"""Who and where on Slack: Slack user IDs to DevExAI names, channel names to channel IDs.

The bot knows people by name. A Slack user is a maintainer only when their Slack email matches an
active person's email on the People page; everyone else gets a name of their own that never equals a
person's name, so a display name can never borrow a maintainer's rights. Both directions are kept in
the database, so mentions in old ideas still work after a restart.
"""

from __future__ import annotations

import http.client
import logging
import re
import threading
import time
import urllib.error

log = logging.getLogger(__name__)


def _is_network_error(exc: Exception) -> bool:
    """True for transient network/rate-limit/5xx errors where a cached Slack ID is a reasonable fallback."""
    if isinstance(exc, (OSError, TimeoutError, urllib.error.URLError, http.client.HTTPException)):
        return True
    response = getattr(exc, "response", None)
    if response is not None:
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and (status == 429 or status >= 500):
            return True
        if hasattr(response, "get") and response.get("error") == "ratelimited":
            return True
    return False

_USER_TTL = 3600  # re-read a Slack profile (email, name) after an hour
_SLUG = re.compile(r"[^a-z0-9._-]+")
_MENTION = re.compile(r"<@([UW][A-Z0-9]+)>")


def unmention(text: str, meta) -> str:
    """'<@U0123>' back to '@name' for places outside Slack (dashboard history, command replies)."""
    return _MENTION.sub(lambda m: f"@{meta.get(f'slack:uid:{m.group(1)}') or m.group(1)}", text)


class SlackIds:
    def __init__(self, web, store):
        self.web = web
        self.store = store
        self._lock = threading.Lock()
        self._profiles: dict[str, tuple[float, str, str]] = {}  # uid -> (read at, email, display name)
        self._by_email: dict[str, tuple[float, str]] = {}       # email -> (read at, uid)
        self._channels: dict[str, str] = {}  # "#name" -> channel ID
        self._names: dict[str, str] = {}     # channel ID -> "#name"

    # people
    def _profile(self, uid: str) -> tuple[str, str]:
        hit = self._profiles.get(uid)
        if hit and time.monotonic() - hit[0] < _USER_TTL:
            return hit[1], hit[2]
        user = self.web.users_info(user=uid)["user"]
        prof = user.get("profile") or {}
        email = (prof.get("email") or "").strip().lower()
        shown = prof.get("display_name") or prof.get("real_name") or user.get("name") or uid
        self._profiles[uid] = (time.monotonic(), email, shown)
        return email, shown

    def name_for(self, uid: str) -> str:
        """The DevExAI name for a Slack user."""
        email, shown = self._profile(uid)
        people = self.store.people.list()
        meta = self.store.meta
        with self._lock:
            match = next((p for p in people if email and (p.email or "").lower() == email), None)
            if match:
                name = match.name
            else:
                taken = {p.name.lower() for p in self.store.people.list(include_inactive=True)}
                name = meta.get(f"slack:uid:{uid}")
                if not name or name.lower() in taken:  # a person now has that name: pick another
                    base = _SLUG.sub("-", shown.lower()).strip("-") or "slack-user"
                    name = base if base not in taken and not meta.get(f"slack:name:{base}") else f"{base}-{uid.lower()}"
            meta.set(f"slack:uid:{uid}", name)
            meta.set(f"slack:name:{name}", uid)
        return name

    def uid_for(self, name: str) -> str | None:
        """The Slack user ID behind a DevExAI name. For people with an email, resolve by email and refresh cache."""
        person = self.store.people.get(name)
        if person and person.email:
            email = person.email.strip().lower()
            with self._lock:
                hit = self._by_email.get(email)
            if hit and time.monotonic() - hit[0] < _USER_TTL:
                return hit[1]
            try:
                uid = self.web.users_lookupByEmail(email=person.email)["user"]["id"]
            except Exception as e:
                if not _is_network_error(e):
                    return None  # users_not_found or other non-network error: never fall back to a stale ID
                uid = None  # transient network error: the last known ID is the best guess
            if uid:
                with self._lock:
                    self._by_email[email] = (time.monotonic(), uid)
                self.store.meta.set(f"slack:name:{name}", uid)
                self.store.meta.set(f"slack:uid:{uid}", name)
                return uid
            return self.store.meta.get(f"slack:name:{name}") or None
        return self.store.meta.get(f"slack:name:{name}") or None

    # channels
    def _load_channels(self) -> None:
        cursor, found = None, {}
        while True:
            resp = self.web.conversations_list(types="public_channel", exclude_archived=True, limit=1000,
                                               cursor=cursor)
            for ch in resp.get("channels", ()):
                found[f"#{ch['name']}"] = ch["id"]
            cursor = (resp.get("response_metadata") or {}).get("next_cursor")
            if not cursor:
                break
        with self._lock:
            self._channels = found
            self._names = {v: k for k, v in found.items()}

    def channel_id(self, channel: str) -> str:
        """'#ai-ideas' -> 'C0123'. IDs (DMs, channels we only know by ID) pass through."""
        if not channel.startswith("#"):
            return channel
        key = channel.lower()
        if key not in self._channels:
            self._load_channels()
        try:
            return self._channels[key]
        except KeyError:
            raise LookupError(f"Slack has no public channel {channel}") from None

    def channel_name(self, cid: str) -> str:
        """'C0123' -> '#ai-ideas', so commands can compare with the configured channel names."""
        if cid.startswith("D"):
            return cid
        if cid not in self._names:
            try:
                self._load_channels()
            except Exception:
                log.exception("slack: could not list channels")
        return self._names.get(cid, cid)
