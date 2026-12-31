# /// script
# requires-python = ">=3.12"
# dependencies = ["fonttools", "uharfbuzz"]
# ///
"""Draws docs/architecture-overview.svg. Explained in architecture-overview.md.

    uv run docs/architecture-overview.py

Text is saved as shapes, not as text with a font: GitHub shows the file as an
image, where web fonts can't load. Colours and fonts are the app's own
(frontend/src/index.css). Orange always means "a person". Icons: docs/icons/.
"""

import re
import urllib.request
from pathlib import Path

import uharfbuzz as hb
from fontTools.pens.svgPathPen import SVGPathPen

HERE = Path(__file__).parent
CACHE = Path.home() / ".cache" / "arch-fonts"
GOOGLE_FONTS = "https://raw.githubusercontent.com/google/fonts/main/ofl/"

PAPER, SURFACE, SUNK = "#f5f3ee", "#fbfaf7", "#eeebe4"
RULE, RULE_STRONG = "#e4e0d7", "#cfc9bc"
INK, INK_2, INK_3 = "#1d1b18", "#4f4a42", "#6f695f"
PERSON, PERSON_DARK, PERSON_SOFT = "#c8461b", "#a93a15", "#f6e4da"
SENT, SENT_SOFT = "#56663f", "#e5e8da"
DATA = "#4c5a63"

FONTS = {  # name: (file, path on Google Fonts, weight)
    "title": ("SpaceGrotesk.ttf", "spacegrotesk/SpaceGrotesk%5Bwght%5D.ttf", 600),
    "body": ("IBMPlexSans.ttf", "ibmplexsans/IBMPlexSans%5Bwdth,wght%5D.ttf", 400),
    "bold": ("IBMPlexSans.ttf", "ibmplexsans/IBMPlexSans%5Bwdth,wght%5D.ttf", 600),
    "mono": ("IBMPlexMono.ttf", "ibmplexmono/IBMPlexMono-Regular.ttf", None),
}

out: list[str] = []
glyphs: dict[tuple[str, int], tuple[str, str]] = {}  # (font, glyph) -> (id, path)
fonts: dict[str, tuple[hb.Font, int]] = {}


def font(name: str) -> tuple[hb.Font, int]:
    if name not in fonts:
        file, url, weight = FONTS[name]
        path = CACHE / file
        if not path.exists():
            CACHE.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(GOOGLE_FONTS + url, path)
        face = hb.Face(hb.Blob.from_file_path(str(path)))
        f = hb.Font(face)
        if weight:
            f.set_variations({"wght": weight})
        fonts[name] = (f, face.upem)
    return fonts[name]


def shape(name: str, s: str) -> tuple[list[tuple[int, float]], float]:
    """Glyphs with their x position, and the total width, in font units."""
    buf = hb.Buffer()
    buf.add_str(s)
    buf.guess_segment_properties()
    hb.shape(font(name)[0], buf)
    x, placed = 0, []
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions, strict=True):
        placed.append((info.codepoint, x + pos.x_offset))
        x += pos.x_advance
    return placed, x


def width(s: str, size: float, name: str = "body") -> float:
    return shape(name, s)[1] * size / font(name)[1]


def text(x, y, s, size=14, name="body", fill=INK, anchor="start", max_width=None):
    f, upem = font(name)
    placed, total = shape(name, s)
    k = size / upem
    if max_width and total * k > max_width + 0.5:
        raise ValueError(f"{s!r} is {total * k:.0f} wide, only {max_width:.0f} fits")
    x -= {"start": 0, "middle": total * k / 2, "end": total * k}[anchor]
    uses = []
    for gid, gx in placed:
        if (name, gid) not in glyphs:
            pen = SVGPathPen(None, ntos=lambda v: f"{v:.0f}")
            f.draw_glyph_with_pen(gid, pen)
            glyphs[name, gid] = (f"g{len(glyphs)}", pen.getCommands())
        gid_, path = glyphs[name, gid]
        if path:
            uses.append(f'<use href="#{gid_}" x="{gx:.0f}"/>')
    out.append(
        f'<g fill="{fill}" transform="translate({x:.1f} {y:.1f}) scale({k:.5f} {-k:.5f})">'
        + "".join(uses) + "</g>"
    )


def lines(x, y, rows, size=14, leading=18, **kw):
    for i, row in enumerate(rows):
        text(x, y + i * leading, row, size, **kw)


def rect(x, y, w, h, fill=SURFACE, stroke=RULE_STRONG, r=8, sw=1.25):
    out.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{r}" fill="{fill}" '
        f'stroke="{stroke}" stroke-width="{sw}"/>'
    )


