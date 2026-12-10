#!/usr/bin/env python3
"""Build the polished cocomem README figures, dark and light, from one source.

    python3 build_polished.py <out-dir> <mascot-frag-dir>

Same figures as the first draft, in a quieter language: one accent, hairline
glass cards, slow eased motion. Every file is checked to parse as XML.
"""
import base64
import math
import os
import re
import sys
import xml.etree.ElementTree as ET

OUT = sys.argv[1] if len(sys.argv) > 1 else "assets"
FRAG = sys.argv[2] if len(sys.argv) > 2 else "."
SANS = "'cm-sans', Inter, -apple-system, system-ui, 'Segoe UI', sans-serif"
MONO = "'cm-mono', 'JetBrains Mono', ui-monospace, SFMono-Regular, Menlo, monospace"
EASE = "cubic-bezier(.2,.7,.2,1)"

T = {
    "dark": dict(
        text="#F1EADF", muted="rgba(241,234,223,0.60)", faint="rgba(241,234,223,0.34)",
        hair="rgba(241,234,223,0.10)", hair2="rgba(241,234,223,0.18)", hi="rgba(255,255,255,0.07)",
        dot="rgba(241,234,223,0.07)", card="rgba(241,234,223,0.035)", card2="rgba(241,234,223,0.07)",
        panel="#0F141A", green="#4ED994", gold="#E2BE6A", rose="#E08A96", violet="#A9A3D6",
        barA="#8B7CF0", barB="#34B573", grid="rgba(241,234,223,0.08)",
        robot="#E9DCC3", face="#14110E", eye="#4ED994", heart="#E2BE6A",
        trunk1="#8A5A3B", trunk2="#5C3A22", leaf1="#3FCF83", leaf2="#1F9E5C", leaf3="#146A3E",
        nut="#6E4529", nutdot="#2E1A0E", sand="rgba(241,234,223,0.06)",
    ),
    "light": dict(
        text="#1C1917", muted="rgba(28,25,23,0.62)", faint="rgba(28,25,23,0.38)",
        hair="rgba(28,25,23,0.12)", hair2="rgba(28,25,23,0.20)", hi="none",
        dot="rgba(28,25,23,0.08)", card="rgba(28,25,23,0.025)", card2="rgba(28,25,23,0.05)",
        panel="#FBFAF7", green="#15803D", gold="#B7791F", rose="#B9475A", violet="#6D5BD0",
        barA="#6F63A8", barB="#15803D", grid="rgba(28,25,23,0.08)",
        robot="#DCC9A6", face="#1C1917", eye="#15803D", heart="#B7791F",
        trunk1="#8A5A3B", trunk2="#5C3A22", leaf1="#34B873", leaf2="#1E8E53", leaf3="#146A3E",
        nut="#6E4529", nutdot="#2E1A0E", sand="rgba(28,25,23,0.06)",
    ),
}

# Embedded fonts. Inter and JetBrains Mono are subset to the characters the figures use
# (gen/fonts/*.woff2, OFL licensed) and inlined as data URLs, so the figures render the same
# on GitHub, PyPI and any OS, whether or not the fonts are installed. JetBrains Mono is only
# available here in regular and medium; its medium face covers 500 to 700.
FONT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")
FONT_FACES = {("sans", 400): "inter-400.woff2", ("sans", 500): "inter-500.woff2",
              ("sans", 600): "inter-600.woff2", ("sans", 700): "inter-700.woff2",
              ("mono", 400): "jbm-400.woff2", ("mono", 500): "jbm-500.woff2"}
_font_b64 = {}


def font_b64(name):
    if name not in _font_b64:
        with open(os.path.join(FONT_DIR, name), "rb") as f:
            _font_b64[name] = base64.b64encode(f.read()).decode()
    return _font_b64[name]


def font_faces(markup):
    """@font-face rules for the family/weight pairs the markup's text uses, nothing more."""
    wanted = {}
    for tag in re.findall(r"<(?:text|tspan)\b[^>]*>", markup):
        fam = re.search(r"font-family=\"'cm-(sans|mono)'", tag)
        w = re.search(r'font-weight="(\d+)"', tag)
        if not fam and not w:
            continue
        fam = fam.group(1) if fam else "sans"      # a tspan inherits; only sans text has them
        w = int(w.group(1)) if w else 400
        face = w if fam == "sans" else (400 if w < 500 else 500)
        face = face if (fam, face) in FONT_FACES else 400
        wanted.setdefault((fam, face), set()).add(w)
    out = []
    for (fam, face), ws in sorted(wanted.items()):
        lo, hi = min(ws | {face}), max(ws | {face})
        rng = f"{lo}" if lo == hi else f"{lo} {hi}"
        out.append(f"@font-face{{font-family:'cm-{fam}';font-style:normal;font-weight:{rng};font-display:block;"
                   f"src:url(data:font/woff2;base64,{font_b64(FONT_FACES[(fam, face)])}) format('woff2')}}")
    return "".join(out)


BASE_CSS = (
    ".blink{animation:bl 5s ease-in-out infinite;transform-origin:center;transform-box:fill-box}"
    "@keyframes bl{0%,94%,100%{transform:scaleY(1)}97%{transform:scaleY(.1)}}"
    ".beat{animation:hb 2.4s ease-in-out infinite;transform-origin:center;transform-box:fill-box}"
    "@keyframes hb{0%,100%{transform:scale(1)}50%{transform:scale(1.18)}}"
    ".dash{stroke-dasharray:3 9;animation:mv 2.2s linear infinite}"
    "@keyframes mv{from{stroke-dashoffset:0}to{stroke-dashoffset:-24}}"
    ".pulse{animation:p 3s ease-in-out infinite}.pulse2{animation:p 3s ease-in-out infinite;animation-delay:1s}"
    "@keyframes p{0%,100%{opacity:1}50%{opacity:.35}}"
    ".float{animation:fl 3.2s ease-in-out infinite;transform-origin:center;transform-box:fill-box}"
    "@keyframes fl{0%,100%{transform:translateY(0)}50%{transform:translateY(-4px)}}"
    ".rise{opacity:0;animation:rise .9s " + EASE + " forwards}"
    "@keyframes rise{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:translateY(0)}}"
    ".coco-eye{transform-box:fill-box;transform-origin:center;animation:cocoBlink 5.5s ease-in-out infinite}"
    "@keyframes cocoBlink{0%,40%,44%,92%,100%{transform:scaleY(1)}42%{transform:scaleY(.08)}95%{transform:scaleY(.08)}}"
    ".coco-mouth{transform-box:fill-box;transform-origin:center;animation:cocoMouth 5.5s ease-in-out infinite}"
    "@keyframes cocoMouth{0%,100%{transform:translateY(0) scale(1)}50%{transform:translateY(.6px) scale(1.04)}}"
)


# ----------------------------------------------------------------- helpers
def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def rule(sel, css):
    return sel + "{" + css + "}"


def kf(name, stops):
    return "@keyframes " + name + "{" + "".join(p + "{" + c + "}" for p, c in stops) + "}"


def svg(w, h, label, css, body, defs=""):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
            f'role="img" aria-label="{esc(label)}">\n<defs><style>{font_faces(body + css)}{BASE_CSS}{css}</style>{defs}</defs>\n'
            f'{body}\n</svg>\n')


def seq(name, cycle, t_in, t_out, dy=6, dur=0.7):
    """Fade and rise in at t_in seconds, fade out at t_out, in a loop of `cycle` seconds."""
    a = 100.0 * t_in / cycle
    b = min(100.0, a + 100.0 * dur / cycle)
    c = 100.0 * t_out / cycle
    d = min(100.0, c + 100.0 * 0.5 / cycle)
    return (rule("." + name, f"opacity:0;animation:{name} {cycle}s {EASE} infinite")
            + kf(name, [(f"0%,{a:.2f}%", f"opacity:0;transform:translateY({dy}px)"),
                        (f"{b:.2f}%,{c:.2f}%", "opacity:1;transform:translateY(0)"),
                        (f"{d:.2f}%,100%", "opacity:0;transform:translateY(0)")]))


def typewriter(name, cycle, t_start, t_end, steps):
    a = 100.0 * t_start / cycle
    b = 100.0 * t_end / cycle
    return (rule("." + name, f"clip-path:inset(0 100% 0 0);animation:{name} {cycle}s linear infinite")
            + kf(name, [(f"0%,{a:.2f}%", f"clip-path:inset(0 100% 0 0);animation-timing-function:steps({steps},end)"),
                        (f"{b:.2f}%,100%", "clip-path:inset(0 0 0 0)")]))


def eyebrow(x, y, text, t, anchor="start", color=None):
    return (f'<text x="{x}" y="{y}" font-family="{MONO}" font-size="9" font-weight="600" letter-spacing="0.26em" '
            f'fill="{color or t["muted"]}" text-anchor="{anchor}">{esc(text)}</text>')


def txt(x, y, s, size=12, fill="#000", weight=400, anchor="start", mono=False, extra=""):
    fam = MONO if mono else SANS
    return (f'<text x="{x}" y="{y}" font-family="{fam}" font-size="{size}" font-weight="{weight}" '
            f'fill="{fill}" text-anchor="{anchor}" {extra}>{s}</text>')


def card(x, y, w, h, t, rx=14, fill=None, stroke=None, gloss=True, extra=""):
    out = (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill or t["card"]}" '
           f'stroke="{stroke or t["hair"]}" stroke-width="1" {extra}/>')
    if gloss and t["hi"] != "none":
        out += f'<path d="M{x + rx} {y + 1} H{x + w - rx}" stroke="{t["hi"]}" stroke-width="1" stroke-linecap="round"/>'
    return out


_gid = [0]


def glow(cx, cy, r, color, op=0.2):
    _gid[0] += 1
    i = f"g{_gid[0]}"
    d = (f'<radialGradient id="{i}" cx="50%" cy="50%" r="50%"><stop offset="0%" stop-color="{color}" stop-opacity="{op}"/>'
         f'<stop offset="55%" stop-color="{color}" stop-opacity="{op * 0.35:.3f}"/><stop offset="100%" stop-color="{color}" stop-opacity="0"/></radialGradient>')
    return d, f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="url(#{i})"/>'


def cylinder(cx, top, w, h, t, stroke):
    rx, ry = w / 2, w / 9
    return (f'<path d="M{cx - rx} {top} v{h} a{rx} {ry} 0 0 0 {w} 0 v-{h}" fill="{t["card2"]}" stroke="{stroke}" stroke-width="1"/>'
            f'<ellipse cx="{cx}" cy="{top}" rx="{rx}" ry="{ry}" fill="{t["card2"]}" stroke="{stroke}" stroke-width="1"/>'
            f'<path d="M{cx - rx} {top + h * 0.42} a{rx} {ry} 0 0 0 {w} 0" fill="none" stroke="{stroke}" stroke-opacity=".45" stroke-width="1"/>')


def mascot(theme, cx, cy, scale):
    frag = open(os.path.join(FRAG, f"mascot_{theme}.frag")).read()
    old = 'transform="translate(420,160) scale(0.4) translate(-109.7,-130)"'
    new = f'transform="translate({cx},{cy}) scale({scale}) translate(-109.7,-130)"'
    assert old in frag, "mascot fragment transform not found"
    return frag.replace(old, new)


def robot(x, y, t, scale=1.0, mouth="smile"):
    m = f'<path d="M-7 4 Q 0 9 7 4" stroke="{t["eye"]}" stroke-width="1.6" fill="none" stroke-linecap="round"/>' if mouth == "smile" \
        else f'<line x1="-6" y1="6" x2="6" y2="6" stroke="{t["eye"]}" stroke-width="1.6" stroke-linecap="round"/>'
    return f'''<g transform="translate({x},{y}) scale({scale})">
  <line x1="0" y1="-44" x2="0" y2="-31" stroke="{t['muted']}" stroke-width="1.6" stroke-linecap="round"/>
  <circle class="beat" cx="0" cy="-47" r="3.4" fill="{t['heart']}"/>
  <rect x="-32" y="-30" width="64" height="54" rx="16" fill="{t['robot']}"/>
  <rect x="-24" y="-20" width="48" height="32" rx="10" fill="{t['face']}"/>
  <g fill="{t['eye']}"><circle class="blink" cx="-10" cy="-6" r="3.2"/><circle class="blink" cx="10" cy="-6" r="3.2"/></g>
  {m}
  <rect x="-18" y="26" width="36" height="7" rx="3.5" fill="{t['robot']}" fill-opacity=".5"/>
</g>'''


def arrow_marker(mid, color):
    return (f'<marker id="{mid}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto">'
            f'<path d="M1 1 L9 5 L1 9" fill="none" stroke="{color}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></marker>')


def magnifier(x, y, color, scale=1.0, cls=""):
    return (f'<g class="{cls}" transform="translate({x},{y}) scale({scale})">'
            f'<circle cx="0" cy="0" r="7" fill="none" stroke="{color}" stroke-width="1.8"/>'
            f'<line x1="5" y1="5" x2="12" y2="12" stroke="{color}" stroke-width="2.2" stroke-linecap="round"/></g>')


def star_points(cx, cy, ro, ri):
    pts = []
    for i in range(10):
        r = ro if i % 2 == 0 else ri
        a = -math.pi / 2 + i * math.pi / 5
        pts.append(f"{cx + r * math.cos(a):.2f},{cy + r * math.sin(a):.2f}")
    return " ".join(pts)


TIGHT = 'letter-spacing="-0.02em"'
BIGTIGHT = 'letter-spacing="-0.04em"'
CURSOR = "M0 0 L0 15 L4.2 11.6 L7.4 18.2 L9.9 17 L6.7 10.4 L11.6 10.4 Z"


