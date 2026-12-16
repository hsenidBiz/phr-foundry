"""Draw a test design mind map as SVG from a test case file.

usage: python mindkit.py <test-cases.json> <out.svg> [<out.md> [<cases.md>]]

With <out.md>, also write a page that shows the map and, below it, each
test design technique with the test cases that came from it.
With <cases.md>, also write every test case in full: test scenario,
preconditions, and each step with its expected result.

Test case file (example.json beside this script shows every field):
  title, subtitle    text at the top of the map
  root               name at the centre of the map
  uacs               every UAC label in the requirement. A UAC with no test case is reported.
  techniques[]       {name, gives}: the test design techniques, in the order to list them.
                     "gives" explains the technique in plain words, for a reader new to testing.
  topics[]           middle nodes: {label, uac, children[] or cases[], design[]}
      label      short name of a functional layer or a test scenario
      uac        UAC labels shown on the branch that leads to this node.
                 They cover every test case after the branch.
      children   more middle nodes
      design     on a test scenario, one entry for each technique its test cases use:
                 {technique, how, why}
          how        how the technique was applied here to get the test cases
          why        why this technique fits this test scenario best
      cases      {id, type, priority, tags, title, technique, uac, ado, scenario, preconditions, steps,
                 refs, note}
          title      "Verify" and what the test case shows, in about 60 characters. Written in
                     the test case box. On the test cases page the Feature and the functional
                     layer of the test case go before it: Feature | Functional layer | Verify ...
          type       positive | negative | edge, written on the branch
          priority   1 | 2 | 3, written in the test case box as P1, P2 or P3
          tags       "functional", "smoke" and "regression" when they apply, and "To Be Automated"
                     unless the test case cannot be automated. Drawn to the right of the test case.
                     One more tag for each UAC of the test case, such as "RTM/UAC 1.2", is made
                     here and is not written in tags. It is not drawn: the UACs are on the branches.
          technique  name of the technique the case came from. Not drawn on the map.
          uac        UAC labels shown on the branch that leads to this test case
          ado        the test case ID in Azure DevOps, once the case is written there
          scenario       one sentence: what the test case shows
          preconditions  what must be true before step 1, beyond common_preconditions
          steps          {do, expect}: one action and its expected result
          refs           where the steps and results come from, beyond the UACs. A test case
                         that covers an edge case of the test analysis names its label here.
          note           a conflict between sources, or a limit of the case. A test case that
                         cannot be automated ends its note with "Not automated." and the reason.
  module, feature         the Module and the Feature the test cases belong to, as the user gave
                          them. Written at the top of the design page.
  feature_slug            the feature in two or three lower case words joined with hyphens, such as
                          document-upload. A tag of every test case, as is the Module.
                          The tags of every test case are not drawn on the map.
  common_preconditions[]  preconditions of every test case
  sources[]             {name, what}: the sources named in refs, such as Solution, Code,
                          Knowledge and Edge case. Written as a table on the test cases page.
  documents[]             {source, file, version}: every input of the run.
                          source   Requirement | Solution design | Test analysis | Code | Knowledge
                          file     the file, the code folder, or the name of the knowledge source
                          version  the version the document states. For the test analysis, the
                                   date of its last run. For the code, its branch and commit.
                          Written as a table in the opening section of the design page.
  deviations[]            deviations from the input check that the user accepted for this run,
                          one sentence each (optional). Listed under the documents table.
  changes[]               {date, what}: one row per update run, oldest first (optional).
                          Written as a change history under the techniques table.

Errors stop the run and nothing is written. Warnings are problems to fix.
"""
import html
import json
import os
import re
import sys

FONT = "Segoe UI, Arial, sans-serif"
MONO = "Consolas, 'Courier New', monospace"
INK, LINE, GREY = "#1F2933", "#4B5563", "#5B6570"
PURPLE = "#6D28D9"
LAYER = ("#DCEBFF", "#2F6FDE")
SCENARIO = ("#F1F3F5", "#7B848E")
TYPES = {
    "positive": ("#DFF3E4", "#2E8B57"),
    "negative": ("#FDE7E7", "#C94A4A"),
    "edge": ("#FFF3CF", "#C6951A"),
}
X0, TOP = 30, 168
ROOT_W, ROOT_H = 150, 56
LAYER_W, LAYER_H = 170, 44
SCEN_W, SCEN_H = 190, 40
LEAF_W, LEAF_H, PITCH = 560, 22, 28
MID_GAP, LEAF_GAP, STUB = 130, 190, 16
ID_W, ADO_W, PRIO_W = 46, 78, 26
PRIORITIES = (1, 2, 3)
TAGS = ("functional", "smoke", "regression", "To Be Automated")
TAG_GAP, TAG_SEP = 12, 5
RTM = "RTM/"
NOT_AUTOMATED = "Not automated."
SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*$")
SHOULD = re.compile(r"\bshould\b", re.IGNORECASE)
TITLE_MAX = 255  # the longest title Azure DevOps takes

