"""Build the coverage review page of one feature workspace.

usage: python coverage.py --dir <workspace> [--warning "<text>"]...

Reads, and never changes:
  test-design/test-cases.json          the test cases (required)
  test-analysis/test-analysis.md       the UAC wording, edge cases, journeys, versions (required)
  test-analysis/questions-and-answers.md   the open questions (optional)
  requirement/*.md                     scanned for UAC labels (optional)

Writes only:
  coverage-review/coverage-review.md
  coverage-review/coverage-review.html

Prints a JSON summary. A missing required input prints one error line and exits 1.
--warning adds a line at the top of the page, such as "The test design is stale on the wiki."
"""
import argparse
import datetime
import html
import json
import re
import sys
from pathlib import Path

# The same pattern phx-page-view/labels.json uses for a UAC label.
UAC_RE = re.compile(r"\bUAC \d+(?:\.\d+)*[a-z]?\b")
# A label the requirement defines: it starts a heading, a list item, a table's first cell or a line,
# after any bold or italic marks. A label in the middle of a sentence ("formerly UAC 3.3") is only a mention.
UAC_DEF_RE = re.compile(r"^\s*(?:#{1,6}\s*)?(?:[-*+]\s+|\d+[.)]\s+|\|\s*)?(?:[*_]{1,3}\s*)?(UAC \d+(?:\.\d+)*[a-z]?)\b")
EC_RE = re.compile(r"\bEC\d+\b")
Q_RE = re.compile(r"\bQ\d+\b")
OUT_DIR = "coverage-review"
OUT_NAME = "coverage-review"


class InputError(Exception):
    pass


# ---------- reading ----------

def read_text(path):
    return path.read_text(encoding="utf-8-sig")


def split_row(line):
    s = line.strip()
    if not s.startswith("|"):
        return None
    s = s[1:-1] if s.endswith("|") and len(s) > 1 else s[1:]
    cells, cur, i = [], "", 0
    while i < len(s):
        if s[i] == "\\" and i + 1 < len(s) and s[i + 1] == "|":
            cur += "|"
            i += 2
            continue
        if s[i] == "|":
            cells.append(cur.strip())
            cur = ""
        else:
            cur += s[i]
        i += 1
    cells.append(cur.strip())
    return cells


def is_separator(cells):
    return cells is not None and all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c) and any(cells)