# ------------------------------------------------------------------- cover
def cover(theme):
    t = T[theme]
    W, H = 880, 380
    cyc = 9.0
    ox, oy = 330, 224          # the coconut that is asked for
    lx, ly = 640, 240          # where it lands
    dx, dy = lx - ox, ly - oy
    css = (rule(".sway", "animation:sway 6s ease-in-out infinite;transform-origin:300px 150px")
           + kf("sway", [("0%,100%", "transform:rotate(-1deg)"), ("50%", "transform:rotate(1deg)")])
           + rule(".halo", f"opacity:0;animation:halo {cyc}s ease-out infinite;transform-box:fill-box;transform-origin:center")
           + kf("halo", [("0%,3%", "opacity:0;transform:scale(.7)"), ("7%", "opacity:.9;transform:scale(.85)"),
                         ("17%", "opacity:0;transform:scale(1.7)"), ("100%", "opacity:0")])
           + rule(".halo2", "animation-delay:.9s")
           + rule(".fx", f"animation:fx {cyc}s linear infinite")
           + kf("fx", [("0%,20%", "transform:translateX(0);opacity:1"), ("33%,84%", f"transform:translateX({dx}px);opacity:1"),
                       ("88%", f"transform:translateX({dx}px);opacity:0"), ("90%", "transform:translateX(0);opacity:0"),
                       ("94%,100%", "transform:translateX(0);opacity:1")])
           + rule(".fy", f"animation:fy {cyc}s linear infinite")
           + kf("fy", [("0%,20%", "transform:translateY(0);animation-timing-function:cubic-bezier(.2,.6,.4,1)"),
                       ("26%", "transform:translateY(-62px);animation-timing-function:cubic-bezier(.5,0,.8,.4)"),
                       ("33%,100%", f"transform:translateY({dy}px)")])
           + rule(".rot", f"animation:rot {cyc}s linear infinite;transform-box:fill-box;transform-origin:center")
           + kf("rot", [("0%,20%", "transform:rotate(0)"), ("33%,100%", "transform:rotate(150deg)")])
           + rule(".land", f"opacity:0;animation:land {cyc}s ease-out infinite;transform-box:fill-box;transform-origin:center")
           + kf("land", [("0%,33%", "opacity:0;transform:scale(.5)"), ("35%", "opacity:.7;transform:scale(.8)"),
                         ("46%,100%", "opacity:0;transform:scale(2.1)")])
           + seq("ask", cyc, 0.4, 7.8) + seq("hit", cyc, 3.4, 7.8) + seq("arms", cyc, 1.6, 7.9, 0))
    g1d, g1 = glow(300, 160, 200, t["green"], .17)
    g2d, g2 = glow(640, 250, 140, t["gold"], .11)
    defs = (f'<pattern id="dots" width="14" height="14" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="{t["dot"]}"/></pattern>'
            f'<linearGradient id="tr" x1="0" x2="1"><stop offset="0" stop-color="{t["trunk1"]}"/><stop offset="1" stop-color="{t["trunk2"]}"/></linearGradient>'
            f'<linearGradient id="lf" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{t["leaf1"]}"/><stop offset="1" stop-color="{t["leaf2"]}"/></linearGradient>'
            f'<linearGradient id="lf2" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{t["leaf2"]}"/><stop offset="1" stop-color="{t["leaf3"]}"/></linearGradient>'
            f'<clipPath id="pc"><rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="20"/></clipPath>' + g1d + g2d)
    b = [card(0.5, 0.5, W - 1, H - 1, t, rx=20)]
    b.append(f'<g clip-path="url(#pc)"><rect width="{W}" height="{H}" fill="url(#dots)"/>{g1}{g2}</g>')
    b.append(eyebrow(28, 34, "EVERY SESSION · STILL ON THE TREE", t))
    b.append(f'<circle cx="31" cy="{H - 31}" r="3" fill="{t["green"]}"/>')
    b.append(txt(42, H - 26, "cocomem", 15, t["text"], 600, extra='letter-spacing="-0.01em"'))
    b.append(eyebrow(W - 28, H - 27, "LOCAL · NO MODEL · SQLITE + FTS5", t, "end"))
    # ground
    b.append(f'<ellipse cx="300" cy="340" rx="200" ry="6" fill="{t["sand"]}"/>')
    b.append(f'<ellipse cx="640" cy="331" rx="84" ry="5" fill="{t["sand"]}"/>')
    # trunk
    b.append('<path d="M270 341 C 286 272, 274 206, 298 152 L 314 154 C 292 206, 302 272, 292 341 Z" fill="url(#tr)"/>')
    for k in range(7):
        yy = 186 + k * 22
        xx = 300 - (yy - 152) * 0.07 + (k % 2) * 2
        b.append(f'<path d="M{xx - 5:.1f} {yy} q 11 3 22 0" fill="none" stroke="{t["trunk2"]}" stroke-opacity=".7" stroke-width="1.6" stroke-linecap="round"/>')
    # crown
    fronds = [("M300 150 C 250 90, 170 86, 112 124 C 176 110, 240 124, 300 150 Z", "lf", (200, 104, 112, 124)),
              ("M300 150 C 276 90, 282 50, 328 32 C 300 64, 300 106, 300 150 Z", "lf", (296, 86, 328, 32)),
              ("M300 150 C 352 92, 428 88, 486 128 C 424 118, 360 130, 300 150 Z", "lf", (400, 112, 486, 128)),
              ("M300 150 C 230 136, 168 170, 136 226 C 196 184, 246 166, 300 150 Z", "lf2", (210, 168, 136, 226)),
              ("M300 150 C 372 138, 440 172, 470 230 C 412 188, 358 168, 300 150 Z", "lf2", (396, 170, 470, 230)),
              ("M300 150 C 276 190, 280 232, 310 274 C 294 232, 292 190, 300 150 Z", "lf2", (292, 212, 310, 274))]
    g = ['<g class="sway">']
    for d, grad, (qx, qy, tx, ty) in fronds:
        g.append(f'<path d="{d}" fill="url(#{grad})"/>')
        g.append(f'<path d="M300 150 Q {qx} {qy} {tx} {ty}" fill="none" stroke="{t["leaf3"]}" stroke-opacity=".55" stroke-width="1.1" stroke-linecap="round"/>')
    g.append(mascot(theme, 372, 150, 0.2))
    g.append('</g>')
    b.append("".join(g))

    def coconut(x, y, r=11):
        return (f'<circle cx="{x}" cy="{y}" r="{r}" fill="{t["nut"]}"/>'
                f'<circle cx="{x - r * 0.3:.1f}" cy="{y - r * 0.3:.1f}" r="{r * 0.55:.1f}" fill="#fff" fill-opacity=".07"/>'
                f'<circle cx="{x - 3}" cy="{y - 3}" r="1.5" fill="{t["nutdot"]}"/><circle cx="{x + 3}" cy="{y - 3}" r="1.5" fill="{t["nutdot"]}"/>'
                f'<circle cx="{x}" cy="{y + 2}" r="1.5" fill="{t["nutdot"]}"/>')
    for x, y in [(284, 172), (310, 166), (272, 196), (298, 200), (324, 194)]:
        b.append(coconut(x, y))
    b.append(f'<circle class="halo" cx="{ox}" cy="{oy}" r="18" fill="none" stroke="{t["gold"]}" stroke-width="1.4"/>')
    b.append(f'<circle class="halo halo2" cx="{ox}" cy="{oy}" r="18" fill="none" stroke="{t["gold"]}" stroke-width="1"/>')
    b.append(f'<g class="fx"><g class="fy"><g class="rot">{coconut(ox, oy, 13)}</g></g></g>')
    b.append(f'<circle class="land" cx="{lx}" cy="{ly}" r="16" fill="none" stroke="{t["green"]}" stroke-width="1.4"/>')
    # the agent
    ry = ly + 56
    b.append(f'<g class="arms"><rect x="{lx - 44}" y="{ly + 16}" width="12" height="36" rx="6" fill="{t["robot"]}" transform="rotate(-28 {lx - 38} {ly + 52})"/>'
             f'<rect x="{lx + 32}" y="{ly + 16}" width="12" height="36" rx="6" fill="{t["robot"]}" transform="rotate(28 {lx + 38} {ly + 52})"/></g>')
    b.append(robot(lx, ry, t, 1.0))
    # question and answer
    qx, qy, qw = 492, 118, 296
    b.append(f'<g class="ask">{card(qx, qy, qw, 44, t, rx=12, fill=t["card2"], stroke=t["hair2"])}'
             f'<rect x="{qx + 1}" y="{qy + 12}" width="2" height="20" rx="1" fill="{t["gold"]}"/>'
             f'<path d="M{lx - 7} {qy + 44} l 7 9 l 7 -9 z" fill="{t["card2"]}" stroke="{t["hair2"]}" stroke-width="1"/>'
             f'<rect x="{lx - 7}" y="{qy + 42}" width="14" height="3" fill="{t["card2"]}"/>'
             f'{txt(qx + qw / 2, qy + 27, "why did the merge queue fail last time?", 13, t["text"], 500, "middle")}</g>')
    ax, ay = 704, 236
    b.append(f'<g class="hit">{card(ax, ay, 160, 74, t, rx=12, fill=t["card2"], stroke=t["hair2"])}'
             f'{txt(ax + 12, ay + 19, "3f9a1c2b:212", 9.5, t["green"], 600, mono=True)}{txt(ax + 148, ay + 19, "2 days ago", 8.5, t["faint"], 400, "end", True)}'
             f'{txt(ax + 12, ay + 38, "merge queue failed", 11, t["text"], 600)}'
             f'{txt(ax + 12, ay + 53, "e2e timed out after 30m", 9.5, t["muted"])}'
             f'{txt(ax + 12, ay + 66, "cocomem read 3f9a1c2b:212", 8.5, t["green"], 500, mono=True)}</g>')
    return svg(W, H, "A palm tree hung with coconuts, one per past session. The agent asks why the merge queue failed last time; coco drops the right coconut into its hands and the matching record appears.",
               css, "\n".join(b), defs)


# ------------------------------------------------------------------- stats
def stats(theme):
    t = T[theme]
    W, H = 880, 92
    cells = [("2.4–4.7×", "more questions answered right"),
             ("Already on disk", "Claude Code and Codex log every turn"),
             ("No model", "SQLite + FTS5, no vector DB"),
             ("Local", "runs on your machine")]
    b = [card(0.5, 0.5, W - 1, H - 1, t, rx=16)]
    cw = (W - 2) / 4
    for i, (big, small) in enumerate(cells):
        x = 1 + i * cw
        if i:
            b.append(f'<line x1="{x:.1f}" y1="18" x2="{x:.1f}" y2="{H - 18}" stroke="{t["hair"]}"/>')
        b.append(f'<g class="rise" style="animation-delay:{0.15 + i * 0.14:.2f}s">'
                 f'{txt(x + cw / 2, 44, big, 24, t["green"] if i == 0 else t["text"], 600, "middle", extra=TIGHT)}'
                 f'{txt(x + cw / 2, 66, small, 10.5, t["muted"], 400, "middle")}</g>')
    return svg(W, H, "2.4 to 4.7 times more questions answered right; already on disk, Claude Code and Codex log every turn; no model, SQLite with FTS5 and no vector database; local, runs on your machine.", "", "\n".join(b))


# ---------------------------------------------------------------- terminal
def terminal(theme):
    t = T[theme]
    W, H = 880, 360
    cyc = 17.0
    LH = 20
    x0, y0 = 28, 68
    style = typewriter("tw1", cyc, 0.5, 2.1, 33) + typewriter("tw2", cyc, 7.0, 8.2, 26)
    style += seq("c1", cyc, 0.5, 15.6, 0) + seq("c2", cyc, 7.0, 15.6, 0)
    for i, tin in enumerate([2.6, 2.95, 3.3, 3.65, 4.0, 4.35]):
        style += seq(f"r{i}", cyc, tin, 15.6, 3)
    for i, tin in enumerate([8.7, 9.0, 9.3, 9.6]):
        style += seq(f"w{i}", cyc, tin, 15.6, 3)
    style += rule(".cur", "animation:cur 1.1s steps(2,end) infinite") + kf("cur", [("0%,100%", "opacity:1"), ("50%", "opacity:0")])

    def m(x, y, s, fill=None, weight=400, size=12.5):
        return txt(x, y, s, size, fill or t["text"], weight, mono=True)

    hl = lambda s: f'<tspan fill="{t["gold"]}">{s}</tspan>'
    b = [card(0.5, 0.5, W - 1, H - 1, t, rx=16, fill=t["panel"], stroke=t["hair2"])]
    b.append(f'<g fill="{t["faint"]}"><circle cx="22" cy="21" r="5"/><circle cx="40" cy="21" r="5"/><circle cx="58" cy="21" r="5"/></g>')
    b.append(txt(W / 2, 25, "cocomem", 10.5, t["muted"], 500, "middle", True))
    b.append(f'<line x1="0.5" y1="42" x2="{W - 0.5}" y2="42" stroke="{t["hair"]}"/>')
    y = y0
    b.append(f'<g class="c1">{m(x0, y, "❯", t["green"], 700)}<g class="tw1">{m(x0 + 20, y, "cocomem search merge queue failed", None, 600)}</g></g>')
    y += LH + 6
    hits = [("3f9a1c2b:212", "tool_result", "2 days ago", "fix the flaky deploy job", "✗ " + hl("merge queue failed") + ' · check "e2e" timed out after 30m'),
            ("3f9a1c2b:230", "answer", "2 days ago", "fix the flaky deploy job", "The " + hl("merge queue failed") + " because e2e runs without the warm cache…"),
            ("91c0de44:17", "prompt", "3 weeks ago", "merge queue retries", "why does the " + hl("merge queue") + " keep failing on Mondays?")]
    i = 0
    for addr, kind, when, title, snip in hits:
        b.append(f'<g class="r{i}">{m(x0, y, addr, t["green"], 600)}{m(x0 + 130, y, kind, t["violet"])}'
                 f'{m(x0 + 240, y, when, t["muted"])}{m(x0 + 350, y, esc(title), t["muted"])}</g>')
        y += LH
        b.append(f'<g class="r{i + 1}">{m(x0 + 20, y, snip)}</g>')
        y += LH + 4
        i += 2
    y += 6
    b.append(f'<g class="c2">{m(x0, y, "❯", t["green"], 700)}<g class="tw2">{m(x0 + 20, y, "cocomem read 3f9a1c2b:212", None, 600)}</g></g>')
    y += LH + 6
    window = [("209", "tool_call", t["violet"], "Bash  gh pr merge 418 --squash"),
              ("212", "tool_result", t["rose"], '✗ merge queue failed · check "e2e" timed out after 30m'),
              ("214", "answer", t["green"], "The queue rejected it because e2e ran cold. Warming the cache first…"),
              ("215", "prompt", t["gold"], "ok, add a retry and warm the cache in CI")]
    for j, (seqn, kind, col, line) in enumerate(window):
        w = 600 if seqn == "212" else 400
        b.append(f'<g class="w{j}">{m(x0, y, seqn, t["faint"])}{m(x0 + 44, y, kind, col, 600)}{m(x0 + 150, y, esc(line), None, w)}</g>')
        y += LH
    b.append(f'<rect class="cur" x="{x0}" y="{y + 2}" width="8" height="14" fill="{t["green"]}" fill-opacity=".9"/>')
    return svg(W, H, "Terminal: cocomem search finds the earlier session; cocomem read shows the records around the hit.", style, "\n".join(b))


