"""Draw a user-journey flowchart as SVG from a layout file.

usage: python flowkit.py <layout.json> <out.svg>

Layout file (example.json beside this script shows every field):
  title, subtitle    text at the top of the chart
  lanes_from_col     first column the lane bands cover (default 0)
  lanes[]            {title, rows: [first, last]}   one lane per journey
  nodes[]            {id, kind, col, row, label, uac, existing, q, note}
      kind   human | system | decision | outcome | stop | question
      uac    list of UAC labels as written in the requirement.
             Needed on every node except kind "question" and an existing step.
      existing  where the step was found, for a step the product has today that
             no UAC states. Takes the place of uac. Only on kind human or system.
      q      list of question numbers flagged on the node.
             Needed on kind "question" (a branch whose outcome no UAC states).
      note   one or two short lines of detail under the node (string or list)
  edges[]            {from, to, label, bend, via}
      bend   "near" or "far": where an elbow turns, when the default crosses a node
      via    grid points [[col, row], ...] for a hand-routed line; fractions allowed

Nodes sit on a grid: col counts from the left, row from the top, both from 0.
Errors stop the run and nothing is written. Warnings are layout problems to fix.
"""
import html
import json
import sys

FONT = "Segoe UI, Arial, sans-serif"
MONO = "Consolas, 'Courier New', monospace"
X0, CW, BW, BH, DH = 40, 260, 200, 44, 84
RH, LANE_HEAD, TOP = 150, 44, 132
GAP = CW - BW
CHANNEL = 58
INK, LINE, GREY = "#1F2933", "#4B5563", "#5B6570"
PURPLE, ORANGE = "#6D28D9", "#E8590C"
STYLE = {
    "human": ("#DCEBFF", "#2F6FDE", 6),
    "system": ("#F1F3F5", "#7B848E", 6),
    "outcome": ("#DFF3E4", "#2E8B57", 22),
    "stop": ("#FDE7E7", "#C94A4A", 22),
    "question": ("#FFF4EC", ORANGE, 22),
}
KINDS = set(STYLE) | {"decision"}
ENDS = {"outcome", "stop", "question"}

errors, warnings = [], []
bg, lines, shapes, top = [], [], [], []


def esc(s):
    return html.escape(str(s), quote=False)


def text(layer, x, y, s, size=13, anchor="middle", weight="400", fill=INK, family=FONT, halo=False):
    extra = ' stroke="#FFFFFF" stroke-width="4" paint-order="stroke" stroke-linejoin="round"' if halo else ""
    layer.append(
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
        f'text-anchor="{anchor}" fill="{fill}"{extra}>{esc(s)}</text>'
    )


def badge(layer, x, y, scale=1.0):
    layer.append(
        f'<g transform="translate({x:.1f},{y:.1f}) scale({scale})"><circle r="10" fill="#2F6FDE"/>'
        '<circle cx="0" cy="-3" r="3.2" fill="#FFFFFF"/>'
        '<path d="M -5.5 6.5 A 5.5 5 0 0 1 5.5 6.5 Z" fill="#FFFFFF"/></g>'
    )


def chip_w(label):
    return len(label) * 5.7 + 14


def chip(layer, x, yc, label, fill=PURPLE):
    w = chip_w(label)
    layer.append(f'<rect x="{x:.1f}" y="{yc - 8:.1f}" width="{w:.1f}" height="16" rx="8" fill="{fill}"/>')
    text(layer, x + w / 2, yc + 3.5, label, size=10, weight="700", fill="#FFFFFF")
    return w


def uac_text(labels):
    """'UAC 1.2', 'UAC 1.10' -> 'UAC 1.2 · 1.10'. Labels with no shared first word are joined as written."""
    words = [str(u).split(" ", 1) for u in labels]
    if len(words) > 1 and all(len(w) == 2 and w[0] == words[0][0] for w in words):
        return words[0][0] + " " + " · ".join(w[1] for w in words)
    return " · ".join(str(u) for u in labels)


# ---------- read and check the layout ----------
if len(sys.argv) != 3:
    sys.exit(__doc__)
src, out = sys.argv[1], sys.argv[2]
with open(src, encoding="utf-8") as f:
    spec = json.load(f)