def tables(md):
    """[(section heading path, header cells, [row cells])] for every table in the page."""
    out, heads, lines = [], {}, md.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^(#{1,6})\s+(.*?)\s*$", lines[i])
        if m:
            level = len(m.group(1))
            heads = {k: v for k, v in heads.items() if k < level}
            heads[level] = m.group(2)
            i += 1
            continue
        head = split_row(lines[i])
        sep = split_row(lines[i + 1]) if i + 1 < len(lines) else None
        if head is not None and is_separator(sep):
            rows, j = [], i + 2
            while j < len(lines):
                r = split_row(lines[j])
                if r is None:
                    break
                rows.append(r)
                j += 1
            out.append(([heads[k] for k in sorted(heads)], head, rows))
            i = j
            continue
        i += 1
    return out


def norm(s):
    return re.sub(r"\s+", " ", s.strip().lower())


def load_cases(data):
    """Every test case with the UACs it covers: its own and every branch above it."""
    cases = []

    def walk(nodes, inherited, layer):
        for n in nodes or []:
            uacs = inherited + [u for u in (n.get("uac") or []) if u not in inherited]
            here = layer if layer is not None else n.get("label", "")
            for c in n.get("cases") or []:
                own = uacs + [u for u in (c.get("uac") or []) if u not in uacs]
                cases.append(dict(c, uacs=own, layer=here))
            walk(n.get("children"), uacs, here)

    walk(data.get("topics"), [], None)
    return cases


def load_analysis(md):
    out = {"uacs": [], "edge_cases": [], "documents": [], "journeys": [], "last_run": None}
    for path, head, rows in tables(md):
        h = [norm(c) for c in head]
        section = norm(path[-1]) if path else ""
        if h[:1] == ["uac"] and section == "uacs":
            for r in rows:
                if r and r[0]:
                    out["uacs"].append({"label": r[0], "wording": r[1] if len(r) > 1 else ""})
        elif h[:2] == ["no.", "edge case"]:
            for r in rows:
                if r and EC_RE.fullmatch(r[0]):
                    out["edge_cases"].append({
                        "label": r[0], "text": r[1] if len(r) > 1 else "",
                        "uacs": UAC_RE.findall(r[2]) if len(r) > 2 else [],
                        "kind": r[3] if len(r) > 3 else "",
                        "journey": re.sub(r"^\d+\.\s*", "", path[-2]) if len(path) > 1 else "",
                    })
        elif h[:3] == ["document", "file", "version"]:
            for r in rows:
                if len(r) >= 3:
                    out["documents"].append({"source": r[0], "file": r[1], "version": r[2]})
    in_journeys = False
    for line in md.splitlines():
        m = re.match(r"^(#{2,3})\s+(.*?)\s*$", line)
        if m and m.group(1) == "##":
            in_journeys = norm(m.group(2)) == "user journeys"
        elif m and in_journeys:
            out["journeys"].append(re.sub(r"^\d+\.\s*", "", m.group(2)))
    m = re.search(r"Last run:\s*([0-9]{4}-[0-9]{2}-[0-9]{2})", md)
    if m:
        out["last_run"] = m.group(1)
    return out


def load_questions(md):
    qs = []
    for path, head, rows in tables(md):
        if [norm(c) for c in head[:4]] == ["no.", "question", "for", "status"]:
            for r in rows:
                if len(r) >= 4 and Q_RE.fullmatch(r[0]):
                    qs.append({"no": r[0], "question": r[1], "for": r[2], "status": r[3]})
    return qs


def requirement_labels(folder):
    """The UAC labels the requirement defines. When it defines none in a form the pattern knows,
    every label it mentions is taken instead, so a requirement in another layout is still scanned."""
    defined, mentioned = [], []
    if folder.is_dir():
        for f in sorted(folder.glob("*.md")):
            for line in read_text(f).splitlines():
                m = UAC_DEF_RE.match(line)
                if m and m.group(1) not in defined:
                    defined.append(m.group(1))
                for lab in UAC_RE.findall(line):
                    if lab not in mentioned:
                        mentioned.append(lab)
    return defined or mentioned


def coverage_note(note):
    """The note without its "Not automated." part, which says nothing about coverage."""
    if not note:
        return ""
    return note.split("Not automated.", 1)[0].strip()


# ---------- working out ----------

def build(root, warnings, today):
    design = root / "test-design" / "test-cases.json"
    analysis = root / "test-analysis" / "test-analysis.md"
    missing = [str(p.relative_to(root)).replace("\\", "/") for p in (design, analysis) if not p.is_file()]
    if missing:
        raise InputError("Missing input: " + ", ".join(missing))
    try:
        data = json.loads(read_text(design))
    except ValueError as e:
        raise InputError("test-design/test-cases.json is not valid JSON: %s" % e)
    ta = load_analysis(read_text(analysis))
    qa_path = root / "test-analysis" / "questions-and-answers.md"
    questions = load_questions(read_text(qa_path)) if qa_path.is_file() else []
    req_labels = requirement_labels(root / "requirement")
    cases = load_cases(data)

    # UAC order: the analysis's UAC table, then the design's list, then the requirement.
    order, wording = [], {}
    for u in ta["uacs"]:
        if u["label"] not in order:
            order.append(u["label"])
            wording[u["label"]] = u["wording"]
    for lab in list(data.get("uacs") or []) + req_labels:
        if lab not in order:
            order.append(lab)
    for c in cases:
        for lab in c["uacs"]:
            if lab not in order:
                order.append(lab)

    by_uac = {lab: [c for c in cases if lab in c["uacs"]] for lab in order}
    design_uacs = set(data.get("uacs") or [])

    ec_cases = {}
    for c in cases:
        for ref in c.get("refs") or []:
            for lab in EC_RE.findall(ref):
                ec_cases.setdefault(lab, []).append(c["id"])

    open_qs = [q for q in questions if norm(q["status"]) != "closed"]
    for q in open_qs:
        q["cases"] = [c["id"] for c in cases if q["no"] in Q_RE.findall(coverage_note(c.get("note")))]

    smoke = [c["id"] for c in cases if "smoke" in (c.get("tags") or [])]

    # Staleness: the design's recorded inputs against the analysis's document table.
    stale = []
    ta_docs = {d["file"]: d["version"] for d in ta["documents"]}
    for d in data.get("documents") or []:
        src = norm(d.get("source", ""))
        if src == "test analysis":
            if ta["last_run"] and ta["last_run"] not in str(d.get("version", "")):
                stale.append("The test design used the test analysis of %s. The test analysis was last run %s."
                             % (d.get("version"), ta["last_run"]))
        elif d.get("file") in ta_docs and ta_docs[d["file"]] != d.get("version"):
            stale.append("%s: the test design used %s. The test analysis records %s."
                         % (d["file"], d.get("version"), ta_docs[d["file"]]))

    gaps = {
        "uncovered": [lab for lab in order if not by_uac[lab]],
        "not_in_design": [lab for lab in req_labels if lab not in design_uacs],
        "positive_only": [lab for lab in order if by_uac[lab]
                          and all(c.get("type") == "positive" for c in by_uac[lab])],
        "edge_cases_uncovered": [e for e in ta["edge_cases"] if e["label"] not in ec_cases],
        "journeys_without_smoke": (len(ta["journeys"]) - len(smoke)) if len(smoke) < len(ta["journeys"]) else 0,
    }
    kinds = {}
    for c in cases:
        kinds[c.get("type", "unknown")] = kinds.get(c.get("type", "unknown"), 0) + 1

    return {
        "date": today,
        "module": data.get("module") or "Not given",
        "feature": data.get("feature") or data.get("root") or "Not given",
        "warnings": list(warnings),
        "documents": data.get("documents") or [],
        "stale": stale,
        "order": order, "wording": wording, "by_uac": by_uac,
        "cases": cases, "kinds": kinds, "smoke": smoke, "journeys": ta["journeys"],
        "edge_cases": ta["edge_cases"], "ec_cases": ec_cases,
        "open_questions": open_qs, "gaps": gaps,
        "requirement_scanned": (root / "requirement").is_dir(),
        "questions_read": qa_path.is_file(),
    }


# ---------- writing ----------

def full_title(r, c):
    return " | ".join(x for x in (r["feature"], c.get("layer"), c.get("title", "")) if x)


def summary_rows(r):
    g = r["gaps"]
    covered = len(r["order"]) - len(g["uncovered"])
    ec_total = len(r["edge_cases"])
    noted = sum(1 for c in r["cases"] if coverage_note(c.get("note")))
    return [
        ("UACs", "%d, %d covered, %d with no test case" % (len(r["order"]), covered, len(g["uncovered"]))),
        ("Edge cases", "%d of %d covered" % (ec_total - len(g["edge_cases_uncovered"]), ec_total)),
        ("Test cases", "%d (%s)" % (len(r["cases"]), ", ".join("%d %s" % (n, k) for k, n in sorted(r["kinds"].items())) or "none")),
        ("Test cases with a note", str(noted)),
        ("Open questions", str(len(r["open_questions"])) if r["questions_read"] else "questions-and-answers.md not found"),
    ]


def gap_items(r):
    """[(heading, [lines])] for each gap list that is not empty."""
    g, out = r["gaps"], []
    if g["uncovered"]:
        out.append(("UACs with no test case",
                    ["%s: %s" % (lab, r["wording"].get(lab, "wording not in the test analysis")) for lab in g["uncovered"]]))
    if g["not_in_design"]:
        out.append(("UAC labels in the requirement that the test design does not list", list(g["not_in_design"])))
    if g["edge_cases_uncovered"]:
        out.append(("Edge cases with no test case",
                    ["%s (%s, %s): %s" % (e["label"], e["kind"] or "kind not given", ", ".join(e["uacs"]) or "no UAC",
                                          e["text"]) for e in g["edge_cases_uncovered"]]))
    if g["positive_only"]:
        out.append(("UACs covered by positive test cases only", list(g["positive_only"])))
    if g["journeys_without_smoke"]:
        out.append(("Smoke test cases",
                    ["%d journeys in the test analysis, %d smoke test cases (%s)."
                     % (len(r["journeys"]), len(r["smoke"]), ", ".join(r["smoke"]) or "none")]))
    return out


def md_cell(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def write_md(r):
    L = ["# Coverage review: %s" % r["feature"], ""]
    L += ["| | |", "|---|---|", "| Module | %s |" % md_cell(r["module"]),
          "| Feature | %s |" % md_cell(r["feature"]), "| Built | %s |" % r["date"], ""]
    for w in r["warnings"]:
        L += ["Warning: %s" % w, ""]
    if r["documents"]:
        L += ["The test design was built from:", "", "| Source | File | Version |", "|---|---|---|"]
        L += ["| %s | %s | %s |" % (md_cell(d.get("source", "")), md_cell(d.get("file", "")), md_cell(d.get("version", "")))
              for d in r["documents"]]
        L.append("")
    for s in r["stale"]:
        L += ["Out of date: %s" % s, ""]
    if not r["requirement_scanned"]:
        L += ["No requirement folder was found, so the requirement was not scanned for UAC labels.", ""]
    L += ["## Summary", "", "| | |", "|---|---|"] + ["| %s | %s |" % (k, md_cell(v)) for k, v in summary_rows(r)] + [""]
    L += ["## Gaps", ""]
    gaps = gap_items(r)
    if not gaps:
        L += ["None found.", ""]
    for head, lines in gaps:
        L += ["### %s" % head, ""] + ["- %s" % x for x in lines] + [""]
    L += ["## UAC by UAC", ""]
    for lab in r["order"]:
        L += ["### %s" % lab, "", r["wording"].get(lab) or "Wording not in the test analysis.", ""]
        cs = r["by_uac"][lab]
        if not cs:
            L += ["No test case covers this UAC.", ""]
            continue
        for c in cs:
            meta = [c.get("type", "kind not given"), "P%s" % c["priority"] if c.get("priority") else "no priority",
                    "ADO %s" % c["ado"] if c.get("ado") else "not in ADO"]
            L += ["#### %s. %s" % (c.get("id", "?"), full_title(r, c)), "", "(%s)" % ", ".join(meta), ""]
            for i, step in enumerate(c.get("steps") or [], 1):
                if step.get("expect"):
                    L.append("%d. %s" % (i, step["expect"]))
            L.append("")
            note = coverage_note(c.get("note"))
            if note:
                L += ["Note: %s" % note, ""]
    L += ["## Open questions", ""]
    if not r["open_questions"]:
        L += ["None open." if r["questions_read"] else "questions-and-answers.md not found.", ""]
    else:
        L += ["| No. | Question | For | Status | Test cases it affects |", "|---|---|---|---|---|"]
        L += ["| %s | %s | %s | %s | %s |" % (q["no"], md_cell(q["question"]), md_cell(q["for"]), md_cell(q["status"]),
                                             ", ".join(q["cases"]) or "none") for q in r["open_questions"]]
        L.append("")
    return "\n".join(L)


CSS = """
:root{color-scheme:light;
--bg:#fafafa;--surface:#ffffff;--surface-2:#f2f2f2;--border:#d6d6d6;--border-strong:#a6a6a6;
--text:#1f1f1f;--muted:#4d4d4d;--faint:#666666;
--accent:#0b57d0;--accent-hover:#0842a0;--accent-soft:rgb(11 87 208 / .1);
--danger:#b3201d;--success:#17692b;--warning:#8a5300;--info:#0b57d0;
--scroll-thumb:#c2c2c2;
--sans:"Fira Sans","Segoe UI",system-ui,sans-serif;--mono:"Fira Code","Cascadia Code",Consolas,monospace}
@media (prefers-color-scheme:dark){:root:not(.light):not(.dark){color-scheme:dark;
--bg:#1e1e1e;--surface:#252526;--surface-2:#2d2d2d;--border:#3e3e42;--border-strong:#5a5a5e;
--text:#e8e8e8;--muted:#b4b4b4;--faint:#9a9a9a;
--accent:#8ab4f8;--accent-hover:#aecbfa;--accent-soft:rgb(138 180 248 / .16);
--danger:#f28b82;--success:#81c995;--warning:#fdd663;--info:#8ab4f8;--scroll-thumb:#4a4a4e}}
:root.dark{color-scheme:dark;
--bg:#1e1e1e;--surface:#252526;--surface-2:#2d2d2d;--border:#3e3e42;--border-strong:#5a5a5e;
--text:#e8e8e8;--muted:#b4b4b4;--faint:#9a9a9a;
--accent:#8ab4f8;--accent-hover:#aecbfa;--accent-soft:rgb(138 180 248 / .16);
--danger:#f28b82;--success:#81c995;--warning:#fdd663;--info:#8ab4f8;--scroll-thumb:#4a4a4e}
*{box-sizing:border-box}
::-webkit-scrollbar{width:8px;height:8px}::-webkit-scrollbar-track{background:transparent}
::-webkit-scrollbar-thumb{background:var(--scroll-thumb);border-radius:8px;border:2px solid transparent;background-clip:content-box}
body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 var(--sans)}
.wrap{display:grid;grid-template-rows:auto 1fr;height:100vh}
header{display:flex;align-items:center;flex-wrap:wrap;gap:14px;padding:10px 18px;background:var(--surface);border-bottom:1px solid var(--border)}
header .crumb{font-size:12px;color:var(--faint)}
header h1{font-size:16px;font-weight:600;margin:0}
header .sp{flex:1}
.pills{display:inline-flex;flex-wrap:wrap;gap:6px}
.pill{display:inline-flex;align-items:center;gap:5px;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:500;border:1px solid var(--border);background:var(--surface-2);color:var(--muted);white-space:nowrap}
.pill.ok{color:var(--success);border-color:color-mix(in srgb,var(--success) 40%,transparent);background:color-mix(in srgb,var(--success) 10%,transparent)}
.pill.warn{color:var(--warning);border-color:color-mix(in srgb,var(--warning) 40%,transparent);background:color-mix(in srgb,var(--warning) 10%,transparent)}
.pill.bad{color:var(--danger);border-color:color-mix(in srgb,var(--danger) 40%,transparent);background:color-mix(in srgb,var(--danger) 10%,transparent)}
.pill.info{color:var(--info);border-color:color-mix(in srgb,var(--info) 40%,transparent);background:color-mix(in srgb,var(--info) 10%,transparent)}
.btn{font:500 13px var(--sans);padding:6px 12px;border-radius:6px;border:1px solid var(--border);background:var(--surface);color:var(--text);cursor:pointer}
.btn:hover{border-color:var(--border-strong)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.main{display:grid;grid-template-columns:230px 1fr 340px;min-height:0}
nav{border-right:1px solid var(--border);background:var(--surface);overflow:auto;padding:12px 0}
nav .h{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--faint);padding:0 16px 6px}
nav .h.next{border-top:1px solid var(--border);margin-top:10px;padding-top:10px}
nav a{display:flex;justify-content:space-between;align-items:center;gap:8px;padding:5px 16px;color:var(--muted);text-decoration:none;font-size:13px;border-left:2px solid transparent}
nav a:hover{background:var(--surface-2);color:var(--text)}
nav a .n{font-family:var(--mono);font-size:11px;color:var(--faint)}
nav a.bad{border-left-color:var(--danger)}nav a.bad .n{color:var(--danger);font-weight:600}
nav a.warn{border-left-color:var(--warning)}nav a.warn .n{color:var(--warning)}
article{overflow:auto;padding:20px 28px;scroll-padding-top:12px;min-width:0}
article h2{font-size:18px;margin:28px 0 10px}article h2:first-child{margin-top:0}
article p{margin:0 0 12px}
.note-line{padding:8px 12px;border-radius:8px;margin:0 0 10px;font-size:13px;border:1px solid}
.note-line.warn{color:var(--warning);border-color:color-mix(in srgb,var(--warning) 40%,transparent);background:color-mix(in srgb,var(--warning) 8%,transparent)}
.tbl{background:var(--surface);border:1px solid var(--border);border-radius:8px;overflow:auto;margin-bottom:18px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{background:var(--surface-2);text-align:left;font-weight:600;color:var(--muted);font-size:12px;padding:8px 10px;border-bottom:1px solid var(--border)}
td{padding:9px 10px;border-bottom:1px solid var(--border);vertical-align:top}
tr:last-child td{border-bottom:0}
.mono{font-family:var(--mono);font-size:12px}
.stats{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px;margin-bottom:18px}
.stat{background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:10px 12px}
.stat .k{font-size:12px;color:var(--faint)}
.stat .v{font-size:20px;font-weight:600;font-family:var(--mono)}
.stat .s{font-size:12px;color:var(--muted)}
.stat.bad{border-color:var(--danger)}.stat.bad .v{color:var(--danger)}
.stat.ok .v{color:var(--success)}.stat.warn .v{color:var(--warning)}
.gap{border:1px solid color-mix(in srgb,var(--danger) 40%,var(--border));border-left:3px solid var(--danger);border-radius:8px;background:var(--surface);padding:10px 14px;margin:0 0 10px}
.gap.flag{border-color:color-mix(in srgb,var(--warning) 40%,var(--border));border-left-color:var(--warning)}
.gap b{font-size:13px}.gap ul{margin:6px 0 0;padding-left:20px;font-size:13px}
.allclear{border:1px solid color-mix(in srgb,var(--success) 40%,var(--border));border-left:3px solid var(--success);border-radius:8px;padding:10px 14px;background:var(--surface);color:var(--success);margin-bottom:10px}
.uac{background:var(--surface);border:1px solid var(--border);border-radius:8px;margin:0 0 14px;scroll-margin-top:12px}
.uac:target{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.uac.bad{border-color:var(--danger)}
.uac-head{display:flex;align-items:center;flex-wrap:wrap;gap:8px;padding:10px 14px;border-bottom:1px solid var(--border)}
.uac-head .lab{font-family:var(--mono);font-weight:600;color:var(--accent)}
.uac-head .sp{flex:1}
.wording{padding:10px 14px;margin:0;font-size:13px;color:var(--muted);background:var(--surface-2);border-bottom:1px solid var(--border)}
.case{padding:10px 14px;border-bottom:1px solid var(--border)}
.case:last-child{border-bottom:0}
.case-head{display:flex;align-items:baseline;flex-wrap:wrap;gap:6px;margin-bottom:4px}
.case-head .id{font-family:var(--mono);font-weight:600;font-size:13px}
.case-head .t{font-weight:500;font-size:13px;flex:1;min-width:240px}
.case ol{margin:4px 0 0;padding-left:22px;font-size:13px;color:var(--text)}
.case ol li::marker{color:var(--faint);font-family:var(--mono);font-size:11px}
.case .exp-h{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--faint);margin-top:6px}
.case .cnote{font-size:12px;color:var(--warning);margin-top:6px;padding-left:8px;border-left:2px solid var(--warning)}
.empty-case{padding:10px 14px;color:var(--danger);font-size:13px}
aside{border-left:1px solid var(--border);background:var(--surface);display:flex;flex-direction:column;min-height:0}
aside .top{padding:14px 16px 10px;border-bottom:1px solid var(--border)}
aside .top b{font-size:14px}
aside .top .sub{font-size:12px;color:var(--faint);margin-top:2px}
aside .list{overflow:auto;padding:10px 12px;flex:1}
.grp{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--faint);margin:14px 4px 6px}
.grp:first-child{margin-top:2px}
.card{display:block;border:1px solid var(--border);border-radius:8px;padding:10px 12px;margin-bottom:8px;background:var(--surface);color:var(--text);text-decoration:none}
a.card:hover{border-color:var(--border-strong)}
.card .row{display:flex;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:4px}
.card .qid{font-family:var(--mono);font-weight:600;font-size:13px}
.card .text{font-size:13px}
.card .src{font-size:12px;color:var(--faint);margin-top:4px}
.card .empty{font-size:13px;color:var(--faint)}
@media (max-width:1100px){.main{grid-template-columns:200px 1fr}aside{display:none}}
@media (max-width:760px){.main{grid-template-columns:1fr}nav{display:none}}
"""

THEME_JS = """
(function () {
  var root = document.documentElement, btn = document.getElementById("cr-theme");
  function get() { try { return localStorage.getItem("phx-theme"); } catch (e) { return null; } }
  function sys() { return window.matchMedia && matchMedia("(prefers-color-scheme: dark)").matches; }
  function apply(t) {
    root.classList.remove("dark", "light");
    if (t === "dark" || t === "light") root.classList.add(t);
    var dark = t ? t === "dark" : sys();
    btn.textContent = dark ? "Light mode" : "Dark mode";
  }
  apply(get());
  btn.addEventListener("click", function () {
    var dark = root.classList.contains("dark") || (!root.classList.contains("light") && sys());
    var next = dark ? "light" : "dark";
    try { localStorage.setItem("phx-theme", next); } catch (e) {}
    apply(next);
  });
})();
"""


def e(s):
    return html.escape(str(s), quote=True)


def anchor(lab):
    return "uac-" + re.sub(r"[^A-Za-z0-9]+", "-", lab).strip("-")


def pill(text, cls=""):
    return "<span class=\"pill %s\">%s</span>" % (cls, e(text))


KIND_CLASS = {"positive": "ok", "negative": "bad", "edge": "warn"}


def write_html(r):
    g = r["gaps"]
    n_uac, n_unc = len(r["order"]), len(g["uncovered"])
    n_ec = len(r["edge_cases"])
    n_ec_unc = len(g["edge_cases_uncovered"])
    gaps = gap_items(r)
    hard_gaps = n_unc + len(g["not_in_design"]) + n_ec_unc
    noted = sum(1 for c in r["cases"] if coverage_note(c.get("note")))

    # Header
    pills = [pill("%d of %d UACs covered" % (n_uac - n_unc, n_uac), "bad" if n_unc else "ok"),
             pill("%d of %d edge cases covered" % (n_ec - n_ec_unc, n_ec), "bad" if n_ec_unc else "ok"),
             pill("%d test cases" % len(r["cases"]), "info")]
    if r["open_questions"]:
        pills.append(pill("%d open questions" % len(r["open_questions"]), "warn"))
    if r["stale"] or r["warnings"]:
        pills.append(pill("Check the warnings", "warn"))
    H = ["<!DOCTYPE html>", "<html lang=\"en\"><head><meta charset=\"utf-8\">",
         "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
         "<title>Coverage review: %s</title><style>%s</style></head><body><div class=\"wrap\">" % (e(r["feature"]), CSS),
         "<header><div><div class=\"crumb\">Coverage review &middot; %s &middot; built %s</div><h1>%s</h1></div>"
         % (e(r["module"]), e(r["date"]), e(r["feature"])),
         "<span class=\"pills\">%s</span><div class=\"sp\"></div>" % "".join(pills),
         "<button class=\"btn\" id=\"cr-theme\" type=\"button\">Dark mode</button></header>",
         "<div class=\"main\">"]

    # Left: sections, then every UAC with its number of test cases.
    H.append("<nav aria-label=\"Page\"><div class=\"h\">Sections</div>")
    H.append("<a href=\"#summary\">Summary</a>")
    H.append("<a href=\"#gaps\" class=\"%s\">Gaps<span class=\"n\">%d</span></a>"
             % ("bad" if hard_gaps else ("warn" if gaps else ""), len(gaps)))
    H.append("<a href=\"#uacs\">UAC by UAC<span class=\"n\">%d</span></a>" % n_uac)
    H.append("<a href=\"#questions\">Open questions<span class=\"n\">%d</span></a>" % len(r["open_questions"]))
    H.append("<a href=\"#inputs\">Inputs</a>")
    H.append("<div class=\"h next\">UACs &middot; test cases</div>")
    for lab in r["order"]:
        cs = r["by_uac"][lab]
        cls = "bad" if not cs else ("warn" if lab in g["positive_only"] else "")
        H.append("<a href=\"#%s\" class=\"%s\">%s<span class=\"n\">%d</span></a>" % (anchor(lab), cls, e(lab), len(cs)))
    H.append("</nav>")

    # Middle
    H.append("<article>")
    for w in r["warnings"]:
        H.append("<div class=\"note-line warn\">%s</div>" % e(w))
    for s in r["stale"]:
        H.append("<div class=\"note-line warn\">Out of date: %s</div>" % e(s))
    if not r["requirement_scanned"]:
        H.append("<div class=\"note-line warn\">No requirement folder was found, so the requirement was not scanned for UAC labels.</div>")

    H.append("<h2 id=\"summary\">Summary</h2><div class=\"stats\">")
    kinds = ", ".join("%d %s" % (n, k) for k, n in sorted(r["kinds"].items())) or "none"
    stats = [
        ("UACs covered", "%d/%d" % (n_uac - n_unc, n_uac), "%d with no test case" % n_unc, "bad" if n_unc else "ok"),
        ("Edge cases covered", "%d/%d" % (n_ec - n_ec_unc, n_ec), "from the test analysis", "bad" if n_ec_unc else "ok"),
        ("Test cases", str(len(r["cases"])), kinds, ""),
        ("Smoke test cases", "%d/%d" % (len(r["smoke"]), len(r["journeys"])), "against journeys",
         "warn" if g["journeys_without_smoke"] else "ok"),
        ("With a note", str(noted), "conflicts, open questions, assumptions", "warn" if noted else ""),
        ("Open questions", str(len(r["open_questions"])) if r["questions_read"] else "?",
         "in questions-and-answers.md" if r["questions_read"] else "file not found", "warn" if r["open_questions"] else ""),
    ]
    for k, v, s, cls in stats:
        H.append("<div class=\"stat %s\"><div class=\"k\">%s</div><div class=\"v\">%s</div><div class=\"s\">%s</div></div>"
                 % (cls, e(k), e(v), e(s)))
    H.append("</div>")

    H.append("<h2 id=\"gaps\">Gaps</h2>")
    if not gaps:
        H.append("<div class=\"allclear\">None found. Every UAC and every edge case has a test case.</div>")
    flags = ("UACs covered by positive test cases only", "Smoke test cases")
    for head, lines in gaps:
        H.append("<div class=\"gap%s\"><b>%s</b><ul>%s</ul></div>"
                 % (" flag" if head in flags else "", e(head), "".join("<li>%s</li>" % e(x) for x in lines)))

    H.append("<h2 id=\"uacs\">UAC by UAC</h2>")
    for lab in r["order"]:
        cs = r["by_uac"][lab]
        cls = "bad" if not cs else ("warn" if lab in g["positive_only"] else "ok")
        ks = {}
        for c in cs:
            ks[c.get("type", "?")] = ks.get(c.get("type", "?"), 0) + 1
        kind_pills = "".join(pill("%d %s" % (n, k), KIND_CLASS.get(k, "")) for k, n in sorted(ks.items()))
        H.append("<section class=\"uac%s\" id=\"%s\"><div class=\"uac-head\"><span class=\"lab\">%s</span>%s<span class=\"sp\"></span>%s</div>"
                 % (" bad" if not cs else "", anchor(lab), e(lab), kind_pills,
                    pill("%d test case%s" % (len(cs), "" if len(cs) == 1 else "s"), cls)))
        H.append("<p class=\"wording\">%s</p>" % e(r["wording"].get(lab) or "Wording not in the test analysis."))
        if not cs:
            H.append("<div class=\"empty-case\">No test case covers this UAC.</div>")
        for c in cs:
            kind = c.get("type", "")
            meta = pill(kind or "kind not given", KIND_CLASS.get(kind, ""))
            meta += pill("P%s" % c["priority"] if c.get("priority") else "no priority")
            meta += pill("ADO %s" % c["ado"] if c.get("ado") else "not in ADO", "info" if c.get("ado") else "")
            H.append("<div class=\"case\"><div class=\"case-head\"><span class=\"id\">%s</span><span class=\"t\">%s</span>%s</div>"
                     % (e(c.get("id", "?")), e(full_title(r, c)), meta))
            exp = [s.get("expect") for s in (c.get("steps") or []) if s.get("expect")]
            if exp:
                H.append("<div class=\"exp-h\">Expected results</div><ol>%s</ol>" % "".join("<li>%s</li>" % e(x) for x in exp))
            note = coverage_note(c.get("note"))
            if note:
                H.append("<div class=\"cnote\">%s</div>" % e(note))
            H.append("</div>")
        H.append("</section>")

    H.append("<h2 id=\"questions\">Open questions</h2>")
    if not r["open_questions"]:
        H.append("<p>%s</p>" % ("None open." if r["questions_read"] else "questions-and-answers.md not found."))
    else:
        H.append("<div class=\"tbl\"><table><tr><th>No.</th><th>Question</th><th>For</th><th>Status</th><th>Test cases it affects</th></tr>")
        H += ["<tr><td class=\"mono\">%s</td><td>%s</td><td>%s</td><td>%s</td><td class=\"mono\">%s</td></tr>"
              % (e(q["no"]), e(q["question"]), e(q["for"]), e(q["status"]), e(", ".join(q["cases"]) or "none"))
              for q in r["open_questions"]]
        H.append("</table></div>")

    H.append("<h2 id=\"inputs\">Inputs</h2>")
    if r["documents"]:
        H.append("<p>The test design was built from these inputs.</p>")
        H.append("<div class=\"tbl\"><table><tr><th>Source</th><th>File</th><th>Version</th></tr>")
        H += ["<tr><td>%s</td><td class=\"mono\">%s</td><td>%s</td></tr>"
              % (e(d.get("source", "")), e(d.get("file", "")), e(d.get("version", ""))) for d in r["documents"]]
        H.append("</table></div>")
    else:
        H.append("<p>The test design records no inputs.</p>")
    H.append("</article>")

    # Right: what needs the reviewer's eye, as cards.
    H.append("<aside aria-label=\"Needs a look\"><div class=\"top\"><b>Needs a look</b>"
             "<div class=\"sub\">%d gap list%s, %d open question%s</div></div><div class=\"list\">"
             % (len(gaps), "" if len(gaps) == 1 else "s", len(r["open_questions"]), "" if len(r["open_questions"]) == 1 else "s"))
    H.append("<div class=\"grp\">Gaps</div>")
    if not (g["uncovered"] or g["not_in_design"] or g["edge_cases_uncovered"] or g["positive_only"] or g["journeys_without_smoke"]):
        H.append("<div class=\"card\"><div class=\"empty\">No gaps.</div></div>")
    for lab in g["uncovered"]:
        H.append("<a class=\"card\" href=\"#%s\"><div class=\"row\"><span class=\"qid\">%s</span>%s</div><div class=\"text\">%s</div></a>"
                 % (anchor(lab), e(lab), pill("No test case", "bad"), e(r["wording"].get(lab) or "Wording not in the test analysis.")))
    for lab in g["not_in_design"]:
        if lab in g["uncovered"]:
            continue
        H.append("<div class=\"card\"><div class=\"row\"><span class=\"qid\">%s</span>%s</div><div class=\"text\">In the requirement, not listed in the test design.</div></div>"
                 % (e(lab), pill("Not in design", "bad")))
    for ec in g["edge_cases_uncovered"]:
        H.append("<div class=\"card\"><div class=\"row\"><span class=\"qid\">%s</span>%s%s</div><div class=\"text\">%s</div><div class=\"src\">%s</div></div>"
                 % (e(ec["label"]), pill("No test case", "bad"), pill(ec["kind"] or "kind not given"), e(ec["text"]),
                    e(", ".join(ec["uacs"]) or "no UAC")))
    for lab in g["positive_only"]:
        H.append("<a class=\"card\" href=\"#%s\"><div class=\"row\"><span class=\"qid\">%s</span>%s</div><div class=\"text\">Covered by positive test cases only.</div></a>"
                 % (anchor(lab), e(lab), pill("Flag", "warn")))
    if g["journeys_without_smoke"]:
        H.append("<div class=\"card\"><div class=\"row\">%s</div><div class=\"text\">%d journeys, %d smoke test cases.</div></div>"
                 % (pill("Smoke", "warn"), len(r["journeys"]), len(r["smoke"])))
    if r["open_questions"]:
        H.append("<div class=\"grp\">Open questions</div>")
        for q in r["open_questions"]:
            H.append("<a class=\"card\" href=\"#questions\"><div class=\"row\"><span class=\"qid\">%s</span>%s%s</div><div class=\"text\">%s</div><div class=\"src\">Test cases: %s</div></a>"
                     % (e(q["no"]), pill(q["for"]), pill(q["status"], "warn"), e(q["question"]), e(", ".join(q["cases"]) or "none")))
    H.append("</div></aside></div></div>")
    H.append("<script>%s</script></body></html>" % THEME_JS)
    return "\n".join(H)


def run(root, warnings=(), today=None):
    root = Path(root)
    r = build(root, warnings, today or datetime.date.today().isoformat())
    out = root / OUT_DIR
    out.mkdir(exist_ok=True)
    md_path, html_path = out / (OUT_NAME + ".md"), out / (OUT_NAME + ".html")
    md_path.write_text(write_md(r), encoding="utf-8")
    html_path.write_text(write_html(r), encoding="utf-8")
    g = r["gaps"]
    return {
        "files": [str(md_path), str(html_path)],
        "module": r["module"], "feature": r["feature"],
        "uacs": len(r["order"]), "test_cases": len(r["cases"]), "kinds": r["kinds"],
        "uncovered_uacs": g["uncovered"], "not_in_design": g["not_in_design"],
        "positive_only": g["positive_only"],
        "uncovered_edge_cases": [x["label"] for x in g["edge_cases_uncovered"]],
        "edge_cases": len(r["edge_cases"]),
        "journeys": len(r["journeys"]), "smoke": r["smoke"],
        "open_questions": [q["no"] for q in r["open_questions"]],
        "stale": r["stale"], "warnings": r["warnings"],
    }


def main(argv=None):
    p = argparse.ArgumentParser(description="Build the coverage review page of a feature workspace.")
    p.add_argument("--dir", default=".")
    p.add_argument("--warning", action="append", default=[])
    a = p.parse_args(argv)
    try:
        res = run(a.dir, a.warning)
    except InputError as err:
        print(str(err))
        return 1
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
