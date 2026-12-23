"""Merge tool settings fragments into assistant settings files, and cleanly undo them on uninstall.

Supports .claude/settings.json, .claude/settings.local.json, .gemini/settings.json,
.codex/hooks.json (JSON/JSONC) and .codex/config.toml (TOML).
The user's value always wins conflicts. Every edit is re-parsed and compared canonically before writing.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import jsonedit, tomledit
from .files import atomic_write_bytes, current_hash, target
from .merge_rules import (KNOWN_LISTS, MERGEABLE, _SERVER_PARENTS, _is_known_list, _is_risky, _op_key,
                          canonical, dedup_fragment, merge_receipt_union, parse_fragment, split_others)
from .migrate import rewrite_global_paths
from .net import DevexError, sha256

__all__ = [
    "KNOWN_LISTS", "MERGEABLE", "Conflict", "MergePlan", "apply", "canonical",
    "parse_fragment", "plan", "undo", "undo_plan",
]


@dataclass
class Conflict:
    path: list[str]
    tool_value: Any
    user_value: Any


@dataclass
class MergePlan:
    rel: str
    fmt: str
    action: str  # new | merge | same | undo
    before_hash: str | None
    before_text: str
    after_text: str
    created: bool
    ops: list[dict[str, Any]] = field(default_factory=list)
    containers: list[list[str]] = field(default_factory=list)
    conflicts: list[Conflict] = field(default_factory=list)
    risky: list[str] = field(default_factory=list)
    kept_edited: list[str] = field(default_factory=list)
    removed_ops: list[dict[str, Any]] = field(default_factory=list)
    neighbor_keys: list[str] = field(default_factory=list)
    delete_file: bool = False
    fragment_text: str = ""


def _read_settings(root: Path, rel: str, fmt: str) -> tuple[str | None, str, dict[str, Any]]:
    path = target(root, rel)
    if not path.is_file():
        return None, "", {}
    raw_bytes = path.read_bytes()
    h = sha256(raw_bytes)
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as e:
        raise DevexError(f"{path}: not valid UTF-8 ({e}); fix it first, devexai will not rewrite it") from None
    data = jsonedit.parse_root(text, str(path)).value if fmt == "json" else tomledit.loads(text, str(path))
    return h, text, data


def _get_at(data: dict[str, Any], path: list[str]) -> tuple[bool, Any]:
    cur: Any = data
    for seg in path:
        if not isinstance(cur, dict) or seg not in cur:
            return False, None
        cur = cur[seg]
    return True, cur


def _set_at(data: dict[str, Any], path: list[str], value: Any) -> None:
    cur: Any = data
    for seg in path[:-1]:
        cur = cur[seg]
    cur[path[-1]] = copy.deepcopy(value)


def _apply_edit(text: str, fmt: str, op_kind: str, path: list[str], value: Any, label: str) -> str:
    ed = jsonedit if fmt == "json" else tomledit
    if op_kind == "set":
        return ed.insert_member(text, path[:-1], path[-1], value, label)
    if op_kind == "append":
        return ed.append_item(text, path, value, label)
    raise DevexError(f"unknown merge op kind: {op_kind}")


def _verify(text: str, fmt: str, expected: dict[str, Any], rel: str, snippet: str) -> None:
    parsed = jsonedit.parse_root(text, rel).value if fmt == "json" else tomledit.loads(text, rel)
    if canonical(parsed) != canonical(expected):
        raise DevexError(
            f"safety check failed while editing {rel}; nothing was written.\n"
            f"Add this to {rel} by hand:\n{snippet}"
        )


def _undo_in_memory(
    rel: str, fmt: str, text: str, data: dict[str, Any], rec: dict[str, Any],
    others: set[tuple[tuple[str, ...], str, str]] | list[dict[str, Any]],
) -> tuple[str, dict[str, Any], list[dict[str, Any]], list[str], dict[tuple[str, ...], set[tuple[str | None, str]]]]:
    other_keys, other_hooks = split_others(others)
    ed = jsonedit if fmt == "json" else tomledit
    cur_text = text
    cur_data = copy.deepcopy(data)
    removed: list[dict[str, Any]] = []
    kept: list[str] = []
    kept_handlers: dict[tuple[str, ...], set[tuple[str | None, str]]] = {}
    for op in reversed(rec.get("ops", [])):
        path, kind, val = op["path"], op["kind"], op["value"]
        is_hook_group = (
            kind == "append" and len(path) == 2 and path[0] == "hooks"
            and isinstance(val, dict) and isinstance(val.get("hooks"), list) and bool(val["hooks"])
        )
        if not is_hook_group and _op_key(path, kind, val) in other_keys:
            continue
        ok, cur_val = _get_at(cur_data, path)
        if is_hook_group:
            if not ok or not isinstance(cur_val, list):
                if ok:
                    kept.append(".".join(path))
                continue
            m = val.get("matcher") if isinstance(val.get("matcher"), str) else None
            oh = other_hooks.get(tuple(path), set())
            missed = False
            for h in reversed(val["hooks"]):
                ch = canonical(h)
                if (m, ch) in oh:
                    continue
                found_loc = None
                for gi in range(len(cur_val) - 1, -1, -1):
                    g = cur_val[gi]
                    if not isinstance(g, dict) or not isinstance(g.get("hooks"), list):
                        continue
                    gm = g.get("matcher") if isinstance(g.get("matcher"), str) else None
                    if gm != m:
                        continue
                    hi = next((j for j in range(len(g["hooks"]) - 1, -1, -1) if canonical(g["hooks"][j]) == ch), None)
                    if hi is not None:
                        found_loc = (gi, hi)
                        break
                if found_loc is not None:
                    gi, hi = found_loc
                    if len(cur_val[gi]["hooks"]) == 1:
                        cur_text = ed.remove(cur_text, path, gi, rel)
                        cur_val.pop(gi)
                    else:
                        cur_text = ed.remove(cur_text, [*path, gi, "hooks"], hi, rel)
                        cur_val[gi]["hooks"].pop(hi)
                    removed.append({"path": list(path), "kind": "append", "value": {**val, "hooks": [h]}})
                else:
                    missed = True
                    cur_h = {
                        canonical(x) for g in cur_val
                        if isinstance(g, dict) and isinstance(g.get("hooks"), list)
                        for x in g["hooks"]
                    }
                    if ch in cur_h:
                        kept_handlers.setdefault(tuple(path), set()).add((m, ch))
            if missed:
                kept.append(".".join(path))
            continue
        if kind == "set":
            if not ok:
                continue
            if canonical(cur_val) == canonical(val):
                cur_text = ed.remove(cur_text, path, None, rel)
                parent_ok, parent = _get_at(cur_data, path[:-1])
                if parent_ok and isinstance(parent, dict):
                    parent.pop(path[-1], None)
                removed.append(op)
            else:
                kept.append(".".join(path))
        elif kind == "append":
            if not ok or not isinstance(cur_val, list):
                if ok:
                    kept.append(".".join(path))
                continue
            want_c = canonical(val)
            idx = next((i for i in range(len(cur_val) - 1, -1, -1) if canonical(cur_val[i]) == want_c), None)
            if idx is not None:
                cur_text = ed.remove(cur_text, path, idx, rel)
                cur_val.pop(idx)
                removed.append(op)
            else:
                kept.append(".".join(path))
    other_paths = {p for p, _, _ in other_keys}
    for cpath in sorted(rec.get("containers", []), key=len, reverse=True):
        ok, cur_val = _get_at(cur_data, cpath)
        if not ok:
            continue
        if (cur_val == {} or cur_val == []) and not any(op_p[:len(cpath)] == tuple(cpath) for op_p in other_paths):
            removed_c = False
            try:
                cur_text = ed.remove(cur_text, cpath, None, rel)
                removed_c = True
            except DevexError:
                if fmt == "toml":
                    exists_in_text, _ = _get_at(tomledit.loads(cur_text, rel), cpath)
                    removed_c = not exists_in_text
            if removed_c:
                parent_ok, parent = _get_at(cur_data, cpath[:-1])
                if parent_ok and isinstance(parent, dict):
                    parent.pop(cpath[-1], None)
    if fmt == "toml" and removed:
        real = tomledit.loads(cur_text, rel)
        for op in removed:
            for n in range(len(op["path"]), 0, -1):
                p = op["path"][:n]
                ok, v = _get_at(cur_data, p)
                if ok and v in ({}, []) and not _get_at(real, p)[0]:
                    parent_ok, parent = _get_at(cur_data, p[:-1])
                    if parent_ok and isinstance(parent, dict):
                        parent.pop(p[-1], None)
    return cur_text, cur_data, removed, kept, kept_handlers


def _merge_hooks_event(
    path: list[str], tool_groups: list[Any], user_groups: list[Any],
    other_keys: set[tuple[tuple[str, ...], str, str]],
    other_hooks: set[tuple[str | None, str]],
    kept_handlers: set[tuple[str | None, str]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return (ops_to_apply, already_shared_ops) for hooks.<event>."""
    existing: dict[str | None, set[str]] = {}
    for ug in user_groups:
        if isinstance(ug, dict) and isinstance(ug.get("hooks"), list):
            m = ug.get("matcher") if isinstance(ug.get("matcher"), str) else None
            existing.setdefault(m, set()).update(canonical(h) for h in ug["hooks"])
    existing_whole = {canonical(ug) for ug in user_groups}
    to_apply: list[dict[str, Any]] = []
    shared: list[dict[str, Any]] = []
    for tg in tool_groups:
        if isinstance(tg, dict) and isinstance(tg.get("hooks"), list):
            m = tg.get("matcher") if isinstance(tg.get("matcher"), str) else None
            have_handlers = existing.get(m, set())
            missing, shared_h = [], []
            for h in tg["hooks"]:
                ch = canonical(h)
                if (m, ch) in kept_handlers:
                    shared_h.append(h)
                    continue
                if ch not in have_handlers:
                    missing.append(h)
                elif (m, ch) in other_hooks:
                    shared_h.append(h)
            if missing:
                new_group = {**tg, "hooks": missing}
                to_apply.append({"path": list(path), "kind": "append", "value": new_group})
                existing.setdefault(m, set()).update(canonical(h) for h in missing)
            for h in shared_h:
                shared.append({"path": list(path), "kind": "append", "value": {**tg, "hooks": [h]}})
        else:
            if canonical(tg) not in existing_whole:
                to_apply.append({"path": list(path), "kind": "append", "value": tg})
                existing_whole.add(canonical(tg))
            elif _op_key(path, "append", tg) in other_keys:
                shared.append({"path": list(path), "kind": "append", "value": tg})
    return to_apply, shared