# ----------------------------------------------------------------- pillars
def pillars(theme):
    t = T[theme]
    W, H = 880, 136
    style = (rule(".shrink", "animation:sh 5s ease-in-out infinite;transform-box:fill-box;transform-origin:right center")
             + kf("sh", [("0%,35%", "transform:scaleX(1)"), ("50%,85%", "transform:scaleX(.3)"), ("100%", "transform:scaleX(1)")])
             + rule(".tick", "animation:tk 4s " + EASE + " infinite;transform-box:fill-box;transform-origin:center")
             + kf("tk", [("0%,55%", "transform:scale(0);opacity:0"), ("65%,100%", "transform:scale(1);opacity:1")])
             + rule(".lock", "animation:lk 4s ease-in-out infinite;transform-box:fill-box;transform-origin:center")
             + kf("lk", [("0%,100%", "transform:translateY(0)"), ("50%", "transform:translateY(-2px)")]))
    cards = [("Nothing to curate", "Your agent's log is the memory."),
             ("Survives compaction", "Earlier turns stay readable."),
             ("Local, no model", "SQLite + FTS5 on your machine.")]
    b = []
    for i, (title, line) in enumerate(cards):
        x = 16 + i * 288
        b.append(card(x, 8, 272, 120, t, rx=16))
        b.append(card(x + 24, 48, 40, 40, t, rx=11, fill=t["card2"], stroke=t["hair2"], gloss=False))
        ix, iy = x + 44, 68
        ink = t["text"]
        if i == 0:
            b.append(f'<rect x="{ix - 8}" y="{iy - 10}" width="16" height="20" rx="2.5" fill="none" stroke="{ink}" stroke-opacity=".8" stroke-width="1.4"/>')
            for k in range(3):
                b.append(f'<line x1="{ix - 4}" y1="{iy - 4 + k * 4.5}" x2="{ix + 4 - (3 if k == 2 else 0)}" y2="{iy - 4 + k * 4.5}" stroke="{ink}" stroke-opacity=".8" stroke-width="1.3" stroke-linecap="round"/>')
            b.append(f'<g class="tick"><circle cx="{ix + 9}" cy="{iy + 9}" r="6" fill="{t["green"]}"/><path d="M{ix + 6} {iy + 9} l2.2 2.2 l4.4 -5" fill="none" stroke="{t["face"]}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></g>')
        elif i == 1:
            b.append(f'<rect class="shrink" x="{ix - 11}" y="{iy - 8}" width="22" height="5" rx="2.5" fill="{t["gold"]}"/>')
            b.append(f'<rect x="{ix - 11}" y="{iy + 3}" width="22" height="5" rx="2.5" fill="{t["green"]}"/>')
        else:
            b.append(f'<g class="lock"><rect x="{ix - 8}" y="{iy - 2}" width="16" height="12" rx="3" fill="{t["green"]}"/>'
                     f'<path d="M{ix - 4.5} {iy - 2} v-3.5 a4.5 4.5 0 0 1 9 0 v3.5" fill="none" stroke="{t["green"]}" stroke-width="1.8"/>'
                     f'<circle cx="{ix}" cy="{iy + 4}" r="1.6" fill="{t["face"]}"/></g>')
        b.append(txt(x + 80, 65, title, 14.5, t["text"], 600, extra='letter-spacing="-0.01em"'))
        b.append(txt(x + 80, 83, line, 11, t["muted"]))
    return svg(W, H, "Three reasons: nothing to curate, survives compaction, local with no model.", style, "\n".join(b))


# -------------------------------------------------------------- compaction
def compaction(theme):
    t = T[theme]
    W, H = 880, 250
    cyc = 10.0
    style = (rule(".sq", f"animation:sq {cyc}s {EASE} infinite;transform-box:fill-box;transform-origin:right center")
             + kf("sq", [("0%,28%", "transform:scaleX(1);opacity:1"), ("36%,90%", "transform:scaleX(.08);opacity:.25"), ("97%,100%", "transform:scaleX(1);opacity:1")])
             + seq("summary", cyc, 3.5, 9.0, 0) + seq("newturn", cyc, 5.0, 9.4, 0) + seq("newturn2", cyc, 6.5, 9.4, 0)
             + rule(".mag", f"animation:mg {cyc}s {EASE} infinite")
             + kf("mg", [("0%,45%", "transform:translate(0,0);opacity:0"), ("50%", "opacity:1"), ("70%", "transform:translate(-520px,0);opacity:1"), ("78%,100%", "transform:translate(-520px,0);opacity:0")])
             + seq("readback", cyc, 7.2, 9.4))
    kinds = [(t["gold"], ".55"), (t["green"], ".8")]
    bw, gap, x0 = 40, 6, 150
    b = [f'<defs>{arrow_marker("ca", t["green"])}</defs>']
    b.append(eyebrow(28, 30, "IN THE AGENT'S CONTEXT", t))
    b.append(eyebrow(28, 150, "ON DISK · COCOMEM INDEX", t))
    b.append(f'<line x1="28" y1="134" x2="{W - 28}" y2="134" stroke="{t["hair"]}"/>')
    for i in range(14):
        x = x0 + i * (bw + gap)
        col, op = kinds[i % 2]
        cls = ' class="sq"' if i < 10 else ""
        b.append(f'<rect{cls} x="{x}" y="44" width="{bw}" height="28" rx="6" fill="{col}" fill-opacity="{op}"/>')
    b.append(f'<g class="summary"><rect x="{x0}" y="44" width="100" height="28" rx="6" fill="none" stroke="{t["gold"]}" stroke-width="1" stroke-dasharray="3 4"/>'
             f'{txt(x0 + 50, 62, "summary", 10.5, t["gold"], 500, "middle", True)}</g>')
    b.append(txt(x0, 92, "turn 1", 9, t["faint"], 400, "start", True))
    b.append(txt(x0 + 14 * 46 - 6, 92, "turn 14 · now", 9, t["faint"], 400, "end", True))
    b.append(txt(x0, 116, "After a compaction the agent keeps a summary and the latest turns.", 11.5, t["muted"]))
    for i in range(14):
        x = x0 + i * (bw + gap)
        col, op = kinds[i % 2]
        b.append(f'<rect x="{x}" y="164" width="{bw}" height="28" rx="6" fill="{col}" fill-opacity="{op}"/>')
    for j, cls in enumerate(["newturn", "newturn2"]):
        x = x0 + (14 + j) * (bw + gap)
        col, op = kinds[j % 2]
        b.append(f'<g class="{cls}"><rect x="{x}" y="164" width="{bw}" height="28" rx="6" fill="{col}" fill-opacity="{op}"/></g>')
    b.append(magnifier(x0 + 14 * 46 + 60, 178, t["text"], 1.1, "mag"))
    b.append(txt(x0, 216, "Every turn stays in the log. cocomem indexes it as it is written.", 11.5, t["muted"]))
    b.append(f'<g class="readback"><path d="M{x0 + 4 * 46 + 20} 158 C {x0 + 4 * 46 + 20} 128, {x0 + 10 * 46} 108, {x0 + 10 * 46 + 20} 78" fill="none" stroke="{t["green"]}" stroke-width="1.4" stroke-dasharray="3 5" marker-end="url(#ca)"/>'
             f'{txt(x0 + 10 * 46 + 30, 104, "cocomem read 3f9a1c2b:212", 9.5, t["green"], 500, "start", True)}</g>')
    return svg(W, H, "Compaction squashes the agent's context to a summary; the full log stays on disk and cocomem lets the agent read its earlier turns back.", style, "\n".join(b))


# ------------------------------------------------------------------- bench
BENCH = [("LongMemEval V1-S", (20.0, 93.8), (37.8, 96.7)),
         ("LongMemEval V1-M", (19.5, 90.0), (37.2, 95.5)),
         ("BEAM 1M", (28.3, 69.3), (31.3, 73.9)),
         ("BEAM 10M", (18.3, 58.9), (22.0, 67.3))]


def bench(theme):
    t = T[theme]
    W, H = 880, 404
    style = rule(".vl", "opacity:0;animation:vl .6s " + EASE + " 1.2s forwards") + kf("vl", [("to", "opacity:1")])
    b = [card(0.5, 0.5, W - 1, H - 1, t, rx=16)]
    b.append(txt(28, 38, "Questions about earlier conversations: Claude Code alone vs with cocomem", 15, t["text"], 600, extra='letter-spacing="-0.01em"'))
    b.append(txt(28, 56, "Score as % of maximum · LongMemEval: share of 60 questions right · BEAM: official 0–1 score · mean of 3 runs", 10.5, t["muted"]))
    b.append(f'<rect x="28" y="72" width="9" height="9" rx="2.5" fill="{t["barA"]}"/>{txt(43, 80, "Claude Code alone", 11, t["muted"])}')
    b.append(f'<rect x="172" y="72" width="9" height="9" rx="2.5" fill="{t["barB"]}"/>{txt(187, 80, "with cocomem", 11, t["muted"])}')
    panels = [(28, "Sonnet 5.5", 1), (468, "Opus 5.5", 2)]
    rows_y0, rh, maxw = 124, 58, 236
    for px, model, idx in panels:
        bx = px + 128
        b.append(txt(px, 108, model, 12.5, t["text"], 600))
        for pct in (0, 25, 50, 75, 100):
            gx = bx + maxw * pct / 100
            b.append(f'<line x1="{gx:.1f}" y1="{rows_y0 - 8}" x2="{gx:.1f}" y2="{rows_y0 + 4 * rh - 14}" stroke="{t["grid"]}" stroke-width="1"/>')
            b.append(txt(gx, rows_y0 + 4 * rh - 2, f"{pct}" + ("%" if pct == 100 else ""), 9, t["faint"], 400, "middle", True))
        for r, (name, s, o) in enumerate(BENCH):
            vals = s if idx == 1 else o
            y = rows_y0 + r * rh
            b.append(txt(bx - 14, y + 15, name, 11, t["muted"], 500, "end"))
            for k, (v, col, hold) in enumerate([(vals[0], t["barA"], 0.0), (vals[1], t["barB"], 0.2)]):
                yy = y + k * 15
                w = maxw * v / 100
                b.append(f'<rect x="{bx}" y="{yy}" width="{w:.1f}" height="10" rx="3" fill="{col}">'
                         f'<animate attributeName="width" values="0;0;{w:.1f}" keyTimes="0;{hold};1" dur="1.3s" begin="0s" fill="freeze" '
                         f'calcMode="spline" keySplines="0 0 1 1;0.2 0.7 0.2 1"/></rect>')
                b.append(f'<rect x="{bx}" y="{yy}" width="5" height="10" fill="{col}"/>')
                b.append(f'<g class="vl">{txt(bx + w + 7, yy + 9, f"{v:.0f}", 10, t["muted"], 600, "start", True)}</g>')
    b.append(txt(28, 388, "cocomem 0.1.2 · Claude Code headless · Sonnet 5.5 and Opus 5.5 at high effort · histories as Claude Code session files, no path in the prompt", 9.5, t["faint"]))
    return svg(W, H, "Bar chart: with cocomem, Claude Code answers far more questions about earlier conversations on LongMemEval and BEAM, for both Sonnet 5.5 and Opus 5.5.", style, "\n".join(b))


