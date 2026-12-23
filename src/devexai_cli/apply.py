"""Write phase for `devexai install`: files, settings backups + merges, status line, then removals.

Split out of tools.py to keep both modules small and focused.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from . import merge, migrate, statusline
from .files import (RECEIPT_SCHEMA, atomic_write_bytes, atomic_write_text, current_hash, load_receipt, made_dirs,
                    save_receipt, target)
from .net import STATE, DevexError, plain, sha256


def _unique_backup(state: Path, name: str, rel: str) -> str:
    base = f"backup/{name}/{rel}"
    cand, n = base, 1
    while target(state, cand).exists():
        cand = f"{base}.{n}"
        n += 1
    return cand


def refresh_same(receipt: dict[str, Any], rel: str, digest: str) -> bool:
    """Keep receipt hash and key casing in sync when a tracked file already matches on disk."""
    files_map = receipt.setdefault("files", {})
    backups_map = receipt.setdefault("backups", {})
    old_key = next((k for k in files_map if k.lower() == rel.lower()), None)
    if old_key is None:
        return False
    changed = False
    if old_key != rel:
        files_map.pop(old_key)
        if old_key in backups_map:
            backups_map[rel] = backups_map.pop(old_key)
        changed = True
    if files_map.get(rel) != digest:
        files_map[rel] = digest
        changed = True
    return changed


def backup_settings(root: Path, name: str, rel: str, raw_bytes: bytes) -> str:
    """Save a pre-merge copy of a settings file under .devex/backup/<tool>/<file> (mode 0600)
    at a free name, after ensuring .devex/backup/.gitignore contains '*'."""
    state = root / STATE
    backup_root = state / "backup"
    atomic_write_text(backup_root / ".gitignore", "*\n")
    bp_rel = _unique_backup(state, name, rel)
    dest = target(state, bp_rel)
    atomic_write_bytes(dest, raw_bytes, mode=0o600)
    return bp_rel


def handoff_merge_ownership(
    root: Path, name: str, receipt: dict[str, Any], *, own_receipt: dict[str, Any] | None = None,
) -> bool:
    """Transfer `created` and `containers` to a remaining tool (or own status line) sharing the same file.
    Returns True if every `created` flag was transferred (or none was set)."""
    merges = receipt.get("merges") or {}
    if not merges:
        return True
    others: list[tuple[str, dict[str, Any]]] = []
    for path in sorted((root / STATE).glob("*.json")):
        if path.stem != name and (data := load_receipt(root, path.stem)):
            others.append((path.stem, data))
    all_created_handed = True
    for rel, rec in merges.items():
        if not rec.get("created") and not rec.get("containers"):
            continue
        created_handed = not rec.get("created")
        for other_name, other_data in others:
            other_m = (other_data.get("merges") or {}).get(rel)
            if other_m is None:
                continue
            changed = False
            if rec.get("created") and not other_m.get("created"):
                other_m["created"] = True
                changed = True
            if rec.get("created"):
                created_handed = True
            existing_c = other_m.setdefault("containers", [])
            missing_c = [c for c in rec.get("containers", []) if c not in existing_c]
            if missing_c:
                other_m["containers"] = sorted(existing_c + missing_c, key=len)
                changed = True
            if changed:
                save_receipt(root, other_name, other_data)
            break
        if not created_handed:
            own_s = (own_receipt or {}).get("settings")
            if own_s and own_s.get("file", "").lower() == rel.lower():
                own_s["created"] = True
                created_handed = True
        if not created_handed:
            for other_name, other_data in others:
                other_s = other_data.get("settings")
                if other_s and other_s.get("file", "").lower() == rel.lower():
                    if not other_s.get("created"):
                        other_s["created"] = True
                        save_receipt(root, other_name, other_data)
                    created_handed = True
                    break
        if not created_handed:
            all_created_handed = False
    return all_created_handed


def handoff_setting_created(
    root: Path, name: str, setting: dict[str, Any] | None, *, own_receipt: dict[str, Any] | None = None,
) -> None:
    """Transfer `created` from a removed status line to a remaining merge or status line on the same file."""
    if not setting or not setting.get("created"):
        return
    sf = setting.get("file", "").lower()
    if not sf:
        return
    for rel, rec in ((own_receipt or {}).get("merges") or {}).items():
        if rel.lower() == sf:
            rec["created"] = True
            return
    for path in sorted((root / STATE).glob("*.json")):
        if path.stem == name:
            continue
        other_data = load_receipt(root, path.stem)
        if not other_data:
            continue
        for rel, other_m in (other_data.get("merges") or {}).items():
            if rel.lower() == sf:
                if not other_m.get("created"):
                    other_m["created"] = True
                    save_receipt(root, path.stem, other_data)
                return
        other_s = other_data.get("settings")
        if other_s and other_s.get("file", "").lower() == sf:
            if not other_s.get("created"):
                other_s["created"] = True
                save_receipt(root, path.stem, other_data)
            return


def apply_install(
    root: Path, name: str, receipt: dict[str, Any], steps: list[tuple[str, str]],
    files: dict[str, bytes], merge_plans: list[merge.MergePlan],
    status: tuple[str, str, str] | None, settings_file: str, force: bool,
    *, mig: migrate.MigrationPlan | None = None, out=print,
) -> list[Path]:
    """Apply file writes, settings merges/restores, status line, and finally dropped-file removals.
    Returns any old migration backup paths that are safe to unlink after every write succeeds."""
    state = root / STATE
    removals: list[str] = []
    post_unlink: list[Path] = []
    deferred = mig.deferred_legacy if mig is not None else {}
    restore_only = mig.restore_only if mig is not None else {}

    # 1. Write / update / replace tool files first (before merges reference them)
    for action, rel in steps:
        if action == "remove":
            removals.append(rel)
            continue
        if action == "same":
            if refresh_same(receipt, rel, sha256(files[rel])):
                save_receipt(root, name, receipt)
            continue
        path = target(root, rel)
        old_key = next((k for k in receipt["files"] if k.lower() == rel.lower() and k != rel), None)
        if old_key is not None:
            receipt["files"].pop(old_key, None)
            if old_key in receipt["backups"]:
                receipt["backups"][rel] = receipt["backups"].pop(old_key)
        if action == "replace":
            backup = _unique_backup(state, name, rel)
            bp = target(state, backup)
            bp.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, bp)
            if prev := receipt["backups"].get(rel):
                receipt.setdefault("prior_backups", []).append(prev)
            receipt["backups"][rel] = backup
        receipt["dirs"] += [d for d in made_dirs(root, rel) if d not in receipt["dirs"]]
        prev_digest = receipt["files"].get(rel)
        receipt["files"][rel] = sha256(files[rel])
        save_receipt(root, name, receipt)
        try:
            atomic_write_bytes(path, files[rel])
        except BaseException:
            if prev_digest is None:
                receipt["files"].pop(rel, None)
            else:
                receipt["files"][rel] = prev_digest
            try:
                save_receipt(root, name, receipt)
            except OSError:
                pass
            raise

    # 2. Apply settings merges: backup (mode 0600 + .gitignore), receipt, atomic write
    merges_rec = receipt.setdefault("merges", {})
    for mp in merge_plans:
        if mp.action == "same":
            # Ensure shared ownership ops are persisted whenever they differ from the receipt
            existing_m = merges_rec.get(mp.rel)
            if mp.ops and (existing_m is None or merge.canonical(existing_m.get("ops", [])) != merge.canonical(mp.ops)):
                merges_rec[mp.rel] = {
                    "format": mp.fmt, "created": mp.created, "ops": mp.ops, "containers": mp.containers,
                }
                receipt["schema"] = RECEIPT_SCHEMA
                save_receipt(root, name, receipt)
            elif not mp.ops and existing_m is not None:
                handed = handoff_merge_ownership(root, name, {"merges": {mp.rel: existing_m}}, own_receipt=receipt)
                if existing_m.get("created") and not handed:
                    merges_rec[mp.rel] = {"format": mp.fmt, "created": True, "ops": [], "containers": []}
                else:
                    merges_rec.pop(mp.rel, None)
                receipt["schema"] = RECEIPT_SCHEMA
                save_receipt(root, name, receipt)
            continue
        if mp.before_hash is not None:
            sbp = backup_settings(root, name, mp.rel, mp.before_text.encode("utf-8"))
            receipt.setdefault("settings_backups", []).append(sbp)
        receipt["dirs"] += [d for d in made_dirs(root, mp.rel) if d not in receipt["dirs"]]
        prev_merge = merges_rec.get(mp.rel)

        def _on_merge_receipt(rec: dict[str, Any] | None, rel: str = mp.rel, prev=prev_merge) -> None:
            if rec is None:
                if prev is None:
                    merges_rec.pop(rel, None)
                else:
                    merges_rec[rel] = prev
            else:
                merges_rec[rel] = rec
            receipt["schema"] = RECEIPT_SCHEMA
            save_receipt(root, name, receipt)

        merges_rec[mp.rel] = merge.apply(root, mp, on_receipt=_on_merge_receipt, old_rec=prev_merge)
        if not mp.ops:
            handed = handoff_merge_ownership(root, name, {"merges": {mp.rel: merges_rec[mp.rel]}}, own_receipt=receipt)
            if merges_rec[mp.rel].get("created") and not handed:
                merges_rec[mp.rel] = {"format": mp.fmt, "created": True, "ops": [], "containers": []}
            else:
                merges_rec.pop(mp.rel, None)
            save_receipt(root, name, receipt)
        if mp.rel.lower() in deferred:
            orig_rel, _, bp_rel = deferred[mp.rel.lower()]
            receipt["files"].pop(orig_rel, None)
            receipt["backups"].pop(orig_rel, None)
            if bp_rel:
                post_unlink.append(target(state, bp_rel))
            save_receipt(root, name, receipt)

    # 2b. Apply restore_only legacy settings (before status line so statusLine sees the restored file)
    for rel_key, (have, base_bytes, bp) in restore_only.items():
        path = target(root, rel_key)
        if current_hash(path) != have:
            raise DevexError(f"{rel_key} changed while waiting for confirmation; run devexai install again")
        atomic_write_bytes(path, base_bytes)
        if rel_key in deferred:
            orig_rel, _, _ = deferred[rel_key]
            receipt["files"].pop(orig_rel, None)
            receipt["backups"].pop(orig_rel, None)
            save_receipt(root, name, receipt)
        post_unlink.append(bp)

    # 3. Status line (planned again on the merged/restored text)
    if status:
        want = statusline.entry(root, status[1], status[2])
        s_action, s_problem = statusline.plan(root, settings_file, want, receipt.get("settings"), force)
        if s_problem:
            raise DevexError(f"not installing, to keep your settings: {s_problem}\n"
                             "Add --force to replace it (the old value is kept to put back on uninstall).")
        if s_action != "same":
            receipt["dirs"] += [d for d in made_dirs(root, settings_file) if d not in receipt["dirs"]]

            def _save_setting(rec: dict | None) -> None:
                if rec is None:
                    receipt.pop("settings", None)
                else:
                    receipt["settings"] = rec
                save_receipt(root, name, receipt)

            receipt["settings"] = statusline.apply(
                root, settings_file, want, receipt.get("settings"), on_receipt=_save_setting
            )
    elif receipt.get("settings"):
        ds = receipt["settings"]
        statusline.undo(root, ds)
        for old_val in ds.get("history", []):
            cmd = (statusline.describe(old_val)
                   if isinstance(old_val, dict) and isinstance(old_val.get("command"), str)
                   else plain(json.dumps(old_val)))
            out(f"  prior {ds['file']} {statusline.KEY}: {cmd}")
        handoff_setting_created(root, name, ds, own_receipt=receipt)
        receipt.pop("settings", None)
        save_receipt(root, name, receipt)

    # 4. Remove dropped files last, so no hook points at a missing script
    for rel in removals:
        path = target(root, rel)
        have = current_hash(path)
        digest = receipt["files"].get(rel)
        if rel in receipt["backups"]:
            bp = target(state, receipt["backups"][rel])
            if have == digest or have is None:
                if bp.is_file():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(bp, path)
                    bp.unlink()
                receipt["backups"].pop(rel, None)
            else:
                out(f"  kept edited {rel} (original backup at {bp})")
        elif have == digest:
            path.unlink()
        receipt["files"].pop(rel, None)
        save_receipt(root, name, receipt)

    if merges_rec:
        receipt["schema"] = RECEIPT_SCHEMA
    save_receipt(root, name, receipt)
    return post_unlink