errors, warnings = [], []
lines, shapes, top = [], [], []


def esc(s):
    return html.escape(str(s), quote=False)


def text(layer, x, y, s, size=13, anchor="middle", weight="400", fill=INK, family=FONT, halo=False):
    extra = ' stroke="#FFFFFF" stroke-width="4" paint-order="stroke" stroke-linejoin="round"' if halo else ""
    layer.append(
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
        f'text-anchor="{anchor}" fill="{fill}"{extra}>{esc(s)}</text>'
    )


def chip_w(label):
    return len(label) * 5.7 + 14


def chip(layer, x, yc, label, fill=PURPLE):
    w = chip_w(label)
    layer.append(f'<rect x="{x:.1f}" y="{yc - 8:.1f}" width="{w:.1f}" height="16" rx="8" fill="{fill}" '
                 'stroke="#FFFFFF" stroke-width="2"/>')
    text(layer, x + w / 2, yc + 3.5, label, size=10, weight="700", fill="#FFFFFF")
    return w


def uac_text(labels):
    """'UAC 1.2', 'UAC 1.10' -> 'UAC 1.2 · 1.10'. Labels with no shared first word are joined as written."""
    words = [str(u).split(" ", 1) for u in labels]
    if len(words) > 1 and all(len(w) == 2 and w[0] == words[0][0] for w in words):
        return words[0][0] + " " + " · ".join(w[1] for w in words)
    return " · ".join(str(u) for u in labels)


def priority_tag(layer, x, yc, priority):
    """P1 is solid, P2 and P3 are outlined, all in the ink colour."""
    solid = priority == 1
    layer.append(f'<rect x="{x:.1f}" y="{yc - 8:.1f}" width="{PRIO_W}" height="16" rx="4" '
                 f'fill="{INK if solid else "#FFFFFF"}" stroke="{INK}" stroke-width="1"/>')
    text(layer, x + PRIO_W / 2, yc + 3.5, f"P{priority}", size=10, weight="700",
         fill="#FFFFFF" if solid else INK, family=MONO)


def tag_w(label):
    return len(label) * 5.5 + 14


def tag_mark(layer, x, yc, label):
    """A tag of the test case: an outlined pill in grey, so it stays behind the kind and the UAC colours."""
    w = tag_w(label)
    layer.append(f'<rect x="{x:.1f}" y="{yc - 8:.1f}" width="{w:.1f}" height="16" rx="8" fill="#FFFFFF" '
                 f'stroke="{GREY}" stroke-width="1"/>')
    text(layer, x + w / 2, yc + 3.5, label, size=10, weight="600", fill=GREY)
    return w


def ado_tag(layer, x, yc, ado):
    if ado:
        layer.append(f'<rect x="{x:.1f}" y="{yc - 8:.1f}" width="{ADO_W}" height="16" rx="4" fill="{INK}"/>')
        text(layer, x + ADO_W / 2, yc + 3.5, f"ADO {ado}", size=10, weight="700", fill="#FFFFFF", family=MONO)
    else:
        layer.append(f'<rect x="{x:.1f}" y="{yc - 8:.1f}" width="{ADO_W}" height="16" rx="4" fill="#FFFFFF" '
                     'stroke="#9AA5B1" stroke-width="1" stroke-dasharray="3 3"/>')
        text(layer, x + ADO_W / 2, yc + 3.5, "ADO ID", size=10, fill="#7B8794", family=MONO)


# ---------- read and check the test cases ----------
if len(sys.argv) not in (3, 4, 5):
    sys.exit(__doc__)
src, out = sys.argv[1], sys.argv[2]
out_md = sys.argv[3] if len(sys.argv) >= 4 else None
out_cases = sys.argv[4] if len(sys.argv) == 5 else None
with open(src, encoding="utf-8") as f:
    spec = json.load(f)