# -------------------------------------------------------------------- flow
def flow(theme):
    t = T[theme]
    W, H = 880, 330
    style = (rule(".pkt", "offset-path:path('M184 140 C 200 140, 204 140, 222 140 H 596 H 640');animation:pk 4.5s linear infinite")
             + kf("pk", [("0%", "offset-distance:0%;opacity:0"), ("8%", "opacity:1"), ("92%", "opacity:1"), ("100%", "offset-distance:100%;opacity:0")]))
    g, gd = t["green"], t["gold"]
    body = [f'<defs>{arrow_marker("fa", g)}{arrow_marker("fb", gd)}</defs>']
    body.append(eyebrow(28, 30, "SESSION FILES", t))
    body.append(eyebrow(412, 30, "COCOMEM DAEMON · THE ONLY WRITER", t, "middle", g))
    body.append(eyebrow(852, 30, "READ-ONLY", t, "end"))

    def src(y, name, sub, pulse):
        return (f'<g transform="translate(16,{y})">{card(0, 0, 164, 50, t, rx=12)}'
                f'{txt(18, 31, "&gt;_", 13, t["muted"], 600, "middle", True)}{txt(36, 21, name, 12.5, t["text"], 600)}'
                f'{txt(36, 37, sub, 9, t["muted"], mono=True)}<circle class="{pulse}" cx="150" cy="25" r="3.5" fill="{g}"/></g>')
    body.append(src(96, "Claude Code", "*.jsonl", "pulse"))
    body.append(src(160, "Codex", "*.jsonl · *.jsonl.zst", "pulse2"))
    body.append(txt(98, 236, "written by the agents as they work", 9.5, t["faint"], 400, "middle"))
    body.append(card(206, 52, 412, 220, t, rx=16, fill="none", stroke=g, gloss=False, extra='stroke-dasharray="3 6" stroke-opacity=".55"'))
    steps = [(220, "watch", "live · incremental", "changed files only"),
             (350, "parse", "adapters", "Claude Code · Codex"),
             (480, "normalize", "turns · redact · caps", "files · cmds · links")]
    for x, name, s1, s2 in steps:
        body.append(f'<g transform="translate({x},104)">{card(0, 0, 116, 72, t, rx=12, fill=t["card2"], stroke=t["hair2"])}'
                    f'{txt(58, 25, name, 12.5, t["text"], 600, "middle")}{txt(58, 43, s1, 8.5, t["muted"], 400, "middle", True)}'
                    f'{txt(58, 57, s2, 8.5, t["muted"], 400, "middle", True)}</g>')
    body.append(txt(412, 210, "only changed files are processed again", 10, t["muted"], 400, "middle", True))
    body.append(txt(412, 226, "the running session is indexed as it grows", 10, t["muted"], 400, "middle", True))
    body.append(txt(412, 254, "starts on first use · stops after 3 idle hours", 9.5, t["faint"], 400, "middle"))
    body.append(cylinder(684, 92, 92, 62, t, g))
    body.append(txt(684, 128, "store.db", 11, t["text"], 600, "middle", True))
    body.append(txt(684, 142, "SQLite · FTS5", 8.5, t["muted"], 400, "middle", True))
    for i, tb in enumerate(["sessions", "events", "turns", "file_touches", "commands", "links"]):
        body.append(txt(684, 186 + i * 13, tb, 9, t["muted"], 400, "middle", True))
    body.append(txt(684, 272, "~/.cocomem · 0700", 8.5, t["faint"], 400, "middle", True))
    body.append(robot(812, 92, t, 0.72))
    body.append(txt(812, 140, "your agent", 10, t["muted"], 500, "middle"))
    for y, name, sub in [(160, "cocomem CLI", "search · read · query"), (214, "MCP server", "cocomem mcp")]:
        body.append(f'<g transform="translate(752,{y})">{card(0, 0, 120, 44, t, rx=12)}<rect x="1" y="12" width="2" height="20" rx="1" fill="{gd}"/>'
                    f'{txt(62, 19, name, 11, t["text"], 600, "middle")}{txt(62, 34, sub, 8.5, t["muted"], 400, "middle", True)}</g>')
    body.append(f'<g stroke="{g}" stroke-width="1.4" fill="none" stroke-linecap="round">'
                f'<path class="dash" d="M180 121 C 200 121, 200 136, 220 138"/>'
                f'<path class="dash" d="M180 185 C 200 185, 200 144, 220 142" style="animation-delay:.4s"/>'
                f'<path class="dash" d="M336 140 H 348" marker-end="url(#fa)"/>'
                f'<path class="dash" d="M466 140 H 478" marker-end="url(#fa)"/>'
                f'<path class="dash" d="M596 140 H 634" marker-end="url(#fa)" style="animation-delay:.8s"/></g>')
    body.append(f'<g stroke="{gd}" stroke-width="1.4" fill="none" stroke-linecap="round">'
                f'<path class="dash" d="M734 182 H 750" marker-end="url(#fb)"/>'
                f'<path class="dash" d="M734 236 H 750" marker-end="url(#fb)"/>'
                f'<path class="dash" d="M812 158 V 150" marker-end="url(#fb)"/></g>')
    body.append(txt(724, 300, "readers open the database read-only", 9, t["faint"], 400, "middle"))
    body.append(f'<circle class="pkt" r="3.5" fill="{g}"/>')
    return svg(W, H, "How cocomem works: session files are watched, parsed and normalised by one daemon into a SQLite store that the CLI and MCP server read.", style, "\n".join(body))


# ------------------------------------------------------------- star button
def starbtn(theme):
    t = T[theme]
    W, H = 92, 36
    cyc = 5.0
    css = (rule(".cur", f"animation:cur {cyc}s {EASE} infinite")
           + kf("cur", [("0%", "transform:translate(64px,34px) rotate(-18deg);opacity:0"), ("8%", "opacity:1"),
                        ("30%,36%", "transform:translate(15px,20px) rotate(0deg) scale(1)"), ("38%", "transform:translate(15px,20px) scale(.88)"),
                        ("42%,78%", "transform:translate(15px,20px) scale(1);opacity:1"), ("90%,100%", "transform:translate(64px,34px) rotate(-18deg);opacity:0")])
           + rule(".empty,.l0", f"animation:emp {cyc}s linear infinite")
           + kf("emp", [("0%,38%", "opacity:1"), ("39%,94%", "opacity:0"), ("97%,100%", "opacity:1")])
           + rule(".full", f"opacity:0;animation:ful {cyc}s {EASE} infinite;transform-box:fill-box;transform-origin:center")
           + kf("ful", [("0%,38%", "opacity:0;transform:scale(.6)"), ("41%", "opacity:1;transform:scale(1.12)"), ("45%,94%", "opacity:1;transform:scale(1)"), ("97%,100%", "opacity:0;transform:scale(1)")])
           + rule(".rip", f"opacity:0;animation:rip {cyc}s ease-out infinite;transform-box:fill-box;transform-origin:center")
           + kf("rip", [("0%,38%", "opacity:0;transform:scale(.6)"), ("40%", "opacity:.8;transform:scale(.8)"), ("56%,100%", "opacity:0;transform:scale(2.1)")])
           + rule(".l1", f"opacity:0;animation:l1 {cyc}s linear infinite")
           + kf("l1", [("0%,38%", "opacity:0"), ("39%,94%", "opacity:1"), ("97%,100%", "opacity:0")]))
    pts = star_points(14, 18, 7, 3.1)
    b = [card(0.5, 4.5, 91, 27, t, rx=8, fill=t["card2"], stroke=t["hair2"])]
    b.append(f'<polygon class="empty" points="{pts}" fill="none" stroke="{t["text"]}" stroke-opacity=".85" stroke-width="1.4" stroke-linejoin="round"/>')
    b.append(f'<polygon class="full" points="{pts}" fill="{t["gold"]}" stroke="{t["gold"]}" stroke-width="1.2" stroke-linejoin="round"/>')
    b.append(f'<circle class="rip" cx="14" cy="18" r="9" fill="none" stroke="{t["gold"]}" stroke-width="1.2"/>')
    b.append(f'<line x1="26" y1="10" x2="26" y2="26" stroke="{t["hair2"]}"/>')
    b.append(txt(34, 22.5, "Star", 12.5, t["text"], 600, extra='class="l0"'))
    b.append(txt(34, 22.5, "Starred", 12.5, t["text"], 600, extra='class="l1"'))
    b.append(f'<g class="cur"><path d="{CURSOR}" fill="{t["text"]}" stroke="{t["panel"]}" stroke-width="1" stroke-linejoin="round"/></g>')
    return svg(W, H, "Star cocomem on GitHub: the cursor clicks the star and it fills.", css, "\n".join(b))


def banner(theme):
    t = T[theme]
    W, H = 620, 80
    cyc = 6.0
    sx, sy = 358, 40
    css = (rule(".cur", f"animation:cur {cyc}s {EASE} infinite")
           + kf("cur", [("0%", "transform:translate(560px,86px) rotate(-18deg);opacity:0"), ("8%", "opacity:1"),
                        ("30%,36%", f"transform:translate({sx + 1}px,{sy + 2}px) rotate(0deg) scale(1)"), ("38%", f"transform:translate({sx + 1}px,{sy + 2}px) scale(.9)"),
                        ("42%,80%", f"transform:translate({sx + 1}px,{sy + 2}px) scale(1);opacity:1"), ("92%,100%", "transform:translate(560px,86px) rotate(-18deg);opacity:0")])
           + rule(".empty,.l0", f"animation:emp {cyc}s linear infinite")
           + kf("emp", [("0%,38%", "opacity:1"), ("39%,95%", "opacity:0"), ("98%,100%", "opacity:1")])
           + rule(".full", f"opacity:0;animation:ful {cyc}s {EASE} infinite;transform-box:fill-box;transform-origin:center")
           + kf("ful", [("0%,38%", "opacity:0;transform:scale(.6)"), ("41%", "opacity:1;transform:scale(1.12)"), ("45%,95%", "opacity:1;transform:scale(1)"), ("98%,100%", "opacity:0")])
           + rule(".rip", f"opacity:0;animation:rip {cyc}s ease-out infinite;transform-box:fill-box;transform-origin:center")
           + kf("rip", [("0%,38%", "opacity:0;transform:scale(.6)"), ("40%", "opacity:.8;transform:scale(.8)"), ("58%,100%", "opacity:0;transform:scale(2.2)")])
           + rule(".l1", f"opacity:0;animation:l1 {cyc}s linear infinite")
           + kf("l1", [("0%,38%", "opacity:0"), ("39%,95%", "opacity:1"), ("98%,100%", "opacity:0")]))
    pts = star_points(sx, sy, 9, 4)
    b = [f'<g transform="translate(17,31)"><g class="beat"><path d="M11 19 C 3 13, -1 9, 1 5 C 3 1, 7 -1, 10 1.5 C 10.8 2.2, 11 3, 11 3.8 C 11 3, 11.2 2.2, 12 1.5 C 15 -1, 19 1, 21 5 C 23 9, 19 13, 11 19 Z" fill="{t["rose"]}"/>'
         f'<ellipse cx="6" cy="4.5" rx="2.4" ry="1.6" fill="#fff" opacity=".35"/></g></g>']
    b.append(txt(50, 45, "Appreciate a star if you like it", 14, t["text"], 500))
    b.append(card(326.5, 17.5, 287, 45, t, rx=12, fill=t["card2"], stroke=t["hair2"]))
    b.append(f'<polygon class="empty" points="{pts}" fill="none" stroke="{t["text"]}" stroke-opacity=".85" stroke-width="1.5" stroke-linejoin="round"/>')
    b.append(f'<polygon class="full" points="{pts}" fill="{t["gold"]}" stroke="{t["gold"]}" stroke-width="1.2" stroke-linejoin="round"/>')
    b.append(f'<circle class="rip" cx="{sx}" cy="{sy}" r="12" fill="none" stroke="{t["gold"]}" stroke-width="1.2"/>')
    b.append(f'<line x1="384" y1="28" x2="384" y2="52" stroke="{t["hair2"]}"/>')
    b.append(txt(398, 45.5, "Star", 15, t["text"], 600, extra='class="l0"'))
    b.append(txt(398, 45.5, "Starred", 15, t["text"], 600, extra='class="l1"'))
    b.append(txt(598, 45, "cocoindex-io/cocomem", 11.5, t["muted"], 500, "end", True))
    b.append(f'<g class="cur"><path d="{CURSOR}" fill="{t["text"]}" stroke="{t["panel"]}" stroke-width="1" stroke-linejoin="round"/></g>')
    return svg(W, H, "Appreciate a star if you like it: a cursor clicks the Star button for cocoindex-io/cocomem and the star fills.", css, "\n".join(b))


# ------------------------------------------------------------ cover options
def frame(t, W, H, glows):
    """A framed panel on a dot grid with soft glows; returns (defs, body)."""
    defs = (f'<pattern id="dots" width="14" height="14" patternUnits="userSpaceOnUse"><circle cx="1" cy="1" r="1" fill="{t["dot"]}"/></pattern>'
            f'<clipPath id="pc"><rect x="0.5" y="0.5" width="{W - 1}" height="{H - 1}" rx="20"/></clipPath>')
    inner = ""
    for cx, cy, r, col, op in glows:
        d, g = glow(cx, cy, r, col, op)
        defs += d
        inner += g
    body = card(0.5, 0.5, W - 1, H - 1, t, rx=20) + f'<g clip-path="url(#pc)"><rect width="{W}" height="{H}" fill="url(#dots)"/>{inner}</g>'
    return defs, body


def wordmark(t, x, y, anchor="start", size=15):
    if anchor == "end":
        return f'<circle cx="{x - 66}" cy="{y - 5}" r="3" fill="{t["green"]}"/>' + txt(x, y, "cocomem", size, t["text"], 600, "end", extra=TIGHT)
    return f'<circle cx="{x}" cy="{y - 5}" r="3" fill="{t["green"]}"/>' + txt(x + 11, y, "cocomem", size, t["text"], 600, extra=TIGHT)


def hero_classic(theme):
    """The very first hero, in the polished language: sources, coco on the store, the agent searching."""
    t = T[theme]
    W, H = 880, 300
    cyc = 9.0
    style = ""
    for i, tin in enumerate([1.2, 2.0, 2.8]):
        style += seq(f"hit{i}", cyc, tin, 8.2)
    for i, tin in enumerate([0.4, 1.6, 2.8, 4.0]):
        style += seq(f"log{i}", cyc, tin, 8.2, dy=6)
    style += seq("foot", cyc, 3.8, 8.2)
    defs, fr = frame(t, W, H, [(420, 150, 160, t["green"], .18)])
    defs += arrow_marker("ah", t["green"])
    b = [fr]
    b.append(eyebrow(28, 34, "SESSIONS · ALREADY ON DISK", t))
    b.append(eyebrow(420, 34, "COCOMEM · LOCAL · NO MODEL", t, "middle", t["green"]))
    b.append(eyebrow(852, 34, "AGENT · REMEMBERS", t, "end"))

    def src(y, name, path, pulse):
        return (f'<g transform="translate(24,{y})">{card(0, 0, 272, 48, t, rx=12, fill=t["card2"], stroke=t["hair2"])}'
                f'{txt(20, 30, "&gt;_", 13, t["muted"], 600, "middle", True)}{txt(42, 21, name, 13, t["text"], 600)}'
                f'{txt(42, 37, path, 9, t["muted"], 400, mono=True)}<circle class="{pulse}" cx="256" cy="24" r="3.5" fill="{t["green"]}"/></g>')
    b.append(src(56, "Claude Code", "~/.claude/projects/**/*.jsonl", "pulse"))
    b.append(src(114, "Codex", "~/.codex/sessions/**/*.jsonl.zst", "pulse2"))
    rows = [("prompt", t["gold"], 150), ("answer", t["green"], 120), ("tool_call", t["violet"], 90), ("tool_result", t["rose"], 160)]
    g = [f'<g transform="translate(24,172)">{card(0, 0, 272, 96, t, rx=12)}{eyebrow(14, 19, "SESSION LOG · APPENDING", t)}']
    for i, (kind, col, wbar) in enumerate(rows):
        y = 31 + i * 16
        g.append(f'<g class="log{i}"><circle cx="18" cy="{y + 4}" r="3" fill="{col}"/>{txt(28, y + 8, kind, 9, t["muted"], 500, mono=True)}'
                 f'<rect x="100" y="{y + 1}" width="{wbar}" height="5" rx="2.5" fill="{t["text"]}" fill-opacity=".35"/></g>')
    g.append('</g>')
    b.append("".join(g))
    b.append(f'<g stroke="{t["green"]}" stroke-width="1.4" fill="none" stroke-linecap="round">'
             f'<path class="dash" d="M296 80 C 330 80, 340 200, 364 212"/>'
             f'<path class="dash" d="M296 138 C 330 138, 340 206, 364 216" style="animation-delay:.4s"/>'
             f'<path class="dash" d="M296 220 C 330 220, 340 220, 364 220" style="animation-delay:.8s"/></g>')
    b.append(mascot(theme, 420, 118, 0.34))
    b.append(cylinder(420, 196, 112, 46, t, t["green"]))
    b.append(txt(420, 222, "store.db", 11, t["text"], 600, "middle", True))
    b.append(txt(420, 236, "SQLite · FTS5", 9, t["muted"], 400, "middle", True))
    b.append(wordmark(t, 382, 272))
    b.append(f'<path class="dash" d="M478 210 C 520 210, 560 140, 640 140" stroke="{t["green"]}" stroke-width="1.4" fill="none" marker-end="url(#ah)" style="animation-delay:.6s"/>')
    b.append(robot(596, 80, t, 0.8))
    b.append(txt(596, 134, "your agent", 10, t["muted"], 500, "middle"))
    q = '$ cocomem search <tspan fill="' + t["gold"] + '">retry</tspan>'
    g = [f'<g transform="translate(652,56)">{card(0, 0, 204, 212, t, rx=12, fill=t["card2"], stroke=t["hair2"])}{eyebrow(12, 19, "SEARCH · THEN READ", t, color=t["green"])}'
         f'{txt(12, 40, q, 9.5, t["text"], 600, mono=True)}{txt(12, 54, "    --file src/client.py", 9.5, t["text"], 600, mono=True)}']
    hits = [("3f9a1c2b:212", "prompt", t["gold"], "why do we retry twice?"),
            ("3f9a1c2b:230", "answer", t["green"], "the queue drops the first…"),
            ("91c0de44:17", "tool_result", t["rose"], "exit code 137, retrying")]
    for i, (addr, kind, col, snip) in enumerate(hits):
        y = 76 + i * 40
        g.append(f'<g class="hit{i}"><circle cx="16" cy="{y + 5}" r="3" fill="{col}"/>{txt(26, y + 9, addr, 9.5, t["green"], 600, mono=True)}'
                 f'{txt(126, y + 9, kind, 8.5, t["muted"], 400, mono=True)}{txt(26, y + 24, esc(snip), 10, t["text"], 400)}</g>')
    g.append(f'<g class="foot">{txt(12, 200, "$ cocomem read 3f9a1c2b:212", 9.5, t["green"], 600, mono=True)}</g></g>')
    b.append("".join(g))
    return svg(W, H, "Claude Code and Codex session logs flow into cocomem's local SQLite store; the agent searches and reads its own history.", style, "\n".join(b), defs)


