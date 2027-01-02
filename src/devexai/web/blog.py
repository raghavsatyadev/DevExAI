"""The company blog, served by the dashboard at /blog until a real blog site exists.

Anyone who can reach the dashboard can read it, without signing in: posts are for every colleague.
Posts are the HTML files in [blog] dir (flow/post.py writes them). A post file may have been edited by hand,
so it is cleaned (clean.py) before it is served, and a tool's README is model output rendered from a small
Markdown subset (markdown.py). A published tool's files are shown with copy and download buttons.
"""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Iterator
from html import escape
from itertools import count
from pathlib import Path
from urllib.parse import quote

from ..flow.post import read_meta
from .blog_theme import BLOG_CSS
from .clean import clean
from .markdown import code_block, inline, split_front, to_html  # noqa: F401  (used by get_routes and tests)
from .theme import CSS, normalize_theme

NAME = re.compile(r"[0-9]{4,18}-[a-z0-9-]{1,60}\.html")  # post.filename(): idea number + ASCII slug
OLD_NAME = re.compile(r"[0-9]{4,18}-[a-z0-9-]{1,60}\.md")  # posts from before they were HTML
MAX_POST_BYTES = 512 * 1024
MAX_POSTS = 500
_INDEX_CACHE: dict[tuple[Path, str], tuple[tuple[tuple[str, int, int], ...], str]] = {}

# Copy and theme-toggle buttons. The page policy allows only this exact script (by its hash), so no inline handlers.
SCRIPT = """
document.addEventListener("click", function (e) {
  var th = e.target.closest("[data-theme-toggle]");
  if (th) {
    var root = document.documentElement;
    var next = root.getAttribute("data-theme") === "light" ? "dark" : "light";
    root.setAttribute("data-theme", next);
    var other = next === "dark" ? "light" : "dark";
    th.textContent = other === "light" ? "Light" : "Dark";
    th.setAttribute("aria-label", "Switch to " + other + " theme");
    try {
      fetch("/theme", {
        method: "POST",
        headers: {"Content-Type": "application/x-www-form-urlencoded"},
        body: "theme=" + next,
        credentials: "same-origin"
      });
    } catch (err) {}
    return;
  }
  var b = e.target.closest("[data-copy]");
  if (!b) return;
  var src = b.dataset.copy ? document.getElementById(b.dataset.copy) : b;
  var text = src ? src.textContent : "";
  function done() {
    b.classList.add("copied");
    if (b.tagName === "BUTTON") b.textContent = "Copied";
    setTimeout(function () {
      b.classList.remove("copied");
      if (b.tagName === "BUTTON") b.textContent = "Copy";
    }, 1500);
  }
  function fallback() {
    var t = document.createElement("textarea");
    t.value = text;
    t.style.position = "fixed";
    t.style.opacity = "0";
    document.body.appendChild(t);
    t.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (err) {}
    t.remove();
    if (ok) done();
  }
  if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(text).then(done, fallback);
  else fallback();
});
"""
SCRIPT_HASH = "'sha256-" + base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode() + "'"
SHAPES = '<span class="shape" aria-hidden="true"></span><span class="shape two" aria-hidden="true"></span>'


