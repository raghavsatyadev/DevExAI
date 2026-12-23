"""Status-line tools: a script plus a settings.example.json whose statusLine runs it.

`devexai install` copies the script under .claude/ and sets statusLine in the assistant's settings file
(settings.local.json in a project, so a machine path is never committed; settings.json with --global).
Edits go through jsonedit so comments, key order, indentation and non-ASCII text are preserved; the old
value is kept in the receipt and put back on uninstall.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import jsonedit
from .files import atomic_write_text, installable, target
from .merge_rules import canonical
from .net import DevexError, plain

EXAMPLE = "settings.example.json"
KEY = "statusLine"
PROJECT_FILE, GLOBAL_FILE = ".claude/settings.local.json", ".claude/settings.json"
INTERPRETERS = {"python", "python3", "py", "node", "bash", "sh", "pwsh"}  # only "<interpreter> <script>"
_ABSENT = object()


def find(files: dict[str, bytes]) -> tuple[str, str, str] | None:
    """(script in the tool, where it goes under .claude/, interpreter) when the tool's settings example
    sets statusLine to a command that runs one of its own files; otherwise None."""
    raw = next((c for p, c in files.items() if p.split("/")[-1] == EXAMPLE), None)
    try:
        entry = json.loads(raw)[KEY] if raw else None
        words = entry["command"].split() if entry and entry.get("type") == "command" else []
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    if len(words) != 2 or words[0] not in INTERPRETERS:
        return None
    base = words[1].strip("\"'").replace("\\", "/").split("/")[-1]
    script = next((p for p in sorted(files, key=lambda p: (p.count("/"), p))
                   if p.split("/")[-1] == base and not p.startswith("tests/")), None)
    if not script:
        return None
    return script, (script if script.startswith(".claude/") else f".claude/{base}"), words[0]


def entry(root: Path, rel: str, interpreter: str) -> dict:
    return {"type": "command", "command": f'{interpreter} "{target(root, rel).as_posix()}"'}


def read(root: Path, rel: str) -> dict | None:
    path = target(root, rel)
    if not path.is_file():
        return None
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise DevexError(f"{path} is not valid JSON (not UTF-8); fix it first, devexai will not rewrite it") from None
    try:
        node = jsonedit.parse(text, str(path))
    except DevexError as e:
        raise DevexError(f"{path} is not valid JSON ({e}); fix it first, devexai will not rewrite it") from None
    if node.kind != "object":
        raise DevexError(f"{path} is not a JSON object; not changing it")
    return node.value


def write(root: Path, rel: str, data: dict) -> None:
    path = target(root, rel)
    atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def plan(
    root: Path, rel: str, want: dict, old: dict | None, force: bool, *, text_override: str | None = None,
) -> tuple[str, str | None]:
    """(action, problem): action set | same | replace | update; problem blocks unless --force."""
    if old and old.get("file") and old.get("file") != rel:
        raise DevexError(
            f"this tool already set {KEY} in {old['file']}; uninstall it there before changing {rel}"
        )
    if text_override is not None:
        data = jsonedit.parse_root(text_override, rel).value if text_override.strip() else {}
    else:
        data = read(root, rel) or {}
    have = data.get(KEY, _ABSENT)
    if have is _ABSENT:
        return "set", None
    if have == want:
        return "same", None
    if old and old.get("file") == rel and have == old.get("after"):
        return "update", None
    return "replace", None if force else f"{rel} already has a {KEY} that is not from this tool"


def apply(root: Path, rel: str, want: dict, old: dict | None, *, on_receipt=None) -> dict:
    """Set statusLine; returns the receipt entry (preserves every replaced value and its raw text)."""
    path = target(root, rel)
    raw_text = path.read_bytes().decode("utf-8") if path.is_file() else ""
    data = read(root, rel)
    have = data[KEY] if data and KEY in data else _ABSENT
    before_raw: str | None = None
    if have is not _ABSENT and raw_text:
        m = next((m for m in jsonedit.parse_root(raw_text, str(path)).members if m.key == KEY), None)
        if m is not None:
            before_raw = raw_text[m.value.start:m.value.end]
    if old and old.get("file") == rel:
        if have == old.get("after"):
            first = dict(old)
        else:
            history = list(old.get("history", []))
            if "before" in old and old["before"] != have:
                history.append(old["before"])
            first = {"file": rel, "created": False if have is not _ABSENT else old.get("created", False)}
            if have is not _ABSENT:
                first["before"] = have
                if before_raw is not None:
                    first["before_raw"] = before_raw
            elif "before" in old:
                first["before"] = old["before"]
                if "before_raw" in old:
                    first["before_raw"] = old["before_raw"]
            if history:
                first["history"] = history
    else:
        first = {"file": rel, "created": data is None}
        if have is not _ABSENT:
            first["before"] = have
            if before_raw is not None:
                first["before_raw"] = before_raw
    rec = {**first, "after": want}
    new_text = jsonedit.set_member(raw_text, [], KEY, want, str(path))
    expected = dict(data or {})
    expected[KEY] = want
    if canonical(jsonedit.parse_root(new_text, str(path)).value) != canonical(expected):
        raise DevexError(f"safety check failed while editing {rel}; nothing was written.")
    if on_receipt is not None:
        on_receipt(rec)
    try:
        atomic_write_text(path, new_text)
    except BaseException:
        if on_receipt is not None:
            try:
                on_receipt(old)
            except OSError:
                pass
        raise
    return rec


def undo_plan(root: Path, rec: dict) -> str:
    have = (read(root, rec["file"]) or {}).get(KEY, _ABSENT)
    if have != rec.get("after"):
        return "keep" if have is not _ABSENT else "gone"
    return "restore" if "before" in rec else "unset"


def undo(root: Path, rec: dict) -> None:
    if undo_plan(root, rec) not in ("restore", "unset"):
        return
    path = target(root, rec["file"])
    raw_text = path.read_bytes().decode("utf-8")
    before_data = jsonedit.parse_root(raw_text, str(path)).value
    expected = dict(before_data)
    if "before" in rec:
        raw_before = rec.get("before_raw")
        root_node = jsonedit.parse_root(raw_text, str(path))
        existing_m = next((m for m in root_node.members if m.key == KEY), None)
        if (isinstance(raw_before, str) and existing_m is not None
                and canonical(jsonedit.parse(raw_before, str(path)).value) == canonical(rec["before"])):
            new_text = raw_text[:existing_m.value.start] + raw_before + raw_text[existing_m.value.end:]
        else:
            new_text = jsonedit.set_member(raw_text, [], KEY, rec["before"], str(path))
        expected[KEY] = rec["before"]
    else:
        new_text = jsonedit.remove(raw_text, [KEY], None, str(path))
        expected.pop(KEY, None)
    after_data = jsonedit.parse_root(new_text, str(path)).value
    if canonical(after_data) != canonical(expected):
        raise DevexError(f"safety check failed while updating {rec['file']}; nothing was written.")
    if not after_data and rec.get("created") and not jsonedit.has_comments(new_text):
        path.unlink()
    else:
        atomic_write_text(path, new_text)


def describe(want: dict) -> str:
    return plain(want["command"])


def install_set(files: dict[str, bytes]) -> tuple[dict[str, bytes], tuple[str, str, str] | None]:
    """What `devexai install` writes: files under assistant folders, plus a status-line script moved under
    .claude/. The blog uses this too, so the page and the command agree."""
    copy = installable(files)
    found = find(files)
    if found:
        copy[found[1]] = files[found[0]]
    return copy, found
