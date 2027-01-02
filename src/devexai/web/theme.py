"""Borealis AI-Era styling for the DevExAI maintainer dashboard (plain CSS; CSP forbids external scripts/fonts).

Pure #000000 / #FFFFFF canvas, smoked/frost glass panels with specular rims, hue-shifted Cobalt->Periwinkle
energy CTAs with #07130D dark ink, luminous semantic status pills, and reduced-motion respect.
"""

from __future__ import annotations

import math


def _cookie(lobes: int = 9, depth: float = 0.07, steps: int = 144) -> str:
    """A subtle geometric emblem outline as a CSS polygon."""
    points = []
    for i in range(steps):
        t = 2 * math.pi * i / steps
        r = 0.5 * (1 - depth + depth * math.cos(lobes * t))
        points.append(f"{50 + 100 * r * math.cos(t):.2f}% {50 + 100 * r * math.sin(t):.2f}%")
    return "polygon(" + ",".join(points) + ")"


COOKIE = _cookie()
THEMES = ("dark", "light")


def normalize_theme(raw: str | None) -> str:
    """Coerce any cookie/form value to 'light' or 'dark' (defaulting to 'dark'; no Follow System mode)."""
    return "light" if raw == "light" else "dark"


_LIGHT = """
--energy-grad:linear-gradient(135deg,#4b8bff 0%,#5c9eff 58%,#77c6fe 100%);
--on-energy:#07130d;
--primary:#1746b3;--on-primary:#ffffff;--primary-container:rgba(43,107,255,.11);--on-primary-container:#12368e;
--primary-rim:rgba(43,107,255,.32);
--secondary:#4a5568;--secondary-container:rgba(43,107,255,.10);--on-secondary-container:#12368e;
--tertiary:#b45309;--tertiary-container:rgba(245,158,11,.13);--on-tertiary-container:#78350f;--tertiary-rim:rgba(245,158,11,.36);
--error:#e11d48;--error-container:rgba(244,63,94,.11);--on-error-container:#9f1239;--error-rim:rgba(244,63,94,.34);
--success-container:rgba(16,185,129,.12);--on-success-container:#065f46;--success-rim:rgba(16,185,129,.34);
--surface:#ffffff;--surface-lowest:#f5f7fc;--surface-low:rgba(255,255,255,.88);--surface-container:#f2f5fc;
--surface-high:#e8eef9;--surface-highest:#dce5f5;--on-surface:#0b0f19;--on-surface-variant:#4a5568;
--outline:rgba(20,40,80,.14);--outline-variant:rgba(20,40,80,.10);
--glow-a:rgba(43,107,255,.10);--glow-b:rgba(16,185,129,.08);
--glass-rim:inset 0 1px 0 rgba(255,255,255,.92);
--shadow:0 1px 2px rgba(10,20,40,.05),0 12px 28px -14px rgba(10,20,40,.10),var(--glass-rim)"""

_DARK = """
--energy-grad:linear-gradient(135deg,#4b8bff 0%,#5c9eff 58%,#77c6fe 100%);
--on-energy:#07130d;
--primary:#92beff;--on-primary:#07130d;--primary-container:rgba(43,107,255,.20);--on-primary-container:#cfe2ff;
--primary-rim:rgba(119,198,254,.34);
--secondary:#9aa7bf;--secondary-container:rgba(43,107,255,.18);--on-secondary-container:#cfe2ff;
--tertiary:#fbbf24;--tertiary-container:rgba(245,158,11,.15);--on-tertiary-container:#fde68a;--tertiary-rim:rgba(251,191,36,.36);
--error:#fb7185;--error-container:rgba(244,63,94,.16);--on-error-container:#fda4af;--error-rim:rgba(251,113,133,.36);
--success-container:rgba(16,185,129,.15);--on-success-container:#6ee7b7;--success-rim:rgba(52,211,153,.34);
--surface:#000000;--surface-lowest:#0a0d15;--surface-low:rgba(14,18,28,.82);--surface-container:rgba(20,26,40,.86);
--surface-high:rgba(28,36,54,.92);--surface-highest:rgba(38,48,70,.95);--on-surface:#f2f5fb;--on-surface-variant:#9aa7bf;
--outline:rgba(255,255,255,.14);--outline-variant:rgba(255,255,255,.10);
--glow-a:rgba(43,107,255,.22);--glow-b:rgba(16,185,129,.14);
--glass-rim:inset 0 1px 0 rgba(255,255,255,.10);
--shadow:0 2px 10px rgba(0,0,0,.45),0 18px 40px -16px rgba(0,0,0,.78),var(--glass-rim)"""