def icon(name, x, y, size, color=INK):
    svg = (HERE / "icons" / f"{name}.svg").read_text()
    box = re.search(r'viewBox="([^"]+)"', svg)[1]
    inner = re.sub(r"<title>.*?</title>", "", svg[svg.index(">") + 1 : svg.rindex("</svg>")])
    out.append(
        f'<svg x="{x}" y="{y}" width="{size}" height="{size}" viewBox="{box}" '
        f'fill="{color}">{inner}</svg>'
    )


def arrow(points, color=INK_2, sw=1.75, r=10, dash=None):
    """A line through the points with rounded corners and a head at the end."""
    (px, py), (ex, ey) = points[-2], points[-1]
    dx, dy = (ex > px) - (ex < px), (ey > py) - (ey < py)
    head = 8
    stop = (ex - dx * head, ey - dy * head)
    pts = [*points[:-1], stop]
    d = f"M{pts[0][0]} {pts[0][1]}"
    for a, b, c in zip(pts, pts[1:], pts[2:], strict=False):
        def toward(p, q):
            length = abs(q[0] - p[0]) + abs(q[1] - p[1])
            k = min(r, length / 2) / length
            return p[0] + (q[0] - p[0]) * k, p[1] + (q[1] - p[1]) * k
        i, o = toward(b, a), toward(b, c)
        d += f"L{i[0]:.1f} {i[1]:.1f}Q{b[0]} {b[1]} {o[0]:.1f} {o[1]:.1f}"
    d += f"L{stop[0]} {stop[1]}"
    extra = f' stroke-dasharray="{dash}"' if dash else ""
    out.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{sw}"{extra}/>')
    a, b = (ex - dx * 9 - dy * 5, ey - dy * 9 - dx * 5), (ex - dx * 9 + dy * 5, ey - dy * 9 + dx * 5)
    out.append(f'<path d="M{ex} {ey}L{a[0]} {a[1]}L{b[0]} {b[1]}Z" fill="{color}"/>')


def step(x, y, w, h, code, title, desc, ai=False, data=None):
    """One step of the agent. Dark = an AI model, light = plain code."""
    rect(x, y, w, h, fill=INK if ai else SURFACE, stroke=INK if ai else RULE_STRONG)
    inner = w - 26
    text(x + 13, y + 23, code, 12.5, "mono", "#b9b2a5" if ai else INK_3, max_width=inner)
    text(x + 13, y + 45, title, 17, "title", PAPER if ai else INK, max_width=inner)
    lines(x + 13, y + 67, desc, 14, 18, fill="#ddd7cb" if ai else INK_2, max_width=inner)
    if data:
        icon("database", x + 12, y + h - 26, 15, DATA)
        text(x + 31, y + h - 13.5, data, 13, fill=DATA, max_width=w - 40)


# ---------- layout ----------
W, H = 1000, 1030
L, R = 28, 972  # outer edges
PANEL_R = 760  # right edge of the agent panel
PX, PW = 796, R - 796  # the person column
COLS = [48 + i * 180 for i in range(4)]
CW = 152

rect(0.75, 0.75, W - 1.5, H - 1.5, fill=PAPER, stroke=RULE, r=16, sw=1.5)

# ---------- 1. the message comes in ----------
Y = 28
rect(L, Y, 264, 124, r=12, stroke=RULE_STRONG)
text(L + 18, Y + 30, "A customer writes", 17, "title")
for i, (name, label) in enumerate(
    [("chat", "Web chat"), ("whatsapp", "WhatsApp"), ("gmail", "Email"), ("mic", "Voice")]
):
    cx = L + 40 + i * 63
    icon(name, cx - 13, Y + 52, 26, INK)
    text(cx, Y + 101, label, 12, fill=INK_2, anchor="middle")

arrow([(L + 264, Y + 62), (328, Y + 62)])
rect(328, Y, PANEL_R - 328, 124, r=12)
text(346, Y + 30, "The API saves it first", 17, "title")
text(PANEL_R - 18, Y + 30, "no AI here", 13.5, fill=INK_3, anchor="end")
for i, rows in enumerate(
    [("Save the", "raw message"), ("Drop", "duplicates"), ("Find the", "customer"),
     ("Hide personal", "details")]
):
    x = 346 + i * 101
    out.append(f'<path d="M{x} {Y + 54}h85" stroke="{INK}" stroke-width="2"/>')
    lines(x, Y + 78, rows, 14, 18, fill=INK_2, max_width=94)

