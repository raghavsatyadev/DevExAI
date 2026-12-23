"""Wires settings, store, chat adapter and AI provider into a running bot."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import os
import re
import shutil
import sys
import threading
import webbrowser
from dataclasses import replace
from pathlib import Path

from .chat import ChatAdapter
from .config import Settings, load_dotenv, load_settings
from .flow.bot import Bot
from .llm import make_provider
from .store import Meta, Store
from .update import start_checks

TICK_SECONDS = 300
# settings the admin changes in the dashboard; they win over settings.toml
OVERRIDES = {"chat_adapter": "cfg:chat_adapter", "ideas_channel": "cfg:ideas_channel",
             "public_channel": "cfg:public_channel"}


def with_overrides(settings: Settings, meta: Meta) -> Settings:
    return replace(settings, **{field: v for field, key in OVERRIDES.items() if (v := meta.get(key))})


def slack_tokens() -> tuple[str, str]:
    return os.environ.get("SLACK_BOT_TOKEN", "").strip(), os.environ.get("SLACK_APP_TOKEN", "").strip()


def switch_chat(bot: Bot, new: ChatAdapter) -> None:
    """Connect the new platform first, then retire the old one; the main loop then runs the new one."""
    if hasattr(new, "start"):
        try:
            new.start(bot.handle)
        except Exception:
            if hasattr(new, "stop"):
                try:
                    new.stop()
                except Exception:
                    logging.debug("stopping failed chat adapter failed", exc_info=True)
            raise
    old, bot.chat = bot.chat, new
    if hasattr(old, "stop"):
        old.stop()


def make_chat(settings: Settings, store: Store, adapter: str | None = None) -> ChatAdapter:
    adapter = adapter or settings.chat_adapter
    used = [int(m.group(1)) for i in store.ideas.list(100_000)
            if i.thread_ref and (m := re.fullmatch(r"t(\d+)", i.thread_ref))]
    if adapter == "console":
        from .chat.console import ConsoleChat

        return ConsoleChat(settings.ideas_channel, user=(store.people.list() or settings.maintainers)[0].name,
                           first_ref=max(used, default=0) + 1)
    if adapter == "none":
        from .chat.headless import HeadlessChat

        return HeadlessChat(first_ref=max(used, default=0) + 1)
    if adapter == "slack":
        from .chat.slack import SlackChat

        bot_token, app_token = slack_tokens()
        if not bot_token or not app_token:
            raise ValueError("Slack needs SLACK_BOT_TOKEN and SLACK_APP_TOKEN in .env (see the Slack page)")
        return SlackChat(bot_token, app_token, store, ideas_channel=settings.ideas_channel)
    raise ValueError(f"unknown [chat] adapter {settings.chat_adapter!r}")


def startup_notices(settings: Settings) -> list[str]:
    if settings.llm.provider == "claude_cli" and not shutil.which(settings.llm.claude_bin):
        return [f"The claude CLI ({settings.llm.claude_bin}) was not found on this server, so ideas cannot be "
                "checked or planned. Install Claude Code, sign it in, and restart DevExAI."]
    return []


def start_tray(bot: Bot, web, log_path: Path):
    """The notification-area icon of the windowed build: open the dashboard, the data or the log, quit."""
    from . import home, tray

    def open_dashboard() -> None:
        if web:
            webbrowser.open(web.setup_url or f"{web.base_url}/")
        else:
            os.startfile(Path.cwd())

    def quit_bot() -> None:
        bot.chat.stop()  # ends the main loop in run()

    menu = [("Open dashboard", open_dashboard),
            ("Open data folder", lambda: os.startfile(Path.cwd())),
            ("Open log", lambda: os.startfile(log_path.resolve())),
            None,
            ("Quit DevExAI", quit_bot)]
    return tray.create("DevExAI", menu, open_dashboard, home.bundled("assets/logo/devexai.ico"), quit_bot)


def remember_server(web) -> None:
    """The admin's own `devexai install <tool>` talks to this dashboard without a `devexai connect` first."""
    from devexai_cli.net import ca_file, config_file, save_server

    from .web.get_routes import authority_pem

    user = Path.home()
    try:
        if not config_file(user).is_file():
            save_server(web.base_url, user)
            if (pem := authority_pem(web.web)) and not ca_file(user).is_file():
                ca_file(user).write_bytes(pem)
    except OSError:
        logging.warning("could not save the server address for devexai install", exc_info=True)


