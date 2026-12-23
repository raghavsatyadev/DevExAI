"""A tool's files, checked again on this computer, and the record of what an install wrote.

Files under .claude/, .gemini/ and .codex/ are installed at the same path under the project or
home folder. Assistant settings files (.claude/settings.json, .claude/settings.local.json,
.gemini/settings.json, .codex/hooks.json, .codex/config.toml) are separated out via fragments()
for format-preserving merge (merge.py), and a status-line script goes under .claude/ (statusline.py).
What was written is recorded in .devex/<tool>.json there.
"""

from __future__ import annotations

import io
import json
import os
import re
import stat
import tempfile
import zipfile
from pathlib import Path

from .net import STATE, DevexError, plain, sha256

ASSISTANT_DIRS = (".claude", ".gemini", ".codex")
MERGEABLE_FILES: dict[str, str] = {
    ".claude/settings.json": "json",
    ".claude/settings.local.json": "json",
    ".gemini/settings.json": "json",
    ".codex/hooks.json": "json",
    ".codex/config.toml": "toml",
}
RECEIPT_SCHEMA = 2
MAX_FILES, MAX_TOTAL_BYTES, MAX_DEPTH = 40, 1_000_000, 6  # as the server's builder allows
_PART = re.compile(r"[A-Za-z0-9._-]{1,80}")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)), *(f"lpt{i}" for i in range(10))}


def safe_path(name: str) -> str:
    parts = name.split("/")
    ok = name and "\\" not in name and not name.startswith("/") and len(parts) <= MAX_DEPTH and all(
        _PART.fullmatch(p) and p not in (".", "..") and not p.endswith(".")
        and p.split(".")[0].lower() not in _RESERVED for p in parts)
    if not ok:
        raise DevexError(f"the tool has an unsafe file name {plain(name)[:120]!r}; not installing it")
    return name


