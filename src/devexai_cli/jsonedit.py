"""Format-preserving JSON / JSONC editor (standard library only).

Preserves comments (// and /* */), key order, indentation, line endings, BOM, trailing commas and
non-ASCII text. Rejects invalid syntax, duplicate keys and non-object roots with file, line and column.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .net import DevexError

_NUM_RE = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


@dataclass
class Member:
    key: str
    key_start: int
    key_end: int
    colon_pos: int
    value: Node
    comma_pos: int | None = None


@dataclass
class Item:
    value: Node
    comma_pos: int | None = None


@dataclass
class Node:
    kind: str  # object | array | string | number | bool | null
    start: int
    end: int
    value: Any
    members: list[Member] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)


class _Scanner:
    def __init__(self, text: str, label: str):
        self.text = text
        self.label = label
        self.n = len(text)
        self.pos = 1 if text.startswith("\ufeff") else 0
        self.saw_comment = False

    def _err(self, msg: str, pos: int | None = None) -> DevexError:
        p = self.pos if pos is None else pos
        line = self.text.count("\n", 0, p) + 1
        col = p - self.text.rfind("\n", 0, p)
        return DevexError(f"{self.label}:{line}:{col}: {msg}")

    def skip_ws(self) -> None:
        t, n, i = self.text, self.n, self.pos
        while i < n:
            c = t[i]
            if c in " \t\r\n":
                i += 1
            elif c == "/" and i + 1 < n and t[i + 1] == "/":
                self.saw_comment = True
                nl = t.find("\n", i + 2)
                i = n if nl == -1 else nl + 1
            elif c == "/" and i + 1 < n and t[i + 1] == "*":
                self.saw_comment = True
                end = t.find("*/", i + 2)
                if end == -1:
                    raise self._err("unterminated block comment", i)
                i = end + 2
            else:
                break
        self.pos = i

    def parse_value(self) -> Node:
        self.skip_ws()
        if self.pos >= self.n:
            raise self._err("unexpected end of JSON")
        c = self.text[self.pos]
        if c == "{":
            return self._parse_object()
        if c == "[":
            return self._parse_array()
        if c == '"':
            return self._parse_string()
        if c in "-0123456789":
            return self._parse_number()
        if self.text.startswith("true", self.pos):
            s = self.pos
            self.pos += 4
            return Node("bool", s, self.pos, True)
        if self.text.startswith("false", self.pos):
            s = self.pos
            self.pos += 5
            return Node("bool", s, self.pos, False)
        if self.text.startswith("null", self.pos):
            s = self.pos
            self.pos += 4
            return Node("null", s, self.pos, None)
        raise self._err(f"unexpected character {c!r}")

    def _parse_string(self) -> Node:
        start = self.pos
        t, n, i = self.text, self.n, start + 1
        while i < n:
            c = t[i]
            if c == '"':
                end = i + 1
                try:
                    val = json.loads(t[start:end])
                except ValueError as e:
                    raise self._err(f"invalid string: {e.msg}", start) from None
                self.pos = end
                return Node("string", start, end, val)
            if c == "\\":
                i += 2
            elif ord(c) < 0x20:
                raise self._err("unescaped control character in string", i)
            else:
                i += 1
        raise self._err("unterminated string", start)

    def _parse_number(self) -> Node:
        m = _NUM_RE.match(self.text, self.pos)
        if not m:
            raise self._err("invalid number")
        raw = m.group(0)
        try:
            val = json.loads(raw)
        except ValueError as e:
            raise self._err(f"invalid number: {e.msg}") from None
        start, end = m.start(), m.end()
        self.pos = end
        return Node("number", start, end, val)

    def _parse_object(self) -> Node:
        start = self.pos
        self.pos += 1
        members: list[Member] = []
        data: dict[str, Any] = {}
        self.skip_ws()
        if self.pos < self.n and self.text[self.pos] == "}":
            self.pos += 1
            return Node("object", start, self.pos, data, members=members)
        while True:
            self.skip_ws()
            if self.pos >= self.n or self.text[self.pos] != '"':
                raise self._err("expected property name")
            knode = self._parse_string()
            if knode.value in data:
                raise self._err(f"duplicate key {knode.value!r}", knode.start)
            self.skip_ws()
            if self.pos >= self.n or self.text[self.pos] != ":":
                raise self._err("expected ':' after key")
            colon = self.pos
            self.pos += 1
            vnode = self.parse_value()
            data[knode.value] = vnode.value
            self.skip_ws()
            comma = None
            if self.pos < self.n and self.text[self.pos] == ",":
                comma = self.pos
                self.pos += 1
                self.skip_ws()
                if self.pos < self.n and self.text[self.pos] == "}":
                    members.append(Member(knode.value, knode.start, knode.end, colon, vnode, comma))
                    self.pos += 1
                    return Node("object", start, self.pos, data, members=members)
                members.append(Member(knode.value, knode.start, knode.end, colon, vnode, comma))
                continue
            members.append(Member(knode.value, knode.start, knode.end, colon, vnode, None))
            if self.pos < self.n and self.text[self.pos] == "}":
                self.pos += 1
                return Node("object", start, self.pos, data, members=members)
            raise self._err("expected ',' or '}'")

    def _parse_array(self) -> Node:
        start = self.pos
        self.pos += 1
        items: list[Item] = []
        data: list[Any] = []
        self.skip_ws()
        if self.pos < self.n and self.text[self.pos] == "]":
            self.pos += 1
            return Node("array", start, self.pos, data, items=items)
        while True:
            vnode = self.parse_value()
            data.append(vnode.value)
            self.skip_ws()
            comma = None
            if self.pos < self.n and self.text[self.pos] == ",":
                comma = self.pos
                self.pos += 1
                self.skip_ws()
                if self.pos < self.n and self.text[self.pos] == "]":
                    items.append(Item(vnode, comma))
                    self.pos += 1
                    return Node("array", start, self.pos, data, items=items)
                items.append(Item(vnode, comma))
                continue
            items.append(Item(vnode, None))
            if self.pos < self.n and self.text[self.pos] == "]":
                self.pos += 1
                return Node("array", start, self.pos, data, items=items)
            raise self._err("expected ',' or ']'")


def parse(text: str, label: str = "<json>") -> Node:
    """Parse JSON/JSONC text into a positioned Node tree. Empty/whitespace-only text is an empty object."""
    sc = _Scanner(text, label)
    sc.skip_ws()
    if sc.pos >= sc.n:
        return Node("object", sc.pos, sc.pos, {})
    node = sc.parse_value()
    sc.skip_ws()
    if sc.pos < sc.n:
        raise sc._err("unexpected trailing content")
    return node


def parse_root(text: str, label: str = "<json>") -> Node:
    node = parse(text, label)
    if node.kind != "object":
        raise DevexError(f"{label}: top-level value must be a JSON object")
    return node


def loads(text: str, label: str = "<json>") -> Any:
    return parse(text, label).value


def loads_strict(text: str, label: str = "<json>") -> Any:
    """Parse strict JSON (no comments, no trailing commas, no duplicate keys)."""
    sc = _Scanner(text, label)
    node = parse(text, label)
    if sc.saw_comment:
        raise DevexError(f"{label}: comments are not allowed in tool settings fragments")
    try:
        json.loads(text.lstrip("\ufeff"))
    except ValueError as e:
        raise DevexError(f"{label}: invalid strict JSON: {e}") from None
    return node.value


def has_comments(text: str) -> bool:
    sc = _Scanner(text, "<json>")
    try:
        sc.skip_ws()
        if sc.pos < sc.n:
            sc.parse_value()
            sc.skip_ws()
    except DevexError:
        return True
    return sc.saw_comment


def _eol(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _line_indent(text: str, pos: int) -> str:
    ls = text.rfind("\n", 0, pos) + 1
    i = ls
    while i < len(text) and text[i] in " \t":
        i += 1
    return text[ls:i]


def _indent_unit(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("\t"):
            return "\t"
        stripped = line.lstrip(" ")
        if stripped and len(line) > len(stripped):
            return " " * (len(line) - len(stripped))
    return "  "


def _dump(value: Any, base_indent: str, unit: str, eol: str, *, multiline: bool) -> str:
    if not multiline:
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2)
    if "\n" not in raw:
        return raw
    lines = raw.split("\n")
    out = [lines[0]]
    for ln in lines[1:]:
        spaces = len(ln) - len(ln.lstrip(" "))
        depth = spaces // 2
        out.append(base_indent + unit * depth + ln.lstrip(" "))
    return eol.join(out)


def _locate(root: Node, path: list[str | int], label: str) -> Node:
    cur = root
    for seg in path:
        if isinstance(seg, int):
            if cur.kind != "array" or not (0 <= seg < len(cur.items)):
                raise DevexError(f"{label}: invalid array index {seg}")
            cur = cur.items[seg].value
            continue
        if cur.kind != "object":
            raise DevexError(f"{label}: expected object at {'.'.join(str(p) for p in path)}")
        found = next((m.value for m in cur.members if m.key == seg), None)
        if found is None:
            raise DevexError(f"{label}: missing key {seg!r}")
        cur = found
    return cur


def _line_end(text: str, pos: int) -> int:
    nl = text.find("\n", pos)
    if nl == -1:
        return len(text)
    return nl - 1 if nl > 0 and text[nl - 1] == "\r" else nl


def _ensure_root_object(text: str) -> tuple[str, bool]:
    """If text has no root object (empty/comments only), materialize '{}' and report whether it was empty."""
    sc = _Scanner(text, "<json>")
    sc.skip_ws()
    if sc.pos >= sc.n:
        bom = "\ufeff" if text.startswith("\ufeff") else ""
        eol = _eol(text)
        rest = text[len(bom):]
        if rest and not rest.endswith("\n"):
            rest += eol
        return bom + rest + "{}" + eol, True
    return text, False


def _insert_into(text: str, container: Node, last_val_end: int | None, last_start: int | None,
                 last_comma: int | None, rendered_single: str, render_multi, *, force_multi: bool = False) -> str:
    eol, unit = _eol(text), _indent_unit(text)
    inner = text[container.start:container.end]
    multiline = "\n" in inner or force_multi
    if last_val_end is None:
        if multiline:
            p_indent = _line_indent(text, container.start)
            c_indent = p_indent + unit
            rendered = render_multi(c_indent, unit, eol)
            if "\n" in inner:
                close_ls = text.rfind("\n", container.start, container.end) + 1
                return text[:close_ls] + c_indent + rendered + eol + text[close_ls:]
            return text[:container.start + 1] + eol + c_indent + rendered + eol + p_indent + text[container.end - 1:]
        if text[container.start + 1:container.end - 1].strip():
            return text[:container.end - 1] + rendered_single + text[container.end - 1:]
        return text[:container.start + 1] + rendered_single + text[container.end - 1:]
    if not multiline:
        if last_comma is not None:
            return text[:last_comma + 1] + " " + rendered_single + "," + text[last_comma + 1:]
        return text[:last_val_end] + ", " + rendered_single + text[last_val_end:]
    assert last_start is not None
    c_indent = _line_indent(text, last_start)
    rendered = render_multi(c_indent, unit, eol)
    close_pos = container.end - 1
    if last_comma is not None:
        ins = _line_end(text, last_comma)
        if ins > close_pos:
            return text[:last_comma + 1] + eol + c_indent + rendered + "," + text[last_comma + 1:]
        return text[:ins] + eol + c_indent + rendered + "," + text[ins:]
    le = _line_end(text, last_val_end)
    if le > close_pos:
        return text[:last_val_end] + "," + eol + c_indent + rendered + text[last_val_end:]
    return text[:last_val_end] + "," + text[last_val_end:le] + eol + c_indent + rendered + text[le:]


def insert_member(text: str, path: list[str], key: str, value: Any, label: str = "<json>") -> str:
    text, was_empty = _ensure_root_object(text)
    root = parse_root(text, label)
    obj = _locate(root, path, label)
    if obj.kind != "object":
        raise DevexError(f"{label}: target is not an object")
    if any(m.key == key for m in obj.members):
        raise DevexError(f"{label}: key {key!r} already exists")
    kjson = json.dumps(key, ensure_ascii=False)
    last = obj.members[-1] if obj.members else None
    return _insert_into(
        text, obj,
        last.value.end if last else None,
        last.key_start if last else None,
        last.comma_pos if last else None,
        f"{kjson}: {_dump(value, '', _indent_unit(text), _eol(text), multiline=False)}",
        lambda ci, u, e: f"{kjson}: {_dump(value, ci, u, e, multiline=True)}",
        force_multi=(was_empty and not path),
    )


def set_member(text: str, path: list[str], key: str, value: Any, label: str = "<json>") -> str:
    """Insert or replace `key` in the object at `path`, preserving surrounding formatting and comments."""
    text_norm, _ = _ensure_root_object(text)
    root = parse_root(text_norm, label)
    obj = _locate(root, path, label)
    if obj.kind != "object":
        raise DevexError(f"{label}: target is not an object")
    existing = next((m for m in obj.members if m.key == key), None)
    if existing is None:
        return insert_member(text, path, key, value, label)
    eol, unit = _eol(text_norm), _indent_unit(text_norm)
    multiline = "\n" in text_norm[obj.start:obj.end]
    c_indent = _line_indent(text_norm, existing.key_start) if multiline else ""
    rendered = _dump(value, c_indent, unit, eol, multiline=multiline)
    return text_norm[:existing.value.start] + rendered + text_norm[existing.value.end:]


def append_item(text: str, path: list[str], value: Any, label: str = "<json>") -> str:
    root = parse_root(text, label)
    arr = _locate(root, path, label)
    if arr.kind != "array":
        raise DevexError(f"{label}: target is not an array")
    last = arr.items[-1] if arr.items else None
    return _insert_into(
        text, arr,
        last.value.end if last else None,
        last.value.start if last else None,
        last.comma_pos if last else None,
        _dump(value, "", _indent_unit(text), _eol(text), multiline=False),
        lambda ci, u, e: _dump(value, ci, u, e, multiline=True),
    )


def _remove_entry(text: str, container: Node, starts: list[int], ends: list[int],
                  commas: list[int | None], idx: int) -> str:
    multiline = "\n" in text[container.start:container.end]
    n, s, e, c, close_pos = len(starts), starts[idx], ends[idx], commas[idx], container.end - 1
    if n == 1:
        end_pos = c + 1 if c is not None else e
        if not multiline:
            if text[container.start + 1:s].strip() or text[end_pos:close_pos].strip():
                return text[:s] + text[end_pos:]
            return text[:container.start + 1] + text[close_pos:]
        ls = text.rfind("\n", container.start, s)
        if ls == -1:
            ls = s if text[container.start + 1:s].strip() else container.start + 1
        elif ls > container.start + 1 and text[ls - 1] == "\r":
            ls -= 1
        le = min(_line_end(text, end_pos), close_pos)
        tail = text[end_pos:le].lstrip(" \t")
        if tail.startswith(("//", "/*")):
            return text[:ls] + _eol(text) + _line_indent(text, s) + tail + text[le:]
        if not text[container.start + 1:ls].strip() and not text[le:close_pos].strip():
            return text[:container.start + 1] + text[close_pos:]
        return text[:ls] + text[le:]
    if not multiline:
        if idx < n - 1:
            return text[:s] + text[starts[idx + 1]:]
        prev_c = commas[idx - 1]
        assert prev_c is not None
        return text[:prev_c + 1] + text[c + 1:] if c is not None else text[:prev_c] + text[e:]
    ls = text.rfind("\n", container.start, s)
    if ls != -1 and ls > 0 and text[ls - 1] == "\r":
        ls -= 1
    end_pos = c + 1 if c is not None else e
    limit = starts[idx + 1] if idx < n - 1 else close_pos
    raw_le = _line_end(text, end_pos)
    if idx < n - 1 and raw_le > limit:
        between = text[end_pos:limit]
        return text[:s] + (between.lstrip(" \t") if "/*" in between else "") + text[limit:]
    le = min(raw_le, limit)
    tail = text[end_pos:le].lstrip(" \t")
    kept = (_eol(text) + _line_indent(text, s) + tail) if tail.startswith(("//", "/*")) else ""
    if idx < n - 1:
        return (text[:ls] + kept + text[le:]) if (ls != -1 and not text[ls:s].strip()) else (text[:s] + text[end_pos:])
    prev_c = commas[idx - 1]
    assert prev_c is not None
    if ls < prev_c:
        return (text[:s] if c is not None else text[:prev_c]) + kept + text[le:]
    return (text[:ls] + kept + text[le:]) if c is not None else (text[:prev_c] + text[prev_c + 1:ls] + kept + text[le:])


def remove(text: str, path: list[str | int], index: int | None = None, label: str = "<json>") -> str:
    """Remove a member (index is None: path[-1] from object at path[:-1]) or array item (index int)."""
    root = parse_root(text, label)
    if index is None:
        if not path or not isinstance(path[-1], str):
            raise DevexError(f"{label}: cannot remove root")
        obj = _locate(root, path[:-1], label)
        if obj.kind != "object":
            raise DevexError(f"{label}: parent is not an object")
        key = path[-1]
        idx = next((i for i, m in enumerate(obj.members) if m.key == key), None)
        if idx is None:
            raise DevexError(f"{label}: key {key!r} not found")
        return _remove_entry(text, obj, [m.key_start for m in obj.members],
                             [m.value.end for m in obj.members], [m.comma_pos for m in obj.members], idx)
    arr = _locate(root, path, label)
    if arr.kind != "array":
        raise DevexError(f"{label}: target is not an array")
    if index < 0:
        index += len(arr.items)
    if not (0 <= index < len(arr.items)):
        raise DevexError(f"{label}: index {index} out of range")
    return _remove_entry(text, arr, [it.value.start for it in arr.items],
                         [it.value.end for it in arr.items], [it.comma_pos for it in arr.items], index)
