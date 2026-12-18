#!/usr/bin/env python3
"""Publish the DBA's SQL standards to phr-foundry and the PHR-X wiki, and check that every copy matches.

Standard library only. Run with `python -I sync_standards.py <command> ...`.

Commands
  locate [ROOT]                 find the three source files by content (NEW standard, OLD standard, review SKILL.md)
  remember --new P --old P --skill P   save the confirmed source paths to .sql-standards-sync.json (cwd)
  recall                        print the saved source paths and whether each still exists
  validate --new P --old P --skill P   check the source files themselves (any subset)
  rules-export --new P [--out F]       print (or write) the generated wiki Rules page for the NEW standard
  check [--new P --old P --skill P]    compare every target with the source (or, with no source, phr-foundry main)
  update --new P --old P --skill P [--dry-run] [--confirm-wiki] [--skip-wiki] [--skip-foundry]

Exit codes: 0 ok, 1 drift / validation errors, 2 usage or input error, 3 remote call failed.
"""

from __future__ import annotations

import argparse
import base64
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE.parent
DEFAULT_TARGETS = SKILL_DIR / "targets.json"
STATE_FILE = ".sql-standards-sync.json"
ADO_RESOURCE = "499b84ac-1321-427f-aa17-267ca6975798"

TITLES = {"new": "PeoplesHR SQL Standards", "old": "SQL Script Standards"}
SKILL_NAMES = ("sql-standards-review", "phx-sql-standards-review")
ROLES = ("new", "old", "skill")

ID = r"[A-Z]{2,4}-\d{2}"
LEVELS = r"MUST|SHOULD|MAY|RETIRED"
RE_RULE_BULLET = re.compile(r"\*\*\[(" + LEVELS + r")\]\s*`(" + ID + r")`\*\*")
RE_RULE_INLINE = re.compile(r"\(`(" + ID + r")`,\s*\[(" + LEVELS + r")\]\)")
RE_RULE_ROW = re.compile(r"^\|\s*(" + ID + r")\s*\|\s*(MUST|SHOULD|MAY|—|-)\s*\|")
RE_RULE_JSON = re.compile(r'"id":\s*"(' + ID + r')"')
RE_ID = re.compile(r"\b" + ID + r"\b")
RE_ANCHOR_LINK = re.compile(r"\[([^\]\n]+)\]\(#[^)\s]*\)")
RE_ADO_URL = re.compile(r"https://dev\.azure\.com/[^\s)\]]+")
RE_VERSION = re.compile(r"\|\s*\*\*Version\*\*\s*\|\s*([0-9][0-9A-Za-z.\-]*)\s*\|")

CATEGORIES = {
    "NC": "naming", "FMT": "formatting", "QRY": "query_structure", "AGG": "aggregation",
    "DTY": "data_types", "PERF": "performance", "TXN": "transactions", "ERR": "error_handling",
    "SEC": "security", "CMT": "documentation", "SPF": "stored_procs", "VCM": "migrations",
    "TST": "testing", "DEP": "deployment",
}

RULES_LINK_MARK = "A machine-readable export of this checklist"
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "bin", "obj", ".idea", ".vs"}


class SyncError(Exception):
    def __init__(self, msg: str, code: int = 3):
        super().__init__(msg)
        self.code = code


# --------------------------------------------------------------------------- text helpers

def read_text(path: Path) -> str:
    return norm_eol(path.read_bytes().decode("utf-8-sig"))


def norm_eol(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in text.split("\n")).rstrip("\n") + "\n"


def first_heading(text: str) -> str | None:
    in_front = False
    for i, line in enumerate(text.split("\n")[:60]):
        if i == 0 and line.strip() == "---":
            in_front = True
            continue
        if in_front:
            if line.strip() == "---":
                in_front = False
            continue
        if line.startswith("# "):
            return line[2:].strip()
    return None


def frontmatter_name(text: str) -> str | None:
    lines = text.split("\n")
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:40]:
        if line.strip() == "---":
            return None
        m = re.match(r"name:\s*['\"]?([A-Za-z0-9_\-]+)", line)
        if m:
            return m.group(1)
    return None


def doc_version(text: str) -> str | None:
    m = RE_VERSION.search(text)
    return m.group(1) if m else None


def detect_role(text: str) -> str | None:
    name = frontmatter_name(text)
    if name in SKILL_NAMES:
        return "skill"
    head = first_heading(text)
    for role, title in TITLES.items():
        if head == title:
            return role
    return None


def strip_code_blocks(lines: list[str]) -> list[tuple[int, str]]:
    """Return (index, line) for lines outside fenced code blocks."""
    out, fence = [], False
    for i, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            fence = not fence
            continue
        if not fence:
            out.append((i, line))
    return out


def body_and_appendix(text: str) -> tuple[list[str], list[str]]:
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if re.match(r"^## Appendix\b", line):
            return lines[:i], lines[i:]
    return lines, []


def section_of(lines: list[str], idx: int) -> str:
    for j in range(idx, -1, -1):
        m = re.match(r"^#{2,3}\s+([0-9]+(?:\.[0-9]+)?)\.?\s", lines[j])
        if m:
            return m.group(1)
    return ""