_TOKENS = f"""
:root{{color-scheme:dark;{_DARK};
--fast-spatial:320ms cubic-bezier(.38,1.21,.22,1);--default-spatial:460ms cubic-bezier(.38,1.21,.22,1);
--fast-effects:150ms cubic-bezier(.31,.94,.34,1);--default-effects:200ms cubic-bezier(.34,.8,.34,1);
--font:"Google Sans Flex","Google Sans Text","Google Sans","Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;
--mono:"Google Sans Code","Roboto Mono","Cascadia Mono",Consolas,ui-monospace,monospace}}
:root[data-theme="light"]{{color-scheme:light;{_LIGHT}}}
"""

_BASE = """
*{box-sizing:border-box}
html{background:var(--surface)}
body{font:400 15px/1.5 var(--font);margin:0;min-height:100vh;color:var(--on-surface);
background-color:var(--surface);
background-image:radial-gradient(760px 420px at 14% -6%,var(--glow-a),transparent 70%),
radial-gradient(620px 360px at 88% 0%,var(--glow-b),transparent 72%);background-repeat:no-repeat;
-webkit-font-smoothing:antialiased}
a{color:var(--primary);text-underline-offset:3px;text-decoration-thickness:1px}
main{max-width:1180px;margin:0 auto;padding:24px}
h1{font-size:32px;line-height:40px;font-weight:700;letter-spacing:-.02em;margin:8px 0 18px;
font-feature-settings:"tnum"}
h2{font-size:21px;line-height:28px;font-weight:700;margin:32px 0 12px;display:inline-flex;align-items:center;gap:8px}
h2::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--energy-grad);
box-shadow:0 0 10px rgba(43,107,255,.65);flex-shrink:0}
h3{font-size:16px;font-weight:600;margin:18px 0 6px}
b{font-weight:600}
.muted{color:var(--on-surface-variant)}
.late,.err{color:var(--error);font-weight:700}
:focus-visible{outline:2px solid var(--primary);outline-offset:2px}
a:focus-visible{border-radius:6px}
"""

_BAR = """
header{position:sticky;top:10px;z-index:5;display:flex;gap:6px;align-items:center;flex-wrap:wrap;
margin:10px auto 0;max-width:1180px;padding:10px 18px;
background:var(--surface-low);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);
border:1px solid var(--outline-variant);border-radius:999px;box-shadow:var(--shadow)}
header .brand{display:flex;align-items:center;gap:10px;margin-right:14px;font-size:17px;font-weight:700;
color:var(--on-surface);text-decoration:none}
header .mark{width:30px;height:30px;display:block;border-radius:9px}
header nav{display:flex;gap:4px;flex-wrap:wrap}
header nav a,header .who a{color:var(--on-surface-variant);text-decoration:none;font-weight:600;
padding:8px 16px;border-radius:999px;transition:background var(--fast-effects),color var(--fast-effects)}
header nav a:hover,header .who a:hover{background:color-mix(in srgb,var(--on-surface) 8%,transparent);color:var(--on-surface)}
header nav a[aria-current],header .who a[aria-current]{background:var(--energy-grad);color:var(--on-energy);font-weight:700}
header .grow{flex:1}
header .who{color:var(--on-surface-variant);font-size:14px}
header form{margin:0}
"""