N, cell = {}, {}
for n in spec.get("nodes", []):
    nid = n.get("id")
    missing = [k for k in ("id", "kind", "col", "row") if k not in n]
    if missing:
        errors.append(f"node {nid!r}: missing {', '.join(missing)}")
        continue
    if nid in N:
        errors.append(f"node id used twice: {nid}")
        continue
    if n["kind"] not in KINDS:
        errors.append(f"node {nid}: unknown kind {n['kind']!r}")
        continue
    if n["kind"] == "question":
        if not n.get("q"):
            errors.append(f"node {nid}: a question end needs its question number in q")
        n.setdefault("label", "Outcome not stated")
    else:
        if n.get("existing"):
            if n.get("uac"):
                errors.append(f"node {nid}: has both uac and existing. A step a UAC states is not an existing step")
            if n["kind"] not in ("human", "system"):
                errors.append(f"node {nid}: an existing step is a user action or a system response")
        elif not n.get("uac"):
            errors.append(f"node {nid}: no UAC. Draw only steps a UAC states")
        if not n.get("label"):
            errors.append(f"node {nid}: no label")
    key = (n["col"], n["row"])
    if key in cell:
        errors.append(f"nodes {cell[key]} and {nid} share column {key[0]}, row {key[1]}")
    cell[key] = nid
    N[nid] = n

E = []
for e in spec.get("edges", []):
    if e.get("from") not in N or e.get("to") not in N:
        errors.append(f"edge {e.get('from')} -> {e.get('to')}: unknown node id")
    else:
        E.append(e)

if not N:
    errors.append("no nodes")
if errors:
    print("ERRORS, nothing written:")
    for m in errors:
        print("  -", m)
    sys.exit(1)

# ---------- grid ----------
ncols = max(n["col"] for n in N.values()) + 1
nrows = max(n["row"] for n in N.values()) + 1
lanes = spec.get("lanes", [])
lane_first = {ln["rows"][0] for ln in lanes}
row_y, y = [], TOP
for r in range(nrows):
    if r in lane_first:
        y += LANE_HEAD
    row_y.append(y + RH / 2)
    y += RH
W = max(X0 + ncols * CW + 10, 1340)
H = int(y + 30)

for n in N.values():
    n["cx"] = X0 + n["col"] * CW + BW / 2
    n["cy"] = row_y[n["row"]]
    n["hw"] = BW / 2
    n["hh"] = DH / 2 if n["kind"] == "decision" else BH / 2


def right(n):
    return (n["cx"] + n["hw"], n["cy"])


def left(n):
    return (n["cx"] - n["hw"], n["cy"])


def top_of(n):
    return (n["cx"], n["cy"] - n["hh"])


def bottom(n):
    return (n["cx"], n["cy"] + n["hh"])


def grid_point(c, r):
    lo = min(int(r), nrows - 1)
    hi = min(lo + 1, nrows - 1)
    return (X0 + c * CW + BW / 2, row_y[lo] + (row_y[hi] - row_y[lo]) * (r - lo))


def blocked(cells, e):
    hit = [cell[c] for c in cells if c in cell and cell[c] not in (e["from"], e["to"])]
    return hit


def port(n, toward):
    dx, dy = toward[0] - n["cx"], toward[1] - n["cy"]
    if abs(dx) * n["hh"] >= abs(dy) * n["hw"]:
        return right(n) if dx >= 0 else left(n)
    return bottom(n) if dy >= 0 else top_of(n)


def route(e):
    a, b = N[e["from"]], N[e["to"]]
    ac, ar, bc, br = a["col"], a["row"], b["col"], b["row"]
    name = f"edge {e['from']} -> {e['to']}"
    rows_between = range(min(ar, br) + 1, max(ar, br))
    if e.get("via"):
        mid = [grid_point(c, r) for c, r in e["via"]]
        return [port(a, mid[0])] + mid + [port(b, mid[-1])]
    if bc > ac and ar == br:
        hit = blocked([(c, ar) for c in range(ac + 1, bc)], e)
        if hit:
            warnings.append(f"{name}: line passes through {', '.join(hit)}")
        return [right(a), left(b)]
    if bc > ac and a["kind"] == "decision" and not e.get("bend"):
        hit = blocked([(ac, r) for r in rows_between] + [(c, br) for c in range(ac, bc)], e)
        if hit:
            warnings.append(f"{name}: line passes through {', '.join(hit)}")
        start = bottom(a) if br > ar else top_of(a)
        return [start, (a["cx"], b["cy"]), left(b)]
    if bc > ac:
        far_hit = blocked([(c, ar) for c in range(ac + 1, bc)], e)
        near_hit = blocked([(c, br) for c in range(ac + 1, bc)], e)
        bend = e.get("bend") or ("far" if not far_hit else "near" if not near_hit else "far")
        hit = far_hit if bend == "far" else near_hit
        if hit:
            warnings.append(f"{name}: line passes through {', '.join(hit)}. Move a node, set bend, or use via")
        xm = left(b)[0] - GAP / 2 if bend == "far" else right(a)[0] + GAP / 2
        return [right(a), (xm, a["cy"]), (xm, b["cy"]), left(b)]
    if bc == ac and ar != br:
        hit = blocked([(ac, r) for r in rows_between], e)
        if hit:
            warnings.append(f"{name}: line passes through {', '.join(hit)}")
        return [bottom(a), top_of(b)] if br > ar else [top_of(a), bottom(b)]
    if bc == ac:
        warnings.append(f"{name}: a node cannot link to itself")
        return [right(a), right(a)]
    # the target is to the left: loop back through the channel above the target's row
    ych = b["cy"] - CHANNEL
    if ar >= br:
        hit = blocked([(ac, r) for r in range(br, ar)], e)
        start = top_of(a)
    else:
        hit = blocked([(ac, r) for r in range(ar + 1, br)], e)
        start = bottom(a)
    if hit:
        warnings.append(f"{name}: loop passes through {', '.join(hit)}. Use via")
    return [start, (a["cx"], ych), (b["cx"], ych), top_of(b)]