def rule_definitions(text: str) -> list[dict]:
    """Rules defined in the body of a standards document (not the appendices)."""
    body, _ = body_and_appendix(text)
    rules = []
    for idx, line in strip_code_blocks(body):
        for m in RE_RULE_BULLET.finditer(line):
            rules.append({"id": m.group(2), "level": m.group(1), "line": idx, "text": line, "kind": "bullet",
                          "start": m.end()})
        for m in RE_RULE_INLINE.finditer(line):
            rules.append({"id": m.group(1), "level": m.group(2), "line": idx, "text": line, "kind": "inline",
                          "start": m.start()})
    return rules


def rule_lines(text: str) -> dict[str, str]:
    """Every rule-bearing line keyed by ID (with an occurrence suffix when an ID repeats), for diffs."""
    out: dict[str, str] = {}
    seen: dict[str, int] = {}
    lines = text.split("\n")
    if "```json" in text:
        for line in lines:
            m = RE_RULE_JSON.search(line)
            if m:
                out[m.group(1)] = line.strip()
        return out
    for _, line in strip_code_blocks(lines):
        ids = [m.group(2) for m in RE_RULE_BULLET.finditer(line)]
        ids += [m.group(1) for m in RE_RULE_INLINE.finditer(line)]
        m = RE_RULE_ROW.match(line)
        if m:
            ids.append(m.group(1))
        for rid in ids:
            n = seen.get(rid, 0)
            seen[rid] = n + 1
            out[rid if n == 0 else f"{rid}#{n + 1}"] = line.strip()
    return out


def expand_ids(fragment: str) -> tuple[set[str], set[str]]:
    """IDs named in a checklist fragment: (explicit, from-ranges). `A-04`–`A-07` expands within one prefix."""
    explicit, ranged = set(), set()
    for m in re.finditer(r"`(" + ID + r")`\s*[–—-]\s*`(" + ID + r")`", fragment):
        a, b = m.group(1), m.group(2)
        pa, na = a.rsplit("-", 1)
        pb, nb = b.rsplit("-", 1)
        if pa == pb:
            for n in range(int(na), int(nb) + 1):
                ranged.add(f"{pa}-{n:02d}")
    for m in re.finditer(r"`(" + ID + r")`", fragment):
        explicit.add(m.group(1))
    return explicit, ranged


def checklist_section(text: str) -> str:
    lines = text.split("\n")
    start = None
    for i, line in enumerate(lines):
        if line.startswith("## ") and "Quick-Reference Checklist" in line:
            start = i
            continue
        if start is not None and line.startswith("## "):
            return "\n".join(lines[start:i])
    return "\n".join(lines[start:]) if start is not None else ""


# --------------------------------------------------------------------------- wiki rewrites

def strip_anchor_links(text: str) -> str:
    lines = text.split("\n")
    keep = {i for i, _ in strip_code_blocks(lines)}
    return "\n".join(RE_ANCHOR_LINK.sub(r"\1", line) if i in keep else line for i, line in enumerate(lines))


def add_rules_link(text: str, rules_url: str) -> str:
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("## ") and "Quick-Reference Checklist" in line:
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            while j < len(lines) and lines[j].strip():
                j += 1
            para = (f"{RULES_LINK_MARK} — `{{id, level, category, section, summary}}` per rule — is maintained "
                    f"alongside this document at [PeoplesHR SQL Standards — Rules Export]({rules_url}), for tooling "
                    "and AI agents that want structured access instead of parsing markdown. If the two ever "
                    "disagree, this document is authoritative.")
            return "\n".join(lines[:j] + ["", para] + lines[j:])
    return text


def wiki_render(role: str, source: str, rules_url: str | None) -> str:
    out = strip_anchor_links(source)
    if role == "new" and rules_url:
        out = add_rules_link(out, rules_url)
    return norm_eol(out)


def foundry_render(role: str, source: str, cfg: dict) -> str:
    if role != "skill":
        return source
    name = cfg["roles"]["skill"]["skill_name"]
    return re.sub(r"(?m)^(name:\s*)['\"]?sql-standards-review['\"]?\s*$", r"\g<1>" + name, source, count=1)