seen_ids, covered, counts = set(), set(), {t: 0 for t in TYPES}
by_priority = {p: [] for p in PRIORITIES}  # priority -> test case ids, in the order of the file
by_tag = {t: [] for t in TAGS}
by_uac = {u: [] for u in spec.get("uacs", [])}  # UAC -> test case ids, for the traceability table
left_out = []  # (test case id, title, reason) of each test case that is not to be automated
max_depth = 0
technique_names = [t.get("name") for t in spec.get("techniques", [])]
derived = []  # (technique, scenario key, scenario name, test case id), in the order of the file
design_of = {}  # scenario key -> {technique: {how, why}}


def full_title(c):
    """Feature | Functional layer | Verify ... The layer is the first node on the way to the test case."""
    return " | ".join(str(p).strip() for p in (spec.get("feature"), c.get("_layer"), c.get("title")) if p)


def check(node, depth, inherited, path, layer=None):
    global max_depth
    name = node.get("label")
    if not name:
        errors.append(f"a middle node under {path} has no label")
        name = "?"
    layer = layer or name
    here = f"{path} > {name}"
    max_depth = max(max_depth, depth)
    uacs = inherited + list(node.get("uac", []))
    kids, cases = node.get("children", []), node.get("cases", [])
    if kids and cases:
        errors.append(f"{here}: give children or cases, not both")
    if not kids and not cases:
        errors.append(f"{here}: no test cases")
    for k in kids:
        check(k, depth + 1, uacs, here, layer)
    design = {d.get("technique"): d for d in node.get("design", [])}
    design_of[id(node)] = design
    if cases and out_md:
        used = [c.get("technique") for c in cases]
        for tech in dict.fromkeys(used):
            d = design.get(tech)
            if not d or not d.get("how") or not d.get("why"):
                errors.append(f"{here}: design needs how and why for the technique {tech!r}")
        for tech in design:
            if tech not in used:
                warnings.append(f"{here}: design names {tech!r} and no test case here uses it")
    for c in cases:
        cid = c.get("id")
        if not cid:
            errors.append(f"{here}: a test case has no id")
        elif cid in seen_ids:
            errors.append(f"test case id used twice: {cid}")
        seen_ids.add(cid)
        c["_layer"] = layer
        if c.get("type") not in TYPES:
            errors.append(f"{cid}: type must be positive, negative or edge")
        else:
            counts[c["type"]] += 1
        if not c.get("title"):
            errors.append(f"{cid}: no title")
        else:
            if not str(c["title"]).startswith("Verify "):
                warnings.append(f"{cid}: the title does not start with 'Verify'")
            if len(full_title(c)) > TITLE_MAX:
                warnings.append(f"{cid}: the whole title, with the Feature and the functional layer, is longer than "
                                f"{TITLE_MAX} characters")
        if type(c.get("priority")) is not int or c["priority"] not in PRIORITIES:
            errors.append(f"{cid}: priority must be 1, 2 or 3")
        else:
            by_priority[c["priority"]].append(cid)
        for tag in dict.fromkeys(c.get("tags") or []):
            if tag not in TAGS:
                errors.append(f"{cid}: tag {tag!r} is not known. tags holds only "
                              + ", ".join(f"'{t}'" for t in TAGS) + ", spelled exactly so")
            else:
                by_tag[tag].append(cid)
        own = c.get("tags") or []
        # A smoke test case walks the main path, so it is positive, functional and in the regression scope.
        if "smoke" in own:
            if c.get("type") != "positive":
                errors.append(f"{cid}: the tag 'smoke' goes only on a positive test case")
            for tag in ("functional", "regression"):
                if tag not in own:
                    errors.append(f"{cid}: a test case with the tag 'smoke' has the tag {tag!r} too")
        # Every test case has the tag "To Be Automated", or a note that says why it cannot be automated.
        # The map alone is drawn before the test cases have their tags, so this is checked with the pages.
        tagged = "To Be Automated" in own
        _, marked, reason = str(c.get("note") or "").partition(NOT_AUTOMATED)
        if not out_md:
            pass
        elif tagged and marked:
            errors.append(f"{cid}: it has the tag 'To Be Automated' and a note that says 'Not automated.'. Keep one")
        elif not tagged and not marked:
            errors.append(f"{cid}: give it the tag 'To Be Automated', or end its note with 'Not automated.' "
                          "and the reason")
        elif marked and not reason.strip():
            errors.append(f"{cid}: the note gives no reason after 'Not automated.'")
        elif marked:
            left_out.append((cid, c.get("title", ""), reason.strip()))
        all_uacs = list(dict.fromkeys(uacs + list(c.get("uac", []))))
        if not all_uacs:
            errors.append(f"{cid}: no UAC on any branch that leads to it")
        covered.update(all_uacs)
        for u in all_uacs:
            by_uac.setdefault(u, []).append(cid)
        tech = c.get("technique")
        if not tech:
            errors.append(f"{cid}: no technique")
        elif tech not in technique_names:
            errors.append(f"{cid}: technique {tech!r} is not in the techniques list")
        derived.append((tech, id(node), name, cid))
        c["_uacs"] = all_uacs
        if out_cases:
            if not c.get("scenario"):
                errors.append(f"{cid}: no test scenario")
            if not c.get("steps"):
                errors.append(f"{cid}: no steps")
            for i, st in enumerate(c.get("steps", []), 1):
                if not st.get("do") or not st.get("expect"):
                    errors.append(f"{cid}: step {i} needs an action and an expected result")
            plain = [str(i) for i, st in enumerate(c.get("steps", []), 1)
                     if st.get("expect") and not SHOULD.search(str(st["expect"]))]
            if plain:
                warnings.append(f"{cid}: no 'should' in the expected result of step{'s' * (len(plain) > 1)} "
                                + ", ".join(plain))