def label_at(pts):
    (x0, y0), (x1, y1) = pts[0], pts[1]
    if len(pts) > 2 and abs(y1 - y0) < 60 and abs(pts[2][0] - x1) > 120:
        # a short rise into a long channel (a loop back): label the channel
        return (x1 + pts[2][0]) / 2, y1 - 7, "middle"
    if abs(x1 - x0) >= abs(y1 - y0):
        step = min(GAP / 2, abs(x1 - x0) / 2) * (1 if x1 >= x0 else -1)
        return x0 + step, y0 - 7, "middle"
    return x0 + 8, y0 + (18 if y1 > y0 else -10), "start"


# ---------- header and legend ----------
text(bg, X0, 46, spec.get("title", "User journeys"), size=24, anchor="start", weight="700")
if spec.get("subtitle"):
    text(bg, X0, 72, spec["subtitle"], size=13, anchor="start", fill="#52606D")

lx, ly = X0, 104
for kind, label in (("human", "User action"), ("system", "System response"), ("decision", "Decision"),
                    ("outcome", "Outcome"), ("stop", "Not accepted")):
    if kind == "decision":
        bg.append(f'<polygon points="{lx},{ly} {lx + 23},{ly - 13} {lx + 46},{ly} {lx + 23},{ly + 13}" '
                  'fill="#FFF3CF" stroke="#C6951A" stroke-width="1.5"/>')
    else:
        fill, stroke, rx = STYLE[kind]
        bg.append(f'<rect x="{lx}" y="{ly - 12}" width="46" height="24" rx="{min(rx, 12)}" fill="{fill}" '
                  f'stroke="{stroke}" stroke-width="1.5"/>')
        if kind == "human":
            badge(bg, lx + 13, ly, 0.8)
    text(bg, lx + 54, ly + 4.5, label, size=12, anchor="start", fill="#374151")
    lx = round(lx + 54 + len(label) * 6.6 + 26)
lx = round(lx + chip(bg, lx, ly, "UAC 1.2") + 8)
text(bg, lx, ly + 4.5, "UAC that states the step", size=12, anchor="start", fill="#374151")
lx = round(lx + 24 * 6.6 + 26)
lx = round(lx + chip(bg, lx, ly, "Q1", ORANGE) + 8)
text(bg, lx, ly + 4.5, "Open question", size=12, anchor="start", fill="#374151")
if any(n.get("existing") for n in N.values()):
    lx = round(lx + 13 * 6.6 + 26)
    lx = round(lx + chip(bg, lx, ly, "Existing", GREY) + 8)
    text(bg, lx, ly + 4.5, "In the product today, no UAC", size=12, anchor="start", fill="#374151")
    W = max(W, round(lx + 28 * 6.6 + 30))

# ---------- lanes ----------
band_x = X0 + spec.get("lanes_from_col", 0) * CW - 16
for i, ln in enumerate(lanes):
    first, last = ln["rows"][0], ln["rows"][-1]
    y0 = row_y[first] - RH / 2 - LANE_HEAD + 6
    y1 = row_y[last] + RH / 2 - 4
    fill, stroke = (("#F8FAFF", "#C5D6F5"), ("#F8FCF9", "#C4E3CE"))[i % 2]
    bg.append(f'<rect x="{band_x}" y="{y0:.1f}" width="{W - 20 - band_x}" height="{y1 - y0:.1f}" rx="10" '
              f'fill="{fill}" stroke="{stroke}" stroke-width="1.2"/>')
    bg.append(f'<circle cx="{band_x + 25}" cy="{y0 + 18:.1f}" r="10" fill="#374151"/>')
    text(bg, band_x + 25, y0 + 22, i + 1, size=11, weight="700", fill="#FFFFFF")
    text(bg, band_x + 42, y0 + 22.5, ln.get("title", ""), size=13, anchor="start", weight="700", fill="#374151")