arrow([(PANEL_R, Y + 62), (PX, Y + 62)])
rect(PX, Y, PW, 124, r=12)
text(PX + 16, Y + 30, "Queue", 17, "title")
icon("redis", R - 46, Y + 14, 28)
lines(PX + 16, Y + 78, ["Redis + arq,", "one job per message"], 14, 18, fill=INK_2, max_width=PW - 30)

# ---------- 2. the agent ----------
AY = 196
ROW1, ROW2, ROW3 = AY + 96, AY + 280, AY + 504
H1, H2, H3 = 124, 160, 124
AGENT_H = ROW3 + H3 + 52 - AY
arrow([(PX + PW / 2, Y + 124), (PX + PW / 2, Y + 146), (COLS[0] + 76, Y + 146), (COLS[0] + 76, AY)])
rect(L, AY, PANEL_R - L, AGENT_H, fill=SUNK, stroke=RULE_STRONG, r=12)
text(48, AY + 33, "One agent for every channel", 20, "title")
text(48, AY + 55, "LangGraph, run by a separate worker", 14, fill=INK_2)
for x, fill, stroke, label in (
    (478, INK, INK, "uses an AI model"), (628, SURFACE, INK_3, "plain code"),
):
    rect(x, AY + 21, 14, 14, fill=fill, stroke=stroke, r=3)
    text(x + 21, AY + 33, label, 14, fill=INK_2)

x1, x2, x3, x4 = COLS
mid1, mid2, mid3 = ROW1 + H1 / 2, ROW2 + H2 / 2, ROW3 + H3 / 2

# ---------- 3. the person column, drawn first so the lines end on top ----------
rect(PX, AY, PW, AGENT_H, fill=PERSON_SOFT, stroke=PERSON, r=12, sw=1.5)
icon("headset", PX + 14, AY + 16, 26, PERSON_DARK)
text(PX + 48, AY + 35, "A person", 20, "title", PERSON_DARK)

# row 1
step(x1, ROW1, CW, H1, "prepare", "Load", ["the ticket and", "recent messages"], data="tickets")
step(x2, ROW1, CW, H1, "classify", "Understand", ["what does the", "customer want?"], ai=True)
step(x3, ROW1, CW, H1, "hard_route", "Safety check", ["person needed?", "Unclear? Ask one", "question first."])
step(x4, ROW1, CW, H1, "supervisor", "Pick", ["1 or 2 specialists", "from a fixed table"])
for a, b in ((x1, x2), (x2, x3), (x3, x4)):
    arrow([(a + CW, mid1), (b, mid1)])

# row 2
wrap = ROW1 + H1 + 20
arrow([(x4 + 76, ROW1 + H1), (x4 + 76, wrap), (x1 + 76, wrap), (x1 + 76, ROW2)])
step(x1, ROW2, CW, H2, "retrieve", "Search help", ["by meaning and", "by keyword, then", "rerank"], data="help articles")
rect(x2, ROW2, CW, H2, fill=INK, stroke=INK)
text(x2 + 13, ROW2 + 23, "specialist", 12.5, "mono", "#b9b2a5")
text(x2 + 13, ROW2 + 45, "Propose", 17, "title", PAPER)
for i, name in enumerate(("Orders", "Delivery", "Payments")):
    rect(x2 + 12, ROW2 + 58 + i * 23, CW - 24, 19, fill="#37332d", stroke="#5b554b", r=4, sw=1)
    text(x2 + 21, ROW2 + 72 + i * 23, name, 13, "bold", PAPER)
text(x2 + 13, ROW2 + H2 - 12, "side by side", 13, fill="#ddd7cb")
step(x3, ROW2, CW, H2, "reconcile", "Settle", ["disagreements,", "with a rule table"])
step(x4, ROW2, CW, H2, "commit", "Act", ["if authorize()", "allows it, on", "fresh data"], data="orders, refunds")
for a, b in ((x1, x2), (x2, x3), (x3, x4)):
    arrow([(a + CW, mid2), (b, mid2)])

# row 3
wrap = ROW2 + H2 + 20
arrow([(x4 + 76, ROW2 + H2), (x4 + 76, wrap), (x1 + 76, wrap), (x1 + 76, ROW3)])
step(x1, ROW3, CW, H3, "answer", "Write", ["the reply, only", "from what was", "found"], ai=True)
step(x2, ROW3, CW, H3, "verify", "Fact-check", ["is every claim", "backed by the", "data?"], ai=True)
w = x4 + CW - x3
rect(x3, ROW3, w, H3, fill=SENT_SOFT, stroke=SENT, sw=1.5)
text(x3 + 16, ROW3 + 23, "respond", 12.5, "mono", SENT)
text(x3 + 16, ROW3 + 45, "Send the reply", 17, "title")
text(x3 + 16, ROW3 + 67, "saved first, then sent on the same channel", 14, fill=INK_2, max_width=w - 26)
for i, name in enumerate(("chat", "whatsapp", "gmail", "mic")):
    icon(name, x3 + 16 + i * 34, ROW3 + 84, 22, SENT)