for t in spec.get("topics", []):
    check(t, 1, [], spec.get("root", "root"))
if not spec.get("topics"):
    errors.append("no topics")
if not technique_names:
    errors.append("no techniques list")
if out_md:
    for t in spec.get("techniques", []):
        if not t.get("gives"):
            errors.append(f"technique {t.get('name')!r} has no explanation in gives")
    for key in ("module", "feature"):
        if not str(spec.get(key) or "").strip():
            errors.append(f"{key} is missing: the {key.capitalize()} these test cases belong to")
    if not SLUG.match(str(spec.get("feature_slug") or "")):
        errors.append("feature_slug is missing, or is not lower case words joined with hyphens, "
                      "such as document-upload")
# The tags of every test case: the Module and the Feature slug.
common_tags = [str(t) for t in (spec.get("module"), spec.get("feature_slug")) if t]
if errors:
    print("ERRORS, nothing written:")
    for m in errors:
        print("  -", m)
    sys.exit(1)
if out_md and not by_tag["smoke"]:
    warnings.append("no test case has the tag 'smoke': the main path of each journey needs one")
for u in spec.get("uacs", []):
    if u not in covered:
        warnings.append(f"{u} has no test case")
for u in sorted(covered - set(spec.get("uacs", covered))):
    warnings.append(f"{u} is on the map and is not in the uacs list")


# ---------- preconditions: few, and none that names another test case ----------
def all_cases(node):
    for k in node.get("children", []):
        yield from all_cases(k)
    yield from node.get("cases", [])


OTHER_CASE = re.compile(r"(?<![\w-])(?:" + "|".join(re.escape(str(i)) for i in sorted(seen_ids, key=len, reverse=True))
                        + r"|#\d{3,}|ADO \d+|test case \d+)(?![\w-])", re.IGNORECASE)
for p in spec.get("common_preconditions", []):
    m = OTHER_CASE.search(str(p))
    if m:
        warnings.append(f"a common precondition names a test case ({m.group(0)}): say what must be true instead")
for t in spec["topics"]:
    for c in all_cases(t):
        own = c.get("preconditions") or []
        if len(own) > 7:
            warnings.append(f"{c['id']}: {len(own)} preconditions of its own. Check each is needed, or split the case")
        for p in own:
            m = OTHER_CASE.search(str(p))
            if m:
                warnings.append(f"{c['id']}: a precondition names a test case ({m.group(0)}): "
                                "say what must be true instead")

# ---------- columns ----------
col_x, col_w = {0: X0}, {0: ROOT_W}
for d in range(1, max_depth + 1):
    col_x[d] = col_x[d - 1] + col_w[d - 1] + MID_GAP
    col_w[d] = LAYER_W if d == 1 else SCEN_W
LEAF_X = col_x[max_depth] + col_w[max_depth] + LEAF_GAP


def own_tags(c):
    return [t for t in TAGS if t in (c.get("tags") or [])]