# ---------- nodes ----------
for nid, n in N.items():
    cx, cy, kind = n["cx"], n["cy"], n["kind"]
    label = n["label"]
    room = BW - 16
    if kind == "decision":
        shapes.append(
            f'<polygon points="{cx - BW / 2},{cy} {cx},{cy - DH / 2} {cx + BW / 2},{cy} {cx},{cy + DH / 2}" '
            'fill="#FFF3CF" stroke="#C6951A" stroke-width="1.5"/>'
        )
        text(shapes, cx, cy + 4.5, label)
        room = BW - 56
    else:
        fill, stroke, rx = STYLE[kind]
        dash = ' stroke-dasharray="5 4"' if kind == "question" or n.get("existing") else ""
        shapes.append(
            f'<rect x="{cx - BW / 2}" y="{cy - BH / 2}" width="{BW}" height="{BH}" rx="{rx}" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="1.5"{dash}/>'
        )
        if kind == "human":
            badge(shapes, cx - BW / 2 + 18, cy)
            text(shapes, cx + 11, cy + 4.5, label)
            room = BW - 46
        elif kind == "question":
            label = "Q" + ", Q".join(str(q) for q in n["q"]) + "  " + label
            text(shapes, cx, cy + 4.5, label, fill="#9A3B05", weight="600")
        else:
            text(shapes, cx, cy + 4.5, label)
    if len(label) * 6.5 > room:
        warnings.append(f"node {nid}: label is too long for the shape ({len(label)} characters)")

    note = n.get("note")
    for i, detail in enumerate([note] if isinstance(note, str) else (note or [])):
        text(shapes, cx, cy + n["hh"] + 15 + i * 14, detail, size=11, fill=GREY, family=MONO)
        if len(detail) * 6.1 > CW - 8:
            warnings.append(f"node {nid}: note is too long ({len(detail)} characters)")

    if kind != "question":
        u = "Existing" if n.get("existing") else uac_text(n["uac"])
        if kind == "decision":
            chip(top, cx - 30 - chip_w(u), cy - 30, u)
            limit = 120
        else:
            chip(top, cx - BW / 2 + 6, cy - BH / 2, u, GREY if n.get("existing") else PURPLE)
            limit = BW - 12 - 34 * len(n.get("q", []))
        if chip_w(u) > limit:
            warnings.append(f"node {nid}: UAC tag is too wide ({u})")
        fx = cx + 30 if kind == "decision" else cx + BW / 2 - 6
        fy = cy - 30 if kind == "decision" else cy - BH / 2
        flags = n.get("q", [])
        for q in flags if kind == "decision" else reversed(flags):
            w = chip_w(f"Q{q}")
            if kind == "decision":
                chip(top, fx, fy, f"Q{q}", ORANGE)
                fx += w + 4
            else:
                fx -= w
                chip(top, fx, fy, f"Q{q}", ORANGE)
                fx -= 4

# ---------- edges ----------
outgoing = {nid: [] for nid in N}
incoming = {nid: 0 for nid in N}
for e in E:
    outgoing[e["from"]].append(e)
    incoming[e["to"]] += 1
    pts = route(e)
    d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    lines.append(f'<polyline points="{d}" fill="none" stroke="{LINE}" stroke-width="1.6" marker-end="url(#arr)"/>')
    if e.get("label"):
        x, y, anchor = label_at(pts)
        text(top, x, y, e["label"], size=12, anchor=anchor, weight="600", fill="#374151", halo=True)

starts = [nid for nid, c in incoming.items() if c == 0]
if len(starts) != 1:
    warnings.append(f"every journey should start from one first point; nodes with no line in: {', '.join(starts)}")
for nid, n in N.items():
    outs = outgoing[nid]
    if n["kind"] == "decision" and (len(outs) < 2 or any(not e.get("label") for e in outs)):
        warnings.append(f"decision {nid}: needs two or more branches, each with a label")
    if n["kind"] not in ENDS and not outs:
        warnings.append(f"node {nid}: the flow stops here without an outcome")

svg = [
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">',
    '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="8" markerHeight="8" '
    f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 Z" fill="{LINE}"/></marker></defs>',
    f'<rect width="{W}" height="{H}" fill="#FFFFFF"/>',
]
svg += bg + lines + shapes + top + ["</svg>"]
with open(out, "w", encoding="utf-8", newline="\n") as f:
    f.write("\n".join(svg))

steps = sum(1 for n in N.values() if n["kind"] != "question")
existing = sum(1 for n in N.values() if n.get("existing"))
print(f"written {out}: {steps} steps{f' ({existing} existing)' if existing else ''}, {len(E)} lines, {W}x{H}")
if warnings:
    print("WARNINGS, fix before using the chart:")
    for m in warnings:
        print("  -", m)