def cover_hybrid(theme):
    """Terminal left, the agent asking on the right; coco drops the coconut as the read lands."""
    t = T[theme]
    W, H = 880, 380
    cyc = 12.0
    ox, oy = 826, 142
    lx, ly = 716, 214
    dx, dy = lx - ox, ly - oy
    style = typewriter("tw1", cyc, 0.6, 2.0, 33) + seq("c1", cyc, 0.6, 11.0, 0)
    for i, tin in enumerate([2.4, 2.7, 3.0, 3.3]):
        style += seq(f"r{i}", cyc, tin, 11.0, 3)
    style += typewriter("tw2", cyc, 4.6, 5.6, 26) + seq("c2", cyc, 4.6, 11.0, 0)
    for i, tin in enumerate([6.2, 6.5, 6.8]):
        style += seq(f"w{i}", cyc, tin, 11.0, 3)
    style += seq("ask", cyc, 0.3, 11.0) + seq("arms", cyc, 5.2, 11.2, 0)
    style += (rule(".fx", f"animation:fx {cyc}s linear infinite")
              + kf("fx", [("0%,46%", "transform:translateX(0);opacity:1"), ("54%,90%", f"transform:translateX({dx}px);opacity:1"),
                          ("92%", f"transform:translateX({dx}px);opacity:0"), ("93%", "transform:translateX(0);opacity:0"), ("96%,100%", "transform:translateX(0);opacity:1")])
              + rule(".fy", f"animation:fy {cyc}s linear infinite")
              + kf("fy", [("0%,46%", "transform:translateY(0);animation-timing-function:cubic-bezier(.2,.6,.4,1)"),
                          ("49%", "transform:translateY(-36px);animation-timing-function:cubic-bezier(.5,0,.8,.4)"), ("54%,100%", f"transform:translateY({dy}px)")])
              + rule(".land", f"opacity:0;animation:land {cyc}s ease-out infinite;transform-box:fill-box;transform-origin:center")
              + kf("land", [("0%,54%", "opacity:0;transform:scale(.5)"), ("56%", "opacity:.7;transform:scale(.8)"), ("64%,100%", "opacity:0;transform:scale(2.1)")])
              + rule(".cur", "animation:cur 1.1s steps(2,end) infinite") + kf("cur", [("0%,100%", "opacity:1"), ("50%", "opacity:0")]))
    defs, fr = frame(t, W, H, [(300, 190, 220, t["green"], .10), (720, 250, 150, t["gold"], .12)])
    b = [fr]
    # terminal
    tx0, ty0, tw, th = 20, 20, 540, 340
    b.append(card(tx0, ty0, tw, th, t, rx=14, fill=t["panel"], stroke=t["hair2"]))
    b.append(f'<g fill="{t["faint"]}"><circle cx="{tx0 + 20}" cy="{ty0 + 19}" r="4.5"/><circle cx="{tx0 + 36}" cy="{ty0 + 19}" r="4.5"/><circle cx="{tx0 + 52}" cy="{ty0 + 19}" r="4.5"/></g>')
    b.append(txt(tx0 + tw / 2, ty0 + 23, "cocomem", 10, t["muted"], 500, "middle", True))
    b.append(f'<line x1="{tx0 + 1}" y1="{ty0 + 38}" x2="{tx0 + tw - 1}" y2="{ty0 + 38}" stroke="{t["hair"]}"/>')

    def m(x, y, s, fill=None, weight=400, size=12):
        return txt(x, y, s, size, fill or t["text"], weight, mono=True)
    hl = lambda s: f'<tspan fill="{t["gold"]}">{s}</tspan>'
    x0, y, LH = tx0 + 20, ty0 + 66, 22
    b.append(f'<g class="c1">{m(x0, y, "❯", t["green"], 700)}<g class="tw1">{m(x0 + 18, y, "cocomem search merge queue failed", None, 600)}</g></g>')
    y += LH + 5
    hits = [("3f9a1c2b:212", "tool_result", "2 days ago", "✗ " + hl("merge queue failed") + ' · check "e2e" timed out after 30m'),
            ("3f9a1c2b:230", "answer", "2 days ago", "The " + hl("merge queue failed") + " because e2e runs without the warm cache…")]
    i = 0
    for addr, kind, when, snip in hits:
        b.append(f'<g class="r{i}">{m(x0, y, addr, t["green"], 600)}{m(x0 + 118, y, kind, t["violet"])}{m(x0 + 216, y, when, t["muted"])}</g>')
        y += LH
        b.append(f'<g class="r{i + 1}">{m(x0 + 18, y, snip)}</g>')
        y += LH + 4
        i += 2
    y += 4
    b.append(f'<g class="c2">{m(x0, y, "❯", t["green"], 700)}<g class="tw2">{m(x0 + 18, y, "cocomem read 3f9a1c2b:212", None, 600)}</g></g>')
    y += LH + 5
    window = [("212", "tool_result", t["rose"], '✗ merge queue failed · check "e2e" timed out after 30m'),
              ("214", "answer", t["green"], "e2e ran cold, so the queue rejected it. Warming the cache first…"),
              ("215", "prompt", t["gold"], "ok, add a retry and warm the cache in CI")]
    for j, (seqn, kind, col, line) in enumerate(window):
        b.append(f'<g class="w{j}">{m(x0, y, seqn, t["faint"])}{m(x0 + 36, y, kind, col, 600)}{m(x0 + 130, y, esc(line), None, 600 if seqn == "212" else 400)}</g>')
        y += LH
    b.append(f'<rect class="cur" x="{x0}" y="{y + 1}" width="7" height="13" fill="{t["green"]}" fill-opacity=".9"/>')
    # the agent, asking
    qx, qy, qw = 580, 58, 206
    b.append(f'<g class="ask">{card(qx, qy, qw, 56, t, rx=12, fill=t["card2"], stroke=t["hair2"])}'
             f'<rect x="{qx + 1}" y="{qy + 16}" width="2" height="24" rx="1" fill="{t["gold"]}"/>'
             f'{txt(qx + 16, qy + 24, "why did the merge queue", 12, t["text"], 500)}'
             f'{txt(qx + 16, qy + 42, "fail last time?", 12, t["text"], 500)}</g>')
    b.append(f'<g class="arms"><rect x="{lx - 44}" y="{ly + 16}" width="12" height="36" rx="6" fill="{t["robot"]}" transform="rotate(-28 {lx - 38} {ly + 52})"/>'
             f'<rect x="{lx + 32}" y="{ly + 16}" width="12" height="36" rx="6" fill="{t["robot"]}" transform="rotate(28 {lx + 38} {ly + 52})"/></g>')
    b.append(robot(lx, ly + 56, t, 1.0))
    b.append(f'<ellipse cx="{lx}" cy="{ly + 92}" rx="70" ry="5" fill="{t["sand"]}"/>')
    # coco on the right edge with the coconut
    b.append(f'<g class="float">{mascot(theme, 826, 98, 0.22)}</g>')

    def coconut(x, y, r=11):
        return (f'<circle cx="{x}" cy="{y}" r="{r}" fill="{t["nut"]}"/>'
                f'<circle cx="{x - r * 0.3:.1f}" cy="{y - r * 0.3:.1f}" r="{r * 0.55:.1f}" fill="#fff" fill-opacity=".07"/>'
                f'<circle cx="{x - 3}" cy="{y - 3}" r="1.5" fill="{t["nutdot"]}"/><circle cx="{x + 3}" cy="{y - 3}" r="1.5" fill="{t["nutdot"]}"/><circle cx="{x}" cy="{y + 2}" r="1.5" fill="{t["nutdot"]}"/>')
    b.append(f'<g class="fx"><g class="fy">{coconut(ox, oy, 12)}</g></g>')
    b.append(f'<circle class="land" cx="{lx}" cy="{ly}" r="16" fill="none" stroke="{t["green"]}" stroke-width="1.4"/>')
    b.append(wordmark(t, W - 28, H - 26, "end"))
    return svg(W, H, "A terminal runs cocomem search and cocomem read while the agent on the right asks why the merge queue failed last time; coco drops the matching coconut into its hands.", style, "\n".join(b), defs)


def cover_split(theme, courier=False):
    """Left: after a compaction the agent alone has a summary. Right: with cocomem it reads the turn back."""
    t = T[theme]
    W, H = 880, 340
    cyc = 10.0
    style = (rule(".sq", f"animation:sq {cyc}s {EASE} infinite;transform-box:fill-box;transform-origin:right center")
             + kf("sq", [("0%,22%", "transform:scaleX(1);opacity:1"), ("30%,92%", "transform:scaleX(.08);opacity:.25"), ("98%,100%", "transform:scaleX(1);opacity:1")])
             + seq("summary", cyc, 3.0, 9.2, 0) + seq("sayL", cyc, 3.6, 9.2) + seq("sayR", cyc, 5.0 if courier else 4.2, 9.2) + seq("readback", cyc, 3.4, 9.2)
             + rule(".courier", f"opacity:0;animation:courier {cyc}s {EASE} infinite;offset-rotate:0deg")
             + kf("courier", [("0%,30%", "offset-distance:0%;opacity:0"), ("34%", "opacity:1"), ("38%", "offset-distance:0%"), ("48%,92%", "offset-distance:100%;opacity:1"), ("97%,100%", "offset-distance:100%;opacity:0")])
             + seq("new1", cyc, 1.2, 9.4, 0) + seq("new2", cyc, 2.2, 9.4, 0))
    defs, fr = frame(t, W, H, [(660, 180, 220, t["green"], .14)])
    defs += arrow_marker("ca", t["green"])
    b = [fr]
    b.append(f'<line x1="440" y1="28" x2="440" y2="{H - 28}" stroke="{t["hair"]}"/>')
    kinds = [(t["gold"], ".55"), (t["green"], ".8")]
    bw, gap = 20, 4

    def row(x0, y, n, collapse):
        out = []
        for i in range(n):
            x = x0 + i * (bw + gap)
            col, op = kinds[i % 2]
            cls = ' class="sq"' if collapse and i < 8 else ""
            out.append(f'<rect{cls} x="{x}" y="{y}" width="{bw}" height="18" rx="4" fill="{col}" fill-opacity="{op}"/>')
        return "".join(out)
    # left
    b.append(eyebrow(32, 42, "AFTER A COMPACTION · THE AGENT ALONE", t))
    b.append(row(32, 64, 14, True))
    b.append(f'<g class="summary"><rect x="32" y="64" width="78" height="18" rx="4" fill="none" stroke="{t["gold"]}" stroke-width="1" stroke-dasharray="3 4"/>'
             f'{txt(71, 77, "summary", 9.5, t["gold"], 500, "middle", True)}</g>')
    b.append(txt(32, 100, "turn 1", 8.5, t["faint"], 400, "start", True))
    b.append(txt(32 + 14 * 24 - 4, 100, "turn 14 · now", 8.5, t["faint"], 400, "end", True))
    b.append(robot(96, 210, t, 0.85, mouth="flat"))
    b.append(f'<g class="sayL">{card(160, 176, 244, 50, t, rx=12, fill=t["card2"], stroke=t["hair2"])}'
             f'{txt(176, 196, "Why did the merge queue fail?", 11, t["muted"], 500)}'
             f'{txt(176, 214, "I no longer have that conversation.", 11.5, t["text"], 500)}</g>')
    # right
    b.append(eyebrow(472, 42, "AFTER A COMPACTION · WITH COCOMEM", t, color=t["green"]))
    b.append(row(472, 64, 14, False))
    for j, cls in enumerate(["new1", "new2"]):
        x = 472 + (14 + j) * (bw + gap)
        col, op = kinds[j % 2]
        b.append(f'<g class="{cls}"><rect x="{x}" y="{y if False else 64}" width="{bw}" height="18" rx="4" fill="{col}" fill-opacity="{op}"/></g>')
    b.append(txt(472, 100, "turn 1", 8.5, t["faint"], 400, "start", True))
    b.append(txt(472 + 16 * 24 - 4, 100, "every turn · on disk", 8.5, t["faint"], 400, "end", True))
    b.append(robot(536, 210, t, 0.85))
    if courier:
        b.append(f'<g class="courier" style="offset-path:path(\'M{472 + 4 * 24 + 10} 78 C {472 + 4 * 24 + 10} 122, 592 136, 606 166\')">{mascot(theme, 0, 0, 0.12)}'
                 f'<circle cx="10" cy="10" r="4.5" fill="{t["nut"]}"/><circle cx="8.5" cy="8.5" r=".9" fill="{t["nutdot"]}"/><circle cx="11.5" cy="8.5" r=".9" fill="{t["nutdot"]}"/></g>')
    else:
        b.append(f'<g class="readback"><path d="M{472 + 4 * 24 + 10} 86 C {472 + 4 * 24 + 10} 130, 600 140, 612 176" fill="none" stroke="{t["green"]}" stroke-width="1.4" stroke-dasharray="3 5" marker-end="url(#ca)"/></g>')
    b.append(f'<g class="sayR">{card(600, 176, 252, 50, t, rx=12, fill=t["card2"], stroke=t["hair2"])}'
             f'{txt(616, 196, "cocomem read 3f9a1c2b:212", 10, t["green"], 600, mono=True)}'
             f'{txt(616, 214, "e2e timed out after 30m.", 11.5, t["text"], 500)}</g>')
    b.append(wordmark(t, 32, H - 28))
    b.append(eyebrow(W - 32, H - 30, "LOCAL · NO MODEL · SQLITE + FTS5", t, "end"))
    return svg(W, H, "Two agents after a compaction. Alone, the agent has a summary and no longer has the conversation. With cocomem it reads the earlier turn back and answers.", style, "\n".join(b), defs)


