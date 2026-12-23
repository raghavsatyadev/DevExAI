"""Finds links in an idea and fetches them through fetch_worker in a separate, secret-free process."""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass

from ..config import FetchSettings
from ..proc import NO_WINDOW, worker_command

_URL = re.compile(r"https?://[^\s<>\"'`]+", re.IGNORECASE)
# The worker gets only what Python and Windows sockets need; nothing from .env.
_ENV_KEEP = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH")  # no proxies: they would bypass the IP check


@dataclass(frozen=True)
class Page:
    url: str
    ok: bool
    text: str = ""
    error: str = ""
    truncated: bool = False


def all_links(text: str) -> list[str]:
    seen: list[str] = []
    for match in _URL.finditer(text):
        url = match.group(0).rstrip(".,;:!?)]}>")
        if url not in seen:
            seen.append(url)
    return seen


def find_links(text: str, limit: int) -> list[str]:
    return all_links(text)[:limit]


def _worker_env() -> dict[str, str]:
    return {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}


def _parse_worker_output(raw: str | bytes | None) -> dict[str, Page]:
    if not raw:
        return {}
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    found: dict[str, Page] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        items = obj.get("pages", []) if isinstance(obj, dict) and "pages" in obj else [obj]
        for p in items:
            if isinstance(p, dict) and "url" in p and "ok" in p:
                found[p["url"]] = Page(p["url"], p["ok"], p.get("text", ""), p.get("error", ""),
                                       p.get("truncated", False))
    return found


def fetch_pages(urls: list[str], settings: FetchSettings) -> list[Page]:
    if not urls:
        return []
    job = {
        "urls": urls, "max_bytes": settings.max_bytes,
        "timeout": settings.timeout_seconds, "max_chars": settings.max_chars_per_page,
    }
    overall = settings.timeout_seconds * len(urls) * 3 + 10  # connect + redirects + read, per link
    # a packaged build has no python -m; the exe runs the worker itself (see __main__.py)
    cmd = worker_command("devexai.gate.fetch_worker", "--fetch-worker")
    fallback = "fetch worker failed"
    try:
        proc = subprocess.run(
            cmd,
            input=json.dumps(job), capture_output=True, env=_worker_env(),
            encoding="utf-8", errors="replace", timeout=overall, creationflags=NO_WINDOW,
        )
        got = _parse_worker_output(proc.stdout)
    except subprocess.TimeoutExpired as e:
        got = _parse_worker_output(e.stdout)
        fallback = "fetch timed out"
    except OSError:
        got = {}
    return [got.get(u, Page(u, False, error=fallback)) for u in urls]