def plan(
    root: Path, rel: str, fragment_raw: bytes, old_rec: dict[str, Any] | None,
    others: set[tuple[tuple[str, ...], str, str]] | list[dict[str, Any]],
    *, glob: bool = False, home: Path | None = None,
    shipped: dict[str, bytes] | None = None,
    base_override: tuple[str, str] | None = None,
    omit_keys: set[str] | None = None,
) -> MergePlan:
    rel_key = rel.lower()
    fmt = MERGEABLE[rel_key]
    other_keys, other_hooks = split_others(others)
    frag_data, frag_text = parse_fragment(rel, fragment_raw)
    if omit_keys:
        frag_data = {k: v for k, v in frag_data.items() if k not in omit_keys}
    if glob and home is not None:
        frag_data = rewrite_global_paths(rel, frag_data, home, shipped or {})
    frag_data = dedup_fragment(rel, frag_data)
    if base_override is not None:
        before_hash, before_text = base_override
        before_data = jsonedit.parse_root(before_text, rel).value if fmt == "json" else tomledit.loads(before_text, rel)
        created = False
    else:
        before_hash, before_text, before_data = _read_settings(root, rel, fmt)
        created = before_hash is None if old_rec is None else bool(old_rec.get("created", False))
    neighbor_keys = sorted(before_data.keys())

    base_text, base_data = before_text, copy.deepcopy(before_data)
    removed_ops: list[dict[str, Any]] = []
    kept_edited: list[str] = []
    kept_handlers: dict[tuple[str, ...], set[tuple[str | None, str]]] = {}
    if old_rec is not None and before_hash is not None and base_override is None:
        base_text, base_data, removed_ops, kept_edited, kept_handlers = _undo_in_memory(
            rel, fmt, before_text, before_data, old_rec, others
        )

    cur_text = base_text
    cur_data = copy.deepcopy(base_data)
    recorded_ops: list[dict[str, Any]] = []
    containers: list[list[str]] = []
    conflicts: list[Conflict] = []
    risky: list[str] = []

    def _ensure_container(cpath: list[str], empty_val: Any) -> None:
        nonlocal cur_text
        ok, _ = _get_at(cur_data, cpath)
        if ok:
            return
        if len(cpath) > 1:
            _ensure_container(cpath[:-1], {})
        if fmt == "json":
            cur_text = jsonedit.insert_member(cur_text, cpath[:-1], cpath[-1], empty_val, rel)
        elif isinstance(empty_val, list) and not (len(cpath) == 2 and cpath[0] == "hooks"):
            cur_text = tomledit.insert_member(cur_text, cpath[:-1], cpath[-1], empty_val, rel)
        _set_at(cur_data, cpath, empty_val)
        containers.append(list(cpath))

    def _walk(path: list[str], src: dict[str, Any], dst: dict[str, Any]) -> None:
        nonlocal cur_text
        for k, v in src.items():
            p = [*path, k]
            if k not in dst:
                if isinstance(v, dict) and v and tuple(path) not in _SERVER_PARENTS:
                    _ensure_container(p, {})
                    _, sub = _get_at(cur_data, p)
                    _walk(p, v, sub)
                    continue
                if (len(p) == 2 and p[0] == "hooks" or _is_known_list(rel, p)) and isinstance(v, list):
                    _ensure_container(p, [])
                    for item in v:
                        op = {"path": p, "kind": "append", "value": item}
                        cur_text = _apply_edit(cur_text, fmt, "append", p, item, rel)
                        _, arr = _get_at(cur_data, p)
                        arr.append(copy.deepcopy(item))
                        recorded_ops.append(op)
                else:
                    if len(p) > 1:
                        _ensure_container(p[:-1], {})
                    cur_text = _apply_edit(cur_text, fmt, "set", p, v, rel)
                    _set_at(cur_data, p, v)
                    recorded_ops.append({"path": p, "kind": "set", "value": v})
                if _is_risky(p, v):
                    risky.append(".".join(p))
                continue

            cur_v = dst[k]
            if tuple(path) in _SERVER_PARENTS:
                if canonical(cur_v) == canonical(v):
                    if _op_key(p, "set", v) in other_keys:
                        recorded_ops.append({"path": p, "kind": "set", "value": v})
                else:
                    conflicts.append(Conflict(p, v, cur_v))
                continue

            if isinstance(v, dict) and isinstance(cur_v, dict):
                _walk(p, v, cur_v)
                continue

            if len(p) == 2 and p[0] == "hooks" and isinstance(v, list) and isinstance(cur_v, list):
                to_apply, shared = _merge_hooks_event(
                    p, v, cur_v, other_keys, other_hooks.get(tuple(p), set()), kept_handlers.get(tuple(p), set())
                )
                for op in to_apply:
                    cur_text = _apply_edit(cur_text, fmt, "append", p, op["value"], rel)
                    _, arr = _get_at(cur_data, p)
                    arr.append(copy.deepcopy(op["value"]))
                    recorded_ops.append(op)
                    if _is_risky(p, op["value"]):
                        risky.append(".".join(p))
                recorded_ops.extend(shared)
                continue

            if _is_known_list(rel, p) and isinstance(v, list) and isinstance(cur_v, list):
                have_c = {canonical(x) for x in cur_v}
                for item in v:
                    if canonical(item) not in have_c:
                        op = {"path": p, "kind": "append", "value": item}
                        cur_text = _apply_edit(cur_text, fmt, "append", p, item, rel)
                        _, arr = _get_at(cur_data, p)
                        arr.append(copy.deepcopy(item))
                        have_c.add(canonical(item))
                        recorded_ops.append(op)
                        if _is_risky(p, item):
                            risky.append(".".join(p))
                    elif _op_key(p, "append", item) in other_keys:
                        recorded_ops.append({"path": p, "kind": "append", "value": item})
                continue

            if canonical(cur_v) == canonical(v):
                if _op_key(p, "set", v) in other_keys:
                    recorded_ops.append({"path": p, "kind": "set", "value": v})
                continue

            conflicts.append(Conflict(p, v, cur_v))

    _walk([], frag_data, cur_data)
    if old_rec is not None and base_override is None:
        kept_c = [c for c in old_rec.get("containers", []) if c not in containers and _get_at(cur_data, c)[0]]
        if kept_c:
            containers = kept_c + containers

    if base_override is None and before_hash is None and not recorded_ops and not removed_ops and not containers:
        return MergePlan(
            rel=rel, fmt=fmt, action="same", before_hash=None, before_text="",
            after_text="", created=False, neighbor_keys=neighbor_keys, fragment_text=frag_text,
        )

    same_data = base_override is None and before_hash is not None and canonical(cur_data) == canonical(before_data)
    if same_data and (
        not removed_ops
        or {_op_key(o["path"], o["kind"], o["value"]) for o in recorded_ops}
        == {_op_key(o["path"], o["kind"], o["value"]) for o in (old_rec or {}).get("ops", [])}
    ):
        return MergePlan(
            rel=rel, fmt=fmt, action="same", before_hash=before_hash, before_text=before_text,
            after_text=before_text, created=created, ops=recorded_ops,
            containers=(old_rec or {}).get("containers", containers),
            conflicts=conflicts, risky=[], kept_edited=kept_edited, removed_ops=[],
            neighbor_keys=neighbor_keys, fragment_text=frag_text,
        )

    _verify(cur_text, fmt, cur_data, rel, frag_text)
    action = "new" if before_hash is None else "merge"
    return MergePlan(
        rel=rel, fmt=fmt, action=action, before_hash=before_hash, before_text=before_text,
        after_text=cur_text, created=created, ops=recorded_ops, containers=containers,
        conflicts=conflicts, risky=list(dict.fromkeys(risky)), kept_edited=kept_edited, removed_ops=removed_ops,
        neighbor_keys=neighbor_keys, fragment_text=frag_text,
    )


