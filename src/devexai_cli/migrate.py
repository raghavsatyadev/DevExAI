"""Old-receipt migration and --global path rewriting for settings merges."""

from __future__ import annotations

import copy
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .files import RECEIPT_SCHEMA, atomic_write_bytes, current_hash, load_receipt, save_receipt, target
from .net import STATE, DevexError

_PROJECT_DIR_RE = re.compile(
    r"""(?P<q>["']?)\$\{?(?:CLAUDE|GEMINI)_PROJECT_DIR\}?(?P=q)/(?P<sub>[^\s"']+)"""
)
_CODEX_REL_RE = re.compile(r"(?<![A-Za-z0-9_./-])(\.codex/[^\s\"']+)")


def rewrite_global_paths(rel: str, data: dict[str, Any], home: Path, shipped: dict[str, bytes]) -> dict[str, Any]:
    """For --global installs, rewrite $CLAUDE_PROJECT_DIR / $GEMINI_PROJECT_DIR / relative .codex/ paths
    only when they point to a file shipped by the tool."""
    shipped_ci = {p.lower(): p for p in shipped}
    is_codex = rel.lower().startswith(".codex/")

    def _quote_if_needed(resolved: str, start: int, text: str) -> str:
        if start > 0 and text[start - 1] in ('"', "'"):
            return resolved
        return f'"{resolved}"'

    def _rewrite_str(s: str) -> str:
        def _rep_env(m: re.Match[str]) -> str:
            sub = m.group("sub").lstrip("/")
            if sub.lower() not in shipped_ci:
                return m.group(0)
            resolved = (home / shipped_ci[sub.lower()]).as_posix()
            return _quote_if_needed(resolved, m.start(), s)

        out = _PROJECT_DIR_RE.sub(_rep_env, s)
        if is_codex:
            def _rep_codex(m: re.Match[str]) -> str:
                sub = m.group(1)
                if sub.lower() not in shipped_ci:
                    return m.group(0)
                resolved = (home / shipped_ci[sub.lower()]).as_posix()
                return _quote_if_needed(resolved, m.start(), out)

            out = _CODEX_REL_RE.sub(_rep_codex, out)
        return out

    def _walk(v: Any) -> Any:
        if isinstance(v, str):
            return _rewrite_str(v)
        if isinstance(v, list):
            return [_walk(x) for x in v]
        if isinstance(v, dict):
            return {k: _walk(val) for k, val in v.items()}
        return v

    return _walk(data)


def _ops_from_data(rel: str, data: dict[str, Any], server_parents, is_known_list) -> tuple[list[dict], list[list[str]]]:
    ops: list[dict[str, Any]] = []
    containers: list[list[str]] = []

    def _walk(path: list[str], obj: dict[str, Any]) -> None:
        for k, v in obj.items():
            p = [*path, k]
            if tuple(path) in server_parents:
                ops.append({"path": p, "kind": "set", "value": v})
            elif isinstance(v, dict):
                containers.append(p)
                _walk(p, v)
            elif is_known_list(rel, p) and isinstance(v, list):
                containers.append(p)
                for item in v:
                    ops.append({"path": p, "kind": "append", "value": item})
            else:
                ops.append({"path": p, "kind": "set", "value": v})

    _walk([], data)
    return ops, containers


def _unique_backup(state: Path, name: str, rel: str) -> str:
    base = f"backup/{name}/{rel}"
    cand, n = base, 1
    while target(state, cand).exists():
        cand = f"{base}.{n}"
        n += 1
    return cand


@dataclass
class MigrationPlan:
    receipt: dict[str, Any]
    base_overrides: dict[str, tuple[str, str]] = field(default_factory=dict)  # rel_key -> (disk_hash, base_text)
    deferred_legacy: dict[str, tuple[str, str, str | None]] = field(default_factory=dict)  # rel_key -> (orig_rel, digest, bp_rel)
    preserve_backups: list[tuple[str, str]] = field(default_factory=list)  # (rel, old_backup_rel)
    restore_only: dict[str, tuple[str, bytes, Path]] = field(default_factory=dict)
    messages: list[str] = field(default_factory=list)
    changed: bool = False