_CONTROLS = """
button,summary.btn{font:700 14px/20px var(--font);letter-spacing:.01em;min-height:40px;padding:10px 22px;
border:1px solid rgba(255,255,255,.26);border-radius:999px;cursor:pointer;
background:var(--energy-grad);color:var(--on-energy);
box-shadow:0 6px 20px -6px rgba(43,107,255,.52),inset 0 1px 0 rgba(255,255,255,.35);
transition:transform var(--fast-spatial),filter var(--fast-effects),background var(--fast-effects);
display:inline-flex;align-items:center;justify-content:center;gap:8px}
button:hover,summary.btn:hover{filter:brightness(1.07)}
button:active,summary.btn:active{transform:scale(.96)}
button[disabled]{opacity:.45;cursor:not-allowed;box-shadow:none;transform:none}
button.tonal,summary.btn.tonal{background:var(--secondary-container);color:var(--on-secondary-container);
border-color:var(--primary-rim);box-shadow:none}
button.danger,summary.btn.danger{background:var(--error-container);color:var(--on-error-container);
border-color:var(--error-rim);box-shadow:none}
button.danger.strong{background:linear-gradient(135deg,#f43f5e,#fb7185);color:#07130d;border-color:transparent}
button.text{background:transparent;color:var(--primary);border-color:transparent;box-shadow:none;padding:10px 14px}
button.theme-btn{min-height:38px;padding:8px 16px;font-size:13.5px}
button.big{min-height:54px;width:100%;font-size:16px;border-radius:999px}
summary.btn{list-style:none;user-select:none}summary.btn::-webkit-details-marker{display:none}
details.confirm{display:inline-block}
details.confirm[open] summary.btn{background:var(--surface-highest);color:var(--on-surface);border-color:var(--outline)}
details.confirm form{display:flex;gap:8px;align-items:center;margin-top:8px;animation:pop var(--default-effects)}
input[type=text],input[type=email],input[type=password],input[type=search],select,textarea{font:400 15px var(--font);width:100%;
min-height:46px;padding:10px 16px;margin:6px 0 14px;color:var(--on-surface);background:var(--surface-lowest);
border:1px solid var(--outline);border-radius:16px;transition:border-color var(--fast-effects),box-shadow var(--fast-effects)}
select{width:auto;min-width:160px}select.wide{width:100%}
input:hover,select:hover,textarea:hover{border-color:var(--primary-rim)}
input:not([type=checkbox]):not([type=radio]):is(:focus,:focus-visible),select:is(:focus,:focus-visible),textarea:is(:focus,:focus-visible){outline:none;border-color:var(--primary);box-shadow:0 0 0 3px var(--primary-container)}
input:user-invalid{border-color:var(--error);box-shadow:0 0 0 2px var(--error-container)}
form b,form label{display:inline-block;margin:4px 6px 0 0;font-size:13px;font-weight:600;letter-spacing:.02em;color:var(--on-surface-variant)}
"""

