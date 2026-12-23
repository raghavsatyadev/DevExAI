"""The AI steps (safety gate, planning, building) run here, one job at a time, off the chat thread."""

from __future__ import annotations

import logging
import queue
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ..chat import Button
from ..gate import safety
from ..gate.fetch import Page, all_links, fetch_pages
from ..llm import LLMError
from ..plan import planner
from ..stages import LABELS, InvalidTransition, Stage
from . import building

if TYPE_CHECKING:
    from .bot import Bot

log = logging.getLogger(__name__)

GATE, PLAN, BUILD = "gate", "plan", "build"
MAINTAINER, POSTER = "maintainer", "poster"
_PAST_GATE = frozenset({Stage.RESEARCHING, Stage.PLAN_READY, Stage.PLAN_FAILED, Stage.WAITING_APPROVAL,
                        Stage.BUILDING, Stage.UNDER_REVIEW, Stage.PUBLISHED})


@dataclass(frozen=True)
class Job:
    kind: str
    idea_id: int
    note: str = ""  # a suggested change for a re-plan
    by: str = MAINTAINER  # who suggested it; a poster's suggestion passes the safety gate first


class Pipeline:
    def __init__(self, bot: Bot, inline: bool = False):
        self.bot = bot
        self.inline = inline  # tests run jobs immediately on the calling thread
        self.jobs: queue.Queue[Job | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    def submit(self, job: Job) -> None:
        if self.inline:
            self.run(job)
        else:
            self.jobs.put(job)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="devexai-pipeline", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.jobs.put(None)

    def _loop(self) -> None:
        while (job := self.jobs.get()) is not None:
            try:
                self.run(job)
            except Exception:  # last line of defence: keep the worker alive
                log.exception("worker survived an error in job %s", job)

    def run(self, job: Job) -> None:
        try:
            {GATE: self._gate, PLAN: self._plan, BUILD: self._build}[job.kind](job)
        except InvalidTransition as e:  # someone stopped or moved the idea meanwhile
            log.info("job %s skipped: %s", job, e)
        except Exception:  # one bad job must not kill the worker
            log.exception("job %s failed", job)
            try:
                self.bot.fail(job.idea_id, f"internal error during {job.kind}")
            except Exception:
                log.exception("could not report failure of job %s", job)

    # Step 1
    def _gate(self, job: Job) -> None:
        bot = self.bot
        idea = bot.store.ideas.get(job.idea_id)
        if idea.stage is Stage.RECEIVED:  # already SAFETY_CHECK when resuming after a restart
            idea = bot.move(idea, Stage.SAFETY_CHECK, "Safety check started.")
        if idea.stage is not Stage.SAFETY_CHECK:
            return  # stopped meanwhile
        try:
            result = safety.check_idea(bot.llm, bot.current_settings(), idea.text, _earlier(bot, idea))
        except LLMError as e:
            idea = bot.assign(idea, None)
            idea = bot.store.ideas.update(idea.id, gate={
                "verdict": "error", "error": str(e), "skipped_links": all_links(idea.text),
            })
            bot.store.audit.add(idea.id, "bot", "gate_error", str(e))
            bot.move(idea, Stage.SAFETY_UNSURE, "The automatic safety check could not run, so a maintainer must decide.",
                     buttons=_decide_buttons(idea.id))
            return
        idea = bot.store.ideas.update(idea.id, gate=result.record(), topic=result.topic, title=result.title)
        idea = bot.assign(idea, result.topic)
        bot.store.audit.add(idea.id, "bot", f"gate_{result.verdict}", "; ".join(result.reasons))
        reasons = "".join(f"\n  - {r}" for r in result.reasons)
        unread = ("\nLinks not read (above limit): " + ", ".join(result.skipped_links)) if result.skipped_links else ""
        if result.verdict == safety.PASS and result.duplicate_of:
            same = bot.store.ideas.get(result.duplicate_of)
            bot.move(idea, Stage.POSSIBLE_DUPLICATE, f"This looks like the same tool as {same.label} "
                     f"({LABELS[same.stage]}), so it is on hold. {bot.chat.mention(idea.poster)}, to add to it, "
                     f"reply in that idea's thread. Maintainer: if it is a different tool, let it go ahead.{unread}",
                     buttons=(Button("Not a duplicate", f"/devex-approve {idea.id} at:{Stage.POSSIBLE_DUPLICATE.value}:0"),
                              Button("Same idea, close it", f"/devex-deny {idea.id} at:{Stage.POSSIBLE_DUPLICATE.value}:0 duplicate of #{same.id}")))
        elif result.verdict == safety.PASS:
            idea = bot.move(idea, Stage.RESEARCHING, f"Safety check passed. Researching and planning now.{unread}")
            ask_live(bot, idea)
            bot.pipeline.submit(Job(PLAN, idea.id))
        elif result.verdict == safety.UNSURE:
            bot.move(idea, Stage.SAFETY_UNSURE,
                     f"The safety check is unsure, so a maintainer will decide.{reasons}{unread}",
                     buttons=_decide_buttons(idea.id))
        else:
            bot.move(idea, Stage.REJECTED, "Sorry, this idea can't go ahead because it did not pass "
                     f"the safety check.{reasons}\nIf you think this is a mistake, reply here and the maintainer will look.")

    # Steps 2-4
    def _plan(self, job: Job) -> None:
        bot = self.bot
        idea = bot.store.ideas.get(job.idea_id)
        if idea.stage is not Stage.RESEARCHING:
            return  # stopped meanwhile
        suggestions = list(idea.suggestions or [])
        if job.note and (not suggestions or suggestions[-1].get("text") != job.note):
            suggestions.append({"by": job.by, "text": job.note, "checked": False, "links": [], "skipped_links": []})
        kept: list[dict] = []
        changed = False
        new_accepted = False
        for idx, entry in enumerate(suggestions):
            if entry.get("checked"):
                kept.append(entry)
                continue
            if entry.get("by") == POSTER:
                status, checked = self._check_poster_note(idea, entry["text"])
                if status == "error":
                    # Keep this and any remaining suggestions unchecked so a retry/re-plan can check them later.
                    bot.store.ideas.update(idea.id, suggestions=[*kept, *suggestions[idx:]])
                    if idea.plan is not None:
                        bot.move(idea, Stage.PLAN_READY,
                                 f"{bot.chat.mention(idea.poster)}, the safety check for your suggestion could "
                                 f"not run right now, so the plan is unchanged for now. Try again later or ask a "
                                 f"maintainer.\n{_PLAN_READY}",
                                 buttons=_plan_buttons(idea))
                    else:
                        bot.move(idea, Stage.PLAN_FAILED,
                                 "The safety check for a suggestion could not run right now.\n"
                                 "Maintainer: retry planning or stop the idea.",
                                 buttons=_retry_plan_buttons(idea.id))
                    return
                changed = True
                if status != "pass":
                    remaining = suggestions[idx + 1:]
                    bot.store.ideas.update(idea.id, suggestions=[*kept, *remaining])
                    if idea.plan is not None and not remaining and not new_accepted:
                        bot.move(idea, Stage.PLAN_READY,
                                 f"{bot.chat.mention(idea.poster)}, your suggestion did not pass the "
                                 f"safety check, so the plan is unchanged. A maintainer can look at it.\n{_PLAN_READY}",
                                 buttons=_plan_buttons(idea))
                        return
                    if idea.plan is not None:
                        bot.say(idea,
                                f"{bot.chat.mention(idea.poster)}, your suggestion did not pass the "
                                f"safety check, so it was skipped. A maintainer can look at it.")
                    continue
                new_accepted = True
                kept.append({**entry, "checked": True, "links": checked["links"],
                             "skipped_links": checked["skipped_links"]})
            else:
                changed = True
                new_accepted = True
                found = all_links(entry["text"])
                limit = bot.settings.fetch.max_links
                fetched = fetch_pages(found[:limit], bot.settings.fetch) if found else []
                kept.append({
                    **entry, "checked": True,
                    "links": [{"url": p.url, "ok": p.ok, "error": p.error, "text": p.text,
                               "truncated": p.truncated} for p in fetched],
                    "skipped_links": found[limit:],
                })
        if changed:
            idea = bot.store.ideas.update(idea.id, suggestions=kept)

        parts = [idea.text]
        for entry in kept:
            parts.append(f"{entry.get('by', MAINTAINER).capitalize()}'s suggestion: {entry['text']}")
        text = "\n\n".join(parts)

        pages = list(safety.checked_pages(idea.gate))
        seen_urls = {p.url for p in pages}
        unread: list[str] = []
        for u in [*safety.skipped_links(idea.gate), *all_links(idea.text)]:
            if u not in seen_urls and u not in unread:
                unread.append(u)
        for entry in kept:
            for link in entry.get("links", []):
                if link["url"] not in seen_urls:
                    pages.append(Page(link["url"], link["ok"], link.get("text", ""), link.get("error", ""),
                                      link.get("truncated", False)))
                    seen_urls.add(link["url"])
            for u in entry.get("skipped_links", []):
                if u not in seen_urls and u not in unread:
                    unread.append(u)
        for p in pages:
            if not p.ok and p.url not in unread:
                unread.append(p.url)

        recent = [o for o in bot.store.ideas.all()
                  if o.id != idea.id and (o.stage in _PAST_GATE or o.plan is not None)]
        plan, last_err = None, None
        for attempt in range(2):
            try:
                plan = planner.make_plan(bot.llm, bot.settings, replace(idea, text=text), pages,
                                         bot.store.projects.list(), recent,
                                         previous_plan=idea.plan, unread_links=unread)
                break
            except LLMError as e:
                last_err = e
                log.warning("planning attempt %d failed for idea #%d: %s", attempt + 1, idea.id, e)
        if plan is None:
            bot.store.audit.add(idea.id, "bot", "plan_error", str(last_err))
            if idea.plan is not None:
                bot.move(idea, Stage.PLAN_READY,
                         f"Re-planning failed ({last_err}), so the previous plan still stands.\n{_PLAN_READY}",
                         buttons=_plan_buttons(idea))
            else:
                bot.move(idea, Stage.PLAN_FAILED,
                         f"Planning failed: {last_err}\nMaintainer: retry planning or stop the idea.",
                         buttons=_retry_plan_buttons(idea.id))
            return
        plan["version"] = plan_version(idea) + 1
        idea = bot.store.ideas.update(idea.id, plan=plan)
        if bot.store.ideas.get(idea.id).stage is not Stage.RESEARCHING:
            return
        bot.store.audit.add(idea.id, "bot", "plan_ready", plan["summary"][:200])
        unread_note = ("\n\nLinks not read during planning: " + ", ".join(unread)) if unread else ""
        idea = bot.move(idea, Stage.PLAN_READY, planner.format_plan(plan) + unread_note + "\n\n" + _PLAN_READY,
                        buttons=_plan_buttons(idea))
        ask_poster(bot, idea)

    # Step 5
    def _build(self, job: Job) -> None:
        building.run(self.bot, job.idea_id)

    def _check_poster_note(self, idea, note: str) -> tuple[str, dict | None]:
        """A poster's suggestion is new untrusted text, so it passes the safety gate like the idea did."""
        bot = self.bot
        res, last_err = None, None
        for attempt in range(2):
            try:
                res = safety.check_idea(bot.llm, bot.current_settings(), note)
                break
            except LLMError as e:
                last_err = e
                log.warning("suggestion safety check attempt %d failed for idea #%d: %s", attempt + 1, idea.id, e)
        if res is None:
            bot.store.audit.add(idea.id, "bot", "suggestion_gate", f"error: {last_err}")
            return "error", None
        bot.store.audit.add(idea.id, "bot", "suggestion_gate", res.verdict)
        if res.verdict == safety.PASS:
            return "pass", res.record()
        return "reject", None


def _earlier(bot: Bot, idea) -> list:
    """Older ideas the gate compares against: only text that passed the gate, nothing stopped or rejected."""
    seen = _PAST_GATE | {Stage.POSSIBLE_DUPLICATE}
    return [o for o in bot.store.ideas.all() if o.id < idea.id and o.stage in seen]


_PLAN_READY = "Maintainer: approve the plan, suggest a change, or stop it."


def plan_version(idea) -> int:
    if not idea.plan:
        return 0
    return int(idea.plan.get("version") or 1)


def build_version(idea) -> int:
    if not idea.build:
        return 0
    return int(idea.build.get("version") or (1 if idea.build.get("files") else 0))


def approve_token(idea) -> str:
    ver = build_version(idea) if idea.stage is Stage.UNDER_REVIEW else plan_version(idea)
    return f"at:{idea.stage.value}:{ver}"


def _plan_buttons(idea) -> tuple[Button, ...]:
    # Built before the move to PLAN_READY, so the token names that stage, not the idea's current one.
    token = f"at:{Stage.PLAN_READY.value}:{plan_version(idea)}"
    return (Button("Approve plan", f"/devex-approve {idea.id} {token}"),
            Button("Suggest change", f"/devex-suggest {idea.id} <what to change>"),
            Button("Stop", f"/devex-stop {idea.id} <reason>"))


def _retry_plan_buttons(idea_id: int) -> tuple[Button, ...]:
    return (Button("Retry planning", f"/devex-retry {idea_id}"),
            Button("Stop", f"/devex-stop {idea_id} <reason>"))


def stage_buttons(idea) -> tuple[Button, ...]:
    """Action buttons for the idea's current stage (used on hand-over and reassignment)."""
    s = idea.stage
    if s is Stage.SAFETY_UNSURE:
        return _decide_buttons(idea.id)
    if s is Stage.POSSIBLE_DUPLICATE:
        return (Button("Not a duplicate", f"/devex-approve {idea.id} {approve_token(idea)}"),
                Button("Same idea, close it", f"/devex-deny {idea.id} <reason>"))
    if s is Stage.PLAN_FAILED:
        return _retry_plan_buttons(idea.id)
    if s is Stage.PLAN_READY:
        return _plan_buttons(idea)
    if s is Stage.WAITING_APPROVAL:
        return (Button("Approve", f"/devex-approve {idea.id} {approve_token(idea)}"),
                Button("Deny", f"/devex-deny {idea.id} <reason>"),
                Button("Suggest alternative", f"/devex-suggest {idea.id} <alternative>"))
    build = idea.build or {}
    unsafe = (build.get("review") or {}).get("safe") is False
    if s is Stage.BUILDING and not build.get("pending") and (build.get("error") or build.get("files") or unsafe):
        return (Button("Try again", f"/devex-retry {idea.id}"),
                Button("Stop", f"/devex-stop {idea.id} <reason>"))
    if s is Stage.UNDER_REVIEW:
        return (Button("Publish", f"/devex-publish {idea.id} {approve_token(idea)}"),
                Button("Send back", f"/devex-deny {idea.id} <changes needed>"))
    return ()


def ask_live(bot: Bot, idea) -> None:
    """Ask once, right after the safety gate. Planning never waits for the answer; no answer means no."""
    bot.say(idea, f"{bot.chat.mention(idea.poster)}, do you want this tool built live, in public? You would "
            "answer the bot's questions here and can steer it with your own suggestions; everyone in this "
            "channel can follow along. If you don't answer, the maintainer handles it quietly.", buttons=(
                Button("Yes, build it live", f"/devex-live {idea.id} yes"),
                Button("No thanks", f"/devex-live {idea.id} no"),
            ))


def ask_poster(bot: Bot, idea) -> None:
    """In a live build, the plan's open questions go to the poster."""
    questions = (idea.plan or {}).get("questions") or []
    if idea.live != "yes" or not questions or idea.stage not in (Stage.PLAN_READY, Stage.WAITING_APPROVAL):
        return
    listing = "\n".join(f"  - {q}" for q in questions)
    bot.say(idea, f"{bot.chat.mention(idea.poster)}, the bot has questions for you:\n{listing}\n"
            f"Answer or steer it with `/devex-suggest {idea.id} <your answer>`.")


def _decide_buttons(idea_id: int) -> tuple[Button, ...]:
    return (Button("Allow", f"/devex-approve {idea_id} at:{Stage.SAFETY_UNSURE.value}:0"),
            Button("Reject", f"/devex-deny {idea_id} <reason>"))

