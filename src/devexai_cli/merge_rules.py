"""Shared constants, canonical comparison, risk classification and fragment validation for merges."""

from __future__ import annotations

import datetime
import json
from typing import Any

from . import jsonedit, tomledit
from .net import DevexError

MERGEABLE: dict[str, str] = {
    ".claude/settings.json": "json",
    ".claude/settings.local.json": "json",
    ".gemini/settings.json": "json",
    ".codex/hooks.json": "json",
    ".codex/config.toml": "toml",
}

KNOWN_LISTS: dict[str, frozenset[tuple[str, ...]]] = {
    ".claude/settings.json": frozenset({
        ("permissions", "allow"),
        ("permissions", "ask"),
        ("permissions", "deny"),
        ("permissions", "additionalDirectories"),
    }),
    ".claude/settings.local.json": frozenset({
        ("permissions", "allow"),
        ("permissions", "ask"),
        ("permissions", "deny"),
        ("permissions", "additionalDirectories"),
    }),
    ".gemini/settings.json": frozenset({
        ("includeDirectories",),
        ("context", "includeDirectories"),
        ("tools", "allowed"),
        ("tools", "exclude"),
    }),
    ".codex/hooks.json": frozenset(),
    ".codex/config.toml": frozenset(),
}

_SERVER_PARENTS = frozenset({("mcpServers",), ("mcp_servers",)})

# Short safe allowlist of purely cosmetic/preference scalar keys; every other key is risky.
_SAFE_PATHS: frozenset[tuple[str, ...]] = frozenset({
    ("model",),
    ("theme",),
    ("language",),
    ("alwaysThinkingEnabled",),
    ("includeCoAuthoredBy",),
    ("ui", "theme"),
})


def canonical(value: Any) -> str:
    """Strict canonical form: True != 1, 1 != 1.0, dict key order normalized."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return f"int:{value}"
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise DevexError("NaN and Infinity are not valid settings values")
        return f"float:{repr(value)}"
    if isinstance(value, str):
        return f"str:{json.dumps(value, ensure_ascii=False)}"
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return f"{type(value).__name__}:{value.isoformat()}"
    if isinstance(value, list):
        return "[" + ",".join(canonical(x) for x in value) + "]"
    if isinstance(value, dict):
        items = [f"{json.dumps(k, ensure_ascii=False)}:{canonical(value[k])}" for k in sorted(value)]
        return "{" + ",".join(items) + "}"
    raise DevexError(f"unsupported settings value type: {type(value).__name__}")


def _op_key(path: list[str], kind: str, value: Any) -> tuple[tuple[str, ...], str, str]:
    return (tuple(path), kind, canonical(value))


def _is_known_list(rel: str, path: list[str]) -> bool:
    if len(path) == 2 and path[0] == "hooks":
        return True
    return tuple(path) in KNOWN_LISTS.get(rel.lower(), frozenset())


def _is_risky(path: list[str], value: Any) -> bool:
    if not path:
        return False
    return not (tuple(path) in _SAFE_PATHS and not isinstance(value, (dict, list)))


def _reject_dates(value: Any, rel: str) -> None:
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        raise DevexError(f"tool's {rel} contains a TOML date/time value, which is not supported")
    if isinstance(value, list):
        for x in value:
            _reject_dates(x, rel)
    elif isinstance(value, dict):
        for v in value.values():
            _reject_dates(v, rel)


def parse_fragment(rel: str, raw: bytes) -> tuple[dict[str, Any], str]:
    fmt = MERGEABLE[rel.lower()]
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise DevexError(f"tool's {rel} is not valid UTF-8") from None
    if fmt == "json":
        data = jsonedit.loads_strict(text, rel)
        if not isinstance(data, dict):
            raise DevexError(f"tool's {rel} must be a JSON object")
        return data, text
    data = tomledit.loads(text, rel)
    _reject_dates(data, rel)
    return data, text


def dedup_fragment(rel: str, data: dict[str, Any]) -> dict[str, Any]:
    """Drop duplicate hook handlers (per event+matcher) and duplicate known-list items in a tool fragment."""
    def _walk(path: list[str], obj: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for k, v in obj.items():
            p = [*path, k]
            if len(p) == 2 and p[0] == "hooks" and isinstance(v, list):
                seen_h: set[tuple[str | None, str]] = set()
                seen_other: set[str] = set()
                groups: list[Any] = []
                for g in v:
                    if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                        m = g.get("matcher") if isinstance(g.get("matcher"), str) else None
                        kept = []
                        for h in g["hooks"]:
                            key = (m, canonical(h))
                            if key not in seen_h:
                                seen_h.add(key)
                                kept.append(h)
                        if kept:
                            groups.append({**g, "hooks": kept})
                    else:
                        cg = canonical(g)
                        if cg not in seen_other:
                            seen_other.add(cg)
                            groups.append(g)
                if groups:
                    out[k] = groups
            elif _is_known_list(rel, p) and isinstance(v, list):
                seen_l: set[str] = set()
                items: list[Any] = []
                for item in v:
                    ci = canonical(item)
                    if ci not in seen_l:
                        seen_l.add(ci)
                        items.append(item)
                out[k] = items
            elif isinstance(v, dict) and tuple(path) not in _SERVER_PARENTS:
                sub = _walk(p, v)
                if sub or not v:
                    out[k] = sub
            else:
                out[k] = v
        return out

    return _walk([], data)


def split_others(
    others: set[tuple[tuple[str, ...], str, str]] | list[dict[str, Any]],
) -> tuple[set[tuple[tuple[str, ...], str, str]], dict[tuple[str, ...], set[tuple[str | None, str]]]]:
    """Return (op_keys, hook_handler_keys_by_path) from either raw op dicts or a legacy op-key set."""
    if isinstance(others, set):
        return others, {}
    op_keys = {_op_key(op["path"], op["kind"], op["value"]) for op in others}
    hooks: dict[tuple[str, ...], set[tuple[str | None, str]]] = {}
    for op in others:
        p = tuple(op["path"])
        if op["kind"] == "append" and len(p) == 2 and p[0] == "hooks":
            val = op["value"]
            if isinstance(val, dict) and isinstance(val.get("hooks"), list):
                m = val.get("matcher") if isinstance(val.get("matcher"), str) else None
                hooks.setdefault(p, set()).update((m, canonical(h)) for h in val["hooks"])
    return op_keys, hooks


def merge_receipt_union(old_rec: dict[str, Any], new_rec: dict[str, Any]) -> dict[str, Any]:
    """Combine old and new merge receipt entries so a crash before or after writing still uninstalls cleanly."""
    ops = list(old_rec.get("ops", []))
    seen = {_op_key(o["path"], o["kind"], o["value"]) for o in ops}
    for o in new_rec.get("ops", []):
        k = _op_key(o["path"], o["kind"], o["value"])
        if k not in seen:
            ops.append(o)
            seen.add(k)
    containers = list(old_rec.get("containers", []))
    for c in new_rec.get("containers", []):
        if c not in containers:
            containers.append(c)
    containers.sort(key=len)
    return {
        "format": new_rec["format"],
        "created": bool(old_rec.get("created") or new_rec.get("created")),
        "ops": ops,
        "containers": containers,
    }