def run(settings_path: Path, env_path: Path = Path(".env"), *, adapter: str | None = None,
        open_browser: bool = False, replay: bool = False, tray: bool = False, open_dashboard: bool = False) -> None:
    """Run until the chat platform stops (Ctrl+C, Quit in the tray icon's menu, or `devexai stop admin`).

    With tray, there is no console: the console chat is replaced by none, and messages that would be
    printed are shown as notifications next to the icon.
    """
    load_dotenv(env_path)
    settings = load_settings(settings_path)
    if replay:
        settings = replace(settings, llm=replace(settings.llm, provider="replay",
                                                 recordings=settings.llm.recordings or "llm-replies"))
    log_path = settings.db_path.with_suffix(".log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handler = RotatingFileHandler(log_path, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    logging.basicConfig(handlers=[log_handler], level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    store = Store(settings.db_path)
    store.people.seed(settings.maintainers)
    from .flow.post import migrate

    try:
        for name in migrate(settings.blog.dir, store):
            logging.info("blog post %s is now HTML", name)
    except OSError:
        logging.exception("old blog posts not converted to HTML")
    settings = with_overrides(settings, store.meta)
    if tray and (adapter or settings.chat_adapter) == "console":
        adapter = "none"  # nobody can type into a console that is not there
    target_adapter = adapter or settings.chat_adapter
    notices = startup_notices(settings)
    bot = Bot(settings, store, make_chat(settings, store, "none"), make_provider(settings.llm))
    chat_connected = False
    try:
        switch_chat(bot, make_chat(settings, store, target_adapter))
        chat_connected = True
    except Exception as e:  # bad tokens, Slack down: keep the dashboard up so the admin can fix it
        logging.exception("chat platform not started")
        notices.append(f"Chat not connected: {e}. Retrying in the background, or fix it on the Slack page.")
    bot.pipeline.start()
    resumed = threading.Event()
    if chat_connected or target_adapter != "slack":
        bot.resume()
        resumed.set()

    stop = threading.Event()
    retry_lock = threading.Lock()

    def ticker() -> None:
        while not stop.wait(TICK_SECONDS):
            try:
                bot.tick()
            except Exception:
                logging.exception("tick failed")

    threading.Thread(target=ticker, name="devexai-tick", daemon=True).start()
    from .instance import watch_stop

    watch_stop(Path.cwd(), stop, lambda: bot.chat.stop())  # `devexai stop admin`
    for note in notices:
        logging.warning(note)
        print(f"Warning: {note}", flush=True)
    web = None
    if settings.web.enabled:
        from .web import Dashboard

        try:
            web = Dashboard(bot, settings.web, env_path)
        except (OSError, ValueError) as e:  # port taken, bad TLS files...: the bot still works from chat
            logging.error("dashboard not started: %s", e)
            print(f"Maintainer dashboard not started: {e}", flush=True)
        else:
            web.notices.extend(notices)
            if not bot.settings.blog.base_url:  # no blog site yet: the dashboard serves the posts at /blog
                bot.settings = replace(bot.settings, blog=replace(bot.settings.blog, base_url=f"{web.base_url}/blog"))
            web.start()
            if getattr(sys, "frozen", False):  # the installed build; not test runs from source
                remember_server(web)
            print(web.startup_message(), flush=True)
            if open_dashboard or (open_browser and web.setup_url):  # first run: create the admin account
                webbrowser.open(web.setup_url or f"{web.base_url}/")
    icon = start_tray(bot, web, log_path) if tray else None
    if icon:
        if notices:  # Windows shows one notification at a time, so the warnings go first and together
            icon.notify("DevExAI needs attention", " ".join(notices), warning=True)
        else:
            icon.notify("DevExAI is running", web.startup_message() if web else "The dashboard is off.")

    def update_ready(text: str) -> None:
        print(text, flush=True)
        if icon:
            icon.notify("DevExAI update", text)
        if web and text not in web.notices:
            web.notices.append(text)

    resume_lock = threading.Lock()

    def resume_once() -> None:
        with resume_lock:  # a manual Connect and the startup retry can get here together
            if resumed.is_set():
                return
            resumed.set()
        bot.resume()

    updates_started = threading.Event()

    def ensure_updates() -> None:
        if not updates_started.is_set() and settings.update.url and settings.update.licence:
            updates_started.set()
            start_checks(settings.update, stop, update_ready)

    ensure_updates()
    if web:
        web.on_licence_saved = ensure_updates
        web.on_chat_connected = resume_once

    if not chat_connected and target_adapter == "slack":
        from .chat.slack import SlackChat

        def retry_slack() -> None:
            delay = 5.0
            while not stop.wait(delay):
                if isinstance(bot.chat, SlackChat):
                    return
                if store.meta.get("cfg:chat_adapter") == "none":
                    resume_once()
                    return
                lock = web.chat_lock if web else retry_lock
                with lock:
                    if isinstance(bot.chat, SlackChat):
                        return
                    if store.meta.get("cfg:chat_adapter") == "none":
                        resume_once()
                        return
                    try:
                        switch_chat(bot, make_chat(bot.settings, store, "slack"))
                    except Exception:
                        logging.warning("slack reconnect attempt failed; retrying in %.0fs", min(delay * 2, 60.0))
                        delay = min(delay * 2, 60.0)
                        continue
                if web:
                    web.notices[:] = [n for n in web.notices if not n.startswith("Chat not connected")]
                resume_once()
                logging.info("slack connected after startup retry")
                return

        threading.Thread(target=retry_slack, name="devexai-slack-retry", daemon=True).start()
    try:
        while True:  # the dashboard can switch platforms (e.g. console -> Slack) while we run
            current = bot.chat
            current.run(bot.handle)
            if bot.chat is current:
                break
    finally:
        stop.set()
        if icon:
            icon.close()
        if hasattr(bot.chat, "stop"):  # e.g. close the Slack socket so its threads do not hold the exit
            try:
                bot.chat.stop()
            except Exception:  # the dashboard below must still shut down, or the process never ends
                logging.exception("closing the chat failed")
        if web:
            web.shutdown()
            web.server_close()
        bot.pipeline.stop()