# The tags of a test case follow its box, one after the other. The map is as wide as the longest row needs.
tags_w = max(sum(tag_w(t) + TAG_SEP for t in own_tags(c)) for t_ in spec["topics"] for c in all_cases(t_))
W = max(round(LEAF_X + LEAF_W + (TAG_GAP + tags_w - TAG_SEP if tags_w else 0) + 30), 1340)


# ---------- rows ----------
def gap_for(node, depth):
    if node.get("cases"):
        return 0
    return 26 if depth == 0 else 12


def height(node, depth):
    if depth > 0 and node.get("cases"):
        inner = PITCH * len(node["cases"])
    else:
        kids = node["children"]
        inner = sum(height(k, depth + 1) for k in kids) + gap_for(node, depth) * (len(kids) - 1)
    node["_inner"] = inner
    node["_h"] = max(inner, (LAYER_H if depth == 1 else SCEN_H) + 8)
    return node["_h"]


def place(node, depth, y0):
    y = y0 + (node["_h"] - node["_inner"]) / 2
    if depth > 0 and node.get("cases"):
        for c in node["cases"]:
            c["_cy"] = y + PITCH / 2
            y += PITCH
        ys = [c["_cy"] for c in node["cases"]]
    else:
        for k in node["children"]:
            place(k, depth + 1, y)
            y += k["_h"] + gap_for(node, depth)
        ys = [k["_cy"] for k in node["children"]]
    node["_cy"] = (ys[0] + ys[-1]) / 2


root = {"label": spec.get("root", "Test cases"), "children": spec["topics"]}
height(root, 0)
place(root, 0, TOP)
H = int(TOP + root["_h"] + 40)


# ---------- branches and nodes ----------
def trunk(x_from, x_trunk, cy, ys):
    lines.append(f'<polyline points="{x_from:.1f},{cy:.1f} {x_trunk:.1f},{cy:.1f}" fill="none" stroke="{LINE}" '
                 'stroke-width="1.6"/>')
    if len(ys) > 1 or abs(ys[0] - cy) > 0.5:
        lines.append(f'<polyline points="{x_trunk:.1f},{min(ys + [cy]):.1f} {x_trunk:.1f},{max(ys + [cy]):.1f}" '
                     f'fill="none" stroke="{LINE}" stroke-width="1.6" stroke-linecap="round"/>')


