<p align="center">
  <img src="assets/logo/devexai-logo-256.png" alt="DevExAI logo" width="96">
</p>

<h1 align="center">DevExAI</h1>

<p align="center">
  Self-hosted AI toolsmith for team chat: post an idea, run a safety check, plan with Claude Opus, build and review the tool, and publish one-command installs.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-0.1.3-3b4cca?style=flat-square" alt="Version 0.1.3">
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-1b6b46?style=flat-square" alt="Platforms: Windows, Linux, macOS">
  <img src="https://img.shields.io/badge/license-MIT-d97706?style=flat-square" alt="MIT License">
</p>

<p align="center">
  <a href="docs/media/devexai-flow.mp4">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/media/devexai-flow-dark.gif">
      <img src="docs/media/devexai-flow-light.gif" alt="DevExAI dashboard and published blog walkthrough" width="92%">
    </picture>
  </a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/ideas-dark.jpg">
    <img src="docs/media/ideas-light.jpg" alt="Ideas queue listing four demo ideas across stages" width="45%">
  </picture>
  &nbsp;
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/plan-dark.jpg">
    <img src="docs/media/plan-light.jpg" alt="Safety check pass verdict and Claude Opus plan card" width="45%">
  </picture>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/blog-dark.jpg">
    <img src="docs/media/blog-light.jpg" alt="Published blog post with author credit and sticky Install it panel" width="45%">
  </picture>
  &nbsp;
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/terminal-dark.jpg">
    <img src="docs/media/terminal-light.jpg" alt="Terminal output from devexai list and devexai install --dry-run" width="45%">
  </picture>
</p>

## Install

DevExAI is open source (MIT) and runs on your own machine or network. The server requires Python 3.12 or newer, `uv`, and the local `claude` CLI signed in on the host (unless running with `--replay`). Developer machines installing tools that include settings fragments also need the local `claude` CLI for the pre-merge safety check.

### Install with an AI agent (recommended)

```text
Clone https://github.com/raghavsatyadev/DevExAI and inspect pyproject.toml, settings.example.toml, and src/devexai/app.py for safety.
Tell me what dependencies and files will be created before running anything.
After I approve, copy settings.example.toml to settings.toml, run `uv sync`, and start a token-free local demo with `uv run devexai --home tmp/demo-home --replay --headless`.
```

### Manual install

```bash
git clone https://github.com/raghavsatyadev/DevExAI.git
cd DevExAI
cp settings.example.toml settings.toml
uv sync
uv run devexai
```

On first run, DevExAI creates its SQLite database and prints a one-time `/setup?token=...` link to create the admin account on `http://127.0.0.1:8765/`.

<details>
<summary>Run modes, Slack setup, and developer downloads</summary>

