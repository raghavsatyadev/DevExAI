"""Encrypted-at-rest SQLite persistence and schema.

File databases are encrypted on disk as AES-256-GCM envelopes (DEVEXDB1 || 12-byte nonce || ciphertext+tag)
keyed from the host OS keystore (store/keystore.py), and execute in memory via sqlite3 serialize/deserialize
so no plaintext SQLite pages, -wal, or -journal sidecars ever hit disk. Existing unencrypted SQLite files are
migrated losslessly on first open.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import threading
import time
from typing import Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .keystore import KEY_BYTES, database_key

MAGIC = b"DEVEXDB1"
_SQLITE_MAGIC = b"SQLite format 3\x00"
_NONCE_BYTES = 12
_HEADER_BYTES = len(MAGIC) + _NONCE_BYTES
_MIN_ENVELOPE = _HEADER_BYTES + 16  # AES-GCM tag is 16 bytes

SCHEMA = """
CREATE TABLE IF NOT EXISTS ideas (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    poster        TEXT NOT NULL,
    text          TEXT NOT NULL,
    channel       TEXT NOT NULL,
    thread_ref    TEXT,
    stage         TEXT NOT NULL,
    maintainer    TEXT,
    topic         TEXT,
    title         TEXT,
    gate_json     TEXT,
    plan_json     TEXT,
    blog_url      TEXT,
    stop_reason   TEXT,
    waiting_since TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    idea_id INTEGER,
    at      TEXT NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    detail  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS audit_idea ON audit(idea_id);
CREATE TABLE IF NOT EXISTS projects (
    name       TEXT PRIMARY KEY,
    summary    TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS people (
    name       TEXT PRIMARY KEY,
    email      TEXT UNIQUE,
    role       TEXT NOT NULL DEFAULT 'maintainer',
    topics     TEXT NOT NULL DEFAULT '[]',
    pw_hash    TEXT,
    active     INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Columns added after the first release: (table, column, definition).
_ADDED_COLUMNS = (
    ("ideas", "live", "TEXT"),
    ("ideas", "build_json", "TEXT"),
    ("ideas", "suggestions_json", "TEXT"),
)


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, definition in _ADDED_COLUMNS:
        if column not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class _Vault:
    def __init__(self, path: Path):
        self.path = path
        self.lock_path = Path(f"{path}.lock")
        self.lock = threading.RLock()
        self.active_conn: sqlite3.Connection | None = None
        self.depth = 0
        self.last_header = b""
        self.last_size = -1
        self.cached_bytes: bytes | None = None
        self.cached_key_digest = b""


_VAULTS_GUARD = threading.Lock()
_VAULTS: dict[Path, _Vault] = {}


def _vault_for(path: Path) -> _Vault:
    resolved = path.resolve()
    with _VAULTS_GUARD:
        vault = _VAULTS.get(resolved)
        if vault is None:
            vault = _Vault(resolved)
            _VAULTS[resolved] = vault
        return vault


@contextmanager
def _cross_process_lock(lock_path: Path, timeout: float = 30.0) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as f:
        f.seek(0, os.SEEK_END)
        if f.tell() == 0:
            f.write(b"\x00")
            f.flush()
        f.seek(0)
        if sys.platform == "win32":
            import msvcrt

            deadline = time.monotonic() + timeout
            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise sqlite3.OperationalError("database is locked") from None
                    time.sleep(0.005)
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _encrypt_envelope(key: bytes, sqlite_bytes: bytes) -> bytes:
    nonce = secrets.token_bytes(_NONCE_BYTES)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, sqlite_bytes, MAGIC)


def _decrypt_envelope(key: bytes, raw: bytes) -> bytes:
    if len(raw) < _MIN_ENVELOPE or not raw.startswith(MAGIC):
        raise sqlite3.DatabaseError("file is not a valid encrypted DevExAI database")
    nonce = raw[len(MAGIC):_HEADER_BYTES]
    ct = raw[_HEADER_BYTES:]
    try:
        plain = AESGCM(key).decrypt(nonce, ct, MAGIC)
    except InvalidTag as e:
        raise sqlite3.DatabaseError("cannot decrypt database: wrong key or corrupted file") from e
    if plain and not plain.startswith(_SQLITE_MAGIC):
        raise sqlite3.DatabaseError("decrypted payload is not a valid SQLite image")
    return plain


def _read_legacy_sqlite(path: Path) -> bytes:
    src = sqlite3.connect(str(path), timeout=30)
    dst = sqlite3.connect(":memory:")
    try:
        src.backup(dst)
        return dst.serialize()
    finally:
        dst.close()
        src.close()


def _atomic_write_db(target: Path, blob: bytes, *, cleanup_legacy_sidecars: bool = False) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(6)}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(blob)
            f.flush()
            os.fsync(f.fileno())
        replaced = False
        for attempt in range(5):
            try:
                os.replace(tmp, target)
                replaced = True
                break
            except PermissionError:
                if attempt < 4:
                    time.sleep(0.01 * (attempt + 1))
        if not replaced:
            # Fallback on Windows when an unclosed legacy sqlite3 handle holds target with
            # FILE_SHARE_READ|FILE_SHARE_WRITE (no FILE_SHARE_DELETE): tmp is already fsynced on disk.
            with open(target, "r+b" if target.exists() else "wb") as f:
                f.seek(0)
                f.write(blob)
                f.truncate()
                f.flush()
                os.fsync(f.fileno())
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    if cleanup_legacy_sidecars:
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = Path(f"{target}{suffix}")
            if sidecar.exists():
                try:
                    sidecar.unlink()
                except OSError:
                    pass


class Database:
    def __init__(self, path: Path | str, *, key: bytes | None = None):
        self.path = str(path)
        if key is not None and len(key) != KEY_BYTES:
            raise ValueError(f"database key must be {KEY_BYTES} bytes")
        self._explicit_key = key
        if self.path == ":memory:":
            self._shared: sqlite3.Connection | None = sqlite3.connect(":memory:", check_same_thread=False)
            self._lock = threading.RLock()
            self._vault: _Vault | None = None
        else:
            db_path = Path(self.path)
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._shared = None
            self._vault = _vault_for(db_path)
            self._lock = self._vault.lock
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            _migrate(conn)

    def _key(self) -> bytes:
        assert self._vault is not None
        return self._explicit_key if self._explicit_key is not None else database_key(self._vault.path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        if self._shared is not None:
            with self._lock:
                self._shared.row_factory = sqlite3.Row
                try:
                    yield self._shared
                    self._shared.commit()
                except BaseException:
                    self._shared.rollback()
                    raise
            return

        vault = self._vault
        assert vault is not None
        with vault.lock:
            if vault.depth > 0:
                assert vault.active_conn is not None
                vault.depth += 1
                try:
                    yield vault.active_conn
                finally:
                    vault.depth -= 1
                return

            with _cross_process_lock(vault.lock_path):
                key = self._key()
                key_digest = hashlib.sha256(key).digest()
                before_bytes = b""
                migrated_legacy = False

                if vault.path.is_file():
                    st_size = vault.path.stat().st_size
                    if st_size > 0:
                        with open(vault.path, "rb") as f:
                            header = f.read(_HEADER_BYTES)
                            if (header == vault.last_header and st_size == vault.last_size
                                    and key_digest == vault.cached_key_digest and vault.cached_bytes is not None):
                                before_bytes = vault.cached_bytes
                            else:
                                raw = header + f.read()
                                if raw.startswith(MAGIC):
                                    before_bytes = _decrypt_envelope(key, raw)
                                    vault.last_header = raw[:_HEADER_BYTES]
                                    vault.last_size = len(raw)
                                    vault.cached_bytes = before_bytes
                                    vault.cached_key_digest = key_digest
                                elif raw.startswith(_SQLITE_MAGIC):
                                    before_bytes = _read_legacy_sqlite(vault.path)
                                    migrated_legacy = True
                                else:
                                    raise sqlite3.DatabaseError("file is not a valid DevExAI database")

                conn = sqlite3.connect(":memory:")
                try:
                    if before_bytes:
                        conn.deserialize(before_bytes)
                    conn.row_factory = sqlite3.Row
                    vault.active_conn = conn
                    vault.depth = 1
                    try:
                        yield conn
                        conn.commit()
                    except BaseException:
                        conn.rollback()
                        raise
                    finally:
                        vault.depth = 0
                        vault.active_conn = None

                    after_bytes = conn.serialize()
                    if migrated_legacy or after_bytes != before_bytes:
                        blob = _encrypt_envelope(key, after_bytes)
                        _atomic_write_db(vault.path, blob, cleanup_legacy_sidecars=migrated_legacy)
                        vault.last_header = blob[:_HEADER_BYTES]
                        vault.last_size = len(blob)
                        vault.cached_bytes = after_bytes
                        vault.cached_key_digest = key_digest
                finally:
                    conn.close()