def draw(node, depth):
    x, w, cy = col_x[depth], col_w[depth], node["_cy"]
    label = node["label"]
    if depth == 0:
        shapes.append(f'<rect x="{x}" y="{cy - ROOT_H / 2:.1f}" width="{w}" height="{ROOT_H}" rx="22" fill="{INK}"/>')
        text(shapes, x + w / 2, cy - 1, label, size=15, weight="700", fill="#FFFFFF")
        total = sum(counts.values())
        text(shapes, x + w / 2, cy + 16, f"{total} test cases", size=11, fill="#CBD2D9")
        room = w - 24
    elif depth == 1:
        shapes.append(f'<rect x="{x}" y="{cy - LAYER_H / 2:.1f}" width="{w}" height="{LAYER_H}" rx="6" '
                      f'fill="{LAYER[0]}" stroke="{LAYER[1]}" stroke-width="1.5"/>')
        text(shapes, x + w / 2, cy + 4.5, label, weight="600")
        room = w - 16
    else:
        shapes.append(f'<rect x="{x}" y="{cy - SCEN_H / 2:.1f}" width="{w}" height="{SCEN_H}" rx="6" '
                      f'fill="{SCENARIO[0]}" stroke="{SCENARIO[1]}" stroke-width="1.5"/>')
        text(shapes, x + w / 2, cy + 4.5, label, size=12.5, weight="600")
        room = w - 16
    if len(label) * 7.2 > room:
        warnings.append(f"{label}: name is too long for the shape ({len(label)} characters)")

    x_from, x_trunk = x + w, x + w + STUB
    if depth > 0 and node.get("cases"):
        cases = node["cases"]
        trunk(x_from, x_trunk, cy, [c["_cy"] for c in cases])
        for c in cases:
            fill, stroke = TYPES[c["type"]]
            y = c["_cy"]
            lines.append(f'<polyline points="{x_trunk:.1f},{y:.1f} {LEAF_X},{y:.1f}" fill="none" stroke="{stroke}" '
                         'stroke-width="1.8"/>')
            text(top, x_trunk + 8, y - 5, c["type"], size=11, anchor="start", weight="700", fill=stroke, halo=True)
            if c.get("uac"):
                u = uac_text(c["uac"])
                chip(top, LEAF_X - 10 - chip_w(u), y, u)
                if chip_w(u) > LEAF_X - x_trunk - 70:
                    warnings.append(f"{c['id']}: UAC tag is too wide for the branch ({u})")
            shapes.append(f'<rect x="{LEAF_X}" y="{y - LEAF_H / 2:.1f}" width="{LEAF_W}" height="{LEAF_H}" rx="6" '
                          f'fill="{fill}" stroke="{stroke}" stroke-width="1.2"/>')
            text(shapes, LEAF_X + 10, y + 4, c["id"], size=11, anchor="start", weight="700", family=MONO)
            text(shapes, LEAF_X + 10 + ID_W, y + 4.2, c["title"], size=12, anchor="start")
            priority_tag(shapes, LEAF_X + LEAF_W - ADO_W - PRIO_W - 8, y, c["priority"])
            ado_tag(shapes, LEAF_X + LEAF_W - ADO_W - 4, y, c.get("ado"))
            tx = LEAF_X + LEAF_W + TAG_GAP
            for t in own_tags(c):
                tx += tag_mark(shapes, tx, y, t) + TAG_SEP
            if len(c["title"]) * 6.3 > LEAF_W - ID_W - ADO_W - PRIO_W - 28:
                warnings.append(f"{c['id']}: title is too long ({len(c['title'])} characters)")
    else:
        kids = node["children"]
        trunk(x_from, x_trunk, cy, [k["_cy"] for k in kids])
        kx = col_x[depth + 1]
        for k in kids:
            y = k["_cy"]
            lines.append(f'<polyline points="{x_trunk:.1f},{y:.1f} {kx},{y:.1f}" fill="none" stroke="{LINE}" '
                         'stroke-width="1.6"/>')
            if k.get("uac"):
                u = uac_text(k["uac"])
                chip(top, (x_trunk + kx) / 2 - chip_w(u) / 2, y, u)
                if chip_w(u) > kx - x_trunk - 10:
                    warnings.append(f"{k['label']}: UAC tag is too wide for the branch ({u})")
            draw(k, depth + 1)


draw(root, 0)

# ---------- header and legend ----------
head = []
text(head, X0, 46, spec.get("title", "Test design"), size=24, anchor="start", weight="700")
if spec.get("subtitle"):
    text(head, X0, 72, spec["subtitle"], size=13, anchor="start", fill="#52606D")


def legend_text(x, y, s):
    text(head, x, y + 4.5, s, size=12, anchor="start", fill="#374151")
    return round(x + len(s) * 6.6 + 26)


lx, ly = X0, 104
for (fill, stroke), label in ((LAYER, "Functional layer"), (SCENARIO, "Test scenario")):
    head.append(f'<rect x="{lx}" y="{ly - 12}" width="46" height="24" rx="6" fill="{fill}" stroke="{stroke}" '
                'stroke-width="1.5"/>')
    lx = legend_text(lx + 54, ly, label)
lx = round(lx + chip(head, lx, ly, "UAC 1.2") + 8)
lx = legend_text(lx, ly, "UAC for every test case after that branch")
for p in PRIORITIES:
    priority_tag(head, lx, ly, p)
    lx += PRIO_W + 4
legend_text(lx + 4, ly, "Priority of the test case")

lx, ly = X0, 136
for kind, (fill, stroke) in TYPES.items():
    head.append(f'<polyline points="{lx},{ly} {lx + 64},{ly}" fill="none" stroke="{stroke}" stroke-width="1.8"/>')
    text(head, lx + 4, ly - 5, kind, size=11, anchor="start", weight="700", fill=stroke)
    head.append(f'<rect x="{lx + 64}" y="{ly - 11}" width="30" height="22" rx="6" fill="{fill}" stroke="{stroke}" '
                'stroke-width="1.2"/>')
    lx += 112
lx = legend_text(lx, ly, "Kind of test case, written on its branch")
ado_tag(head, lx, ly, None)
lx = legend_text(lx + ADO_W + 8, ly, "Not in ADO yet")
ado_tag(head, lx, ly, "12345")
lx = legend_text(lx + ADO_W + 8, ly, "Test case ID in ADO")
lx = round(lx + tag_mark(head, lx, ly, "smoke") + 8)
legend_text(lx, ly, "Tag of the test case, to its right")