def cover_minimal(theme):
    """Wordmark, one line, one command. Coco peeks in."""
    t = T[theme]
    W, H = 880, 300
    cyc = 9.0
    style = (typewriter("tw", cyc, 0.8, 2.3, 33) + seq("cmd", cyc, 0.8, 8.4, 0) + seq("hit", cyc, 2.8, 8.4, 4)
             + rule(".cur", "animation:cur 1.1s steps(2,end) infinite") + kf("cur", [("0%,100%", "opacity:1"), ("50%", "opacity:0")]))
    defs, fr = frame(t, W, H, [(160, 60, 260, t["green"], .14), (780, 300, 220, t["gold"], .10)])
    b = [fr]
    b.append(eyebrow(44, 56, "LOCAL SEARCH OVER YOUR AGENT'S OWN HISTORY", t))
    b.append(f'<circle cx="50" cy="118" r="5" fill="{t["green"]}"/>')
    b.append(txt(64, 136, "cocomem", 56, t["text"], 600, extra='letter-spacing="-0.035em"'))
    b.append(txt(44, 172, "Claude Code and Codex already write every turn to disk. cocomem indexes it, and your agent reads it back.", 13, t["muted"]))
    b.append(card(44, 198, 560, 60, t, rx=12, fill=t["panel"], stroke=t["hair2"]))
    hl = f'<tspan fill="{t["gold"]}">merge queue failed</tspan>'
    b.append(f'<g class="cmd">{txt(62, 222, "❯", 12, t["green"], 700, mono=True)}<g class="tw">{txt(80, 222, "cocomem search merge queue failed", 12, t["text"], 600, mono=True)}</g></g>')
    b.append(f'<g class="hit">{txt(62, 244, "3f9a1c2b:212", 10.5, t["green"], 600, mono=True)}{txt(164, 244, "tool_result", 10.5, t["violet"], 400, mono=True)}'
             f'{txt(254, 244, "2 days ago", 10.5, t["muted"], 400, mono=True)}{txt(340, 244, "✗ " + hl + " · e2e timed out", 10.5, t["text"], 400, mono=True)}</g>')
    b.append(f'<g class="float">{mascot(theme, 790, 196, 0.36)}</g>')
    return svg(W, H, "cocomem: local search over your agent's own history. A command finds the earlier session; coco peeks in.", style, "\n".join(b), defs)


OPTIONS = {"a2-first-version-polished": hero_classic, "b-palm-tree": cover, "d-hybrid": cover_hybrid, "e-split": cover_split, "f-minimal": cover_minimal}


# ------------------------------------------------------- more cover options
def cover_ask(theme):
    """What it feels like in Claude Code: you ask, the agent searches, the answer cites the session."""
    t = T[theme]
    W, H = 880, 320
    cyc = 11.0
    style = (typewriter("tw", cyc, 0.5, 2.4, 48) + seq("q", cyc, 0.5, 10.0, 0) + seq("tool", cyc, 3.0, 10.0)
             + seq("a1", cyc, 4.4, 10.0) + seq("a2", cyc, 4.9, 10.0) + seq("a3", cyc, 5.6, 10.0) + seq("arms", cyc, 4.4, 10.1, 0))
    defs, fr = frame(t, W, H, [(300, 160, 230, t["green"], .10), (760, 190, 130, t["gold"], .12)])
    b = [fr]
    b.append(eyebrow(28, 34, "IN CLAUDE CODE · JUST ASK", t))
    b.append(eyebrow(852, 34, "LOCAL · NO MODEL · SQLITE + FTS5", t, "end"))
    b.append(f'<g class="q">{card(40, 56, 600, 42, t, rx=12, fill=t["card2"], stroke=t["hair2"])}<rect x="41" y="68" width="2" height="18" rx="1" fill="{t["gold"]}"/>'
             f'{txt(58, 82, "❯", 13, t["gold"], 700, mono=True)}<g class="tw">{txt(76, 82, "Why did we add the retry logic in src/client.py?", 13, t["text"], 500)}</g></g>')
    b.append(f'<g class="tool">{mascot(theme, 58, 122, 0.085)}{txt(76, 126, "cocomem search retry --file src/client.py", 11, t["muted"], 500, mono=True)}'
             f'{txt(640, 126, "3 hits", 10, t["faint"], 400, "end", True)}</g>')
    b.append(card(40, 142, 600, 118, t, rx=12))
    b.append(f'<rect x="41" y="154" width="2" height="18" rx="1" fill="{t["green"]}"/>')
    b.append(f'<g class="a1">{txt(58, 172, "Two days ago, in session 3f9a1c2b. The merge queue dropped the first request", 12.5, t["text"])}</g>')
    b.append(f'<g class="a2">{txt(58, 192, "when e2e ran cold, so client.py now retries once after warming the cache.", 12.5, t["text"])}</g>')
    b.append(f'<g class="a3">{txt(58, 222, "sources", 9.5, t["faint"], 500, mono=True)}{txt(118, 222, "3f9a1c2b:212 · 3f9a1c2b:230", 9.5, t["green"], 600, mono=True)}'
             f'{txt(58, 244, "cocomem read 3f9a1c2b:212", 9.5, t["muted"], 400, mono=True)}{txt(300, 244, "shows the conversation around it", 9.5, t["faint"])}</g>')
    lx, ly = 760, 190
    b.append(f'<g class="arms"><rect x="{lx - 44}" y="{ly - 4}" width="12" height="36" rx="6" fill="{t["robot"]}" transform="rotate(-28 {lx - 38} {ly + 32})"/>'
             f'<rect x="{lx + 32}" y="{ly - 4}" width="12" height="36" rx="6" fill="{t["robot"]}" transform="rotate(28 {lx + 38} {ly + 32})"/></g>')
    b.append(robot(lx, ly + 36, t, 1.0))
    b.append(f'<ellipse cx="{lx}" cy="{ly + 72}" rx="64" ry="5" fill="{t["sand"]}"/>')
    b.append(wordmark(t, 40, H - 26))
    return svg(W, H, "In Claude Code you ask why the retry logic was added; the agent runs cocomem search and answers with the session and the two records it came from.", style, "\n".join(b), defs)


def cover_grid(theme):
    """A contribution grid of sessions; a search lights two of them and lists the hits."""
    t = T[theme]
    W, H = 880, 330
    cyc = 9.0
    gx0, gy0, cs, gp, cols, rows = 40, 76, 12, 4, 26, 7
    style = (seq("hit0", cyc, 2.4, 8.4) + seq("hit1", cyc, 2.8, 8.4) + seq("hit2", cyc, 3.2, 8.4) + seq("qline", cyc, 0.3, 8.6, 0)
             + typewriter("tw", cyc, 0.4, 1.6, 18)
             + rule(".ring", f"opacity:0;animation:ring {cyc}s ease-out infinite;transform-box:fill-box;transform-origin:center")
             + kf("ring", [("0%,22%", "opacity:0;transform:scale(.6)"), ("26%", "opacity:1;transform:scale(1)"), ("90%", "opacity:1;transform:scale(1)"), ("96%,100%", "opacity:0")])
             + rule(".link", f"opacity:0;animation:link {cyc}s {EASE} infinite")
             + kf("link", [("0%,28%", "opacity:0"), ("34%,90%", "opacity:1"), ("96%,100%", "opacity:0")]))
    defs, fr = frame(t, W, H, [(260, 150, 240, t["green"], .12)])
    b = [fr]
    b.append(eyebrow(28, 34, "EVERY SESSION · ONE COCONUT", t))
    b.append(eyebrow(852, 34, "LOCAL · NO MODEL", t, "end"))
    levels = [".07", ".16", ".32", ".55", ".85"]
    months = {0: "Jun", 4: "Jul", 9: "Aug", 13: "Sep", 17: "Oct", 22: "Nov"}
    for c in range(cols):
        if c in months:
            b.append(txt(gx0 + c * (cs + gp), gy0 - 8, months[c], 8.5, t["faint"], 400, "start", True))
        g = [f'<g class="rise" style="animation-delay:{0.05 + c * 0.035:.3f}s">']
        for r in range(rows):
            k = (c * 7 + r * 13 + (c * r) % 5) % 9
            lv = levels[0] if k in (0, 4) else levels[1 + (k % 4)]
            g.append(f'<rect x="{gx0 + c * (cs + gp)}" y="{gy0 + r * (cs + gp)}" width="{cs}" height="{cs}" rx="3" fill="{t["green"]}" fill-opacity="{lv}"/>')
        g.append('</g>')
        b.append("".join(g))
    hits = [(25, 1), (22, 3)]
    for i, (c, r) in enumerate(hits):
        cx, cy = gx0 + c * (cs + gp) + cs / 2, gy0 + r * (cs + gp) + cs / 2
        b.append(f'<rect x="{cx - cs / 2}" y="{cy - cs / 2}" width="{cs}" height="{cs}" rx="3" fill="{t["green"]}"/>')
        b.append(f'<circle class="ring" cx="{cx}" cy="{cy}" r="{cs / 2 + 4}" fill="none" stroke="{t["gold"]}" stroke-width="1.4"/>')
    # search line and results
    rx0, ry0 = 500, 64
    b.append(f'<g class="qline">{magnifier(rx0 + 10, ry0 + 10, t["muted"], 0.8)}<g class="tw">{txt(rx0 + 32, ry0 + 14, "merge queue failed", 13, t["text"], 600, mono=True)}</g></g>')
    rowsd = [("3f9a1c2b:212", "tool_result", "2 days ago"), ("3f9a1c2b:230", "answer", "2 days ago"), ("91c0de44:17", "prompt", "3 weeks ago")]
    for i, (addr, kind, when) in enumerate(rowsd):
        y = ry0 + 46 + i * 28
        b.append(f'<g class="hit{i}">{card(rx0, y - 17, 340, 24, t, rx=8)}{txt(rx0 + 12, y, addr, 10.5, t["green"], 600, mono=True)}'
                 f'{txt(rx0 + 130, y, kind, 10, t["violet"], 400, mono=True)}{txt(rx0 + 328, y, when, 9.5, t["muted"], 400, "end", True)}</g>')
    c1 = (gx0 + 25 * (cs + gp) + cs / 2, gy0 + 1 * (cs + gp) + cs / 2)
    c2 = (gx0 + 22 * (cs + gp) + cs / 2, gy0 + 3 * (cs + gp) + cs / 2)
    b.append(f'<g class="link" fill="none" stroke="{t["gold"]}" stroke-opacity=".7" stroke-width="1" stroke-dasharray="2 4">'
             f'<path d="M{c1[0] + 8} {c1[1]} C 470 {c1[1]}, 480 {ry0 + 42}, {rx0} {ry0 + 42}"/>'
             f'<path d="M{c1[0] + 8} {c1[1] + 4} C 470 {c1[1] + 30}, 480 {ry0 + 70}, {rx0} {ry0 + 70}"/>'
             f'<path d="M{c2[0] + 8} {c2[1]} C 470 {c2[1]}, 480 {ry0 + 98}, {rx0} {ry0 + 98}"/></g>')
    b.append(txt(gx0, gy0 + rows * (cs + gp) + 22, "1,300 sessions · 2.2 GB of session files · indexed in about 70 s", 10, t["muted"]))
    b.append(f'<g class="float">{mascot(theme, 826, 262, 0.2)}</g>')
    b.append(wordmark(t, 40, H - 26))
    return svg(W, H, "A contribution-style grid of past sessions, one cell each. A search for merge queue failed lights two cells and lists three hits with their addresses.", style, "\n".join(b), defs)