def read_zip(data: bytes) -> dict[str, bytes]:
    """Every file in the download, checked again here: the names, the count and the size."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise DevexError("the download is not a zip file") from None
    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILES or sum(i.file_size for i in infos) > MAX_TOTAL_BYTES:
            raise DevexError("the tool has more files or bytes than DevExAI allows; not installing it")
        out: dict[str, bytes] = {}
        seen: set[str] = set()
        for info in infos:
            name = safe_path(info.filename)
            key = name.lower()  # Windows and macOS ignore case
            if key in seen or any(k.startswith(key + "/") or key.startswith(k + "/") for k in seen):
                raise DevexError(f"the tool has two files called {name}; not installing it")
            seen.add(key)
            out[name] = zf.read(info)
    if sum(len(v) for v in out.values()) > MAX_TOTAL_BYTES:
        raise DevexError("the tool is bigger than DevExAI allows; not installing it")
    return out


def installable(files: dict[str, bytes]) -> dict[str, bytes]:
    return {
        p: c for p, c in files.items()
        if p.split("/")[0] in ASSISTANT_DIRS and "/" in p and p.lower() not in MERGEABLE_FILES
    }


def fragments(files: dict[str, bytes]) -> dict[str, bytes]:
    """Settings files shipped by a tool, keyed by their canonical lowercase path in MERGEABLE_FILES."""
    return {p.lower(): c for p, c in files.items() if p.lower() in MERGEABLE_FILES}


def _file_mode(dest: Path, mode: int | None) -> int | None:
    if os.name == "nt":
        return None
    if mode is not None:
        return mode
    try:
        return stat.S_IMODE(dest.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0o022)
        os.umask(umask)
        return 0o666 & ~umask


def atomic_write_bytes(path: Path, data: bytes, *, mode: int | None = None) -> None:
    """Write bytes to a temp file in the same directory and atomically replace `path` (preserving symlinks and mode)."""
    dest = path.resolve() if path.is_symlink() else path
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if (want_mode := _file_mode(dest, mode)) is not None:
            os.chmod(tmp, want_mode)
        os.replace(tmp, dest)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, *, mode: int | None = None) -> None:
    """Write UTF-8 text atomically, preserving exact line endings, symlinks and file mode."""
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)


def save_receipt(root: Path, name: str, receipt: dict) -> None:
    atomic_write_text(receipt_path(root, name), json.dumps(receipt, indent=2) + "\n")


def target(root: Path, rel: str) -> Path:
    path = root.joinpath(*rel.split("/"))
    if not path.resolve().is_relative_to(root.resolve()):  # e.g. a folder on the way is a link elsewhere
        raise DevexError(f"{rel} would land outside {root}; not installing it")
    return path


def receipt_path(root: Path, name: str) -> Path:
    return root / STATE / f"{name}.json"


def load_receipt(root: Path, name: str) -> dict | None:
    path = receipt_path(root, name)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise DevexError(f"{path} is damaged; remove it by hand") from None
    schema = data.get("schema", 1)
    if not isinstance(schema, int) or schema > RECEIPT_SCHEMA:
        raise DevexError(f"{path} uses receipt schema {schema}, newer than this devexai; run devexai update")
    # The receipt may sit in a shared repository: only ever act on assistant folders inside root.
    settings = [data["settings"].get("file", "")] if isinstance(data.get("settings"), dict) else []
    for rel in [*data.get("files", {}), *data.get("backups", {}), *data.get("dirs", []), *settings]:
        if safe_path(rel).split("/")[0] not in ASSISTANT_DIRS:
            raise DevexError(f"{path} names {plain(rel)!r}, outside {', '.join(ASSISTANT_DIRS)}; not touching it")
    merges = data.get("merges")
    if merges is not None:
        if not isinstance(merges, dict):
            raise DevexError(f"{path} has invalid merges section; not touching it")
        for rel, rec in merges.items():
            if rel not in MERGEABLE_FILES or not isinstance(rec, dict):
                raise DevexError(f"{path} names unsupported settings merge {plain(str(rel))!r}; not touching it")
            if rec.get("format") != MERGEABLE_FILES[rel]:
                raise DevexError(f"{path} has mismatched format for {rel}; not touching it")
            for op in rec.get("ops", []):
                if (not isinstance(op, dict) or op.get("kind") not in ("set", "append")
                        or not isinstance(op.get("path"), list) or not op["path"]
                        or not all(isinstance(s, str) for s in op["path"])):
                    raise DevexError(f"{path} has invalid merge op for {rel}; not touching it")
            for cpath in rec.get("containers", []):
                if not isinstance(cpath, list) or not cpath or not all(isinstance(s, str) for s in cpath):
                    raise DevexError(f"{path} has invalid merge container for {rel}; not touching it")
    return data


def owners(root: Path, skip: str) -> dict[str, str]:
    """{file: tool} for files other installs here own."""
    out: dict[str, str] = {}
    for path in sorted((root / STATE).glob("*.json")):
        if path.stem != skip and (data := load_receipt(root, path.stem)):
            out.update({rel.lower(): path.stem for rel in data.get("files", {})})
    return out


def merge_owners(root: Path, skip: str) -> dict[str, list[dict]]:
    """{settings_rel: [ops...]} for merge entries owned by other installed tools."""
    out: dict[str, list[dict]] = {}
    for path in sorted((root / STATE).glob("*.json")):
        if path.stem != skip and (data := load_receipt(root, path.stem)):
            for rel, rec in (data.get("merges") or {}).items():
                out.setdefault(rel, []).extend(rec.get("ops", []))
    return out


def current_hash(path: Path) -> str | None:
    return sha256(path.read_bytes()) if path.is_file() else None


def made_dirs(root: Path, rel: str) -> list[str]:
    """The folders on the way to rel that do not exist yet, outermost first (so uninstall can remove them)."""
    parts, out = rel.split("/")[:-1], []
    for i in range(1, len(parts) + 1):
        if not root.joinpath(*parts[:i]).exists():
            out.append("/".join(parts[:i]))
    return out