svg = [
    f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}">',
    f'<rect width="{W}" height="{H}" fill="#FFFFFF"/>',
]
svg += head + lines + shapes + top + ["</svg>"]
with open(out, "w", encoding="utf-8", newline="\n") as f:
    f.write("\n".join(svg))


# ---------- page with the map and the techniques ----------
def id_list(ids):
    """['TC23', 'TC24', 'TC25', 'TC27', 'TC28'] -> 'TC23 to TC25, TC27, TC28'"""
    def number(i):
        m = re.search(r"(\d+)$", i)
        return (i[:m.start()], int(m.group(1))) if m else (i, None)

    runs = []
    for i in ids:
        prefix, n = number(i)
        if runs and n is not None and runs[-1][2] == (prefix, n - 1):
            runs[-1][1], runs[-1][2], runs[-1][3] = i, (prefix, n), runs[-1][3] + 1
        else:
            runs.append([i, i, (prefix, n), 1])
    return ", ".join(a if size == 1 else f"{a}, {b}" if size == 2 else f"{a} to {b}" for a, b, _, size in runs)


def cell(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


if out_md:
    by_tech = {name: {} for name in technique_names}
    for tech, key, scenario, cid in derived:
        by_tech[tech].setdefault(key, (scenario, []))[1].append(cid)
    page = [f"# {spec.get('title', 'Test design')}", ""]
    if spec.get("subtitle"):
        page += [spec["subtitle"], ""]
    names = (("Module", spec.get("module")), ("Feature", spec.get("feature")))
    page += [" ".join(f"{k}: {v}." for k, v in names if v), ""]
    if spec.get("documents"):
        page += ["| Source | File | Version |", "|---|---|---|"]
        page += [f"| {cell(d.get('source', ''))} | {cell(d.get('file', ''))} "
                 f"| {cell(d.get('version') or 'None stated')} |" for d in spec["documents"]]
        page.append("")
        if any(not d.get("source") for d in spec["documents"]):
            warnings.append("documents: every row needs its source, such as Requirement, Code or Knowledge")
        used = {str(d.get("source", "")).split(" ")[0] for d in spec["documents"]}
        if not used & {"Code", "Knowledge"} and not spec.get("deviations"):
            warnings.append("documents: no Code or Knowledge row. The design page must say which of them "
                            "the run used, or list the accepted deviation")
    else:
        warnings.append("no documents list: the sources of the run and their versions are not on the design page")
    if spec.get("deviations"):
        page += ["This run went ahead with these deviations:", ""]
        page += [f"- {one}" for one in spec["deviations"]]
        page.append("")
    page += [f"![Test design mind map]({os.path.basename(out)})", ""]
    if out_cases:
        page += [f"Each test case, with its preconditions and steps, is in [{os.path.basename(out_cases)}]"
                 f"({os.path.basename(out_cases)}).", ""]
    # one table: the technique, what it gives and its total sit on the first row of its test scenarios.
    # Each test scenario row says how the technique was applied there and why it fits.
    page += ["## Test design techniques", "",
             "| Technique | What it gives | Test scenario | How the test cases were derived | Why this technique "
             "| Test cases | Total |", "|---|---|---|---|---|---|---|"]
    for t in spec["techniques"]:
        name = t["name"]
        n = sum(len(ids) for _, ids in by_tech[name].values())
        first = True
        for key, (scenario, ids) in by_tech[name].items():
            d = design_of[key][name]
            lead = f"| {name} | {cell(t['gives'])} |" if first else "| | |"
            page.append(f"{lead} {scenario} | {cell(d['how'])} | {cell(d['why'])} | {id_list(ids)} "
                        f"| {n if first else ''} |")
            first = False
        if first:
            warnings.append(f"technique {name!r} has no test case")
    page += ["", "## Priority and tags", "",
             "Every test case also has these tags: " + ", ".join(f"`{t}`" for t in common_tags)
             + ". They are not drawn on the map.", "",
             "| Priority or tag | Test cases | Total |", "|---|---|---|"]
    page += [f"| Priority {p} | {id_list(ids) or 'None'} | {len(ids)} |" for p, ids in by_priority.items()]
    page += [f"| `{tag}` | {id_list(ids) or 'None'} | {len(ids)} |" for tag, ids in by_tag.items()]
    if left_out:
        n = sum(counts.values())
        page += ["", f"{n - len(left_out)} of {n} test cases are to be automated.", "",
                 "| Not to be automated | Reason |", "|---|---|"]
        page += [f"| {cid} {cell(title)} | {cell(reason)} |" for cid, title, reason in left_out]
    else:
        page += ["", "Every test case is to be automated."]
    page += ["", "## Requirement traceability", "",
             "Each UAC with the test cases that cover it. A test case has one tag for each of its UACs, such as "
             f"`{RTM}{next(iter(by_uac), 'UAC 1.1')}`. RTM stands for Requirement Traceability Matrix.", "", "| UAC | Test cases | Total |", "|---|---|---|"]
    page += [f"| {cell(u)} | {id_list(ids) or 'None'} | {len(ids)} |" for u, ids in by_uac.items()]
    if spec.get("changes"):
        page += ["", "## Change history", "", "| Date | What changed |", "|---|---|"]
        page += [f"| {cell(x.get('date', ''))} | {cell(x.get('what', ''))} |" for x in spec["changes"]]
    with open(out_md, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(page) + "\n")
    print(f"written {out_md}")


def write_cases(node, depth, page, conflicts):
    if depth:
        page += ["#" * (depth + 1) + " " + node["label"], ""]
    for k in node.get("children", []):
        write_cases(k, depth + 1, page, conflicts)
    for c in node.get("cases", []):
        page += ["#" * (depth + 2) + f" {c['id']}. {full_title(c)}", ""]
        page.append(f"- Test scenario: {c['scenario']}")
        page.append(f"- Kind: {c['type']}. Priority: {c['priority']}. UACs: {', '.join(c['_uacs'])}.")
        tags = own_tags(c) + [RTM + u for u in c["_uacs"]] + common_tags
        page.append(f"- Tags: {', '.join(tags)}.")
        pre = c.get("preconditions", [])
        if pre:
            page.append("- Preconditions: the common preconditions, and:")
            page += [f"    - {p}" for p in pre]
        else:
            page.append("- Preconditions: the common preconditions.")
        if c.get("refs"):
            page.append(f"- Sources: {', '.join(c['refs'])}.")
        page += ["", "| Step | Action | Expected result |", "|---|---|---|"]
        page += [f"| {i} | {cell(st['do'])} | {cell(st['expect'])} |" for i, st in enumerate(c["steps"], 1)]
        page.append("")
        if c.get("note"):
            page += [f"Note: {c['note']}", ""]
            if c["note"].startswith("Conflict."):
                conflicts.append((c["id"], c["note"][len("Conflict."):].partition(NOT_AUTOMATED)[0].strip()))


if out_cases:
    body, conflicts = [], []
    write_cases(root, 0, body, conflicts)
    page = [f"# Test cases: {spec.get('root', '')}".rstrip(": "), ""]
    if spec.get("subtitle"):
        page += [spec["subtitle"], ""]
    if out_md:
        page += [f"The map of these test cases is in [{os.path.basename(out_md)}]({os.path.basename(out_md)}).", ""]
    page += ["## Common preconditions", "", "These apply to every test case.", ""]
    page += [f"{i}. {p}" for i, p in enumerate(spec.get("common_preconditions", []), 1)]
    if spec.get("sources"):
        page += ["", "## Sources", "", "| Source | What it is |", "|---|---|"]
        page += [f"| {cell(x['name'])} | {cell(x['what'])} |" for x in spec["sources"]]
    else:
        warnings.append("no sources list: the test cases page does not say which sources the run used")
    if conflicts:
        page += ["", "## Conflicts between the sources", "",
                 "The expected result follows the requirement. Each conflict needs an answer before the test case "
                 "is run.", "", "| Test case | Conflict |", "|---|---|"]
        page += [f"| {cid} | {cell(text_)} |" for cid, text_ in conflicts]
    page += [""] + body
    with open(out_cases, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(page).rstrip() + "\n")
    print(f"written {out_cases}")

total = sum(counts.values())
with_ado = sum(1 for line in shapes if ">ADO " in line and ">ADO ID<" not in line)
print(f"written {out}: {total} test cases ({counts['positive']} positive, {counts['negative']} negative, "
      f"{counts['edge']} edge), " + ", ".join(f"{len(ids)} of priority {p}" for p, ids in by_priority.items())
      + f", {len(left_out)} not to be automated, {with_ado} with an ADO ID, {W}x{H}")
if warnings:
    print("WARNINGS, fix before using the map:")
    for m in warnings:
        print("  -", m)