def cover_strip(theme):
    """A filmstrip of session cards; a scan sweeps across and one card lights up with the hit."""
    t = T[theme]
    W, H = 880, 320
    cyc = 9.0
    n, cw, ch, gap, x0, y0 = 8, 86, 100, 8, 40, 124
    lit = 5
    style = (typewriter("tw", cyc, 0.4, 1.6, 18)
             + rule(".scan", f"animation:scan {cyc}s {EASE} infinite;opacity:0")
             + kf("scan", [("0%,18%", f"transform:translateX(0);opacity:0"), ("22%", "opacity:1"), ("48%", f"transform:translateX({(lit) * (cw + gap)}px);opacity:1"), ("54%,100%", f"transform:translateX({(lit) * (cw + gap)}px);opacity:0")])
             + rule(".lit", f"opacity:.45;animation:lit {cyc}s {EASE} infinite")
             + kf("lit", [("0%,46%", "opacity:.45"), ("52%,92%", "opacity:1"), ("98%,100%", "opacity:.45")])
             + seq("res", cyc, 5.0, 8.4) + seq("pop", cyc, 4.8, 8.4, 10))
    defs, fr = frame(t, W, H, [(400, 180, 260, t["green"], .10)])
    b = [fr]
    b.append(eyebrow(28, 34, "1,300 SESSIONS · ONE SEARCH", t))
    b.append(eyebrow(852, 34, "LOCAL · NO MODEL", t, "end"))
    b.append(card(40, 56, 420, 40, t, rx=12, fill=t["panel"], stroke=t["hair2"]))
    b.append(magnifier(62, 76, t["muted"], 0.85))
    b.append(f'<g class="tw">{txt(84, 81, "merge queue failed", 13, t["text"], 600, mono=True)}</g>')
    dates = ["Oct 2", "Oct 9", "Oct 21", "Nov 3", "Nov 12", "Dec 7", "Dec 8", "Dec 9"]
    for i in range(n):
        x = x0 + i * (cw + gap)
        cls = ' class="lit"' if i == lit else ' opacity=".45"'
        g = [f'<g{cls}>{card(x, y0, cw, ch, t, rx=10, fill=t["card2"], stroke=t["green"] if i == lit else t["hair2"])}'
             f'{txt(x + 10, y0 + 18, dates[i], 8.5, t["faint"], 400, mono=True)}']
        for k, wbar in enumerate([(52, 40, 58, 36, 50, 44, 60, 38)[i], 30, 46]):
            g.append(f'<rect x="{x + 10}" y="{y0 + 30 + k * 12}" width="{wbar}" height="5" rx="2.5" fill="{t["text"]}" fill-opacity=".35"/>')
        for k in range(3):
            g.append(f'<circle cx="{x + 16 + k * 12}" cy="{y0 + ch - 16}" r="3.5" fill="{t["nut"]}"/>')
        g.append('</g>')
        b.append("".join(g))
    b.append(f'<rect class="scan" x="{x0 - 4}" y="{y0 - 6}" width="{cw + 8}" height="{ch + 12}" rx="12" fill="none" stroke="{t["gold"]}" stroke-width="1.2"/>')
    lxp = x0 + lit * (cw + gap)
    b.append(f'<g class="pop">{mascot(theme, lxp + cw / 2, y0 - 22, 0.13)}</g>')
    b.append(f'<g class="res">{card(lxp - 60, y0 + ch + 14, 206, 40, t, rx=10, fill=t["card2"], stroke=t["hair2"])}'
             f'{txt(lxp - 48, y0 + ch + 30, "3f9a1c2b:212", 10.5, t["green"], 600, mono=True)}{txt(lxp + 134, y0 + ch + 30, "2 days ago", 9, t["muted"], 400, "end", True)}'
             f'{txt(lxp - 48, y0 + ch + 45, "✗ merge queue failed · e2e timed out", 10, t["text"], 400)}</g>')
    b.append(wordmark(t, 40, H - 26))
    return svg(W, H, "A row of session cards. A search for merge queue failed scans across them, one lights up and its hit appears beneath.", style, "\n".join(b), defs)


def cover_nouns(theme):
    """Three nouns: the files, the store, your agent."""
    t = T[theme]
    W, H = 880, 250
    style = (rule(".pkt", "offset-path:path('M284 130 H 316');animation:pk 2.4s linear infinite")
             + rule(".pkt2", "offset-path:path('M564 130 H 596');animation:pk 2.4s linear infinite;animation-delay:1.2s")
             + kf("pk", [("0%", "offset-distance:0%;opacity:0"), ("15%", "opacity:1"), ("85%", "opacity:1"), ("100%", "offset-distance:100%;opacity:0")]))
    defs, fr = frame(t, W, H, [(440, 130, 300, t["green"], .10)])
    defs += arrow_marker("na", t["green"])
    b = [fr]
    b.append(eyebrow(28, 34, "WHAT COCOMEM IS", t))
    cards = [(40, "*.jsonl", "Claude Code and Codex already", "write every turn to disk"),
             (320, "store.db", "SQLite + FTS5, one daemon writes", "2.2 GB indexed in about 70 s"),
             (600, "your agent", "searches and reads it back", "a new line is searchable in 0.1 s")]
    for i, (x, noun, s1, s2) in enumerate(cards):
        b.append(card(x, 68, 240, 124, t, rx=16, fill=t["card2"] if i == 1 else None, stroke=t["green"] if i == 1 else None))
        b.append(txt(x + 120, 118, noun, 22, t["text"], 600, "middle", True, extra=TIGHT))
        b.append(txt(x + 120, 146, s1, 10.5, t["muted"], 400, "middle"))
        b.append(txt(x + 120, 162, s2, 10.5, t["muted"], 400, "middle"))
    b.append(f'<g stroke="{t["green"]}" stroke-width="1.4" fill="none" stroke-linecap="round"><path class="dash" d="M284 130 H 312" marker-end="url(#na)"/><path class="dash" d="M564 130 H 592" marker-end="url(#na)"/></g>')
    b.append(f'<circle class="pkt" r="3" fill="{t["green"]}"/><circle class="pkt2" r="3" fill="{t["green"]}"/>')
    b.append(f'<g class="float">{mascot(theme, 440, 62, 0.15)}</g>')
    b.append(robot(720, 44, t, 0.5))
    b.append(wordmark(t, 40, H - 26))
    b.append(eyebrow(852, H - 27, "NOTHING LEAVES YOUR MACHINE", t, "end"))
    return svg(W, H, "Three nouns: the session files the agents already write, the SQLite store cocomem builds, and your agent reading it back.", style, "\n".join(b), defs)


def cover_headline(theme):
    """The thesis as the picture: a headline, a rule that draws itself, one command."""
    t = T[theme]
    W, H = 880, 320
    cyc = 9.0
    style = (rule(".draw", "stroke-dasharray:520;stroke-dashoffset:520;animation:draw 1.4s " + EASE + " .3s forwards")
             + kf("draw", [("to", "stroke-dashoffset:0")])
             + typewriter("tw", cyc, 1.4, 2.9, 33) + seq("cmd", cyc, 1.4, 8.6, 0) + seq("hit", cyc, 3.4, 8.6, 4))
    defs, fr = frame(t, W, H, [(120, 80, 260, t["green"], .12), (820, 300, 200, t["gold"], .10)])
    b = [fr]
    b.append(eyebrow(44, 56, "COCOMEM · LOCAL SEARCH OVER YOUR AGENT'S OWN HISTORY", t))
    b.append(f'<text x="44" y="132" font-family="{SANS}" font-size="46" font-weight="600" letter-spacing="-0.03em" fill="{t["text"]}">The log <tspan font-style="italic" font-weight="500">is</tspan> the memory.</text>')
    b.append(f'<path class="draw" d="M44 150 H 564" stroke="{t["green"]}" stroke-width="2" stroke-linecap="round" fill="none"/>')
    b.append(txt(44, 180, "Claude Code and Codex already write every turn to disk. cocomem indexes it and your agent reads it back.", 13, t["muted"]))
    b.append(card(44, 206, 540, 60, t, rx=12, fill=t["panel"], stroke=t["hair2"]))
    hl = f'<tspan fill="{t["gold"]}">merge queue failed</tspan>'
    b.append(f'<g class="cmd">{txt(62, 230, "❯", 12, t["green"], 700, mono=True)}<g class="tw">{txt(80, 230, "cocomem search merge queue failed", 12, t["text"], 600, mono=True)}</g></g>')
    b.append(f'<g class="hit">{txt(62, 252, "3f9a1c2b:212", 10.5, t["green"], 600, mono=True)}{txt(164, 252, "tool_result", 10.5, t["violet"], 400, mono=True)}'
             f'{txt(254, 252, "2 days ago", 10.5, t["muted"], 400, mono=True)}{txt(340, 252, "✗ " + hl + " · e2e timed out", 10.5, t["text"], 400, mono=True)}</g>')
    # coco peeks over the bottom-right edge, cropped by the frame
    b.append(f'<g clip-path="url(#pc)"><g class="float">{mascot(theme, 790, 286, 0.4)}</g></g>')
    return svg(W, H, "The log is the memory: a headline, one command that finds the earlier session, and coco peeking over the edge.", style, "\n".join(b), defs)


def cover_numbers(theme):
    """Numbers first: the headline gain and a small cost-versus-accuracy chart."""
    t = T[theme]
    W, H = 880, 300
    style = rule(".vl", "opacity:0;animation:vl .6s " + EASE + " 1.1s forwards") + kf("vl", [("to", "opacity:1")])
    defs, fr = frame(t, W, H, [(160, 120, 240, t["green"], .12)])
    b = [fr]
    b.append(eyebrow(28, 34, "CLAUDE CODE · ALONE VS WITH COCOMEM", t))
    b.append(f'<g class="rise">{txt(44, 136, "2.4–4.7×", 64, t["green"], 600, extra=BIGTIGHT)}</g>')
    b.append(f'<g class="rise" style="animation-delay:.2s">{txt(46, 168, "more questions about earlier conversations answered right", 13.5, t["text"], 500)}</g>')
    b.append(f'<g class="rise" style="animation-delay:.35s">{txt(46, 190, "LongMemEval and BEAM · Sonnet 5.5 and Opus 5.5 · three runs per question", 10.5, t["muted"])}'
             f'{txt(46, 206, "Opus 5.5 scores about the same as an agent told where the logs are,", 10.5, t["muted"])}'
             f'{txt(46, 222, "at half to nine tenths of the cost", 10.5, t["muted"])}</g>')
    # mini chart: Opus 5.5, cost per run vs score
    cx0, cy0, cw, chh = 560, 72, 272, 150
    b.append(txt(cx0, cy0 - 14, "Opus 5.5 · score vs median cost per run", 10, t["muted"], 500))
    for pct in (0, 50, 100):
        y = cy0 + chh - chh * pct / 100
        b.append(f'<line x1="{cx0}" y1="{y:.1f}" x2="{cx0 + cw}" y2="{y:.1f}" stroke="{t["grid"]}"/>')
        b.append(txt(cx0 - 6, y + 3, f"{pct}", 8.5, t["faint"], 400, "end", True))
    for cost in (0, 0.1, 0.2):
        x = cx0 + cw * cost / 0.25
        b.append(txt(x, cy0 + chh + 14, f"${cost:.2f}" if cost else "$0", 8.5, t["faint"], 400, "middle", True))
    pts = [((0.016, 37.8), (0.049, 96.7), (0.055, 97.2)), ((0.016, 37.2), (0.065, 95.5), (0.074, 96.2)),
           ((0.018, 31.3), (0.120, 73.9), (0.187, 74.1)), ((0.017, 22.0), (0.121, 67.3), (0.239, 71.3))]
    def P(c, s):
        return cx0 + cw * c / 0.25, cy0 + chh - chh * s / 100
    for alone, coco, hint in pts:
        ax, ay = P(*alone); bx, by = P(*coco); hx, hy = P(*hint)
        b.append(f'<line class="vl" x1="{ax:.1f}" y1="{ay:.1f}" x2="{bx:.1f}" y2="{by:.1f}" stroke="{t["hair2"]}" stroke-dasharray="2 3"/>')
        b.append(f'<circle class="vl" cx="{hx:.1f}" cy="{hy:.1f}" r="4" fill="none" stroke="{t["muted"]}" stroke-width="1.2"/>')
        b.append(f'<circle cx="{ax:.1f}" cy="{ay:.1f}" r="4.5" fill="{t["barA"]}" stroke="{t["panel"]}" stroke-width="1.5"/>')
        b.append(f'<circle cx="{bx:.1f}" cy="{by:.1f}" r="4.5" fill="{t["barB"]}" stroke="{t["panel"]}" stroke-width="1.5"/>')
    ly = cy0 + chh + 34
    b.append(f'<circle cx="{cx0 + 4}" cy="{ly - 3}" r="4" fill="{t["barA"]}"/>{txt(cx0 + 14, ly, "alone", 9.5, t["muted"])}'
             f'<circle cx="{cx0 + 62}" cy="{ly - 3}" r="4" fill="{t["barB"]}"/>{txt(cx0 + 72, ly, "with cocomem", 9.5, t["muted"])}'
             f'<circle cx="{cx0 + 160}" cy="{ly - 3}" r="4" fill="none" stroke="{t["muted"]}" stroke-width="1.2"/>{txt(cx0 + 170, ly, "told where the logs are", 9.5, t["muted"])}')
    b.append(f'<g class="float">{mascot(theme, 470, 236, 0.2)}</g>')
    b.append(wordmark(t, 44, H - 26))
    return svg(W, H, "2.4 to 4.7 times more questions answered right. A chart of score against median cost per run for Opus 5.5 on four benchmarks: alone, with cocomem, and told where the logs are. With cocomem the score sits by the hinted agent's at half to nine tenths of its cost.", style, "\n".join(b), defs)


def cover_terminal_palm(theme):
    """The terminal, with a palm silhouette behind the text and coco peeking over the corner."""
    t = T[theme]
    s = terminal(theme)
    fronds = ["M300 150 C 250 90, 170 86, 112 124 C 176 110, 240 124, 300 150 Z", "M300 150 C 276 90, 282 50, 328 32 C 300 64, 300 106, 300 150 Z",
              "M300 150 C 352 92, 428 88, 486 128 C 424 118, 360 130, 300 150 Z", "M300 150 C 230 136, 168 170, 136 226 C 196 184, 246 166, 300 150 Z",
              "M300 150 C 372 138, 440 172, 470 230 C 412 188, 358 168, 300 150 Z", "M300 150 C 276 190, 280 232, 310 274 C 294 232, 292 190, 300 150 Z"]
    wm = (f'<g transform="translate(480,60) scale(0.95)" fill="{t["text"]}" opacity="{.055 if theme == "dark" else .07}">'
          + "".join(f'<path d="{d}"/>' for d in fronds)
          + '<path d="M270 341 C 286 272, 274 206, 298 152 L 314 154 C 292 206, 302 272, 292 341 Z"/></g>')
    head, rest = s.split("</defs>\n", 1)
    first, tail = rest.split("\n", 1)
    peek = f'<clipPath id="tp"><rect x="0.5" y="0.5" width="879" height="359" rx="16"/></clipPath>'
    coco = f'<g clip-path="url(#tp)"><g class="float">{mascot(theme, 806, 352, 0.3)}</g></g>'
    out = head + peek + "</defs>\n" + first + "\n" + wm + "\n" + tail
    return out.replace("\n</svg>", "\n" + coco + "\n</svg>")


