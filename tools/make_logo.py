"""Draw the DevExAI logo: SVG sources and transparent PNGs in assets/logo/.

The mark is the dashboard's M3 Expressive cookie shape in the primary colour, holding a terminal prompt
(the developer tool) and a spark (the idea and the AI). The wordmark's letters are converted to outlines
so the SVG looks the same everywhere without the font installed.

    uv run --with fonttools python tools/make_logo.py

PNGs are rendered by headless Chrome or Edge, so one of them must be installed.
"""

from __future__ import annotations

import base64
import io
import math
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "logo"
SOURCE = OUT / "devexai-logo-1024.png"
FONT = Path(r"C:\Windows\Fonts\arialbd.ttf")
BROWSERS = (r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

PRIMARY, SPARK = "#4355b9", "#ffd7f1"  # web/theme.py: --primary, --tertiary-container
INK, INK_DARK, PRIMARY_DARK = "#1b1b21", "#e4e1e9", "#bac3ff"


def _source_data_uri(source: Path = SOURCE) -> str:
    encoded = base64.b64encode(source.read_bytes()).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def mark(x: float = 0, y: float = 0, s: float = 1024, source: Path = SOURCE) -> str:
    """The icon in a box of side s at (x, y), embedded from the master PNG."""
    return f'<image href="{_source_data_uri(source)}" x="{x}" y="{y}" width="{s}" height="{s}"/>'


def text_paths(text: str, x: float, baseline: float, size: float) -> tuple[list[str], float]:
    """SVG paths per letter, outlined from the font and placed on the baseline, and where the text ends."""
    from fontTools.pens.svgPathPen import SVGPathPen
    from fontTools.pens.transformPen import TransformPen
    from fontTools.ttLib import TTFont

    font = TTFont(FONT)
    glyphs, cmap = font.getGlyphSet(), font.getBestCmap()
    scale = size / font["head"].unitsPerEm
    out = []
    for ch in text:
        name = cmap[ord(ch)]
        pen = SVGPathPen(glyphs)
        glyphs[name].draw(TransformPen(pen, (scale, 0, 0, -scale, x, baseline)))
        out.append(pen.getCommands())
        x += glyphs[name].width * scale
    return out, x


def svg(width: int, height: int, body: str) -> str:
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}" '
            f'width="{width}" height="{height}" role="img" aria-label="DevExAI">\n{body}\n</svg>\n')


def wordmark(dark: bool) -> tuple[str, int, int]:
    h, size = 256, 150
    letters, end = text_paths("DevExAI", 300, 182, size)
    width = math.ceil(end + 24)
    ink, accent = (INK_DARK, PRIMARY_DARK) if dark else (INK, PRIMARY)
    body = mark(16, 16, 224) + "".join(
        f'<path d="{d}" fill="{accent if i >= 5 else ink}"/>' for i, d in enumerate(letters))
    return svg(width, h, body), width, h


def render_png(svg_path: Path, png_path: Path, width: int, height: int) -> None:
    browser = next((b for b in BROWSERS if Path(b).exists()), None) or shutil.which("chrome")
    if not browser:
        sys.exit("No Chrome or Edge found to render PNGs.")
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "page.html"
        page.write_text(f'<html><body style="margin:0;background:transparent">'
                        f'<img src="{svg_path.as_uri()}" width="{width}" height="{height}" style="display:block">'
                        f'</body></html>', encoding="utf-8")
        subprocess.run([browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--allow-file-access-from-files",
                        "--default-background-color=00000000", f"--window-size={width},{height}",
                        f"--user-data-dir={Path(tmp) / 'profile'}", f"--screenshot={png_path}", page.as_uri()],
                       check=True, capture_output=True, timeout=120)


def write_ico(source: Path, ico_path: Path, sizes: tuple[int, ...] = (16, 24, 32, 48, 64, 256)) -> None:
    """A Windows icon (exe, tray, Start menu) whose entries are PNGs, which Windows reads since Vista."""
    base = Image.open(source).convert("RGBA")
    images = []
    for px in sizes:
        buf = io.BytesIO()
        base.resize((px, px), Image.Resampling.LANCZOS).save(buf, format="PNG")
        images.append((px, buf.getvalue()))
    head = struct.pack("<HHH", 0, 1, len(images))
    offset, entries = len(head) + 16 * len(images), b""
    for px, data in images:
        side = 0 if px >= 256 else px  # 0 means 256 in an icon directory
        entries += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    ico_path.write_bytes(head + entries + b"".join(data for _, data in images))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    if not SOURCE.is_file():
        sys.exit(f"Missing master icon PNG: {SOURCE}")
    base = Image.open(SOURCE).convert("RGBA")
    if base.size != (1024, 1024):
        base = base.resize((1024, 1024), Image.Resampling.LANCZOS)
        base.save(SOURCE, format="PNG")
    icon = OUT / "devexai-logo.svg"
    icon.write_text(svg(1024, 1024, mark()), encoding="utf-8")
    for px in (512, 256):
        base.resize((px, px), Image.Resampling.LANCZOS).save(OUT / f"devexai-logo-{px}.png", format="PNG")
    write_ico(SOURCE, OUT / "devexai.ico")
    for dark in (False, True):
        name = "devexai-wordmark-dark" if dark else "devexai-wordmark"
        text, w, h = wordmark(dark)
        path = OUT / f"{name}.svg"
        path.write_text(text, encoding="utf-8")
        render_png(path, OUT / f"{name}.png", w * 2, h * 2)
    for p in sorted(OUT.iterdir()):
        print(p.relative_to(ROOT), p.stat().st_size)


if __name__ == "__main__":
    main()