def plan_migration(
    root: Path, receipt: dict[str, Any], *, shipping_frags: set[str] | None = None,
    for_other: bool = False, other_name: str = "", only_rels: set[str] | None = None,
) -> MigrationPlan:
    """Plan old-receipt migration purely in memory without touching disk."""
    from . import jsonedit, merge, tomledit

    files_map = receipt.get("files") or {}
    legacy = [
        rel for rel in list(files_map)
        if rel.lower() in merge.MERGEABLE and (only_rels is None or rel.lower() in only_rels)
    ]
    if not legacy:
        return MigrationPlan(receipt=receipt)
    rec = copy.deepcopy(receipt)
    backups = rec.setdefault("backups", {})
    merges = rec.setdefault("merges", {})
    state = root / STATE
    mp = MigrationPlan(receipt=rec, changed=True)
    for rel in legacy:
        rel_key = rel.lower()
        fmt = merge.MERGEABLE[rel_key]
        path = target(root, rel)
        have = current_hash(path)
        digest = rec["files"].get(rel)
        bp_rel = backups.get(rel)
        bp = target(state, bp_rel) if bp_rel else None
        if have is not None and have == digest:
            raw = path.read_bytes()
            if bp is not None and bp.is_file():
                if for_other:
                    raise DevexError(
                        f"{rel} is owned by an older install of {other_name} with a backup of your original settings; "
                        f"update or uninstall {other_name} first"
                    )
                base_bytes = bp.read_bytes()
                try:
                    base_text = base_bytes.decode("utf-8")
                except UnicodeDecodeError as e:
                    raise DevexError(f"{bp}: backup is not valid UTF-8 ({e}); fix it first") from None
                if fmt == "json":
                    jsonedit.parse_root(base_text, str(bp))
                else:
                    tomledit.loads(base_text, str(bp))
                if shipping_frags is None or rel_key in shipping_frags:
                    mp.base_overrides[rel_key] = (have, base_text)
                else:
                    mp.restore_only[rel_key] = (have, base_bytes, bp)
                mp.deferred_legacy[rel_key] = (rel, digest, bp_rel)
                backups.pop(rel, None)
            else:
                frag_data, _ = merge.parse_fragment(rel_key, raw)
                ops, containers = _ops_from_data(rel_key, frag_data, merge._SERVER_PARENTS, merge._is_known_list)
                merges[rel_key] = {"format": fmt, "created": True, "ops": ops, "containers": containers}
        else:
            mp.messages.append(f"  keeping edited {rel} as user-owned settings (migrated old receipt)")
            if bp is not None and bp.is_file():
                mp.preserve_backups.append((rel, backups[rel]))
                backups.pop(rel, None)
        rec["files"].pop(rel, None)
    rec["schema"] = RECEIPT_SCHEMA
    return mp


def prepare_preserve_backups(root: Path, name: str, receipt: dict[str, Any], mp: MigrationPlan) -> None:
    """Copy backups of edited legacy files into prior_backups, save receipt, then delete old copies."""
    if not mp.preserve_backups:
        return
    state = root / STATE
    to_unlink: list[Path] = []
    for rel, old_bp_rel in mp.preserve_backups:
        old_bp = target(state, old_bp_rel)
        if old_bp.is_file():
            new_rel = _unique_backup(state, name, rel)
            new_bp = target(state, new_rel)
            new_bp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old_bp, new_bp)
            receipt.setdefault("prior_backups", []).append(new_rel)
            to_unlink.append(old_bp)
        receipt.get("backups", {}).pop(rel, None)
    receipt["schema"] = RECEIPT_SCHEMA
    save_receipt(root, name, receipt)
    for old_bp in to_unlink:
        old_bp.unlink(missing_ok=True)


def commit_migration(root: Path, name: str, receipt: dict[str, Any], mp: MigrationPlan) -> None:
    """Persist planned migration changes when no settings merge/write follows (never deletes backups early)."""
    if not mp.changed:
        return
    prepare_preserve_backups(root, name, receipt, mp)
    receipt["schema"] = RECEIPT_SCHEMA
    save_receipt(root, name, receipt)


def plan_other_migrations(root: Path, skip_name: str, rels: set[str]) -> list[tuple[str, MigrationPlan]]:
    """Plan migrations for any other installed tool with a legacy whole-file receipt for `rels`."""
    out: list[tuple[str, MigrationPlan]] = []
    for path in sorted((root / STATE).glob("*.json")):
        if path.stem == skip_name:
            continue
        data = load_receipt(root, path.stem)
        if not data:
            continue
        if any(k.lower() in rels for k in (data.get("files") or {})):
            mp = plan_migration(root, data, for_other=True, other_name=path.stem, only_rels=rels)
            if mp.changed:
                out.append((path.stem, mp))
    return out


def commit_other_migrations(root: Path, other_migs: list[tuple[str, MigrationPlan]]) -> None:
    """Persist migrations for other tools before a new tool merges into the same settings file."""
    for other_name, mp in other_migs:
        commit_migration(root, other_name, mp.receipt, mp)