arrow([(x1 + CW, mid3), (x2, mid3)])
arrow([(x2 + CW, mid3), (x3, mid3)], color=SENT, sw=2.25)

# fact-check fails: back to writing
loop = ROW3 + H3 + 16
arrow([(x2 + 40, ROW3 + H3), (x2 + 40, loop), (x1 + 112, loop), (x1 + 112, ROW3 + H3)])

# ---------- to and from the person ----------
e1, e2, e3, e4 = ROW1 - 18, ROW2 - 20, mid2, ROW3 - 20
e5 = ROW3 + H3 + 34
arrow([(x3 + 76, ROW1), (x3 + 76, e1), (PX, e1)], color=PERSON, sw=2)
arrow([(x3 + 76, ROW2), (x3 + 76, e2), (PX, e2)], color=PERSON, sw=2)
arrow([(x4 + CW, e3), (PX, e3)], color=PERSON, sw=2)
arrow([(x2 + 76, ROW3), (x2 + 76, e4), (PX, e4)], color=PERSON, sw=2)
arrow([(PX, e5), (x1 + 40, e5), (x1 + 40, ROW3 + H3)], color=PERSON, sw=2)
text(x2 + 90, loop + 5, "rewrite, 2 tries at most", 13, fill=INK_2)

tx, tw = PX + 16, PW - 28
for y, title, rows in (
    (e1, "Takes over", ["when asked for, or for", "legal threats, distress,", "danger, stolen accounts"]),
    (e2, "No rule fits", ["the specialists disagree"]),
    (e3, "Approves refunds", ["over the AI's limit,", "in one click"]),
    (e4, "Reply not backed up", ["after two rewrites"]),
    (e5 - 38, "Hands it back", ["with a note, and the AI", "carries on"]),
):
    text(tx, y + 5, title, 15, "bold", PERSON_DARK, max_width=tw)
    lines(tx, y + 24, rows, 13.5, 17, fill=INK_2, max_width=tw)
y = e4 + 58
out.append(f'<path d="M{tx} {y}h{tw - 4}" stroke="{PERSON}" stroke-opacity=".35"/>')
lines(tx, y + 20, ["Every handoff comes", "with a summary and a", "suggested reply"], 13.5, 17,
      fill=INK_2, max_width=tw)

# ---------- 4. the database, and MCP ----------
DY = AY + AGENT_H + 34
DH = H - 28 - DY
arrow([(394, AY + AGENT_H), (394, DY)], color=DATA)
text(406, DY - 12, "every run, step and tool call is saved", 13, fill=DATA)
rect(L, DY, PANEL_R - L, DH, r=12)
icon("postgres", 46, DY + 16, 34)
lines(90, DY + 30, ["PostgreSQL 18", "+ pgvector"], 15, 19, name="title")
for x, title, rows in (
    (228, "Tickets", ["messages,", "customers"]),
    (352, "Help articles", ["vectors and", "full text"]),
    (482, "Shop data", ["orders, parcels,", "payments"]),
    (618, "Run record", ["why the AI did", "what it did"]),
):
    out.append(f'<path d="M{x - 14} {DY + 18}v{DH - 36}" stroke="{RULE_STRONG}"/>')
    text(x, DY + 31, title, 15, "bold")
    lines(x, DY + 52, rows, 14, 18, fill=INK_2)

arrow([(PX, DY + DH / 2), (PANEL_R, DY + DH / 2)], color=DATA)
rect(PX, DY, PW, DH, r=12)
icon("plugs", R - 40, DY + 14, 24, DATA)
text(PX + 16, DY + 31, "MCP server", 15, "bold")
lines(PX + 16, DY + 52, ["lookups only, for", "one customer"], 14, 18, fill=INK_2, max_width=tw)

defs = "".join(f'<path id="{i}" d="{d}"/>' for i, d in glyphs.values() if d)
(HERE / "architecture-overview.svg").write_text(
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
    'role="img" aria-labelledby="t"><title id="t">How a support message gets answered</title>'
    f"<defs>{defs}</defs>" + "\n".join(out) + "</svg>\n"
)