def cosmetic_norm(text: str) -> str:
    """Normalisation used only to tell cosmetic drift from content drift."""
    lines = [ln for ln in strip_anchor_links(text).split("\n") if RULES_LINK_MARK not in ln]
    out = "\n".join(lines)
    out = RE_ADO_URL.sub("<ado-url>", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return norm_eol(out)


# --------------------------------------------------------------------------- rules export

ABBREV = ("e.g.", "i.e.", "vs.", "etc.", "approx.", "incl.")


def strip_md(s: str) -> str:
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = s.replace("**", "").replace("`", "")
    return re.sub(r"\s+", " ", s).strip()


def first_sentence(s: str) -> str:
    """Text up to the first sentence end outside brackets; ignores abbreviations and ellipses."""
    guarded = s
    for i, ab in enumerate(ABBREV):
        guarded = guarded.replace(ab, f"\x00{i}\x00")
    depth, end = 0, len(guarded)
    for i, ch in enumerate(guarded):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        elif ch in ".!?" and depth == 0:
            prev = guarded[i - 1] if i else ""
            nxt = guarded[i + 1] if i + 1 < len(guarded) else ""
            if prev != "." and nxt.isspace() and i + 2 < len(guarded) and guarded[i + 2] != ".":
                end = i + 1
                break
    out = guarded[:end]
    for i, ab in enumerate(ABBREV):
        out = out.replace(f"\x00{i}\x00", ab)
    return out.strip()


def rule_summary(rule: dict) -> str:
    line = rule["text"]
    if rule["kind"] == "bullet":
        rest = line[rule["start"]:]
    else:
        lead = line[: rule["start"]].strip().lstrip("-* ").strip()
        tail = line[rule["start"]:]
        tail = re.sub(r"^\(`" + ID + r"`,\s*\[[A-Z]+\]\)\s*:?\**\s*:?", "", tail)
        rest = f"{lead.rstrip(':* ')}: {tail}"
    return first_sentence(strip_md(rest))


def rules_export(new_text: str, std_url: str | None) -> str:
    lines = new_text.split("\n")
    seen, rules = set(), []
    for r in rule_definitions(new_text):
        if r["level"] != "MUST" or r["id"] in seen:
            continue
        seen.add(r["id"])
        rules.append({
            "id": r["id"], "level": "MUST", "category": CATEGORIES.get(r["id"].split("-")[0], "other"),
            "section": section_of(lines, r["line"]), "summary": rule_summary(r),
        })
    version = doc_version(new_text) or ""
    url = std_url or "PeoplesHR SQL Standards"
    note = ("Machine-readable export of Appendix B: every [MUST] rule in the source document, by ID. SHOULD/MAY "
            "rules are intentionally excluded, matching Appendix B's scope. If this file and the markdown document "
            "ever disagree, the markdown document is authoritative.")
    head = {"document": TITLES["new"], "version": version, "generated_by": "phx-sql-standards-sync", "note": note}
    body = ",\n".join("    " + json.dumps(r, ensure_ascii=False).replace('{"', '{ "').replace('"}', '" }')
                      for r in rules)
    head_json = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in head.items())
    intro_link = f"[PeoplesHR SQL Standards]({url})" if std_url else "PeoplesHR SQL Standards"
    return norm_eol(
        "# PeoplesHR SQL Standards — Rules Export\n\n"
        f"Machine-readable export of Appendix B: Quick-Reference Checklist from {intro_link} — every `[MUST]` rule "
        "in the source document, by ID. `SHOULD`/`MAY` rules are intentionally excluded, matching Appendix B's "
        "scope. Generated by the `phx-sql-standards-sync` skill from the source document: do not edit this page "
        "by hand.\n\n"
        "If this export and the markdown document ever disagree, the markdown document is authoritative.\n\n"
        "```json\n{\n" + head_json + ',\n  "rules": [\n' + body + "\n  ]\n}\n```\n"
    )


# --------------------------------------------------------------------------- validation

def validate_doc(role: str, text: str) -> tuple[list[str], list[str]]:
    errors, warns = [], []
    if first_heading(text) != TITLES[role]:
        errors.append(f"first heading is not '# {TITLES[role]}'")
    if not doc_version(text):
        errors.append("Document Control table has no **Version** row")
    defs = [r for r in rule_definitions(text)]
    counts: dict[str, int] = {}
    for r in defs:
        counts[r["id"]] = counts.get(r["id"], 0) + 1
    dups = sorted(k for k, v in counts.items() if v > 1)
    if dups:
        errors.append("rule IDs defined more than once: " + ", ".join(dups))
    must = {r["id"] for r in defs if r["level"] == "MUST"}
    not_must = {r["id"] for r in defs if r["level"] != "MUST"}
    checklist = checklist_section(text)
    if not checklist:
        warns.append("no 'Quick-Reference Checklist' appendix found")
    else:
        explicit, ranged = expand_ids(checklist)
        listed = explicit | ranged
        missing = sorted(must - listed)
        if missing:
            warns.append("[MUST] rules missing from the Quick-Reference Checklist: " + ", ".join(missing))
        extra = sorted(i for i in explicit if i in not_must)
        if extra:
            warns.append("Quick-Reference Checklist names rules that are not [MUST] in the body: " + ", ".join(extra))
        unknown = sorted(i for i in explicit if i not in counts)
        if unknown:
            warns.append("Quick-Reference Checklist names rule IDs the body never defines: " + ", ".join(unknown))
    sections = set()
    for line in text.split("\n"):
        m = re.match(r"^#{2,4}\s+([0-9]+(?:\.[0-9]+)*)\.?\s", line)
        if m:
            sections.add(m.group(1))
    lines = text.split("\n")
    bad = sorted({m.group(1) for _, line in strip_code_blocks(lines)
                  for m in re.finditer(r"§\s?([0-9]+(?:\.[0-9]+)*)", line) if m.group(1) not in sections})
    if bad:
        warns.append("§ references to sections that do not exist: " + ", ".join("§" + b for b in bad))
    for _, line in strip_code_blocks(lines):
        if line.count(" · ") >= 10 and not RE_ID.search(line):
            long_items = [it.strip() for it in line.split(" · ") if len(it.split()) >= 4]
            if long_items:
                warns.append("ER-group list items that may be missing a ' · ' separator: " + ", ".join(long_items))
    return errors, warns


