"""Provider that runs `claude -p` with every tool disabled and a JSON schema for the answer."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from ..config import LLMSettings
from ..proc import NO_WINDOW
from .base import LLMError

log = logging.getLogger(__name__)

# Bot secrets the model process never needs. ANTHROPIC_API_KEY is dropped so the CLI uses
# its logged-in account instead of silently billing an API key.
_STRIP_ENV_PREFIXES = ("SLACK_", "DEVEXAI_")
_STRIP_ENV_NAMES = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"}
_NPM_SCRIPT = re.compile(r'"(?:%dp0%|%~dp0)[\\/]*([^"]+\.(?:c?js|mjs))"', re.IGNORECASE)
_REL_EXE = re.compile(r'"(?:%dp0%|%~dp0)[\\/]*([^"]+\.exe)"', re.IGNORECASE)
_ABS_EXE = re.compile(r'"([A-Za-z]:\\[^"]+\.exe)"', re.IGNORECASE)


def _child_env() -> dict[str, str]:
    return {
        k: v for k, v in os.environ.items()
        if k.upper() not in _STRIP_ENV_NAMES and not k.upper().startswith(_STRIP_ENV_PREFIXES)
    }


def _tail(text: str, n: int = 800) -> str:
    text = (text or "").strip()
    return text[-n:]


def _resolve_cmd_wrapper(path: Path) -> list[str]:
    """On Windows, .cmd shims mangle multi-line args and orphan children on timeout; resolve to [node, script] or [exe]."""
    try:
        body = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        body = ""
    for m in _NPM_SCRIPT.finditer(body):
        script = (path.parent / m.group(1).replace("\\", os.sep)).resolve()
        node = shutil.which("node") or (str(path.parent / "node.exe") if (path.parent / "node.exe").is_file() else None)
        if script.is_file() and node:
            return [node, str(script)]
    for m in _REL_EXE.finditer(body):
        exe = (path.parent / m.group(1).replace("\\", os.sep)).resolve()
        if exe.is_file() and exe.name.lower() != "node.exe":
            return [str(exe)]
    for m in _ABS_EXE.finditer(body):
        exe = Path(m.group(1))
        if exe.is_file() and exe.name.lower() != "node.exe":
            return [str(exe)]
    raise LLMError(
        f"claude_bin ({path.name}) is a Windows .cmd/.bat wrapper that cannot safely run prompts; "
        "set [llm] claude_bin to the real claude.exe"
    )


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True, creationflags=NO_WINDOW)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.communicate(timeout=5)
    except Exception:
        pass


class ClaudeCLI:
    def __init__(self, settings: LLMSettings):
        self.settings = settings

    def _command(self) -> list[str]:
        path = shutil.which(self.settings.claude_bin)
        if not path:
            raise LLMError(f"claude CLI not found: {self.settings.claude_bin!r} (set [llm] claude_bin)")
        if os.name == "nt" and path.lower().endswith((".cmd", ".bat")):
            return _resolve_cmd_wrapper(Path(path))
        return [path]

    def complete(self, role: str, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        args = [
            *self._command(), "-p",
            "--model", self.settings.model_for(role),
            "--tools", "",
            "--output-format", "json",
            "--no-session-persistence",
            "--setting-sources", "",
            "--strict-mcp-config",
            "--disable-slash-commands",
            "--json-schema", json.dumps(schema, separators=(",", ":")),
            "--system-prompt", system,
        ]
        with tempfile.TemporaryDirectory(prefix="devexai-llm-") as cwd:
            try:
                kw: dict[str, Any] = {
                    "stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE,
                    "cwd": cwd, "env": _child_env(), "encoding": "utf-8", "errors": "replace",
                    "creationflags": NO_WINDOW,
                }
                if os.name != "nt":
                    kw["start_new_session"] = True
                proc = subprocess.Popen(args, **kw)
            except OSError as e:
                log.warning("%s: could not run claude: %s", role, e)
                raise LLMError(f"{role}: could not start the AI tool.") from None
            try:
                stdout, stderr = proc.communicate(input=prompt, timeout=self.settings.timeout_seconds)
            except subprocess.TimeoutExpired:
                _kill_tree(proc)
                log.warning("%s: claude timed out after %ss", role, self.settings.timeout_seconds)
                raise LLMError(f"{role}: the AI timed out after {self.settings.timeout_seconds}s.") from None
        if proc.returncode != 0:
            log.warning("%s: claude exited %d: %s", role, proc.returncode, _tail(stderr or stdout))
            raise LLMError(f"{role}: the AI tool exited with code {proc.returncode} (see the bot log for details).")
        try:
            envelope = json.loads(stdout)
        except json.JSONDecodeError:
            log.warning("%s: claude returned non-JSON: %s", role, _tail(stdout))
            raise LLMError(f"{role}: the AI returned an unreadable reply (see the bot log for details).") from None
        if not isinstance(envelope, dict):
            log.warning("%s: claude returned unexpected JSON type %s: %s", role, type(envelope).__name__, _tail(stdout))
            raise LLMError(f"{role}: the AI returned an unexpected reply (see the bot log for details).")
        if envelope.get("is_error"):
            log.warning("%s: claude reported an error: %s", role, _tail(str(envelope.get("result"))))
            raise LLMError(f"{role}: the AI reported an error (see the bot log for details).")
        result = envelope.get("structured_output")
        if not isinstance(result, dict):
            log.warning("%s: no structured_output in claude reply: %s", role, _tail(stdout))
            raise LLMError(f"{role}: the AI did not return a structured answer (see the bot log for details).")
        return result