def undo_plan(
    root: Path, rel: str, rec: dict[str, Any],
    others: set[tuple[tuple[str, ...], str, str]] | list[dict[str, Any]],
) -> MergePlan:
    fmt = rec["format"]
    before_hash, before_text, before_data = _read_settings(root, rel, fmt)
    if before_hash is None:
        return MergePlan(
            rel=rel, fmt=fmt, action="same", before_hash=None, before_text="", after_text="",
            created=bool(rec.get("created", False)),
        )
    after_text, after_data, removed_ops, kept_edited, _ = _undo_in_memory(
        rel, fmt, before_text, before_data, rec, others
    )
    has_c = jsonedit.has_comments(after_text) if fmt == "json" else tomledit.has_comments(after_text)
    delete_file = bool(rec.get("created")) and after_data == {} and not has_c
    if not removed_ops and after_text == before_text and not delete_file:
        return MergePlan(
            rel=rel, fmt=fmt, action="same", before_hash=before_hash, before_text=before_text,
            after_text=before_text, created=bool(rec.get("created", False)), kept_edited=kept_edited,
        )
    _verify(after_text, fmt, after_data, rel, "")
    return MergePlan(
        rel=rel, fmt=fmt, action="undo", before_hash=before_hash, before_text=before_text,
        after_text=after_text, created=bool(rec.get("created", False)),
        removed_ops=removed_ops, kept_edited=kept_edited, delete_file=delete_file,
    )