def validate_skill(text: str, docs: dict[str, str]) -> tuple[list[str], list[str]]:
    errors, warns = [], []
    if frontmatter_name(text) not in SKILL_NAMES:
        errors.append("SKILL.md frontmatter name is not sql-standards-review / phx-sql-standards-review")
    rows = {RE_RULE_ROW.match(ln).group(1) for ln in text.split("\n") if RE_RULE_ROW.match(ln)}
    for role, doc in docs.items():
        live = {r["id"] for r in rule_definitions(doc) if r["level"] != "RETIRED"}
        missing = sorted(live - rows)
        if missing:
            warns.append(f"{role.upper()} rules with no row in the review SKILL.md tables (the reviewer will never "
                         "cite them): " + ", ".join(missing))
    return errors, warns


def run_validate(sources: dict[str, Path]) -> tuple[bool, list[str]]:
    texts = {r: read_text(p) for r, p in sources.items()}
    report, ok = [], True
    for role in ROLES:
        if role not in texts:
            continue
        if role == "skill":
            errs, warns = validate_skill(texts[role], {r: t for r, t in texts.items() if r != "skill"})
        else:
            errs, warns = validate_doc(role, texts[role])
        ver = doc_version(texts[role]) if role != "skill" else None
        report.append(f"{role.upper():5} {sources[role]}" + (f"  (version {ver})" if ver else ""))
        report += [f"  ERROR  {e}" for e in errs] + [f"  warn   {w}" for w in warns]
        if not errs and not warns:
            report.append("  ok")
        ok = ok and not errs
    return ok, report


# --------------------------------------------------------------------------- locate / remember

