"""OS-keystore-backed 256-bit database encryption key management.

Keys are never hardcoded and never stored in plaintext config or environment files:
- Windows: wrapped with Windows DPAPI (CryptProtectData / CryptUnprotectData) bound to the current user;
  only the DPAPI ciphertext blob lives on disk (<db>.dpapi).
- macOS: stored in the login Keychain via /usr/bin/security.
- Linux: stored in the Freedesktop Secret Service keyring via secret-tool.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import os
import secrets
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

KEY_BYTES = 32
_SERVICE = "io.github.raghavsatyadev.devexai.db"
_DPAPI_ENTROPY = b"devexai-db-key-v1"
_CRYPTPROTECT_UI_FORBIDDEN = 0x01

# Monkeypatched by tests/conftest.py so pytest never touches the user's real OS keystore.
_test_key_provider: Callable[[Path], bytes] | None = None


def _account_id(db_path: Path) -> str:
    return hashlib.sha256(str(db_path.resolve()).encode("utf-8")).hexdigest()[:24]


def _atomic_write(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{secrets.token_hex(6)}.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _dpapi_call(protect: bool, payload: bytes, entropy: bytes = _DPAPI_ENTROPY) -> bytes:
    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    in_buf = ctypes.create_string_buffer(payload, len(payload))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DataBlob(len(payload), in_buf)
    ent_blob = _DataBlob(len(entropy), ent_buf)
    out_blob = _DataBlob()

    if protect:
        fn = crypt32.CryptProtectData
        fn.argtypes = [ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
        fn.restype = wintypes.BOOL
        ok = fn(ctypes.byref(in_blob), "DevExAI Database Key", ctypes.byref(ent_blob),
                None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    else:
        fn = crypt32.CryptUnprotectData
        fn.argtypes = [ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.POINTER(_DataBlob),
                       ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DataBlob)]
        fn.restype = wintypes.BOOL
        ok = fn(ctypes.byref(in_blob), None, ctypes.byref(ent_blob),
                None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        raise OSError(f"Windows DPAPI {'CryptProtectData' if protect else 'CryptUnprotectData'} failed "
                      f"(WinError {ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        if out_blob.pbData:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))


def dpapi_protect(raw: bytes) -> bytes:
    return _dpapi_call(True, raw)


def dpapi_unprotect(blob: bytes) -> bytes:
    return _dpapi_call(False, blob)


def _windows_key(db_path: Path) -> bytes:
    blob_path = Path(f"{db_path}.dpapi")
    if blob_path.is_file():
        key = dpapi_unprotect(blob_path.read_bytes())
        if len(key) != KEY_BYTES:
            raise ValueError("invalid database key length in DPAPI store")
        return key
    key = secrets.token_bytes(KEY_BYTES)
    _atomic_write(blob_path, dpapi_protect(key))
    return key


def _macos_key(db_path: Path) -> bytes:
    account = _account_id(db_path)
    res = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", _SERVICE, "-a", account, "-w"],
        capture_output=True, text=True,
    )
    if res.returncode == 0 and res.stdout.strip():
        key = bytes.fromhex(res.stdout.strip())
        if len(key) != KEY_BYTES:
            raise ValueError("invalid database key length in macOS Keychain")
        return key
    key = secrets.token_bytes(KEY_BYTES)
    cmd = f'add-generic-password -U -s "{_SERVICE}" -a "{account}" -w "{key.hex()}"\n'
    subprocess.run(["/usr/bin/security", "-i"], input=cmd, text=True, check=True, capture_output=True)
    return key


def _linux_key(db_path: Path) -> bytes:
    account = _account_id(db_path)
    try:
        res = subprocess.run(
            ["secret-tool", "lookup", "service", _SERVICE, "account", account],
            capture_output=True, text=True,
        )
    except FileNotFoundError as e:
        raise RuntimeError("secret-tool (libsecret) is required on Linux to protect the database key") from e
    if res.returncode == 0 and res.stdout.strip():
        key = bytes.fromhex(res.stdout.strip())
        if len(key) != KEY_BYTES:
            raise ValueError("invalid database key length in Secret Service")
        return key
    key = secrets.token_bytes(KEY_BYTES)
    subprocess.run(
        ["secret-tool", "store", "--label=DevExAI Database Key", "service", _SERVICE, "account", account],
        input=key.hex(), text=True, check=True, capture_output=True,
    )
    return key


def database_key(db_path: Path) -> bytes:
    """Return the 32-byte encryption key for `db_path` from the OS keystore, provisioning one on first run."""
    resolved = db_path.resolve()
    if _test_key_provider is not None:
        key = _test_key_provider(resolved)
        if len(key) != KEY_BYTES:
            raise ValueError(f"database key must be {KEY_BYTES} bytes")
        return key
    if sys.platform == "win32":
        return _windows_key(resolved)
    if sys.platform == "darwin":
        return _macos_key(resolved)
    return _linux_key(resolved)
