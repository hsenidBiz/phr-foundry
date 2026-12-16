"""The workspace of the phx-test-case-generation command: the registry and the wiki sync.

usage: python workspace.py <command> [--dir <workspace folder>] ...

  setup [<wiki page URL>] [--prefer wiki|local]
        [--requirement <page>] [--solution <page>] [--leave-out <page>]
      Download the feature's pages and attachments and write the registry.
      Without a page, refresh the workspace the registry already names.
      The three flags say where a sub-page of the feature page goes, and can be given more
      than once. A page is named by its path under the feature page.
  status [--check-wiki]
      The state of every stage and the next step.
  sources [--code <folder>] [--knowledge <source>]
      Record the code folder and the knowledge source the skills were run with.
  names [--module <name>] [--feature <name>]
      Record the Module and the Feature the user gave. An empty value clears one.
  publish analysis|design [--task <id>] [--yes]
      Upload a stage's pages and files. With --task, comment on that task.
  upload --pbi <id> [--plan <id>] [--module <name>] [--no-suite] [--yes]
      Find or create the plan and the suite, create the test cases, link them to the PBI.

publish and upload are dry runs until run again with --yes: they read, print what
would be written, and write nothing. Output: JSON on stdout. Errors: one plain
line on stderr, exit code 1. Only ado.py talks to Azure DevOps.
"""
import argparse
import datetime
import hashlib
import html
import json
import posixpath
import re
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ado  # noqa: E402

REGISTRY = "phx-test-case-generation.json"

# One entry per stage that has pages: the wiki parent page, the local folder,
# and each markdown file with the name of its wiki sub-page. The first file is
# the stage's main page: files no page shows are linked at its end.
STAGES = {
    "analysis": {"parent": "Test Analysis", "folder": "test-analysis", "what": "Test analysis",
                 "pages": [("test-analysis.md", "Test analysis"),
                           ("questions-and-answers.md", "Questions and answers")]},
    "design": {"parent": "Test Design", "folder": "test-design", "what": "Test design",
               "pages": [("test-design.md", "Test design"), ("test-cases.md", "Test cases")]},
}
ATTACHMENT_TYPES = (".svg", ".json")
INPUTS = (("requirement", "requirement"), ("solution", "solution"))
KINDS = tuple(kind for kind, _ in INPUTS)
NAMES = ("module", "feature")  # what the user names once, at setup
OPENING = 600  # how much of a page that waits to be sorted is shown to the skill
INPUT_FILES = "attachments"  # the folder beside the documents that holds their pictures and files
# A picture or link in a document: ![alt](target), [text](target) or <img src="target">.
LINKED = re.compile(r"(!?\[[^\]]*\]\(\s*|<img\b[^>]*?\bsrc=[\"'])([^)\s\"'>]+)")
FILE_TYPE = re.compile(r"\.[A-Za-z][A-Za-z0-9]{1,5}$")
FOOTER = "\n---\n\nData files: "
SOURCE_AT_END = re.compile(r"\s*\((?:Code|Knowledge) [^)]*\)\s*$")
LINK = re.compile(r"\]\(([^)\s]+)\)")


class WsError(Exception):
    """An error whose message is safe to show."""


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

def new_registry(wiki):
    return {
        "version": 1,
        "wiki": wiki,
        "local_only": False,
        "sorting": {},
        "sources": {"code": None, "knowledge": None},
        "module": None,
        "feature": None,
        "inputs": [],
        "stages": {
            "analysis": {"state": "pending", "stale": None, "task": None, "pages": {}, "attachments": {}},
            "design": {"state": "pending", "stale": None, "task": None, "pages": {}, "attachments": {}},
            "upload": {"state": "pending", "pbi": None, "plan": None, "suite": None, "cases": {}},
        },
        "ledger": [],
    }


def load(root, must=True):
    path = root / REGISTRY
    if not path.exists():
        if must:
            raise WsError("No %s in %s: run setup first" % (REGISTRY, root))
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise WsError("%s is not valid JSON" % REGISTRY) from None