OPTIONS.update({"c2-terminal-palm": cover_terminal_palm, "g-ask": cover_ask, "h-strip": cover_strip, "i-nouns": cover_nouns,
                "j-headline": cover_headline, "k-grid": cover_grid, "l-numbers": cover_numbers})


# ------------------------------------------------- variations on A and on E
def cover_a_ask(theme):
    """The first version's left and centre, with the agent answering a question on the right."""
    t = T[theme]
    W, H = 880, 320
    cyc = 10.0
    style = ""
    for i, tin in enumerate([0.4, 1.4, 2.4, 3.4]):
        style += seq(f"log{i}", cyc, tin, 9.0, dy=6)
    style += seq("q", cyc, 0.3, 9.2, 0) + typewriter("tw", cyc, 0.3, 1.8, 40)
    for i, tin in enumerate([3.6, 4.0, 4.4, 4.8, 5.2, 5.8]):
        style += seq(f"a{i}", cyc, tin, 9.2)
    defs, fr = frame(t, W, H, [(380, 170, 170, t["green"], .16), (700, 200, 140, t["gold"], .10)])
    defs += arrow_marker("ah", t["green"])
    b = [fr]
    b.append(eyebrow(28, 34, "SESSIONS · ALREADY ON DISK", t))
    b.append(eyebrow(380, 34, "COCOMEM", t, "middle", t["green"]))
    b.append(eyebrow(852, 34, "YOUR AGENT · ANSWERS WITH SOURCES", t, "end"))

    def src(y, name, path, pulse):
        return (f'<g transform="translate(24,{y})">{card(0, 0, 220, 44, t, rx=12, fill=t["card2"], stroke=t["hair2"])}'
                f'{txt(18, 28, "&gt;_", 12, t["muted"], 600, "middle", True)}{txt(36, 19, name, 12, t["text"], 600)}'
                f'{txt(36, 34, path, 8.5, t["muted"], 400, mono=True)}<circle class="{pulse}" cx="204" cy="22" r="3.2" fill="{t["green"]}"/></g>')
    b.append(src(60, "Claude Code", "~/.claude/projects/**/*.jsonl", "pulse"))
    b.append(src(112, "Codex", "~/.codex/sessions/**/*.zst", "pulse2"))
    rows = [("prompt", t["gold"], 110), ("answer", t["green"], 90), ("tool_call", t["violet"], 66), ("tool_result", t["rose"], 118)]
    g = [f'<g transform="translate(24,166)">{card(0, 0, 220, 96, t, rx=12)}{eyebrow(14, 19, "SESSION LOG · APPENDING", t)}']
    for i, (kind, col, wbar) in enumerate(rows):
        y = 31 + i * 16
        g.append(f'<g class="log{i}"><circle cx="16" cy="{y + 4}" r="3" fill="{col}"/>{txt(26, y + 8, kind, 9, t["muted"], 500, mono=True)}'
                 f'<rect x="92" y="{y + 1}" width="{wbar}" height="5" rx="2.5" fill="{t["text"]}" fill-opacity=".35"/></g>')
    g.append('</g>')
    b.append("".join(g))
    b.append(f'<g stroke="{t["green"]}" stroke-width="1.4" fill="none" stroke-linecap="round">'
             f'<path class="dash" d="M244 82 C 280 82, 300 200, 330 208"/><path class="dash" d="M244 134 C 280 134, 300 204, 330 212" style="animation-delay:.4s"/>'
             f'<path class="dash" d="M244 214 H 330" style="animation-delay:.8s"/>'
             f'<path class="dash" d="M430 208 C 470 208, 490 206, 520 206" marker-end="url(#ah)" style="animation-delay:.6s"/></g>')
    b.append(mascot(theme, 380, 128, 0.3))
    b.append(cylinder(380, 196, 100, 42, t, t["green"]))
    b.append(txt(380, 220, "store.db", 10.5, t["text"], 600, "middle", True))
    b.append(txt(380, 233, "SQLite · FTS5", 8.5, t["muted"], 400, "middle", True))
    b.append(wordmark(t, 342, 268))
    b.append(f'<g class="q">{card(500, 56, 356, 40, t, rx=12, fill=t["card2"], stroke=t["hair2"])}<rect x="501" y="68" width="2" height="16" rx="1" fill="{t["gold"]}"/>'
             f'{txt(518, 81, "❯", 12.5, t["gold"], 700, mono=True)}<g class="tw">{txt(536, 81, "Why do we retry twice in src/client.py?", 12.5, t["text"], 500)}</g></g>')
    b.append(robot(552, 206, t, 0.8))
    b.append(txt(552, 254, "your agent", 10, t["muted"], 500, "middle"))
    ax, ay = 596, 112
    b.append(card(ax, ay, 260, 152, t, rx=12) + f'<rect x="{ax + 1}" y="{ay + 14}" width="2" height="20" rx="1" fill="{t["green"]}"/>')
    b.append(eyebrow(ax + 16, ay + 22, "CITES THE SESSION", t, color=t["green"]))
    lines = ["Two days ago, in session 3f9a1c2b:", "the merge queue dropped the first", "request when e2e ran cold, so",
             "client.py retries once after", "warming the cache."]
    for i, ln in enumerate(lines):
        b.append(f'<g class="a{i}">{txt(ax + 16, ay + 44 + i * 16, ln, 11.5, t["text"])}</g>')
    b.append(f'<g class="a5">{txt(ax + 16, ay + 136, "3f9a1c2b:212 · 3f9a1c2b:230", 9.5, t["green"], 600, mono=True)}</g>')
    return svg(W, H, "Session logs flow into cocomem's store; on the right the agent answers why client.py retries twice and cites the two records it came from.", style, "\n".join(b), defs)


def cover_a_particles(theme):
    """The first version with fewer boxes: session files drift into the store; the agent reads a hit back."""
    t = T[theme]
    W, H = 880, 300
    cyc = 9.0
    style = (rule(".pm", "animation:pm 6s linear infinite;offset-rotate:0deg")
             + kf("pm", [("0%", "offset-distance:0%;opacity:0"), ("8%", "opacity:1"), ("88%", "opacity:.9"), ("100%", "offset-distance:100%;opacity:0")])
             + seq("hit", cyc, 2.0, 8.4) + seq("hit2", cyc, 2.5, 8.4))
    defs, fr = frame(t, W, H, [(420, 170, 190, t["green"], .16)])
    defs += arrow_marker("ah", t["green"])
    b = [fr]
    b.append(eyebrow(28, 34, "SESSION FILES · ALREADY ON DISK", t))
    b.append(eyebrow(420, 34, "COCOMEM · INDEXES THEM", t, "middle", t["green"]))
    b.append(eyebrow(852, 34, "YOUR AGENT · READS THEM BACK", t, "end"))
    for i in range(14):
        sx = 48 + (i * 53) % 220
        sy = 64 + (i * 37) % 170
        b.append(f'<g class="pm" style="offset-path:path(\'M{sx} {sy} C {sx + 120} {sy}, 300 196, 372 198\');animation-delay:-{i * 0.43:.2f}s">'
                 f'<path d="M-7 -9 h9 l5 5 v13 h-14 z" fill="{t["card2"]}" stroke="{t["hair2"]}" stroke-width="1"/><path d="M2 -9 v5 h5" fill="none" stroke="{t["hair2"]}" stroke-width="1"/>'
                 f'<path d="M-4 1 h8 M-4 5 h6" stroke="{t["text"]}" stroke-opacity=".4" stroke-width="1" stroke-linecap="round"/></g>')
    b.append(txt(40, 262, "Claude Code · ~/.claude/projects/**/*.jsonl", 9, t["faint"], 400, mono=True))
    b.append(txt(40, 276, "Codex · ~/.codex/sessions/**/*.jsonl.zst", 9, t["faint"], 400, mono=True))
    b.append(mascot(theme, 420, 124, 0.32))
    b.append(cylinder(420, 196, 108, 44, t, t["green"]))
    b.append(txt(420, 221, "store.db", 10.5, t["text"], 600, "middle", True))
    b.append(txt(420, 235, "SQLite · FTS5", 8.5, t["muted"], 400, "middle", True))
    b.append(wordmark(t, 382, 270))
    b.append(f'<path class="dash" d="M478 206 C 520 206, 580 118, 630 118" stroke="{t["green"]}" stroke-width="1.4" fill="none" marker-end="url(#ah)"/>')
    b.append(robot(664, 118, t, 0.8))
    b.append(f'<g class="hit">{card(596, 160, 260, 30, t, rx=10, fill=t["card2"], stroke=t["hair2"])}{txt(610, 179, "3f9a1c2b:212", 10.5, t["green"], 600, mono=True)}'
             f'{txt(716, 179, "tool_result", 10, t["violet"], 400, mono=True)}{txt(844, 179, "2 days ago", 9, t["muted"], 400, "end", True)}</g>')
    b.append(f'<g class="hit2">{card(596, 198, 260, 30, t, rx=10, fill=t["card2"], stroke=t["hair2"])}{txt(610, 217, "✗ merge queue failed · e2e timed out", 10.5, t["text"], 400)}</g>')
    b.append(txt(726, 256, "cocomem read 3f9a1c2b:212", 9, t["faint"], 400, "middle", True))
    return svg(W, H, "Session files drift into cocomem's SQLite store, coco on top; the agent on the right reads a hit back.", style, "\n".join(b), defs)


def cover_e_timeline(theme):
    """One session as a single row of turns: a small bracket for what is in context, a long one for what cocomem keeps."""
    t = T[theme]
    W, H = 880, 300
    cyc = 10.0
    n, bw, gap, x0, y0 = 22, 28, 6, 56, 128
    style = (seq("say", cyc, 3.2, 9.0) + seq("pop", cyc, 2.4, 9.0, 8) + seq("rb", cyc, 2.6, 9.0, 0)
             + rule(".dim", f"animation:dim {cyc}s {EASE} infinite") + kf("dim", [("0%,14%", "opacity:1"), ("22%,92%", "opacity:.28"), ("98%,100%", "opacity:1")]))
    defs, fr = frame(t, W, H, [(430, 150, 300, t["green"], .10)])
    defs += arrow_marker("ca", t["green"])
    b = [fr]
    b.append(eyebrow(28, 34, "ONE SESSION · 22 TURNS", t))
    kinds = [(t["gold"], ".55"), (t["green"], ".8")]
    for i in range(n):
        x = x0 + i * (bw + gap)
        col, op = kinds[i % 2]
        cls = ' class="dim"' if i < n - 5 else ""
        b.append(f'<rect{cls} x="{x}" y="{y0}" width="{bw}" height="24" rx="5" fill="{col}" fill-opacity="{op}"/>')
    xa, xb = x0 + 17 * (bw + gap), x0 + 22 * (bw + gap) - gap
    b.append(f'<path d="M{xa} {y0 - 10} v-8 H{xb} v8" fill="none" stroke="{t["gold"]}" stroke-width="1.2"/>')
    b.append(eyebrow((xa + xb) / 2, y0 - 26, "IN CONTEXT NOW", t, "middle", t["gold"]))
    xe = x0 + 22 * (bw + gap) - gap
    b.append(f'<path d="M{x0} {y0 + 34} v8 H{xe} v-8" fill="none" stroke="{t["green"]}" stroke-width="1.2"/>')
    b.append(eyebrow((x0 + xe) / 2, y0 + 62, "ON DISK · EVERY TURN · COCOMEM INDEX", t, "middle", t["green"]))
    rx_ = x0 + 4 * (bw + gap) + bw / 2
    b.append(f'<g class="pop">{mascot(theme, rx_, y0 - 20, 0.12)}</g>')
    b.append(f'<g class="rb"><path d="M{rx_} {y0 - 36} C {rx_} 60, 520 54, 592 70" fill="none" stroke="{t["green"]}" stroke-width="1.4" stroke-dasharray="3 5" marker-end="url(#ca)"/></g>')
    b.append(f'<g class="say">{card(596, 48, 180, 44, t, rx=12, fill=t["card2"], stroke=t["hair2"])}'
             f'{txt(608, 66, "cocomem read 3f9a1c2b:212", 9.5, t["green"], 600, mono=True)}{txt(608, 83, "e2e timed out after 30m.", 11, t["text"], 500)}</g>')
    b.append(robot(816, 86, t, 0.62))
    b.append(txt(x0, y0 + 90, "After a compaction the agent keeps the last few turns. cocomem keeps them all, and the agent reads any of them back.", 11, t["muted"]))
    b.append(wordmark(t, 40, H - 26))
    b.append(eyebrow(852, H - 27, "LOCAL · NO MODEL", t, "end"))
    return svg(W, H, "One session as a row of 22 turns. A short bracket marks the five still in the agent's context; a long one marks all 22 on disk in cocomem's index, and the agent reads turn 5 back.", style, "\n".join(b), defs)


OPTIONS.update({"a3-first-version-ask": cover_a_ask, "a4-first-version-particles": cover_a_particles,
                "e2-timeline": cover_e_timeline, "e3-courier": lambda th: cover_split(th, courier=True)})


BUILDERS = {"cover": cover_split, "stats": stats, "ask": cover_ask, "numbers": cover_numbers, "terminal": terminal, "pillars": pillars, "compaction": compaction,
            "bench": bench, "flow": flow, "star-btn": starbtn, "appreciate-star": banner}


def main():
    builders, out = BUILDERS, OUT
    if len(sys.argv) > 3:           # python3 build_polished.py <assets> <frags> <options-dir>
        builders, out = OPTIONS, sys.argv[3]
    os.makedirs(out, exist_ok=True)
    for name, fn in builders.items():
        for theme in T:
            s = fn(theme)
            ET.fromstring(s.encode())
            p = os.path.join(out, f"{name}-{theme}.svg")
            open(p, "w").write(s)
            print(f"{p}  {len(s):>6} bytes")


if __name__ == "__main__":
    main()