- **Token-free demo:** run `uv run devexai --home tmp/demo-home --replay --headless` to try the dashboard and blog using replay answers (`data/llm-replies/` or built-in sample replies for the git-branch status-line tool).
- **Slack mode:** run `uv run devexai --chat slack` with `SLACK_BOT_TOKEN` and `SLACK_APP_TOKEN` in `.env` (or configure Slack directly from the dashboard's **Slack** page).
- **Public tunnel:** set `[web] public_url = "https://..."` in `settings.toml` when exposing the dashboard through a reverse proxy or tunnel.
- **Admin lifecycle:** `devexai start admin`, `devexai stop admin`, `devexai status`, and `devexai autostart on|off` (Windows tray build `devexaiw.exe`).
- **Self-service `/get` page:** every blog post links to `/get`, which serves developer builds (`DevExAI-User-Setup.exe`, `devexai-linux-x64`, `install.sh`, `devexai.pyz`), `ca.pem`, and the server CA fingerprint so developers can verify the certificate before running `devexai connect https://<server>:<port>` and `devexai list`. The standalone `devexai.pyz` zipapp uses only the Python standard library (Python 3.11 or newer); the full server requires Python 3.12 or newer.
- **Optional self-updates:** `[update] url` in `settings.toml` is empty by default (no update checks run). Self-hosting teams can point it at their own server serving Ed25519-signed manifests.
- **Packaged builds:** pre-built releases are not tagged on GitHub yet. To build installers locally on Windows, run `uv run --group build python tools/build_user.py`, `uv run --group build python tools/build_setup.py user`, `uv run --group build python tools/build.py`, and `uv run --group build python tools/build_setup.py admin`.

</details>

## What it does

Anyone on a team can share an idea in chat (DM, `#ai-ideas`, or `/devex-idea`). DevExAI checks that the idea is safe, plans it with Claude Opus using maintainer-owned project summaries, builds the tool files, has a second AI check the code, waits for a maintainer's approval, and publishes a post on its built-in blog with one-command install instructions and credit to the person who proposed it.

### Pipeline

1. **Intake:** assigns a tracking number, opens a dedicated thread, rejects exact repeats, and flags possible duplicates for a maintainer.
2. **Safety check:** returns `pass`, `unsure`, or `reject` before any work starts. Possible prompt injection forces at least `unsure`.
3. **Link fetching:** a separate worker process reads URLs as plain text with environment secrets stripped, proxies disabled, and public-only DNS checks (blocking localhost, LAN, and cloud metadata addresses).
4. **Planning:** `claude-opus-5-6` (default for all four roles in `settings.example.toml`) produces a plain-language plan. Free resources run automatically; anything paid or behind a login requires explicit maintainer approval (enforced in code).
5. **Live build option:** after a safety pass, the poster can opt to answer plan questions and steer with safety-checked `/devex-suggest`.
6. **Build and review loop:** the builder writes files, tests, and a README; a separate reviewer checks the result for up to 2 rounds. Safety issues block auto-publish.
7. **Publish and announce:** writes a sanitized HTML post to `/blog`, attaches downloadable files and a zip archive, credits `@name`, and posts in the channel.

Built-tool tests are saved on the idea page, but they are **not executed automatically yet** (sandboxed execution is still planned).

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/idea-plan-ready-dark.jpg">
    <img src="docs/media/idea-plan-ready-light.jpg" alt="Idea detail page with stage pill, facts table, and action cards" width="45%">
  </picture>
  &nbsp;
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/media/built-tool-dark.jpg">
    <img src="docs/media/built-tool-light.jpg" alt="Built tool card showing a 1-round Opus review and inspectable files" width="45%">
  </picture>
</p>

## Installing published tools

Developers install tools from the built-in `/blog` using the `devexai` CLI:

```bash
devexai list
devexai install <tool>
devexai install <tool> --global
devexai uninstall <tool>
```

Optional CLI flags include `--dry-run` (preview planned changes without running the AI check or writing files), `--dir <path>` (target a specific project folder), `--force` (replace files not created by this tool), and `--yes` (skip routine prompts).

When a tool ships assistant settings (`.claude/settings.json`, `.claude/settings.local.json`, `.gemini/settings.json`, `.codex/hooks.json`, or `.codex/config.toml`), `devexai install`:

- Backs up your existing file before editing.
- Runs a local `claude -p` safety check on the redacted diff (never sending your own values, and failing closed if `claude` is missing).
- Requires typing `yes` for any non-cosmetic setting, even when `--yes` is passed.
- Merges only the tool's keys while keeping your values on conflicts and preserving formatting and comments.
- Auto-installs `statusLine` scripts into `.claude/settings.local.json` (project) or `~/.claude/settings.json` (`--global`), restoring the previous value on uninstall.

## Architecture and guardrails

| Area | Current implementation |
|---|---|
| Runtime dependencies | `cryptography`, `slack-sdk` (dashboard, blog, auth, and CLI use Python stdlib) |
| Web dashboard | Built-in `ThreadingHTTPServer`, scrypt email/password auth, CSRF protection, Host/Origin allowlist, CSP, login throttling, optional TLS |
| Chat adapters | `slack` (Socket Mode + Block Kit), `console`, and `none` (dashboard-only) |
| LLM providers | `claude_cli` (strips bot/API tokens, disables tools/MCP/sessions) and `replay` (recorded JSON replies + built-in sample replies) |
| Routing | Topic-based round-robin maintainer assignment with 24-hour overdue reassignment |
| Prompt injection defense | Random per-call `<untrusted-<hex>>` delimiter tags around untrusted text plus isolated link fetcher |
| State machine | Atomic stage transitions with `at:<stage>:<version>` staleness tokens on approval actions |
| Packaging | Windows PyInstaller admin/tray/user bundles + Inno Setup scripts, Linux CLI binary, cross-platform `devexai.pyz` |

### Default roles and models (`settings.example.toml`)

| Role | Default model | Responsibility |
|---|---|---|
| `gate` | `claude-opus-5-6` | Safety verdict, prompt-injection check, topic, duplicate flag |
| `planner` | `claude-opus-5-6` | Plain-language plan, deliverables, resource lane classification |
| `builder` | `claude-opus-5-6` | Generates tool files, tests, and README |
| `reviewer` | `claude-opus-5-6` | Reviews builder output in a separate call (up to 2 rounds) |

## Demo data and example setup

All screenshots and recordings in this README were captured from an isolated temporary `--home` with `--replay` and fictional personas (`alex`, `priya`, `marcus`, `lena`). Maintainers in `settings.example.toml` are copied into SQLite only on first start; after that, admins manage people and roles on the **People** page.

## Limitations and roadmap

- Built-tool unit tests are written and displayed for review, not executed automatically yet (requires a sandboxed runner).
- Chat support currently ships with Slack Socket Mode, console, and headless adapters. Teams/Discord/Mattermost adapters are not built yet.
- Multi-account LLM load balancing and budget limits are planned, not implemented yet.
- GitHub Releases and signed Windows installers are not published yet; build from source or configure your own `[update] url` server.

## Related Projects

- [agent-workflow](https://github.com/raghavsatyadev/agent-workflow): local multi-agent skills, hooks, rules, and routing for Claude Code, Antigravity, and T3 Code.
- [TestBench](https://github.com/raghavsatyadev/TestBench): YAML-based end-to-end test runner for Android apps, Windows desktop apps, websites, and static checks.
- [AndroidWorld](https://github.com/raghavsatyadev/AndroidWorld): desktop Android device manager and local MCP server for coding agents.

## License and credits

Released under the [MIT License](LICENSE). The deck photos under `.claude/deck/photos` are from Unsplash and remain under the Unsplash License.