def save(root, reg):
    refresh(root, reg)
    (root / REGISTRY).write_text(json.dumps(reg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def log(reg, text, today=None):
    reg["ledger"].append("%s %s" % ((today or datetime.date.today)().isoformat(), text))


def sha(data):
    return hashlib.sha256(data).hexdigest()


def text_sha(text):
    """Hash of a page's text with line endings set aside, since the wiki may store them its own way."""
    return sha(text.replace("\r\n", "\n").encode("utf-8"))


def file_sha(path):
    data = path.read_bytes()
    if path.suffix == ".md":
        return text_sha(data.decode("utf-8", "replace"))
    return sha(data)


def stage_files(root, stage):
    """(markdown files present, attachment files present), as names inside the stage's folder."""
    spec = STAGES[stage]
    folder = root / spec["folder"]
    pages = [f for f, _ in spec["pages"] if (folder / f).is_file()]
    attachments = []
    if folder.is_dir():
        attachments = sorted(p.name for p in folder.iterdir()
                             if p.is_file() and p.suffix.lower() in ATTACHMENT_TYPES)
    return pages, attachments


def local_changed(root, reg, stage):
    """True when a local file differs from what was last published, is new, or is gone."""
    st = reg["stages"][stage]
    folder = root / STAGES[stage]["folder"]
    pages, attachments = stage_files(root, stage)
    for kind, names in (("pages", pages), ("attachments", attachments)):
        if set(names) != set(st[kind]):
            return True
        for name in names:
            if file_sha(folder / name) != st[kind][name].get("sha"):
                return True
    return False


def read_cases(root):
    """The test cases of test-design/test-cases.json in file order, with the common pre-conditions."""
    path = root / STAGES["design"]["folder"] / "test-cases.json"
    if not path.is_file():
        return None, []
    try:
        spec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise WsError("test-design/test-cases.json is not valid JSON") from None
    cases = []

    def walk(topics, uacs=(), layer=None):
        for t in topics or []:
            here = list(uacs) + list(t.get("uac") or [])
            # The functional layer: the first node on the way to the test case.
            top = layer or t.get("label")
            for c in t.get("cases") or []:
                # The UACs of a test case: the ones on every branch that leads to it, then its own.
                c["_uacs"] = list(dict.fromkeys(here + list(c.get("uac") or [])))
                # The title in Azure DevOps: Feature | Functional layer | Verify ...
                c["_title"] = " | ".join(str(p).strip() for p in (spec.get("feature"), top, c.get("title")) if p)
                cases.append(c)
            walk(t.get("children"), here, top)

    walk(spec.get("topics"))
    return spec, cases


def known_ids(reg, cases):
    """Test case id -> ADO ID, from the registry and from the ado field of test-cases.json."""
    ids = {}
    for c in cases:
        if c.get("ado"):
            ids[c["id"]] = int(c["ado"])
    for cid, wid in reg["stages"]["upload"]["cases"].items():
        ids[cid] = int(wid)
    return ids


def refresh(root, reg):
    """Work out the state of every stage from the files and the records."""
    for stage in STAGES:
        st = reg["stages"][stage]
        pages, attachments = stage_files(root, stage)
        if not pages and not attachments:
            st["state"] = "pending"
        elif local_changed(root, reg, stage):
            st["state"] = "drafted"
        elif st.get("stale"):
            st["state"] = "stale"
        else:
            st["state"] = "published"
    _, cases = read_cases(root)
    have = known_ids(reg, cases)
    missing = [c["id"] for c in cases if c["id"] not in have]
    up = reg["stages"]["upload"]
    up["state"] = "pending" if not cases or len(missing) == len(cases) else ("stale" if missing else "done")
    return reg


LOCAL_ONLY = "the workspace is local only. Run setup --upload to turn uploads on"


def has_requirement(reg):
    return any(i["kind"] == "requirement" for i in reg["inputs"])


def can_run(reg):
    s = reg["stages"]
    out = {"analysis": None, "design": None, "upload": None}
    if not has_requirement(reg):
        out["analysis"] = "no requirement document yet: run setup"
    if reg.get("local_only"):
        # Nothing is uploaded, so the design waits only for the test analysis files.
        if s["analysis"]["state"] == "pending":
            out["design"] = "the test analysis is not written yet: run analysis first"
        out["upload"] = LOCAL_ONLY
        return out
    if s["analysis"]["state"] != "published":
        out["design"] = "the test analysis is %s: publish it first" % s["analysis"]["state"]
    if s["design"]["state"] != "published":
        out["upload"] = "the test design is %s: publish it first" % s["design"]["state"]
    return out


def next_step(reg):
    s = reg["stages"]
    if not has_requirement(reg):
        return "setup"
    if reg.get("local_only"):
        return next((stage for stage in STAGES if s[stage]["state"] == "pending"), None)
    if s["analysis"]["state"] != "published":
        return "analysis"
    if s["design"]["state"] != "published":
        return "design"
    if s["upload"]["state"] != "done":
        return "upload"
    return None


def status(root, reg):
    refresh(root, reg)
    stages = {}
    for name, st in reg["stages"].items():
        stages[name] = {"state": st["state"]}
        if st.get("stale") and st["state"] == "stale":
            stages[name]["because"] = st["stale"]
    local = bool(reg.get("local_only"))
    done = "nothing: " + (LOCAL_ONLY if local else "every stage is published")
    return {"workspace": str(root), "feature": reg["wiki"]["feature_path"], "local_only": local,
            "stages": stages, "next": next_step(reg) or done,
            "blocked": {k: v for k, v in can_run(reg).items() if v},
            "requirement_only": not any(i["kind"] == "solution" for i in reg["inputs"]),
            "sources": reg["sources"], "module": reg["module"],
            "names": {key: reg.get(key) for key in NAMES}}


# ---------------------------------------------------------------------------
# Wiki layout: paths, links and attachment names
# ---------------------------------------------------------------------------

def page_path(reg, stage, title=None):
    path = reg["wiki"]["feature_path"].rstrip("/") + "/" + STAGES[stage]["parent"]
    return path + "/" + title if title else path


def page_link(path):
    """A wiki page path as the wiki writes it in a link: a space is a dash, a dash is %2D."""
    segs = path.strip("/").split("/")
    return "/" + "/".join(quote(s.replace("-", "%2D").replace(" ", "-"), safe="%-._~") for s in segs)


def page_url(reg, path):
    w = reg["wiki"]
    return "%s/%s/_wiki/wikis/%s?pagePath=%s" % (w["organization"], quote(w["project"], safe=""),
                                                quote(w["wiki"], safe=""), quote(path, safe=""))


def attachment_name(reg, local, n):
    p = Path(local)
    return "F%s-%s-v%d%s" % (reg["wiki"]["feature_id"], p.stem, n, p.suffix)


def attachment_link(name):
    return "/.attachments/" + quote(name, safe="")


def attachment_pattern(reg):
    """An attachment the command uploaded, as a page links it. Any key is taken: another
    workspace of the feature may have named the file with a key that differs from this one's."""
    return re.compile(r"/\.attachments/(F(?:\d+|p[0-9a-f]{8})-([^)\s]+?)-v(\d+)(\.[A-Za-z0-9]+))(?=[)\s]|$)")


def to_wiki(text, page_links, names, data_files):
    """A local page as it is sent to the wiki. page_links: local file -> link of its page.
    names: local file -> attachment name. data_files: the attachments to link at the end."""
    def swap(m):
        target = m.group(1)
        if target in page_links:
            return "](%s)" % page_links[target]
        if target in names:
            return "](%s)" % attachment_link(names[target])
        return m.group(0)

    out = LINK.sub(swap, text)
    if data_files:
        out += FOOTER + ", ".join("[%s](%s)" % (f, attachment_link(names[f])) for f in data_files) + "\n"
    return out


def from_wiki(text, reg, page_links):
    """A wiki page turned back into the local page. Returns (text, {local file: (name, n)})."""
    found = {}
    pattern = attachment_pattern(reg)
    for m in pattern.finditer(text):
        found[unquote(m.group(2)) + m.group(4)] = (unquote(m.group(1)), int(m.group(3)))
    cut = text.rfind(FOOTER)
    if cut != -1:
        text = text[:cut]
    text = pattern.sub(lambda m: unquote(m.group(2)) + m.group(4), text)
    for local, link in page_links.items():
        text = text.replace("](%s)" % link, "](%s)" % local)
    return text, found


def stage_page_links(reg, stage):
    return {f: page_link(page_path(reg, stage, title)) for f, title in STAGES[stage]["pages"]}


def unknown_links(text, known):
    """Relative links that point at no file of the stage: they are sent as they are."""
    out = []
    for target in LINK.findall(text):
        if target in known or target.startswith(("/", "#", "http://", "https://", "mailto:")):
            continue
        out.append(target)
    return out


# ---------------------------------------------------------------------------
# setup
# ---------------------------------------------------------------------------

def resolve_page(arg, kw):
    """The URL of a wiki page -> the wiki block of the registry. The URL names the project and
    the wiki, so a page of any project of the organization is taken."""
    org = ado.org_url()
    if not arg.lower().startswith("http"):
        raise WsError("Give the feature page as its URL: open the page in the wiki and copy its address")
    u, o = urlsplit(arg), urlsplit(org)
    segs = [unquote(s) for s in u.path.split("/") if s]
    org_segs = [unquote(s) for s in o.path.split("/") if s]
    if (u.scheme != "https" or u.hostname != o.hostname
            or [s.lower() for s in segs[:len(org_segs)]] != [s.lower() for s in org_segs]):
        raise WsError("The page is not in the configured organization, " + org)
    segs = segs[len(org_segs):]
    if len(segs) < 4 or segs[1] != "_wiki" or segs[2] != "wikis":
        raise WsError("Not a wiki page URL: expected .../{project}/_wiki/wikis/{wiki}/{page id}/{name}")
    project, wiki, path = segs[0], segs[3], None
    q = parse_qs(u.query)
    if q.get("pagePath"):
        # The wiki writes a dash in a page name as %2D here, and the browser encodes it again.
        path = re.sub(r"%2[dD]", "-", q["pagePath"][0])
    elif len(segs) > 4 and segs[4].isdigit():
        path = ado.wiki_page_by_id(project, wiki, segs[4], **kw).get("path")
    if not path:
        raise WsError("The URL names no page: open the page in the wiki and copy its address")
    path = "/" + path.strip("/")
    _, version, page_id = ado.wiki_read(project, wiki, path, content=False, **kw)
    if version is None and page_id is None:
        raise WsError("No wiki page at %s in the wiki %s of the project %s" % (path, wiki, project))
    return {"organization": org, "project": project, "wiki": wiki, "feature_path": path,
            "feature_id": feature_key(path, page_id)}


def feature_key(path, page_id):
    """The key in the names of a feature's attachments: the page's ID. Azure DevOps gives some
    pages none. The key is then made from the page's own path, and starts with p. A number
    taken from a page above it would be shared by every page under that one."""
    if page_id is not None:
        return page_id
    return "p" + sha(path.lower().encode("utf-8"))[:8]


def made_key(key):
    return str(key).startswith("p")


def take_own_key(reg, page_id, today=None):
    """A workspace with an attachment on the wiki keeps its key. One with none takes the key of
    its own page. Returns a note when the key changed. page_id: a call that gives the page's ID."""
    w = reg["wiki"]
    if any(f.get("name") for stage in STAGES for f in reg["stages"][stage]["attachments"].values()):
        return None
    key = feature_key(w["feature_path"], page_id())
    if key == w["feature_id"]:
        return None
    note = ("The key in the attachment names changed from %s to %s. No attachment had the old one"
            % (w["feature_id"], key))
    log(reg, "attachment key changed from %s to %s" % (w["feature_id"], key), today)
    w["feature_id"] = key
    return note


def leaf(path):
    return path.rstrip("/").rsplit("/", 1)[-1]


def kids(node):
    return node.get("subPages") or []


def safe_name(name):
    name = re.sub(r'[\\/:*?"<>|]', "-", name).strip(" .")
    if not name:
        raise WsError("A wiki page has a name that cannot be a file name")
    return name


def linked_file(target, picture, page_file):
    """The path in the wiki's repository of the file a document links, or None when the link
    goes to a page or outside the wiki. page_file is the document's own path there."""
    target = re.split(r"[?#]", target)[0]
    if not target or re.match(r"(?i)[a-z][a-z0-9+.-]*:", target) or target.lower().endswith(".md"):
        return None
    if not picture and not FILE_TYPE.search(target):
        return None
    # A page name keeps its dashes as %2D in the repository: leave those as they are.
    target = unquote(re.sub(r"%2[dD]", "%252D", target))
    base = "" if target.startswith("/") else posixpath.dirname(page_file) + "/"
    return posixpath.normpath(base + target)


def download_linked(root, folder, page_file, content, w, kw):
    """Download the pictures and files a document links, from the wiki's attachments or from a
    path in its repository, and point the links at the local copies.
    Returns (content, local files, links the wiki could not serve)."""
    done, names, missed = {}, {}, []

    def fetch(target, picture):
        source = linked_file(target, picture, page_file)
        if source is None:
            return None
        name = safe_name(posixpath.basename(source))
        if names.setdefault(name, source) != source:
            missed.append("%s (another linked file has the same name)" % unquote(target))
            return None
        path = root / folder / INPUT_FILES / name
        # A wiki attachment is never replaced under the same name, so one already here is current.
        if not (source.startswith("/.attachments/") and path.is_file()):
            try:
                data = ado.wiki_file(w["project"], w["wiki"], source, **kw)
            except ado.AdoError as e:
                if e.status != 404:
                    raise
                del names[name]
                missed.append(unquote(target))
                return None
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return "%s/%s" % (INPUT_FILES, quote(name))

    def swap(m):
        lead, target = m.group(1), m.group(2)
        if target not in done:
            done[target] = fetch(target, lead[0] in "!<")
        return lead + (done[target] or target)

    content = LINKED.sub(swap, content)
    return content, sorted("%s/%s/%s" % (folder, INPUT_FILES, n) for n in names), missed


def input_files(inputs):
    return {f for i in inputs for f in [i["file"]] + i.get("attachments", [])}


def rel_path(reg, path):
    """A page's path under the feature page. "." is the feature page itself."""
    return path[len(reg["wiki"]["feature_path"]):].strip("/") or "."


def own_page(node):
    """A Test Analysis or Test Design page. The command writes these itself: never an input."""
    return leaf(node["path"]).lower() in {spec["parent"].lower() for spec in STAGES.values()}


def pages_under(node):
    """Every page under a page, at any depth, without the command's own pages."""
    for k in kids(node):
        if not own_page(k):
            yield k
            yield from pages_under(k)


def sort_pages(reg, tree):
    """Give each page under the feature page its place. A saved choice decides first, at any depth,
    then the start of a sub-page's name. A choice covers the page and every page under it, until a
    deeper choice. Returns (roots, unsorted): roots are {node, page, kind, by}, with the kind
    requirement, solution or none. unsorted are the sub-pages nothing sorts."""
    choices = reg.get("sorting") or {}
    roots, unsorted = [], []

    def visit(node, top):
        page = rel_path(reg, node["path"])
        name = leaf(node["path"]).lower()
        if page in choices:
            roots.append({"node": node, "page": page, "kind": choices[page], "by": "choice"})
        elif top and name.startswith(KINDS):
            roots.append({"node": node, "page": page, "by": "name",
                          "kind": next(k for k in KINDS if name.startswith(k))})
        elif top:
            unsorted.append(node)
        for k in kids(node):
            visit(k, False)

    tops = [k for k in kids(tree) if not own_page(k)]
    for k in tops:
        visit(k, True)
    if "." in choices:
        roots.append({"node": tree, "page": ".", "kind": choices["."], "by": "choice"})
    elif not any(r["kind"] == "requirement" for r in roots):
        # No page was taken as a requirement: the feature page may be the requirement itself.
        unsorted.append(tree)
    return roots, unsorted


def documents(reg, root, taken):
    """Each page of a sorted page's tree with the name of its file: the page's own name, with
    the names above it in front when it is nested deeper. taken: the names used so far."""
    choices = reg.get("sorting") or {}

    def walk(node, above):
        chain = above + [safe_name(leaf(node["path"]))]
        yield node, " - ".join(chain)
        for k in kids(node):
            # A page with a choice of its own is sorted on its own.
            if rel_path(reg, k["path"]) not in choices and not own_page(k):
                yield from walk(k, chain)

    top = safe_name(leaf(root["node"]["path"]))
    found = [(root["node"], top)]
    if root["page"] != ".":
        for k in kids(root["node"]):
            if rel_path(reg, k["path"]) not in choices and not own_page(k):
                found.extend(walk(k, []))
    for node, name in found:
        if name.lower() in taken and node is not root["node"]:
            name = "%s - %s" % (top, name)
        base, n = name, 2
        while name.lower() in taken:
            name, n = "%s (%d)" % (base, n), n + 1
        taken.add(name.lower())
        yield node, name


def opening(reg, pages, kw):
    """The first lines of a page that waits to be sorted, or of the first page under it that has
    text, so the skill can tell what it is. pages: the page, then the pages under it."""
    w = reg["wiki"]
    for page in pages[:4]:
        text = (ado.wiki_read(w["project"], w["wiki"], page["path"], **kw)[0] or "").strip()
        if text:
            return {"read_from": rel_path(reg, page["path"]), "starts_with": text[:OPENING]}
    return {"read_from": None, "starts_with": ""}


def sync_inputs(root, reg, tree, kw):
    """Download every requirement and solution document, at any depth, with the pictures and files
    it links. The wiki always wins. Returns (changed, notes, sorted, unsorted)."""
    w = reg["wiki"]
    roots, waiting = sort_pages(reg, tree)
    if tree in waiting and not (ado.wiki_read(w["project"], w["wiki"], tree["path"], **kw)[0] or "").strip():
        waiting.remove(tree)  # a feature page with no text is no document
    if not waiting and not any(r["kind"] == "requirement" for r in roots):
        raise WsError("No page under the feature page was taken as a requirement")
    inputs, notes, taken = [], [], {folder: set() for _, folder in INPUTS}
    for kind, folder in INPUTS:
        for r in (r for r in roots if r["kind"] == kind):
            for d, name in documents(reg, r, taken[folder]):
                content, version, _ = ado.wiki_read(w["project"], w["wiki"], d["path"], **kw)
                if not (content or "").strip():
                    # A page with no text and pages under it is only a heading in the wiki.
                    if not kids(d):
                        notes.append("%s has no text and was left out" % d["path"])
                    continue
                page_file = d.get("gitItemPath") or page_link(d["path"]) + ".md"
                content, attached, missed = download_linked(root, folder, page_file, content, w, kw)
                for missing in missed:
                    notes.append("%s is linked in %s, but the wiki does not hold it. It was not downloaded"
                                 % (missing, d["path"]))
                outside = len(re.findall(r"!\[[^\]]*\]\(https?://", content))
                if outside:
                    notes.append("%d picture(s) in %s are kept outside the wiki and were not downloaded"
                                 % (outside, d["path"]))
                rel = "%s/%s.md" % (folder, name)
                (root / folder).mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes(content.encode("utf-8"))
                inputs.append({"kind": kind, "page": d["path"], "file": rel, "version": version,
                               "attachments": attached})
    before = {(i["page"], i["version"], i["kind"]) for i in reg["inputs"]}
    now = {(i["page"], i["version"], i["kind"]) for i in inputs}
    for old in sorted(input_files(reg["inputs"]) - input_files(inputs)):
        if (root / old).is_file():
            (root / old).unlink()
            notes.append("%s is no longer needed and was removed" % old)
    changed = bool(reg["inputs"]) and before != now
    reg["inputs"] = inputs
    if waiting:
        notes.append("%d page(s) under the feature page are not sorted yet" % len(waiting))
    placed = [{"page": r["page"], "folder": r["kind"] if r["kind"] in KINDS else "left out", "by": r["by"]}
              for r in roots]
    unsorted = []
    for n in waiting:
        # The feature page itself waits alone: the pages under it are the command's own.
        under = [] if n is tree else list(pages_under(n))
        unsorted.append(dict({"page": rel_path(reg, n["path"]), "pages": [rel_path(reg, k["path"]) for k in under]},
                             **opening(reg, [n] + under, kw)))
    return changed, notes, placed, unsorted


def sort_choices(reg, tree, a):
    """Save the places given with --requirement, --solution and --leave-out."""
    known = {rel_path(reg, n["path"]).lower(): n for n in pages_under(tree)}
    known["."] = tree
    seen, done = set(), []
    for kind, names in (("requirement", a.requirement), ("solution", a.solution), ("none", a.leave_out)):
        for given in names or []:
            page = rel_path(reg, given) if given.startswith(reg["wiki"]["feature_path"]) else given.strip("/")
            node = known.get(page.lower() or ".")
            if node is None or own_page(node):
                tops = [leaf(k["path"]) for k in kids(tree) if not own_page(k)]
                raise WsError("No page %s under the feature page to sort. Its sub-pages are: %s"
                              % (given, ", ".join(tops) or "none"))
            page = rel_path(reg, node["path"])
            if page in seen:
                raise WsError("The page %s was given two places: give it one" % page)
            seen.add(page)
            if reg.setdefault("sorting", {}).get(page) != kind:
                reg["sorting"][page] = kind
                done.append("%s %s" % (page, "left out" if kind == "none" else "as " + kind))
    return done


def sync_stage(root, reg, stage, tree, prefer, kw):
    """Bring one stage's local files and the wiki together. Returns what was done."""
    spec, st, w = STAGES[stage], reg["stages"][stage], reg["wiki"]
    folder = root / spec["folder"]
    links = stage_page_links(reg, stage)
    parent = next((k for k in kids(tree) if leaf(k["path"]).lower() == spec["parent"].lower()), None)
    on_wiki = {leaf(k["path"]).lower(): k["path"] for k in kids(parent)} if parent else {}
    pages, attached = {}, {}
    for f, title in spec["pages"]:
        path = on_wiki.get(title.lower())
        if not path:
            continue
        content, version, _ = ado.wiki_read(w["project"], w["wiki"], path, **kw)
        text, found = from_wiki(content or "", reg, links)
        pages[f] = {"path": path, "version": version, "text": text}
        attached.update(found)
    if not pages:
        return "nothing on the wiki"
    have_pages, have_files = stage_files(root, stage)
    if not have_pages and not have_files:
        action = "download"
    elif st["pages"]:
        mine = local_changed(root, reg, stage)
        theirs = (set(pages) != set(st["pages"])
                  or any(pages[f]["version"] != st["pages"][f].get("version") for f in pages)
                  or {f: n for f, (n, _) in attached.items()}
                  != {f: r.get("name") for f, r in st["attachments"].items()})
        action = "conflict" if mine and theirs else "download" if theirs else "keep" if mine else "in sync"
    else:
        same = set(pages) == set(have_pages) and all(
            text_sha(pages[f]["text"]) == file_sha(folder / f) for f in pages)
        action = "adopt" if same else "conflict"
    if action == "conflict" and prefer:
        action = "download" if prefer == "wiki" else "keep local"
    if action == "download":
        folder.mkdir(parents=True, exist_ok=True)
        for f, p in pages.items():
            (folder / f).write_bytes(p["text"].encode("utf-8"))
    if action in ("download", "adopt"):
        for f, (name, _) in attached.items():
            if action == "download" or not (folder / f).is_file():
                (folder / f).write_bytes(ado.wiki_attachment(w["project"], w["wiki"], name, **kw))
        st["pages"] = {f: {"path": p["path"], "version": p["version"], "sha": file_sha(folder / f)}
                       for f, p in pages.items()}
        st["attachments"] = {f: {"name": name, "n": n, "sha": file_sha(folder / f)}
                             for f, (name, n) in attached.items() if (folder / f).is_file()}
    elif action == "keep local":
        # The user chose the local files over a newer wiki: record the wiki's versions, so the
        # next publish updates those pages. The hashes stay, so the stage reads as drafted.
        for f, p in pages.items():
            st["pages"].setdefault(f, {"path": p["path"], "sha": None})["version"] = p["version"]
        for f, (name, n) in attached.items():
            st["attachments"].setdefault(f, {"sha": None}).update({"name": name, "n": n})
    return action


def cmd_setup(a, root, kw, today=None):
    reg = load(root, must=False)
    if a.page:
        wiki = resolve_page(a.page, kw)
        if reg and reg["wiki"]["feature_path"] != wiki["feature_path"]:
            raise WsError("This workspace belongs to %s: use another folder for %s"
                          % (reg["wiki"]["feature_path"], wiki["feature_path"]))
        if reg:
            wiki["feature_id"] = reg["wiki"]["feature_id"]
            reg["wiki"] = wiki
    elif not reg:
        raise WsError("Give the feature's wiki page: setup <wiki page URL>")
    first = reg is None
    if first:
        root.mkdir(parents=True, exist_ok=True)
        reg = new_registry(wiki)
    if (a.no_upload or a.upload) and bool(reg.get("local_only")) != a.no_upload:
        reg["local_only"] = a.no_upload
        log(reg, "setup: uploads turned %s" % ("off, the workspace is local only" if a.no_upload else "on"), today)
    w = reg["wiki"]
    tree = ado.wiki_tree(w["project"], w["wiki"], w["feature_path"], **kw)
    for choice in sort_choices(reg, tree, a):
        log(reg, "setup: sorted " + choice, today)
    changed, notes, placed, unsorted = sync_inputs(root, reg, tree, kw)
    actions = {stage: sync_stage(root, reg, stage, tree, a.prefer, kw) for stage in STAGES}
    note = take_own_key(reg, lambda: tree.get("id"), today)
    if note:
        notes.append(note)
    elif first and made_key(w["feature_id"]):
        notes.append("Azure DevOps gave the feature page no ID. Its attachments are named with the key %s"
                     % w["feature_id"])
    if changed:
        for stage in STAGES:
            if reg["stages"][stage]["pages"]:
                reg["stages"][stage]["stale"] = "the requirement or solution documents changed"
        notes.append("The requirement or solution documents changed since the last setup")
    _, cases = read_cases(root)
    for c in cases:
        if c.get("ado"):
            reg["stages"]["upload"]["cases"].setdefault(c["id"], int(c["ado"]))
    log(reg, "setup: %s from %s" % ("workspace created" if first else "workspace refreshed", w["feature_path"]),
        today)
    save(root, reg)
    out = status(root, reg)
    out.update({"documents": [i["file"] for i in reg["inputs"]],
                "attachments": [f for i in reg["inputs"] for f in i.get("attachments", [])],
                "sorted": placed, "unsorted": unsorted, "wiki_sync": actions, "notes": notes})
    conflicts = [s for s, act in actions.items() if act == "conflict"]
    if conflicts:
        out["conflicts"] = ("The local files and the wiki both changed for: %s. Nothing was overwritten. "
                            "Run setup again with --prefer wiki or --prefer local." % ", ".join(conflicts))
    return out


def cmd_status(a, root, kw, today=None):
    reg = load(root)
    out = status(root, reg)
    if a.check_wiki:
        w = reg["wiki"]
        moved = []
        for i in reg["inputs"]:
            _, version, _ = ado.wiki_read(w["project"], w["wiki"], i["page"], content=False, **kw)
            if version != i["version"]:
                moved.append(i["page"])
        out["wiki_changed"] = moved
    save(root, reg)
    return out


def cmd_sources(a, root, kw, today=None):
    reg = load(root)
    for key in ("code", "knowledge"):
        value = getattr(a, key)
        if value is not None:
            reg["sources"][key] = value or None
    save(root, reg)
    return reg["sources"]


def cmd_names(a, root, kw, today=None):
    """Save the Module and the Feature the user gave. An empty value clears one."""
    reg = load(root)
    for key in NAMES:
        value = getattr(a, key)
        if value is not None:
            reg[key] = value.strip() or None
    save(root, reg)
    return {key: reg.get(key) for key in NAMES}


# ---------------------------------------------------------------------------
# publish
# ---------------------------------------------------------------------------

def comment_for(root, reg, stage, urls):
    """The task comment as lines of (text, html)."""
    spec = STAGES[stage]
    lines = [("%s uploaded to the wiki." % spec["what"],) * 2]
    plain = ", ".join("%s: %s" % (t, u) for t, u in urls)
    rich = ", ".join('<a href="%s">%s</a>' % (html.escape(u), html.escape(t)) for t, u in urls)
    lines.append(("Pages: " + plain, "Pages: " + rich))
    folder = root / spec["folder"]
    extra = None
    if stage == "analysis" and (folder / "test-analysis.md").is_file():
        m = re.search(r"Open questions: (\d+) of (\d+)", (folder / "test-analysis.md").read_text(encoding="utf-8"))
        if m:
            extra = "Open questions: %s of %s." % m.groups()
    if stage == "design":
        _, cases = read_cases(root)
        if cases:
            kinds = {}
            for c in cases:
                kinds[c.get("type", "other")] = kinds.get(c.get("type", "other"), 0) + 1
            extra = "Test cases: %d (%s)." % (len(cases), ", ".join("%d %s" % (n, k) for k, n in kinds.items()))
    if extra:
        lines.append((extra, html.escape(extra)))
    return lines


def cmd_publish(a, root, kw, today=None):
    reg = load(root)
    refresh(root, reg)
    stage, spec, w = a.stage, STAGES[a.stage], reg["wiki"]
    st = reg["stages"][stage]
    blocked = LOCAL_ONLY if reg.get("local_only") else can_run(reg)[stage]
    if blocked:
        raise WsError("Cannot publish the %s: %s" % (spec["what"].lower(), blocked))
    folder = root / spec["folder"]
    pages, files = stage_files(root, stage)
    if not pages:
        raise WsError("Nothing to publish: %s holds no page" % spec["folder"])
    project, wiki = w["project"], w["wiki"]
    note = take_own_key(reg, lambda: ado.wiki_read(project, wiki, w["feature_path"], content=False, **kw)[2], today)
    notes = [note] if note else []

    # Attachments: a file whose bytes are as last published keeps its name.
    names, uploads = {}, []
    for f in files:
        rec = st["attachments"].get(f)
        if rec and rec.get("sha") == file_sha(folder / f):
            names[f] = rec["name"]
        else:
            n = (rec or {}).get("n", 0) + 1
            names[f] = attachment_name(reg, f, n)
            uploads.append([f, n])

    links = {f: l for f, l in stage_page_links(reg, stage).items() if f in pages}
    texts = {f: (folder / f).read_bytes().decode("utf-8") for f in pages}
    shown = set()
    for t in texts.values():
        shown.update(x for x in LINK.findall(t) if x in names)
    data_files = [f for f in files if f not in shown]
    loose = sorted({x for t in texts.values() for x in unknown_links(t, set(links) | set(names))})

    def build():
        return {f: to_wiki(texts[f], links, names, data_files if f == pages[0] else []) for f in pages}

    # Pages: read each one now, so nothing newer on the wiki is overwritten.
    plan, titles = [], dict(spec["pages"])
    for f in pages:
        path = page_path(reg, stage, titles[f])
        current, version, _ = ado.wiki_read(project, wiki, path, **kw)
        rec = st["pages"].get(f)
        if current is not None and (not rec or rec.get("version") != version):
            raise WsError("%s changed on the wiki since it was read: run setup first" % path)
        plan.append({"file": "%s/%s" % (spec["folder"], f), "path": path, "version": version,
                     "action": "create" if current is None else "update", "current": current})
    parent_path = page_path(reg, stage)
    _, parent_version, _ = ado.wiki_read(project, wiki, parent_path, content=False, **kw)
    urls = [(titles[f], page_url(reg, page_path(reg, stage, titles[f]))) for f in pages]
    comment = None
    if a.task:
        task = ado.work_item(a.task, **kw)
        fields = task.get("fields") or {}
        comment = {"task": int(a.task), "title": fields.get("System.Title"),
                   "type": fields.get("System.WorkItemType"),
                   "project": fields.get("System.TeamProject") or project,
                   "lines": comment_for(root, reg, stage, urls)}

    if not a.yes:
        new = build()
        for p in plan:
            if p["action"] == "update" and p.pop("current") == new[Path(p["file"]).name] and not uploads:
                p["action"] = "unchanged"
            p.pop("current", None)
            p.pop("version", None)
        return {"dry_run": True, "stage": stage,
                "parent_page": {"path": parent_path, "action": "exists" if parent_version else "create"},
                "attachments": [{"file": "%s/%s" % (spec["folder"], f), "name": names[f],
                                 "action": "upload" if any(u[0] == f for u in uploads) else "keep"}
                                for f in files],
                "pages": plan, "links_left_as_they_are": loose, "notes": notes,
                "comment": comment and {"task": comment["task"], "title": comment["title"],
                                        "type": comment["type"],
                                        "text": "\n".join(t for t, _ in comment["lines"])}}

    wrote = False
    try:
        for f, n in uploads:
            data = (folder / f).read_bytes()
            for _ in range(20):
                try:
                    ado.wiki_attach(project, wiki, names[f], data, **kw)
                    break
                except ado.AttachmentExists:
                    n += 1
                    names[f] = attachment_name(reg, f, n)
            else:
                raise WsError("Could not find a free attachment name for " + f)
            st["attachments"][f] = {"name": names[f], "n": n, "sha": file_sha(folder / f)}
            wrote = True
        for f in list(st["attachments"]):
            if f not in files:
                del st["attachments"][f]
        if not parent_version:
            index = "%s for this feature, written by the phx-test-case-generation command.\n\n%s\n" % (
                spec["what"], "\n".join("- [%s](%s)" % (titles[f], links[f]) for f in pages))
            ado.wiki_write(project, wiki, parent_path, index, **kw)
        new = build()
        for p in plan:
            f = Path(p["file"]).name
            if p["current"] == new[f]:
                version = p["version"]
            else:
                version = ado.wiki_write(project, wiki, p["path"], new[f], p["version"], **kw)
                wrote = True
            st["pages"][f] = {"path": p["path"], "version": version, "sha": file_sha(folder / f)}
        for f in list(st["pages"]):
            if f not in pages:
                del st["pages"][f]
        st["stale"] = None
        if wrote and stage == "analysis" and reg["stages"]["design"]["pages"]:
            reg["stages"]["design"]["stale"] = "the test analysis was published again"
        log(reg, "%s: published %s" % (stage, ", ".join(pages) if wrote else "nothing new"), today)
        result = {"stage": stage, "published": [{"page": t, "url": u} for t, u in urls], "changed": wrote,
                  "notes": notes}
        if comment:
            body = "".join("<p>%s</p>" % h for _, h in comment["lines"])
            result["comment_id"] = ado.add_comment(comment["project"], comment["task"], body, **kw)
            st["task"] = comment["task"]
            log(reg, "%s: commented on task %d" % (stage, comment["task"]), today)
    finally:
        save(root, reg)
    result["status"] = status(root, reg)
    return result


# ---------------------------------------------------------------------------
# upload: plan, suite and test cases
# ---------------------------------------------------------------------------

def norm_path(value):
    return str(value or "").strip().lower().replace("/", "\\")


def area_matches(pbi_area, plan_area):
    """The plan's area is the PBI's area or a parent of it. An empty value never matches."""
    pbi, plan = norm_path(pbi_area), norm_path(plan_area)
    return bool(pbi and plan) and (pbi == plan or pbi.startswith(plan + "\\"))


def iteration_matches(a, b):
    a, b = norm_path(a), norm_path(b)
    return bool(a and b) and (a == b or a.startswith(b + "\\") or b.startswith(a + "\\"))


def rank_plans(plans, pbi_iteration):
    """Best plan first: the most specific area, an iteration that covers the PBI's, active, newest."""
    def key(p):
        state = str(p.get("state") or "").lower()
        return (len(norm_path(p.get("areaPath"))), iteration_matches(pbi_iteration, p.get("iteration")),
                state in ("", "active"), int(p.get("id") or 0))
    return sorted(plans, key=key, reverse=True)


def default_plan_name(area):
    name = str(area or "").replace("/", "\\").rstrip("\\").rsplit("\\", 1)[-1].strip()
    return "%s - Test Plan" % name if name else "Test Plan"


def is_requirement_suite(suite, pbi):
    return (suite.get("suiteType") == "requirementTestSuite"
            and str(suite.get("requirementId")) == str(pbi))


def brief(plan):
    return {"id": plan.get("id"), "name": plan.get("name"), "area": plan.get("areaPath"),
            "iteration": plan.get("iteration"), "state": plan.get("state")}


def find_plan_and_suite(project, pbi, area, iteration, tested, pin, kw):
    """Reads only. Returns {"plan": {...action}, "suite": {...action}, "candidates": [...]}."""
    # 1. Through the test cases already linked to the PBI.
    for case_id in tested[:3]:
        hits = [s for s in ado.suites_of_test_case(case_id, **kw) if is_requirement_suite(s, pbi)
                and str((s.get("project") or {}).get("name") or project).lower() == project.lower()
                and (not pin or str((s.get("plan") or {}).get("id")) == str(pin))]
        if hits:
            s = max(hits, key=lambda x: int((x.get("plan") or {}).get("id") or 0))
            return {"plan": {"id": s["plan"]["id"], "name": s["plan"].get("name"), "action": "exists"},
                    "suite": {"id": s["id"], "action": "exists"}, "candidates": []}
    # 2 and 3. Through the plans for the PBI's area.
    plans = [ado.plan(project, pin, **kw)] if pin else [
        p for p in ado.plans(project, **kw) if area_matches(area, p.get("areaPath"))]
    for p in plans:
        try:
            suites = ado.plan_suites(project, p["id"], **kw)
        except ado.AdoError as e:
            if e.status in (403, 404):
                continue
            raise
        for s in suites:
            if is_requirement_suite(s, pbi):
                return {"plan": dict(brief(p), action="exists"), "suite": {"id": s["id"], "action": "exists"},
                        "candidates": []}
    # 4 and 5. No suite: pick a plan, or name the one to create.
    ranked = rank_plans(plans, iteration)
    if ranked:
        return {"plan": dict(brief(ranked[0]), action="exists", root_suite=(ranked[0].get("rootSuite") or {}).get("id")),
                "suite": {"id": None, "action": "create"}, "candidates": [brief(p) for p in ranked]}
    return {"plan": {"id": None, "name": default_plan_name(area), "area": area, "iteration": iteration,
                     "action": "create"},
            "suite": {"id": None, "action": "create"}, "candidates": []}


def step_html(text):
    lines = [html.escape(ln, quote=False) for ln in str(text or "").splitlines()]
    return "<P>%s</P>" % "<BR/>".join(lines)


def steps_xml(steps):
    """The Steps field: one step per row, ids from 2, each with its action and expected result."""
    parts = ['<steps id="0" last="%d">' % (len(steps) + 1)]
    for i, s in enumerate(steps):
        parts.append('<step id="%d" type="ActionStep">' % (i + 2)
                     + "".join('<parameterizedString isformatted="true">%s</parameterizedString>'
                               % html.escape(step_html(s.get(k)), quote=False) for k in ("do", "expect"))
                     + "<description/></step>")
    return "".join(parts) + "</steps>"


def prerequisites_html(common, own):
    lines = [SOURCE_AT_END.sub("", str(p)).strip() for p in list(common or []) + list(own or [])]
    return "".join("<div>%s</div>" % html.escape(ln, quote=False) for ln in lines if ln)


def common_tags(spec, pbi_id, module):
    """The tags of every test case: the PBI ID, then the Module and the Feature slug of the test
    design. A test design that names no Module gets the workspace's."""
    return [t for t in (pbi_id, spec.get("module") or module, spec.get("feature_slug")) if t]


def case_tags(case, common):
    """The tags of one test case: its own, one RTM tag for each of its UACs, then the tags of every
    test case."""
    own = list(case.get("tags") or []) + ["RTM/%s" % u for u in case.get("_uacs") or []]
    # Azure DevOps ends a tag at ";" or ",", so a name that holds one gets a space there.
    tags = [" ".join(re.sub(r"[;,]", " ", str(t)).split()) for t in own + list(common) if t]
    return list(dict.fromkeys(t for t in tags if t))


def case_priority(case):
    p = case.get("priority")
    return p if type(p) is int and p in (1, 2, 3) else None


def case_patch(case, common, pbi, module, cfg, tags=()):
    """The JSON Patch that creates one test case, linked to the PBI. common: the common
    pre-conditions. tags: the tags of every test case."""
    f = pbi["fields"]
    ops = [("System.Title", case.get("_title") or case["title"]),
           ("System.AreaPath", f.get("System.AreaPath")),
           ("System.IterationPath", f.get("System.IterationPath")),
           ("Microsoft.VSTS.Common.Priority", case_priority(case)),
           ("System.Tags", "; ".join(case_tags(case, tags))),
           (cfg.get("module_field") or "Custom.Module", module),
           (cfg.get("prerequisites_field") or "Custom.ListofPrerequisites",
            prerequisites_html(common, case.get("preconditions"))),
           ("Microsoft.VSTS.TCM.Steps", steps_xml(case.get("steps") or []))]
    patch = [{"op": "add", "path": "/fields/" + name, "value": value} for name, value in ops if value]
    patch.append({"op": "add", "path": "/relations/-",
                  "value": {"rel": "Microsoft.VSTS.Common.TestedBy-Reverse",
                            "url": "%s/_apis/wit/workItems/%d" % (ado.org_url(), int(pbi["id"])),
                            "attributes": {"comment": "Linked by phx-test-case-generation"}}})
    return patch


def tested_by(pbi):
    out = []
    for r in pbi.get("relations") or []:
        if r.get("rel") == "Microsoft.VSTS.Common.TestedBy-Forward":
            tail = str(r.get("url") or "").rstrip("/").rsplit("/", 1)[-1]
            if tail.isdigit():
                out.append(int(tail))
    return out


def cmd_upload(a, root, kw, today=None, sleep=time.sleep):
    reg = load(root)
    refresh(root, reg)
    blocked = can_run(reg)["upload"]
    if blocked:
        raise WsError("Cannot upload the test cases: " + blocked)
    cfg = ado.config()
    up = reg["stages"]["upload"]
    spec, cases = read_cases(root)
    if not cases:
        raise WsError("test-design/test-cases.json holds no test case")
    pbi = ado.work_item(a.pbi, relations=True, **kw)
    f = pbi.get("fields") or {}
    project = f.get("System.TeamProject") or reg["wiki"]["project"]
    if up["pbi"] and int(up["pbi"]) != int(pbi["id"]) and up["cases"]:
        raise WsError("This workspace's test cases were uploaded for PBI %s: use that PBI" % up["pbi"])
    if a.module:
        reg["module"] = a.module.strip()
    if not reg["module"]:
        raise WsError("The Module is needed: run again with --module \"<name>\", "
                      "written exactly as Azure DevOps lists it")
    area, iteration = f.get("System.AreaPath"), f.get("System.IterationPath")
    tested = tested_by(pbi)
    every = common_tags(spec, pbi["id"], reg["module"])
    notes = []
    if spec.get("module") and spec["module"] != reg["module"]:
        notes.append("The test design names the Module %s and the workspace %s. The Module field gets the "
                     "workspace's, the tag gets the test design's" % (spec["module"], reg["module"]))

    # Test cases that already exist: by recorded ID, or by the same title on a linked test case.
    have = known_ids(reg, cases)
    titles = {}
    if tested:
        for wi in ado.work_items(tested, **kw):
            titles.setdefault(str((wi.get("fields") or {}).get("System.Title") or "").strip().lower(), wi["id"])
    adopted = {c["id"]: titles[c["_title"].lower()] for c in cases
               if c["id"] not in have and c["_title"].lower() in titles}
    todo = [c for c in cases if c["id"] not in have and c["id"] not in adopted]

    if a.no_suite:
        found = {"plan": None, "suite": None, "candidates": []}
    elif up.get("suite") and up.get("plan") and not a.plan:
        found = {"plan": dict(up["plan"], action="exists"), "suite": {"id": up["suite"], "action": "exists"},
                 "candidates": []}
    elif up.get("plan") and not a.plan:
        # A plan made by an earlier run whose suite was refused: use it again.
        found = find_plan_and_suite(project, pbi["id"], area, iteration, tested, up["plan"]["id"], kw)
    else:
        found = find_plan_and_suite(project, pbi["id"], area, iteration, tested, a.plan, kw)

    summary = {"pbi": {"id": pbi["id"], "title": f.get("System.Title"), "type": f.get("System.WorkItemType"),
                       "area": area, "iteration": iteration},
               "module": reg["module"], "common_tags": case_tags({}, every), "notes": notes,
               "plan": found["plan"], "suite": found["suite"],
               "other_plans_that_fit": found["candidates"][1:],
               "create": [{"id": c["id"], "title": c["_title"], "steps": len(c.get("steps") or []),
                           "priority": case_priority(c),
                           "tags": case_tags(c, every)} for c in todo],
               "already_in_ado": dict(have, **adopted)}
    if not a.yes:
        save(root, reg)
        return dict(summary, dry_run=True)

    up["pbi"] = int(pbi["id"])
    up["cases"].update(adopted)
    created, result = {}, dict(summary)
    try:
        plan, suite = found["plan"], found["suite"]
        if plan and plan["action"] == "create":
            made = ado.create_plan(project, plan["name"], area, iteration, **kw)
            plan = dict(brief(made), action="created", root_suite=(made.get("rootSuite") or {}).get("id"))
            up["plan"] = {"id": plan["id"], "name": plan["name"]}
            log(reg, "upload: created test plan %s (%s)" % (plan["id"], plan["name"]), today)
            save(root, reg)
        if suite and suite["action"] == "create":
            root_suite = plan.get("root_suite") or (ado.plan(project, plan["id"], **kw).get("rootSuite") or {}).get("id")
            if not root_suite:
                raise WsError("Test plan %s has no root suite: the suite cannot be created" % plan["id"])
            try:
                made = ado.create_requirement_suite(project, plan["id"], root_suite, pbi["id"], **kw)
            except ado.AdoError as e:
                if e.status != 403:
                    raise
                up["plan"] = {"id": plan["id"], "name": plan["name"]}
                result.update({"refused": True, "plan": plan, "created": {}, "message": (
                    "Azure DevOps refused the suite under plan %s (%s). The account needs the Basic + Test Plans "
                    "access level and \"Manage test suites\" on the area %s. No test case was created. To create "
                    "them linked to the PBI without a suite, run again with --no-suite."
                    % (plan["id"], plan["name"], area))})
                return result
            suite = {"id": made["id"], "action": "created"}
            log(reg, "upload: created suite %s for PBI %s in plan %s" % (suite["id"], pbi["id"], plan["id"]), today)
        if plan and suite:
            up["plan"], up["suite"] = {"id": plan["id"], "name": plan["name"]}, suite["id"]
            save(root, reg)
        for c in todo:
            try:
                wid = ado.create_test_case(project, case_patch(c, spec.get("common_preconditions"), pbi,
                                                                reg["module"], cfg, every), **kw)
            except ado.AdoError as e:
                raise WsError("Stopped at %s: %s. %d test case(s) were created before it and are recorded."
                              % (c["id"], e, len(created))) from None
            up["cases"][c["id"]] = created[c["id"]] = wid
            save(root, reg)
        missing = []
        if plan and suite and created:
            want = set(created.values())
            for attempt in range(5):
                inside = {e.get("id") for e in ado.suite_entries(project, suite["id"], **kw)
                          if e.get("suiteEntryType") in (None, "testCase")}
                missing = sorted(want - inside)
                if not missing:
                    break
                sleep(0.8)
            if missing:
                ado.suite_add_cases(project, plan["id"], suite["id"], missing, **kw)
        if created:
            log(reg, "upload: created %d test case(s) for PBI %s" % (len(created), pbi["id"]), today)
        ids = known_ids(reg, cases)
        result.update({"plan": plan, "suite": suite, "created": created, "added_to_suite_by_hand": missing,
                       "ado_ids": ids, "ado_ids_text": ", ".join("%s=%s" % (c["id"], ids[c["id"]])
                                                               for c in cases if c["id"] in ids)})
    finally:
        save(root, reg)
    result["status"] = status(root, reg)
    return result


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise WsError("Usage error: " + message)


def build_parser():
    p = _Parser(prog="workspace.py", description="The phx-test-case-generation workspace")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn):
        s = sub.add_parser(name)
        s.add_argument("--dir", default=".")
        s.set_defaults(fn=fn)
        return s

    s = add("setup", cmd_setup)
    s.add_argument("page", nargs="?")
    s.add_argument("--prefer", choices=["wiki", "local"])
    mode = s.add_mutually_exclusive_group()
    mode.add_argument("--no-upload", action="store_true")
    mode.add_argument("--upload", action="store_true")
    for flag in ("--requirement", "--solution", "--leave-out"):
        s.add_argument(flag, action="append", metavar="PAGE")
    s = add("status", cmd_status)
    s.add_argument("--check-wiki", action="store_true")
    s = add("sources", cmd_sources)
    s.add_argument("--code")
    s.add_argument("--knowledge")
    s = add("names", cmd_names)
    s.add_argument("--module")
    s.add_argument("--feature")
    s = add("publish", cmd_publish)
    s.add_argument("stage", choices=sorted(STAGES))
    s.add_argument("--task")
    s.add_argument("--yes", action="store_true")
    s = add("upload", cmd_upload)
    s.add_argument("--pbi", required=True)
    s.add_argument("--plan")
    s.add_argument("--module")
    s.add_argument("--no-suite", action="store_true")
    s.add_argument("--yes", action="store_true")
    return p


def main(argv=None, opener=None, token_source=None, **extra):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    kw = {}
    if opener is not None:
        kw["opener"] = opener
    if token_source is not None:
        kw["token_source"] = token_source
    try:
        args = build_parser().parse_args(argv)
        for name in ("task", "pbi", "plan"):
            value = getattr(args, name, None)
            if value is not None and not (value.isascii() and value.isdigit()):
                raise WsError("The --%s value must be a number" % name)
        result = args.fn(args, Path(args.dir).resolve(), kw, **extra)
    except (WsError, ado.AdoError) as e:
        print(" ".join(str(e).split()), file=sys.stderr)
        return 1
    except Exception as e:  # no traceback: it could expose request details
        print("Unexpected error (%s)" % type(e).__name__, file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