def _read(folder: Path, name: str) -> tuple[dict[str, str], str] | None:
    """The post's facts and its cleaned HTML, or None."""
    if not NAME.fullmatch(name):
        return None
    path = folder / name
    try:
        if path.resolve().parent != folder.resolve() or not path.is_file() or path.stat().st_size > MAX_POST_BYTES:
            return None
        facts, html = read_meta(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    return facts, clean(html)


def _page(title: str, body: str, *, theme: str = "dark") -> str:
    cur = normalize_theme(theme)
    other = "light" if cur == "dark" else "dark"
    label = "Light" if other == "light" else "Dark"
    return (f'<!doctype html><html lang="en" data-theme="{escape(cur)}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)} - DevExAI</title>'
            f'<link rel="icon" href="/favicon.ico"><link rel="icon" type="image/png" href="/assets/logo.png">'
            f'<style>{CSS}{BLOG_CSS}</style></head><body><header><a class="brand" href="/blog">'
            f'<img class="mark" src="/assets/logo.png" alt="" width="30" height="30">DevExAI blog</a><span class="grow"></span><nav><a href="/blog">All posts</a>'
            f'<a href="/get">Get DevExAI</a><a href="/">Dashboard</a></nav>'
            f'<button type="button" class="tonal theme-btn" data-theme-toggle aria-label="Switch to {other} theme">{label}</button>'
            f'</header><main>{body}</main>'
            f'<script>{SCRIPT}</script></body></html>')


def hero(eyebrow: str, title_html: str, rest: str = "") -> str:
    return (f'<section class="blog-hero">{SHAPES}<p class="eyebrow">{eyebrow}</p>'
            f'<h1>{title_html}</h1>{rest}</section>')


def index_page(folder: Path, *, theme: str = "dark") -> str:
    cur = normalize_theme(theme)
    resolved = folder.resolve()
    entries: list[tuple[str, int, int]] = []
    if resolved.is_dir():
        for p in sorted(resolved.glob("*.html"), key=lambda x: x.name, reverse=True):
            if NAME.fullmatch(p.name):
                try:
                    st = p.stat()
                except OSError:
                    continue
                entries.append((p.name, st.st_mtime_ns, st.st_size))
                if len(entries) >= MAX_POSTS:
                    break
    sig = tuple(entries)
    cache_key = (resolved, cur)
    cached = _INDEX_CACHE.get(cache_key)
    if cached is not None and cached[0] == sig:
        return cached[1]
    cards = []
    for name, _, _ in entries:
        if (post := _read(resolved, name)) is None:
            continue
        facts = post[0]
        topic = f'<span class="chip">{escape(facts["topic"])}</span>' if facts.get("topic") else ""
        by = f" · idea by @{escape(facts['idea_by'])}" if facts.get("idea_by") else ""
        cards.append(f'<a class="post-card" href="/blog/{name}">{topic}<h2>{escape(facts.get("title") or name)}</h2>'
                     f'<p class="muted">{escape(facts.get("date", ""))}{by}</p>'
                     f'<span class="go">Read and install &rarr;</span></a>')
    body = (f'<div class="grid">{"".join(cards)}</div>' if cards else
            '<div class="empty-blog"><b>No tools published yet</b><p class="muted">Ideas show up here once a '
            'maintainer releases the tool.</p></div>')
    lede = ('<p class="lede">Tools built from colleagues\' ideas, reviewed by a maintainer and ready to '
            'install with one command.</p>')
    html = _page("Blog", hero("DevExAI blog", "Published tools", lede) + body, theme=cur)
    _INDEX_CACHE[cache_key] = (sig, html)
    return html


def tool_slug(name: str) -> str:
    """The folder name a downloaded tool unpacks into: the post name without number and extension."""
    return re.sub(r"^\d+-", "", re.sub(r"\.(html|md)$", "", name))


def _section(html: str, cls: str) -> tuple[str, str]:
    """Takes <section class="cls"> out of the post: (its content without the heading, the rest)."""
    m = re.search(rf'<section class="{cls}">(.*?)</section>', html, re.S)
    if not m:
        return "", html
    return re.sub(r"^\s*<h2>.*?</h2>", "", m.group(1), flags=re.S), html[:m.start()] + html[m.end():]


def _download_commands(slug: str, zip_url: str) -> tuple[str, str]:
    """One-line download and unpack commands: (Windows PowerShell, macOS or Linux)."""
    # --ssl-no-revoke: Windows curl also asks the CA for revocation lists, which a company's own CA often
    # does not publish; the certificate itself is still checked.
    win = (f"curl.exe --ssl-no-revoke -fLo {slug}.zip {zip_url}; "
           f"if ($?) {{ mkdir {slug} -Force > $null; tar -xf {slug}.zip -C {slug}; del {slug}.zip }}")
    nix = f"curl -fLo {slug}.zip {zip_url} && unzip -d {slug} {slug}.zip && rm {slug}.zip"
    return win, nix


def _commands_html(slug: str, zip_url: str, ids: Iterator[int]) -> str:
    win, nix = _download_commands(slug, zip_url)
    return f'<h3>Windows (PowerShell)</h3>{code_block(win, ids)}<h3>macOS or Linux</h3>{code_block(nix, ids)}'


def _note_html(note: str) -> str:
    return f'<h3>Notes from the maintainer</h3><div class="note">{note}</div>' if note.strip() else ""


def _words(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _install_panel(slug: str, origin: str, note: str, ids: Iterator[int]) -> str:
    return (f'<div class="panel lift" id="install"><h2>Install it</h2><ol class="steps">'
            f'<li><b>Once per computer</b>, get the DevExAI command. Skip this if you have installed a '
            f'tool from this blog before.<div class="row"><a class="btn tonal" href="{origin}/get">Get DevExAI'
            f'</a></div></li><li><b>In your project folder</b>, run:{code_block(f"devexai install {slug}", ids)}'
            f'</li></ol><p class="muted">It shows what it will add and asks first. Want it in every project? '
            f'Add <code data-copy="" title="Click to copy">--global</code>. To remove it: <code data-copy="" '
            f'title="Click to copy">devexai uninstall {slug}</code></p>{_note_html(note)}</div>')


def _manual_panel(slug: str, zip_url: str, steps: str, note: str, ids: Iterator[int]) -> str:
    """For a tool with nothing devexai can install (no .claude/, .gemini/ or .codex/ files): set up by hand."""
    if _words(note) == _words(escape(steps, quote=False)):
        note = ""  # the publish note often repeats the build's steps; show them once
    steps = to_html(steps, ids) if steps.strip() else "<p>The README in the files says how to set it up.</p>"
    return (f'<div class="panel lift" id="install"><h2>Install it</h2><p>You set this tool up by hand. '
            f'<code>devexai install</code> has nothing to add for it.</p><ol class="steps">'
            f'<li><b>Download the files.</b> This makes a <code>{slug}</code> folder where you run it.'
            f'{_commands_html(slug, zip_url, ids)}</li><li><b>Follow the tool&#39;s own steps:</b>'
            f'<div class="manual-steps">{steps}</div></li></ol>{_note_html(note)}</div>')


def _files_panels(slug: str, base: str, zip_url: str, files: dict[str, str], ids: Iterator[int],
                  by_hand: bool = False) -> str:
    rows = []
    for path, content in files.items():
        n = next(ids)
        size = len(content.encode("utf-8"))
        rows.append(f'<details class="file"><summary>{escape(path)} <span class="muted">({size:,} bytes)</span>'
                    f'</summary><div class="row"><a class="btn tonal" href="{base}/files/{quote(path)}" download>'
                    f'Download</a><button type="button" class="tonal" data-copy="f{n}">Copy</button></div>'
                    f'<pre id="f{n}">{escape(content, quote=False)}</pre></details>')
    readme = next((files[p] for p in files if p.lower() == "readme.md"), None)
    readme = (f'<details class="file"><summary>README.md, shown as a page</summary>{to_html(readme, ids)}'
              f'</details>') if readme else ""
    lede = ("These are the tool's files. The download command is in Install it." if by_hand else
            "You only need these to look inside the tool or to set it up by hand. <code>devexai install</code> "
            "does it for you.")
    commands = "" if by_hand else (f'<details class="file"><summary>Download and unpack with one command</summary>'
                                   f'{_commands_html(slug, zip_url, ids)}</details>')
    return (f'<div class="panel" id="files"><h2>Files</h2><p>{lede}</p>'
            f'<div class="row"><a class="btn tonal" href="{base}/files.zip" download>Download all files (.zip)</a>'
            f'</div>{readme}{"".join(rows)}{commands}</div>')


def post_page(folder: Path, name: str, files: dict[str, str] | None = None, origin: str = "",
              steps: str | None = None, *, theme: str = "dark") -> str | None:
    """The post as a page, or None when there is no such post. `files`: the published tool's files, if any.

    `steps`: None when `devexai install` can install the tool; otherwise it is set up by hand and these are
    its own install steps (model text, rendered from the Markdown subset).
    """
    if (post := _read(folder, name)) is None:
        return None
    facts, html = post
    title = facts.get("title") or name  # plain text, for the browser tab
    html = re.sub(r"</?article>", "", html)
    if m := re.search(r"<h1>(.*?)</h1>", html, re.S):
        heading, html = m.group(1), html[:m.start()] + html[m.end():]
    else:
        heading = escape(title)
    byline = ""
    if m := re.search(r'<p class="byline">.*?</p>', html, re.S):
        byline, html = m.group(0), html[:m.start()] + html[m.end():]
    chips = "".join(f'<span class="chip">{escape(facts[k])}</span>' for k in ("topic", "date") if facts.get(k))
    rest = f'<div class="chips">{chips}</div>' if chips else ""
    ids = count(1)
    if not files:
        page = hero("DevExAI blog", heading, byline + rest) + f'<div class="layout single"><div class="post">{html}</div></div>'
        return _page(title, page, theme=theme)
    slug, base = tool_slug(name), f"/blog/{name}"
    _, html = _section(html, "files")  # the Files panel below replaces the list
    note, html = _section(html, "install")
    links = (f'<div class="row"><a class="btn" href="#install">Install it</a><a class="btn tonal" '
             f'href="#files">See the files</a></div>')
    zip_url, by_hand = f"{origin}{base}/files.zip", steps is not None
    side = _manual_panel(slug, zip_url, steps, note, ids) if by_hand else _install_panel(slug, origin, note, ids)
    main = f'<div class="post">{html}</div>' + _files_panels(slug, base, zip_url, files, ids, by_hand)
    return _page(title, hero("DevExAI blog", heading, byline + rest + links)
                 + f'<div class="layout"><div>{main}</div><aside class="side">{side}</aside></div>', theme=theme)