_SURFACES = """
.card{background:var(--surface-low);backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px);
border:1px solid var(--outline-variant);border-radius:24px;padding:20px 24px;margin:12px 0;box-shadow:var(--shadow)}
table{width:100%;border-collapse:separate;border-spacing:0;background:var(--surface-low);
backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px);
border:1px solid var(--outline-variant);border-radius:24px;overflow:hidden;font-feature-settings:"tnum";box-shadow:var(--shadow)}
th,td{text-align:left;padding:12px 16px;vertical-align:top;border-bottom:1px solid var(--outline-variant)}
tr:last-child>td,tr:last-child>th{border-bottom:0}
th{font-weight:600;font-size:12.5px;letter-spacing:.03em;text-transform:uppercase;color:var(--on-surface-variant);
background:var(--surface-container)}
tr:has(td){transition:background var(--fast-effects)}
tr:has(td):hover{background:color-mix(in srgb,var(--on-surface) 4%,transparent)}
td:first-child{white-space:nowrap}
td form{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:0}
td form input,td form select{margin:0;min-height:40px;width:auto;flex:1 1 140px}
.pill{display:inline-flex;align-items:center;gap:6px;padding:4px 12px 4px 10px;border-radius:999px;
border:1px solid var(--outline-variant);font-size:12.5px;font-weight:700;white-space:nowrap;
background:var(--surface-high);color:var(--on-surface)}
.pill::before{content:"";width:7px;height:7px;border-radius:50%;background:currentColor}
.pill.wait{background:var(--tertiary-container);color:var(--on-tertiary-container);border-color:var(--tertiary-rim)}
.pill.done{background:var(--success-container);color:var(--on-success-container);border-color:var(--success-rim)}
.pill.bad{background:var(--error-container);color:var(--on-error-container);border-color:var(--error-rim)}
.flash{background:var(--secondary-container);color:var(--on-secondary-container);border:1px solid var(--primary-rim);
border-radius:20px;padding:14px 20px;margin:0 0 12px;white-space:pre-wrap;animation:pop var(--default-effects)}
.flash.warn{background:var(--tertiary-container);color:var(--on-tertiary-container);border-color:var(--tertiary-rim)}
pre{font:13px/1.5 var(--mono);white-space:pre-wrap;word-break:break-word;background:var(--surface-lowest);
border:1px solid var(--outline-variant);padding:14px 16px;border-radius:16px;margin:6px 0}
details{margin:6px 0}details>summary{cursor:pointer;border-radius:12px;padding:4px 0}
.actions{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(300px,100%),1fr));gap:12px}
.actions form{background:var(--surface-low);backdrop-filter:blur(18px);border:1px solid var(--outline-variant);
border-radius:24px;padding:18px 20px;margin:0;box-shadow:var(--shadow);
display:flex;flex-direction:column;align-items:flex-start;gap:4px}
.actions form b,.actions form label{font-size:15px;color:var(--on-surface);margin-bottom:4px}
.actions form input,.actions form select{margin:2px 0 10px}
.filters{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 16px}
.filters a{padding:7px 16px;border-radius:999px;border:1px solid var(--outline-variant);text-decoration:none;
background:var(--surface-low);color:var(--on-surface-variant);font-weight:600;font-size:13.5px;transition:background var(--fast-effects)}
.filters a:hover{background:var(--surface-high);color:var(--on-surface)}
.filters a[aria-current]{background:var(--energy-grad);border-color:transparent;color:var(--on-energy);font-weight:700}
.empty{display:flex;flex-direction:column;align-items:center;gap:6px;padding:40px 16px;text-align:center;
background:var(--surface-low);border:1px solid var(--outline-variant);border-radius:28px;box-shadow:var(--shadow);animation:pop var(--default-effects)}
.empty .shape{width:64px;height:64px;background:var(--energy-grad);clip-path:var(--cookie);margin-bottom:8px;opacity:.9}
.empty b{font-size:21px;font-weight:700}
"""

_HERO = """
body.bare{min-height:100vh;display:grid;place-items:center;overflow-x:clip}
body.bare main{position:relative;width:100%}
.bare-theme{position:fixed;top:14px;right:18px;z-index:5;margin:0}
.hero{position:fixed;width:min(90vmin,760px);aspect-ratio:1;right:-18vmin;top:-22vmin;z-index:-1;
background:radial-gradient(circle,var(--glow-a) 0%,var(--glow-b) 45%,transparent 72%);filter:blur(28px);opacity:.95}
.narrow{max-width:440px;margin:40px auto}
.narrow.card{background:var(--surface-low);backdrop-filter:blur(22px);border:1px solid var(--primary-rim);
border-radius:30px;padding:32px;box-shadow:var(--shadow)}
.narrow.card form{margin-top:10px}
@keyframes pop{from{opacity:0;transform:scale(.98)}to{opacity:1;transform:none}}
@media (max-width:760px){main{padding:16px}table{display:block;overflow-x:auto}h1{font-size:26px;line-height:32px}
header{border-radius:24px;margin:8px 12px 0}}
@media (pointer:coarse){button.theme-btn{min-height:44px;min-width:44px}}
@media (prefers-reduced-motion:reduce){*,*::before{animation:none!important;transition-duration:1ms!important}
button:active,summary.btn:active{transform:none}}
"""

CSS = _TOKENS + f":root{{--cookie:{COOKIE}}}" + _BASE + _BAR + _CONTROLS + _SURFACES + _HERO