def locate(root: Path, include_cache: bool) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {r: [] for r in ROLES}
    dirs_seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirs_seen += 1
        if dirs_seen > 60000:
            break
        parts = Path(dirpath).parts
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        if not include_cache and any(p == "plugins" and i > 0 and parts[i - 1] == ".claude"
                                     for i, p in enumerate(parts)):
            dirnames[:] = []
            continue
        for fn in filenames:
            if not fn.lower().endswith(".md"):
                continue
            p = Path(dirpath) / fn
            try:
                with open(p, "rb") as fh:
                    head = norm_eol(fh.read(6000).decode("utf-8-sig", errors="replace"))
            except OSError:
                continue
            role = detect_role(head)
            if role:
                found[role].append({"path": str(p.resolve()), "version": doc_version(head),
                                    "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))})
    return found


def state_path() -> Path:
    return Path.cwd() / STATE_FILE


def load_state() -> dict:
    p = state_path()
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


# --------------------------------------------------------------------------- remotes

def run(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    exe = shutil.which(cmd[0])
    if not exe:
        raise SyncError(f"'{cmd[0]}' is not on PATH", 2)
    res = subprocess.run([exe] + cmd[1:], cwd=cwd, capture_output=True)
    if check and res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise SyncError(f"{' '.join(cmd[:3])} … failed: {err}")
    return res


def gh_raw(repo: str, path: str, ref: str) -> str | None:
    res = run(["gh", "api", f"repos/{repo}/contents/{path}?ref={urllib.parse.quote(ref, safe='')}",
               "-H", "Accept: application/vnd.github.raw"], check=False)
    if res.returncode != 0:
        if b"404" in res.stderr or b"Not Found" in res.stderr:
            return None
        raise SyncError(f"GitHub read of {repo}/{path}@{ref} failed: {res.stderr.decode(errors='replace')}")
    return norm_eol(res.stdout.decode("utf-8-sig"))


def gh_json(args: list[str]):
    return json.loads(run(["gh"] + args).stdout.decode("utf-8") or "null")


class Wiki:
    def __init__(self, cfg: dict):
        a = cfg["ado"]
        self.base = f"{a['org']}/{urllib.parse.quote(a['project'])}/_apis/wiki/wikis/{urllib.parse.quote(a['wiki'])}"
        self.web = f"{a['org']}/{urllib.parse.quote(a['project'])}/_wiki/wikis/{urllib.parse.quote(a['wiki'])}"
        self._auth = None
        self.allowed = [p.rstrip("/") + "/" for p in a.get("allowed_write_prefixes", [])]

    def check_writable(self, path: str) -> None:
        if not self.allowed:
            raise SyncError("targets.json has no ado.allowed_write_prefixes: refusing every wiki write", 2)
        if not any((path.rstrip("/") + "/").startswith(p) for p in self.allowed):
            raise SyncError(f"wiki path {path} is outside the allowed write prefixes {self.allowed}; "
                            "it is never written by this skill", 2)

    def auth(self) -> str:
        if self._auth:
            return self._auth
        pat = os.environ.get("AZURE_DEVOPS_EXT_PAT")
        if pat:
            self._auth = "Basic " + base64.b64encode(f":{pat}".encode()).decode()
        else:
            res = run(["az", "account", "get-access-token", "--resource", ADO_RESOURCE, "--query", "accessToken",
                       "-o", "tsv"], check=False)
            token = res.stdout.decode().strip()
            if res.returncode != 0 or not token:
                raise SyncError("no Azure DevOps credentials: run `az login`, or set AZURE_DEVOPS_EXT_PAT")
            self._auth = "Bearer " + token
        return self._auth

    def _url(self, path: str, content: bool) -> str:
        q = {"path": path, "api-version": "7.1"}
        if content:
            q["includeContent"] = "true"
        return f"{self.base}/pages?{urllib.parse.urlencode(q)}"

    def page_url(self, path: str, page_id=None) -> str:
        if page_id:
            return f"{self.web}/{page_id}/{urllib.parse.quote(path.rstrip('/').split('/')[-1])}"
        return f"{self.web}?pagePath={urllib.parse.quote(path)}"

    def get(self, path: str) -> dict | None:
        req = urllib.request.Request(self._url(path, True), headers={"Authorization": self.auth()})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return {"content": norm_eol(data.get("content", "")), "etag": resp.headers.get("ETag"),
                        "id": data.get("id"), "url": self.page_url(path, data.get("id"))}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise SyncError(f"wiki read of {path} failed: HTTP {e.code} {e.read()[:300]!r}")
        except urllib.error.URLError as e:
            raise SyncError(f"wiki read of {path} failed: {e.reason}")

    def put(self, path: str, content: str, etag: str | None) -> dict:
        self.check_writable(path)
        body = json.dumps({"content": content}).encode("utf-8")
        headers = {"Authorization": self.auth(), "Content-Type": "application/json"}
        if etag:
            headers["If-Match"] = etag
        req = urllib.request.Request(self._url(path, False), data=body, headers=headers, method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return {"id": data.get("id"), "url": self.page_url(path, data.get("id"))}
        except urllib.error.HTTPError as e:
            detail = e.read()[:400].decode("utf-8", errors="replace")
            if e.code in (409, 412):
                raise SyncError(f"wiki page {path} changed since it was read (HTTP {e.code}); re-run update")
            raise SyncError(f"wiki write of {path} failed: HTTP {e.code} {detail}")


# --------------------------------------------------------------------------- comparison

def compare(expected: str | None, actual: str | None) -> dict:
    if actual is None:
        return {"status": "MISSING"}
    if expected is None:
        return {"status": "SKIPPED"}
    if expected == actual:
        return {"status": "IN SYNC"}
    if cosmetic_norm(expected) == cosmetic_norm(actual):
        return {"status": "IN SYNC", "cosmetic": True}
    diff = list(difflib.unified_diff(actual.split("\n"), expected.split("\n"), "current", "source", lineterm="", n=1))
    plus = sum(1 for d in diff if d.startswith("+") and not d.startswith("+++"))
    minus = sum(1 for d in diff if d.startswith("-") and not d.startswith("---"))
    src_rules, cur_rules = rule_lines(expected), rule_lines(actual)
    strip = lambda k: k.split("#")[0]  # noqa: E731
    added = sorted({strip(k) for k in src_rules.keys() - cur_rules.keys()})
    removed = sorted({strip(k) for k in cur_rules.keys() - src_rules.keys()})
    changed = sorted({strip(k) for k in src_rules.keys() & cur_rules.keys() if src_rules[k] != cur_rules[k]})
    return {"status": "DRIFT", "plus": plus, "minus": minus, "added": added, "removed": removed,
            "changed": changed, "diff": "\n".join(diff)}


def fmt_result(name: str, res: dict, extra: str = "") -> list[str]:
    st = res["status"]
    head = f"  {st:8} {name}{extra}"
    if res.get("cosmetic"):
        head += "  (cosmetic differences only: anchor links / wiki URLs)"
    out = [head]
    if st == "DRIFT":
        out.append(f"           {res['plus']} line(s) to add, {res['minus']} to remove")
        for key, label in (("added", "rules only in source"), ("removed", "rules only in target"),
                           ("changed", "rules worded differently")):
            if res[key]:
                ids = res[key]
                shown = ", ".join(ids[:15]) + (f" … and {len(ids) - 15} more" if len(ids) > 15 else "")
                out.append(f"           {label}: {shown}")
    return out


def write_diff(diff_dir: Path, name: str, res: dict) -> str | None:
    if res.get("status") != "DRIFT":
        return None
    diff_dir.mkdir(parents=True, exist_ok=True)
    fn = diff_dir / (re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip("/")) + ".diff")
    fn.write_text(res["diff"] + "\n", encoding="utf-8")
    return str(fn)


def find_sync_pr(cfg: dict) -> dict | None:
    f = cfg["foundry"]
    prs = gh_json(["pr", "list", "--repo", f["repo"], "--state", "open", "--limit", "50",
                   "--json", "number,url,headRefName,headRepositoryOwner,headRepository"])
    for pr in prs or []:
        if pr["headRefName"].startswith(f["branch_prefix"]):
            owner = (pr.get("headRepositoryOwner") or {}).get("login")
            name = (pr.get("headRepository") or {}).get("name") or f["repo"].split("/")[1]
            return {"url": pr["url"], "branch": pr["headRefName"], "repo": f"{owner}/{name}" if owner else f["repo"]}
    return None


def build_expected(cfg: dict, wiki: Wiki | None, texts: dict[str, str], current_wiki: dict) -> dict:
    """Desired content per target: {('foundry', role): text, ('wiki', path): text}."""
    exp: dict = {}
    for role, text in texts.items():
        exp[("foundry", role)] = foundry_render(role, text, cfg)
        for w in cfg["roles"][role].get("wiki", []):
            rules_path = w.get("rules")
            rules_url = None
            if rules_path:
                page = current_wiki.get(rules_path)
                rules_url = page["url"] if page else (wiki.page_url(rules_path) if wiki else rules_path)
                std_page = current_wiki.get(w["path"])
                std_url = std_page["url"] if std_page else (wiki.page_url(w["path"]) if wiki else w["path"])
                exp[("wiki", rules_path)] = rules_export(text, std_url)
            exp[("wiki", w["path"])] = wiki_render(role, text, rules_url)
    return exp


def wiki_paths(cfg: dict, roles) -> list[str]:
    out = []
    for role in roles:
        for w in cfg["roles"][role].get("wiki", []):
            out.append(w["path"])
            if w.get("rules"):
                out.append(w["rules"])
    return out


def run_check(cfg: dict, sources: dict[str, Path], diff_dir: Path) -> tuple[bool, list[str], dict]:
    f = cfg["foundry"]
    report, drift = [], False
    if sources:
        texts = {r: read_text(p) for r, p in sources.items()}
        ref_label = "the local source files"
    else:
        texts = {}
        for role in ROLES:
            t = gh_raw(f["repo"], cfg["roles"][role]["foundry"], f["base"])
            if t is None:
                raise SyncError(f"{cfg['roles'][role]['foundry']} is missing from {f['repo']}@{f['base']}")
            if role == "skill":
                t = re.sub(r"(?m)^(name:\s*)phx-sql-standards-review\s*$", r"\1sql-standards-review", t, count=1)
            texts[role] = t
        ref_label = f"{f['repo']}@{f['base']} (no local source given)"
    report.append(f"Reference: {ref_label}")
    skipped = [r for r in ROLES if r not in texts]

    wiki = Wiki(cfg)
    current = {p: wiki.get(p) for p in wiki_paths(cfg, ROLES)}
    expected = build_expected(cfg, wiki, texts, current)

    pr = find_sync_pr(cfg)
    branches = [("main", f["repo"], f["base"])] if sources else []
    if pr:
        branches.append((f"PR {pr['url']}", pr["repo"], pr["branch"]))
    for label, repo, ref in branches:
        report.append(f"\nphr-foundry {label}:")
        for role in ROLES:
            path = cfg["roles"][role]["foundry"]
            if role in skipped:
                report.append(f"  SKIPPED  {path}  (no source given for {role.upper()})")
                continue
            res = compare(expected[("foundry", role)], gh_raw(repo, path, ref))
            drift |= res["status"] in ("DRIFT", "MISSING")
            report += fmt_result(path, res)
            d = write_diff(diff_dir, f"foundry-{label.split()[0]}-{path}", res)
            if d:
                report.append(f"           diff: {d}")
    if sources and not pr:
        report.append("\nphr-foundry: no open sync pull request")

    report.append("\nWiki (PHR-X.wiki):")
    for role in ROLES:
        for w in cfg["roles"][role].get("wiki", []):
            for path in [w["path"]] + ([w["rules"]] if w.get("rules") else []):
                if role in skipped:
                    report.append(f"  SKIPPED  {path}  (no source given for {role.upper()})")
                    continue
                page = current.get(path)
                res = compare(expected[("wiki", path)], page["content"] if page else None)
                drift |= res["status"] in ("DRIFT", "MISSING")
                extra = ""
                if page and role != "skill" and not path == w.get("rules"):
                    pv, sv = doc_version(page["content"]), doc_version(texts[role])
                    if res["status"] == "DRIFT" and pv and pv == sv:
                        extra = f"  (warning: content differs but both say version {sv})"
                report += fmt_result(path, res, extra)
                d = write_diff(diff_dir, f"wiki-{path}", res)
                if d:
                    report.append(f"           diff: {d}")
    return not drift, report, {"expected": expected, "current": current, "texts": texts, "pr": pr}


# --------------------------------------------------------------------------- foundry PR

def bump_minor(v: str) -> str:
    parts = v.split(".")
    return f"{parts[0]}.{int(parts[1]) + 1}.0"


def foundry_pr(cfg: dict, texts: dict[str, str], summary: list[str], dry_run: bool) -> str:
    f = cfg["foundry"]
    repo = f["repo"]
    name = repo.split("/")[1]
    perms = gh_json(["api", f"repos/{repo}", "--jq", ".permissions"]) or {}
    login = run(["gh", "api", "user", "--jq", ".login"]).stdout.decode().strip()
    if perms.get("push"):
        push_repo = repo
    else:
        res = run(["gh", "api", f"repos/{login}/{name}"], check=False)
        fork = json.loads(res.stdout.decode() or "{}") if res.returncode == 0 else {}
        if not (fork.get("fork") and (fork.get("parent") or {}).get("full_name") == repo):
            raise SyncError(f"you have no push access to {repo} and no fork of it under {login}. Create the fork "
                            f"after the DBA agrees (`gh repo fork {repo} --clone=false`), then re-run.", 3)
        push_repo = f"{login}/{name}"
    versions = "-".join(f"{r}-{doc_version(texts[r])}" for r in ("new", "old") if r in texts and doc_version(texts[r]))
    branch = f"{f['branch_prefix']}-{versions or 'skill'}"
    if dry_run:
        return f"(dry run) would push branch {branch} to {push_repo} and open a PR into {repo}:{f['base']}"

    tmp = Path(tempfile.mkdtemp(prefix="phr-foundry-sync-"))
    run(["git", "clone", "--quiet", "--depth", "1", "--branch", f["base"], f"https://github.com/{repo}.git", str(tmp)])
    if push_repo != repo:
        run(["git", "remote", "add", "push", f"https://github.com/{push_repo}.git"], cwd=tmp)
    remote = "push" if push_repo != repo else "origin"
    base_plugin = json.loads((tmp / f["plugin_json"]).read_text(encoding="utf-8"))["version"]
    exists = run(["git", "ls-remote", "--exit-code", "--heads", remote, branch], cwd=tmp, check=False).returncode == 0
    if exists:
        run(["git", "fetch", "--quiet", "--depth", "1", remote, branch], cwd=tmp)
        run(["git", "checkout", "--quiet", "-b", branch, "FETCH_HEAD"], cwd=tmp)
    else:
        run(["git", "checkout", "--quiet", "-b", branch], cwd=tmp)

    for role, text in texts.items():
        dest = tmp / cfg["roles"][role]["foundry"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(foundry_render(role, text, cfg).encode("utf-8"))
    pj = tmp / f["plugin_json"]
    cur = json.loads(pj.read_text(encoding="utf-8"))["version"]
    bumped = None
    if cur == base_plugin:
        bumped = bump_minor(cur)
        pj.write_text(re.sub(r'("version"\s*:\s*")' + re.escape(cur) + '"', r"\g<1>" + bumped + '"',
                             pj.read_text(encoding="utf-8"), count=1), encoding="utf-8")
        for rule in f.get("version_prose", []):
            p = tmp / rule["file"]
            text = p.read_text(encoding="utf-8")
            find = rule["find"].format(old=cur, new=bumped)
            n = text.count(find)
            if n != 1:
                raise SyncError(f"version prose '{find}' found {n} times in {rule['file']} (expected exactly 1); "
                                "update version_prose in targets.json", 2)
            p.write_text(text.replace(find, rule["replace"].format(old=cur, new=bumped)), encoding="utf-8")
    run(["git", "add", "-A"], cwd=tmp)
    if run(["git", "diff", "--cached", "--quiet"], cwd=tmp, check=False).returncode == 0:
        msg = "phr-foundry already matches the source on that branch; nothing to commit"
    else:
        title = "docs(dba-kit): sync SQL standards from the DBA's source" + (f" ({versions})" if versions else "")
        run(["git", "commit", "--quiet", "-m", title + ("\n\ndba-kit " + cur + " -> " + bumped if bumped else "")],
            cwd=tmp)
        run(["git", "push", "--quiet", remote, branch], cwd=tmp)
        msg = f"pushed {branch} to {push_repo}"
    pr = find_sync_pr(cfg)
    if pr and pr["branch"] == branch:
        url = pr["url"]
    else:
        body = ("Generated by the `phx-sql-standards-sync` skill from the DBA's source files.\n\n"
                + "```\n" + "\n".join(summary) + "\n```\n"
                + (f"\n`dba-kit` version {cur} → {bumped}.\n" if bumped else ""))
        head = branch if push_repo == repo else f"{push_repo.split('/')[0]}:{branch}"
        url = run(["gh", "pr", "create", "--repo", repo, "--base", f["base"], "--head", head, "--title",
                   "docs(dba-kit): sync SQL standards" + (f" ({versions})" if versions else ""), "--body", body],
                  cwd=tmp).stdout.decode().strip()
    shutil.rmtree(tmp, ignore_errors=True)
    return f"{msg}\nPR: {url}"


# --------------------------------------------------------------------------- update

def run_update(cfg: dict, sources: dict[str, Path], args, diff_dir: Path) -> int:
    ok, vreport = run_validate(sources)
    print("Validation:\n" + "\n".join(vreport))
    if not ok:
        print("\nStopped: fix the validation errors in the source first.")
        return 1
    in_sync, creport, ctx = run_check(cfg, sources, diff_dir)
    print("\nCurrent state:\n" + "\n".join(creport))
    texts, expected, current = ctx["texts"], ctx["expected"], ctx["current"]
    wiki = Wiki(cfg)
    for path in wiki_paths(cfg, texts):
        wiki.check_writable(path)  # stop before any write if a target is outside the allowed prefixes

    to_write = []
    if not args.skip_wiki:
        for role in ROLES:
            if role not in texts:
                continue
            for w in cfg["roles"][role].get("wiki", []):
                # the standard page first: a new Rules page may be its child
                for path in [w["path"]] + ([w["rules"]] if w.get("rules") else []):
                    page = current.get(path)
                    res = compare(expected[("wiki", path)], page["content"] if page else None)
                    if res["status"] != "IN SYNC":
                        to_write.append((role, w, path))
    print("\nPlanned:")
    for _, _, path in to_write:
        print(f"  wiki  {'create' if current.get(path) is None else 'update'} {path}")
    if not to_write and not args.skip_wiki:
        print("  wiki  nothing to write")
    if not args.skip_foundry:
        try:
            print("  phr-foundry  " + foundry_pr(cfg, texts, creport, dry_run=True))
        except SyncError as e:
            print(f"  phr-foundry  BLOCKED: {e}")
            if not args.dry_run:
                return e.code
    if args.dry_run:
        print("\nDry run: nothing was written.")
        return 0

    if to_write and not args.confirm_wiki:
        print("\nStopped before writing to the wiki: re-run with --confirm-wiki once the DBA has said yes.")
        return 2
    for role, w, path in to_write:
        page = current.get(path)
        if path == w.get("rules"):
            std = current.get(w["path"])
            content = rules_export(texts[role], std["url"] if std else wiki.page_url(w["path"]))
        else:
            rp = w.get("rules")
            rules_url = (current.get(rp) or {}).get("url") if rp else None
            content = wiki_render(role, texts[role], rules_url or (wiki.page_url(rp) if rp else None))
        res = wiki.put(path, content, page["etag"] if page else None)
        current[path] = {"content": content, "etag": None, "id": res["id"], "url": res["url"]}
        print(f"  wrote {path}  {res['url']}")
    if not args.skip_foundry:
        print("\n" + foundry_pr(cfg, texts, creport, dry_run=False))
    in_sync, creport, _ = run_check(cfg, sources, diff_dir)
    print("\nAfter update:\n" + "\n".join(creport))
    return 0 if in_sync else 1


# --------------------------------------------------------------------------- CLI

def resolve_sources(args, required: bool) -> dict[str, Path]:
    src = {r: Path(getattr(args, r)).expanduser() for r in ROLES if getattr(args, r, None)}
    for role, p in src.items():
        if not p.is_file():
            raise SyncError(f"--{role} {p}: file not found", 2)
        got = detect_role(read_text(p))
        if got != role:
            raise SyncError(f"--{role} {p}: this file looks like {got or 'none of the three sources'}", 2)
    if required and not src:
        raise SyncError("give at least one of --new, --old, --skill", 2)
    return src


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--targets", default=str(DEFAULT_TARGETS))
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_src(p):
        for r in ROLES:
            p.add_argument(f"--{r}", help=f"path to the {r.upper()} source file")

    p = sub.add_parser("locate")
    p.add_argument("root", nargs="?", default=".")
    p.add_argument("--include-plugin-cache", action="store_true")
    add_src(sub.add_parser("remember"))
    sub.add_parser("recall")
    add_src(sub.add_parser("validate"))
    p = sub.add_parser("rules-export")
    p.add_argument("--new", required=True)
    p.add_argument("--out")
    add_src(sub.add_parser("check"))
    p = sub.add_parser("update")
    add_src(p)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--confirm-wiki", action="store_true", help="pass only after the DBA has said yes")
    p.add_argument("--skip-wiki", action="store_true")
    p.add_argument("--skip-foundry", action="store_true")
    args = ap.parse_args(argv)
    cfg = json.loads(Path(args.targets).read_text(encoding="utf-8"))
    diff_dir = Path(tempfile.gettempdir()) / "sql-standards-sync"

    try:
        if args.cmd == "locate":
            print(json.dumps(locate(Path(args.root).resolve(), args.include_plugin_cache), indent=2))
            return 0
        if args.cmd == "remember":
            src = resolve_sources(args, True)
            state_path().write_text(json.dumps({r: str(p.resolve()) for r, p in src.items()}, indent=2) + "\n",
                                    encoding="utf-8")
            print(f"saved {state_path()}")
            return 0
        if args.cmd == "recall":
            st = load_state()
            print(json.dumps({r: {"path": p, "exists": Path(p).is_file()} for r, p in st.items()}, indent=2))
            return 0
        if args.cmd == "validate":
            ok, report = run_validate(resolve_sources(args, True))
            print("\n".join(report))
            return 0 if ok else 1
        if args.cmd == "rules-export":
            src = resolve_sources(argparse.Namespace(new=args.new, old=None, skill=None), True)
            out = rules_export(read_text(src["new"]), None)
            if args.out:
                Path(args.out).write_text(out, encoding="utf-8")
                print(f"wrote {args.out}")
            else:
                sys.stdout.write(out)
            return 0
        if args.cmd == "check":
            ok, report, _ = run_check(cfg, resolve_sources(args, False), diff_dir)
            print("\n".join(report))
            print("\nRESULT: " + ("all targets in sync" if ok else "drift found"))
            return 0 if ok else 1
        if args.cmd == "update":
            return run_update(cfg, resolve_sources(args, True), args, diff_dir)
    except SyncError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return e.code
    return 2


if __name__ == "__main__":
    sys.exit(main())
