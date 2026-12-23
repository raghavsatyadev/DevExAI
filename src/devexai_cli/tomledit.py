"""Format-preserving TOML editor (standard library only, verified with tomllib).

Scans headers, keys, comments, all four TOML string types and brackets to insert/remove entries
without reformatting the rest of the file. Every edit is validated with tomllib.
"""

from __future__ import annotations

import datetime
import json
import re
import tomllib
from dataclasses import dataclass, field
from typing import Any

from .net import DevexError

_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


def loads(text: str, label: str = "<toml>") -> dict[str, Any]:
    raw = text[1:] if text.startswith("\ufeff") else text
    if not raw.strip():
        return {}
    try:
        data = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as e:
        raise DevexError(f"{label}: {e}") from None
    if not isinstance(data, dict):
        raise DevexError(f"{label}: top-level TOML must be a table")
    return data


def _eol(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def format_key(key: str) -> str:
    return key if _BARE_KEY.fullmatch(key) else json.dumps(key, ensure_ascii=False)


def format_path(path: list[str]) -> str:
    return ".".join(format_key(p) for p in path)


def format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(format_value(v) for v in value) + "]"
    if isinstance(value, dict):
        parts = [f"{format_key(k)} = {format_value(v)}" for k, v in value.items()]
        return "{ " + ", ".join(parts) + " }" if parts else "{}"
    raise DevexError(f"unsupported TOML value type: {type(value).__name__}")


def _skip_string(text: str, i: int) -> int:
    n = len(text)
    q = text[i]
    if text[i:i + 3] == q * 3:
        i += 3
        while i < n:
            if q == '"' and text[i] == "\\":
                i += 2
                continue
            if text[i:i + 3] == q * 3:
                i += 3
                while i < n and text[i] == q and i < n:
                    # Up to 2 extra quotes allowed at end of multiline string
                    if text[i:i + 3] == q * 3:
                        break
                    i += 1
                return i
            i += 1
        return n
    i += 1
    while i < n:
        if q == '"' and text[i] == "\\":
            i += 2
            continue
        if text[i] == q:
            return i + 1
        i += 1
    return n


def _skip_balanced(text: str, i: int) -> int:
    open_ch = text[i]
    close_ch = "]" if open_ch == "[" else "}"
    depth = 1
    i += 1
    n = len(text)
    while i < n and depth > 0:
        c = text[i]
        if c in ('"', "'"):
            i = _skip_string(text, i)
        elif c == "#":
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
        elif c == open_ch:
            depth += 1
            i += 1
        elif c == close_ch:
            depth -= 1
            i += 1
        else:
            i += 1
    return i


def _parse_key_path(text: str, i: int, end_chars: str) -> tuple[list[str], int]:
    parts: list[str] = []
    n = len(text)
    while i < n:
        while i < n and text[i] in " \t":
            i += 1
        if i >= n or text[i] in end_chars:
            break
        if text[i] == '"':
            j = _skip_string(text, i)
            parts.append(json.loads(text[i:j]))
            i = j
        elif text[i] == "'":
            j = text.find("'", i + 1)
            if j == -1:
                raise DevexError("unterminated literal key")
            parts.append(text[i + 1:j])
            i = j + 1
        else:
            m = _BARE_KEY.match(text, i)
            if not m:
                raise DevexError(f"invalid TOML key at offset {i}")
            parts.append(m.group(0))
            i = m.end()
        while i < n and text[i] in " \t":
            i += 1
        if i < n and text[i] == ".":
            i += 1
        else:
            break
    return parts, i


@dataclass
class _Entry:
    key: list[str]
    line_start: int
    val_start: int
    val_end: int
    stmt_end: int  # includes trailing comment + eol


@dataclass
class _Section:
    path: list[str]
    is_array: bool
    header_start: int  # -1 for implicit root section
    header_end: int
    end: int = 0
    entries: list[_Entry] = field(default_factory=list)


def _line_end_with_nl(text: str, pos: int) -> int:
    nl = text.find("\n", pos)
    return len(text) if nl == -1 else nl + 1


def _scan(text: str) -> list[_Section]:
    n = len(text)
    i = 1 if text.startswith("\ufeff") else 0
    root = _Section([], False, -1, i)
    sections = [root]
    cur = root
    while i < n:
        line_start = i
        while i < n and text[i] in " \t":
            i += 1
        if i >= n:
            break
        c = text[i]
        if c in "\r\n#":
            i = _line_end_with_nl(text, i)
            continue
        if c == "[":
            cur.end = line_start
            is_arr = i + 1 < n and text[i + 1] == "["
            kstart = i + (2 if is_arr else 1)
            path, j = _parse_key_path(text, kstart, "]")
            hdr_end = _line_end_with_nl(text, j)
            cur = _Section(path, is_arr, line_start, hdr_end)
            sections.append(cur)
            i = hdr_end
            continue
        key, j = _parse_key_path(text, i, "=")
        while j < n and text[j] in " \t":
            j += 1
        if j >= n or text[j] != "=":
            i = _line_end_with_nl(text, j)
            continue
        j += 1
        while j < n and text[j] in " \t":
            j += 1
        val_start = j
        if j < n and text[j] in ('"', "'"):
            val_end = _skip_string(text, j)
        elif j < n and text[j] in ("[", "{"):
            val_end = _skip_balanced(text, j)
        else:
            val_end = j
            while val_end < n and text[val_end] not in "#\r\n":
                val_end += 1
            while val_end > val_start and text[val_end - 1] in " \t":
                val_end -= 1
        stmt_end = _line_end_with_nl(text, val_end)
        cur.entries.append(_Entry(key, line_start, val_start, val_end, stmt_end))
        i = stmt_end
    cur.end = n
    return sections


def has_comments(text: str) -> bool:
    n = len(text)
    i = 1 if text.startswith("\ufeff") else 0
    while i < n:
        c = text[i]
        if c in ('"', "'"):
            i = _skip_string(text, i)
        elif c == "#":
            return True
        else:
            i += 1
    return False


def _scan_bracket_items(text: str, start: int, end: int) -> list[tuple[int, int, int | None]]:
    """Return [(item_start, item_end, comma_pos)] for items in a TOML [...] or {...}."""
    out: list[tuple[int, int, int | None]] = []
    i = start + 1
    limit = end - 1
    while i < limit:
        while i < limit:
            if text[i] in " \t\r\n":
                i += 1
            elif text[i] == "#":
                nl = text.find("\n", i, limit)
                i = limit if nl == -1 else nl + 1
            else:
                break
        if i >= limit:
            break
        istart = i
        iend = i
        while i < limit:
            c = text[i]
            if c in ('"', "'"):
                i = _skip_string(text, i)
                iend = i
            elif c in ("[", "{"):
                i = _skip_balanced(text, i)
                iend = i
            elif c == "#":
                nl = text.find("\n", i, limit)
                i = limit if nl == -1 else nl + 1
            elif c == ",":
                break
            elif c in " \t\r\n":
                i += 1
            else:
                i += 1
                iend = i
        comma = i if i < limit and text[i] == "," else None
        out.append((istart, iend, comma))
        if comma is not None:
            i += 1
    return out


def _find_entry(sections: list[_Section], path: list[str]) -> tuple[_Section, _Entry] | None:
    for sec in sections:
        if sec.is_array:
            continue
        if len(path) >= len(sec.path) and path[:len(sec.path)] == sec.path:
            rem = path[len(sec.path):]
            for e in sec.entries:
                if e.key == rem:
                    return sec, e
    return None


def _append_block(text: str, block: str, eol: str, had_nl: bool) -> str:
    if not text.strip():
        bom = "\ufeff" if text.startswith("\ufeff") else ""
        rest = text[len(bom):]
        sep = eol if rest and not rest.endswith("\n") else ""
        return bom + rest + sep + block + (eol if had_nl else "")
    sep = ("" if text.endswith("\n") else eol) + ("" if text.endswith(eol + eol) else eol)
    return text + sep + block + (eol if had_nl else "")


def _trim_blank_before(text: str, start: int) -> int:
    if start >= 2 and text[start - 2:start] == "\r\n" and (start == 2 or text[start - 3] == "\n"):
        return start - 2
    if start >= 1 and text[start - 1] == "\n" and (start == 1 or text[start - 2] == "\n"):
        return start - 1
    return start


def _check(out: str, label: str) -> str:
    loads(out, label)
    return out


def insert_member(text: str, path: list[str], key: str, value: Any, label: str = "<toml>") -> str:
    loads(text, label)
    eol, had_nl = _eol(text), text.endswith("\n") or not text
    sections = _scan(text)
    if path and (found := _find_entry(sections, path)) is not None:
        _, ent = found
        if text[ent.val_start] == "{":
            items = _scan_bracket_items(text, ent.val_start, ent.val_end)
            rendered = f"{format_key(key)} = {format_value(value)}"
            if not items:
                return _check(text[:ent.val_start + 1] + " " + rendered + " " + text[ent.val_end - 1:], label)
            _, last_end, last_comma = items[-1]
            return _check(text[:last_comma + 1] + " " + rendered + "," + text[last_comma + 1:]
                          if last_comma is not None else text[:last_end] + ", " + rendered + text[last_end:], label)
    line = f"{format_key(key)} = {format_value(value)}"
    if not path:
        root = sections[0]
        if root.entries:
            pos = root.entries[-1].stmt_end
            out = text[:pos] + ("" if text[:pos].endswith("\n") else eol) + line + (eol if had_nl else "") + text[pos:]
        elif len(sections) > 1:
            pos = sections[1].header_start
            out = text[:pos] + line + eol + eol + text[pos:]
        else:
            out = text + (eol if text.strip() and not text.endswith("\n") else "") + line + (eol if had_nl else "")
        return _check(out, label)
    sec = next((s for s in sections if not s.is_array and s.path == path), None)
    if sec is not None:
        pos = sec.entries[-1].stmt_end if sec.entries else sec.header_end
        out = (text[:pos] + ("" if text[:pos].endswith("\n") else eol)
               + line + (eol if (pos < len(text) or had_nl) else "") + text[pos:])
        return _check(out, label)
    return _check(_append_block(text, f"[{format_path(path)}]{eol}{line}", eol, had_nl), label)


def append_item(text: str, path: list[str], value: Any, label: str = "<toml>") -> str:
    loads(text, label)
    eol, had_nl = _eol(text), text.endswith("\n") or not text
    sections = _scan(text)
    if (found := _find_entry(sections, path)) is not None:
        _, ent = found
        if text[ent.val_start] == "[":
            items = _scan_bracket_items(text, ent.val_start, ent.val_end)
            multiline, rendered = "\n" in text[ent.val_start:ent.val_end], format_value(value)
            if not items:
                return _check(text[:ent.val_start + 1] + rendered + text[ent.val_end - 1:], label)
            if not multiline:
                _, last_end, last_comma = items[-1]
                return _check(text[:last_comma + 1] + " " + rendered + "," + text[last_comma + 1:]
                              if last_comma is not None else text[:last_end] + ", " + rendered + text[last_end:], label)
            last_start, last_end, last_comma = items[-1]
            ls = text.rfind("\n", ent.val_start, last_start) + 1
            indent = re.match(r"[ \t]*", text[ls:]).group(0)
            close_pos, anchor = ent.val_end - 1, (last_comma if last_comma is not None else last_end)
            nl = text.find("\n", anchor)
            ins = len(text) if nl == -1 else (nl - 1 if nl > 0 and text[nl - 1] == "\r" else nl)
            if last_comma is not None:
                ins = last_comma + 1 if ins > close_pos else ins
                return _check(text[:ins] + eol + indent + rendered + "," + text[ins:], label)
            if ins > close_pos:
                return _check(text[:last_end] + "," + eol + indent + rendered + text[last_end:], label)
            return _check(text[:last_end] + "," + text[last_end:ins] + eol + indent + rendered + text[ins:], label)
    if isinstance(value, dict):
        lines = [f"[[{format_path(path)}]]", *(f"{format_key(k)} = {format_value(v)}" for k, v in value.items())]
        return _check(_append_block(text, eol.join(lines), eol, had_nl), label)
    return insert_member(text, path[:-1], path[-1], [value], label)


def _keep_comments(chunk: str) -> str:
    return "".join(ln for ln in chunk.splitlines(keepends=True) if ln.lstrip(" \t").startswith("#"))


def _remove_nested_array_item(text: str, sections: list[_Section], arr_path: list[str],
                              gi: int, field_key: str, hi: int, label: str) -> str:
    arr_secs = [s for s in sections if s.is_array and s.path == arr_path]
    if 0 <= gi < len(arr_secs):
        ent = next((e for e in arr_secs[gi].entries if e.key == [field_key]), None)
        if ent is not None and text[ent.val_start] == "[":
            return _check(_remove_bracket_item(
                text, ent.val_start, ent.val_end, _scan_bracket_items(text, ent.val_start, ent.val_end), hi), label)
    if (found := _find_entry(sections, arr_path)) is not None and text[found[1].val_start] == "[":
        outer = _scan_bracket_items(text, found[1].val_start, found[1].val_end)
        if 0 <= gi < len(outer) and text[outer[gi][0]] == "{":
            for fs, fe, _ in _scan_bracket_items(text, outer[gi][0], outer[gi][1]):
                kp, pos = _parse_key_path(text, fs, "=")
                if kp == [field_key] and (br := text.find("[", pos, fe)) != -1:
                    br_end = _skip_balanced(text, br)
                    return _check(_remove_bracket_item(text, br, br_end, _scan_bracket_items(text, br, br_end), hi), label)
    raise DevexError(f"{label}: nested array item not found")


def remove(text: str, path: list[str | int], index: int | None = None, label: str = "<toml>") -> str:
    loads(text, label)
    sections = _scan(text)
    if index is not None and len(path) >= 3 and isinstance(path[-2], int) and isinstance(path[-1], str):
        return _remove_nested_array_item(text, sections, [str(p) for p in path[:-2]], path[-2], path[-1], index, label)
    str_path = [str(p) for p in path]
    if index is None:
        if (found := _find_entry(sections, str_path)) is not None:
            sec, ent = found
            ls, end = ent.line_start, ent.stmt_end
            if not sec.path and len(sec.entries) == 1 and len(sections) > 1:
                end += 2 if text[end:end + 2] == "\r\n" else (1 if text[end:end + 1] == "\n" else 0)
            elif sec.path and len(sec.entries) == 1 and any(
                len(s.path) > len(sec.path) and s.path[:len(sec.path)] == sec.path for s in sections
            ):
                kept = _keep_comments(text[sec.header_end:sec.end])
                return _check(text[:_trim_blank_before(text, sec.header_start)] + kept + text[sec.end:], label)
            if end == len(text) and not text.endswith("\n") and ls > 0:
                ls -= 2 if ls >= 2 and text[ls - 2:ls] == "\r\n" else (1 if text[ls - 1] == "\n" else 0)
            return _check(text[:ls] + text[end:], label)
        if len(str_path) >= 2 and (pf := _find_entry(sections, str_path[:-1])) is not None and text[pf[1].val_start] == "{":
            items = _scan_bracket_items(text, pf[1].val_start, pf[1].val_end)
            for idx, (s, _, _) in enumerate(items):
                if _parse_key_path(text, s, "=")[0] == [str_path[-1]]:
                    return _check(_remove_bracket_item(text, pf[1].val_start, pf[1].val_end, items, idx), label)
        sec = next((s for s in sections if not s.is_array and s.path == str_path), None)
        if sec is not None and not sec.entries:
            kept = _keep_comments(text[sec.header_end:sec.end])
            return _check(text[:_trim_blank_before(text, sec.header_start)] + kept + text[sec.end:], label)
        raise DevexError(f"{label}: {format_path(str_path)!r} not found")

    if (found := _find_entry(sections, str_path)) is not None and text[found[1].val_start] == "[":
        items = _scan_bracket_items(text, found[1].val_start, found[1].val_end)
        idx = index + len(items) if index < 0 else index
        if not (0 <= idx < len(items)):
            raise DevexError(f"{label}: index {index} out of range")
        return _check(_remove_bracket_item(text, found[1].val_start, found[1].val_end, items, idx), label)
    arr_secs = [s for s in sections if s.is_array and s.path == str_path]
    idx = index + len(arr_secs) if index < 0 else index
    if not (0 <= idx < len(arr_secs)):
        raise DevexError(f"{label}: array table {format_path(str_path)!r}[{index}] not found")
    sec = arr_secs[idx]
    block_end = sec.end
    for nxt in sections[sections.index(sec) + 1:]:
        if len(nxt.path) > len(str_path) and nxt.path[:len(str_path)] == str_path:
            block_end = nxt.end
        else:
            break
    kept = _keep_comments(text[sec.header_start:block_end])
    start = sec.header_start if kept else _trim_blank_before(text, sec.header_start)
    return _check(text[:start] + kept + text[block_end:], label)


def _remove_bracket_item(text: str, start: int, end: int, items: list[tuple[int, int, int | None]], idx: int) -> str:
    n, (s, e, c), close_pos = len(items), items[idx], end - 1
    multiline = "\n" in text[start:end]
    if n == 1:
        return text[:start + 1] + text[close_pos:]
    if not multiline:
        if idx < n - 1:
            return text[:s] + text[items[idx + 1][0]:]
        prev_c = items[idx - 1][2]
        assert prev_c is not None
        return text[:prev_c + 1] + text[c + 1:] if c is not None else text[:prev_c] + text[e:]
    ls = text.rfind("\n", start, s)
    if ls != -1 and ls > 0 and text[ls - 1] == "\r":
        ls -= 1
    end_pos = c + 1 if c is not None else e
    limit = items[idx + 1][0] if idx < n - 1 else close_pos
    nl = text.find("\n", end_pos)
    raw_le = len(text) if nl == -1 else (nl - 1 if nl > 0 and text[nl - 1] == "\r" else nl)
    if idx < n - 1 and raw_le > limit:
        return text[:s] + text[limit:]
    le = min(raw_le, limit)
    if idx < n - 1:
        return (text[:ls] + text[le:]) if (ls != -1 and not text[ls:s].strip()) else (text[:s] + text[end_pos:])
    prev_c = items[idx - 1][2]
    assert prev_c is not None
    if ls < prev_c:
        return (text[:s] if c is not None else text[:prev_c]) + text[le:]
    return (text[:ls] + text[le:]) if c is not None else (text[:prev_c] + text[prev_c + 1:ls] + text[le:])