def apply(
    root: Path, mp: MergePlan, *, on_receipt=None, old_rec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write a planned merge atomically; checks hash immediately before writing."""
    path = target(root, mp.rel)
    if current_hash(path) != mp.before_hash:
        raise DevexError(f"{mp.rel} changed since planning; run devexai install again")
    rec = {"format": mp.fmt, "created": mp.created, "ops": mp.ops, "containers": mp.containers}
    pre_rec = merge_receipt_union(old_rec, rec) if old_rec else rec
    if on_receipt is not None:
        on_receipt(pre_rec)
    try:
        atomic_write_bytes(path, mp.after_text.encode("utf-8"))
    except BaseException:
        if on_receipt is not None:
            try:
                on_receipt(None)
            except OSError:
                pass
        raise
    if on_receipt is not None and pre_rec != rec:
        on_receipt(rec)
    return rec


def undo(root: Path, mp: MergePlan) -> None:
    if mp.action == "same":
        return
    path = target(root, mp.rel)
    if current_hash(path) != mp.before_hash:
        raise DevexError(f"{mp.rel} changed during uninstall; run devexai uninstall again")
    if mp.delete_file:
        path.unlink(missing_ok=True)
    else:
        atomic_write_bytes(path, mp.after_text.encode("utf-8"))
