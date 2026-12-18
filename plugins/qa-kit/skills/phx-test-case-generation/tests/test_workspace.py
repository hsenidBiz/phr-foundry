"""workspace.py against a fake Azure DevOps held in memory. Nothing here calls the network.

The checks that matter: a dry run writes nothing, a publish then a setup in an empty
folder gives the same files back, a page that changed on the wiki is never overwritten,
the plan and suite search takes each branch, and a stopped upload creates nothing twice.
"""
import base64
import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import ado  # noqa: E402
import workspace as ws  # noqa: E402

FEATURE = "/HRMWiki/Feature 9 Upload"
WIKI_URL = "https://dev.azure.com/PeoplesHR/HRM/_wiki/wikis/HRM.wiki"
PBI = 500
AREA = "HRM\\Gamma Guardians"


def url(path, wiki=WIKI_URL):
    """The address of a wiki page, as setup takes it."""
    return "%s?pagePath=%s" % (wiki, quote(path))


def j(obj, status=200, headers=None):
    return status, headers or {}, json.dumps(obj).encode("utf-8")


class FakeAdo:
    """A small wiki, work item store and test plan store, called as ado.py's opener."""

    def __init__(self):
        self.pages = {}          # path -> [content, version number, id]
        self.attachments = {}    # name -> bytes
        self.files = {}          # path in the wiki's repository -> bytes, for files that are not attachments
        self.items = {PBI: {"id": PBI, "fields": {"System.Title": "Upload a document",
                                                 "System.WorkItemType": "Product Backlog Item",
                                                 "System.TeamProject": "HRM", "System.AreaPath": AREA,
                                                 "System.IterationPath": "HRM\\Sprint 4"}, "relations": []},
                      700: {"id": 700, "fields": {"System.Title": "Test design task",
                                                 "System.WorkItemType": "Task", "System.TeamProject": "HRM"}}}
        self.plans = {}          # id -> plan
        self.suites = {}         # id -> suite, with planId and cases
        self.comments = []
        self.writes = []
        self.next_id = 1000
        self.refuse_suite = False
        self.autofill = True
        self.fail_create_at = None
        self.created = 0
        self.no_ids = False      # True: page reads carry no id, as for some pages of a live wiki
        self.clash = ("The attachment already exists", 409)   # the reply to a taken attachment name

    def page(self, path, content):
        old = self.pages.get(path)
        self.pages[path] = [content, (old[1] + 1) if old else 1, old[2] if old else len(self.pages) + 1]

    def new_id(self):
        self.next_id += 1
        return self.next_id

    def tree(self, path):
        subs = sorted(p for p in self.pages if p.startswith(path + "/") and "/" not in p[len(path) + 1:])
        out = {"path": path, "subPages": [self.tree(p) for p in subs]}
        if not self.no_ids:
            out["id"] = self.pages[path][2]
        return out

    def __call__(self, method, url, headers, body):
        u = urlsplit(url)
        path = unquote(u.path)[len("/PeoplesHR"):]
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if method != "GET":
            self.writes.append((method, path, q))
        data = json.loads(body.decode("utf-8")) if body and headers.get("Content-Type", "").endswith("json") else None

        if path.endswith("/pages") and "/_apis/wiki/" in path:
            p = q["path"]
            if method == "GET":
                if p not in self.pages:
                    return j({"message": "Page not found"}, 404)
                content, n, pid = self.pages[p]
                if q.get("recursionLevel") == "full":
                    return j(self.tree(p))
                out = {"path": p} if self.no_ids else {"path": p, "id": pid}
                if q.get("includeContent"):
                    out["content"] = content
                return j(out, headers={"etag": '"%d"' % n})
            given = headers.get("If-Match")
            if p in self.pages:
                if given != '"%d"' % self.pages[p][1]:
                    return j({"message": "The page has changed"}, 412 if given else 409)
            elif given:
                return j({"message": "Page not found"}, 404)
            self.page(p, data["content"])
            return j({"path": p}, headers={"etag": '"%d"' % self.pages[p][1]})
        m = re.search(r"/_apis/wiki/wikis/[^/]+/pages/(\d+)$", path)
        if m:
            hit = [p for p, v in self.pages.items() if v[2] == int(m.group(1))]
            return j({"path": hit[0], "id": int(m.group(1))}) if hit else j({"message": "no page"}, 404)
        if path.endswith("/attachments"):
            if q["name"] in self.attachments:
                return j({"message": self.clash[0]}, self.clash[1])
            self.attachments[q["name"]] = base64.b64decode(body)
            return j({"path": "/.attachments/" + q["name"]})
        if re.search(r"/_apis/wiki/wikis/[^/]+$", path):
            return j({"repositoryId": "repo1"})
        if "/_apis/git/repositories/" in path:
            files = dict(self.files, **{"/.attachments/" + n: b for n, b in self.attachments.items()})
            return (200, {}, files[q["path"]]) if q["path"] in files else j({"message": "no file"}, 404)

        m = re.search(r"^/_apis/wit/workitems/(\d+)$", path)
        if m and method == "GET":
            return j(self.items[int(m.group(1))])
        if path == "/_apis/wit/workitems":
            return j({"value": [self.items[int(i)] for i in q["ids"].split(",")]})
        m = re.search(r"/_apis/wit/workItems/(\d+)/comments$", path)
        if m:
            self.comments.append((int(m.group(1)), data["text"]))
            return j({"id": len(self.comments)})
        if path.endswith("/_apis/wit/workitems/$Test Case"):
            self.created += 1
            if self.fail_create_at == self.created:
                return j({"message": "The Module is not on the list"}, 400)
            wid = self.new_id()
            fields = {op["path"][len("/fields/"):]: op["value"] for op in data if op["path"].startswith("/fields/")}
            self.items[wid] = {"id": wid, "fields": fields, "patch": data}
            for op in data:
                if op["path"] == "/relations/-":
                    target = int(op["value"]["url"].rsplit("/", 1)[-1])
                    self.items[target]["relations"].append(
                        {"rel": "Microsoft.VSTS.Common.TestedBy-Forward", "url": "https://x/_apis/wit/workItems/%d" % wid})
                    if self.autofill:
                        for s in self.suites.values():
                            if s.get("requirementId") == target:
                                s["cases"].append(wid)
            return j({"id": wid})

        if path == "/_apis/testplan/suites":
            case = int(q["testCaseId"])
            return j({"value": [dict(s, plan={"id": s["planId"], "name": self.plans[s["planId"]]["name"]},
                                     project={"name": "HRM"})
                                for s in self.suites.values() if case in s["cases"]]})
        if path.endswith("/_apis/testplan/plans"):
            if method == "GET":
                return j({"value": list(self.plans.values())})
            pid, root = self.new_id(), self.new_id()
            self.plans[pid] = dict(data, id=pid, rootSuite={"id": root}, state="Active")
            return j(self.plans[pid])
        m = re.search(r"/_apis/testplan/plans/(\d+)$", path)
        if m:
            return j(self.plans[int(m.group(1))])
        m = re.search(r"/_apis/testplan/Plans/(\d+)/suites$", path)
        if m:
            pid = int(m.group(1))
            if method == "GET":
                return j({"value": [s for s in self.suites.values() if s["planId"] == pid]})
            if self.refuse_suite:
                return j({"message": "You do not have permission to manage test suites"}, 403)
            sid = self.new_id()
            self.suites[sid] = dict(data, id=sid, planId=pid, cases=[])
            return j(self.suites[sid])
        m = re.search(r"/_apis/testplan/suiteentry/(\d+)$", path)
        if m:
            return j({"value": [{"id": c, "suiteEntryType": "testCase"}
                                for c in self.suites[int(m.group(1))]["cases"]]})
        m = re.search(r"/_apis/testplan/Plans/(\d+)/Suites/(\d+)/TestCase$", path)
        if m:
            self.suites[int(m.group(2))]["cases"].extend(i["workItem"]["id"] for i in data)
            return j({"value": []})
        raise AssertionError("the fake has no route for %s %s" % (method, path))


def run(fake, argv, **extra):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = ws.main(argv, opener=fake, token_source=lambda: "TOKEN", **extra)
    return rc, (json.loads(out.getvalue()) if rc == 0 else err.getvalue().strip())


def wiki_with_inputs():
    fake = FakeAdo()
    fake.page("/HRMWiki", "")
    fake.page(FEATURE, "The feature")
    fake.page(FEATURE + "/Requirement", "")
    fake.page(FEATURE + "/Requirement/Upload requirement", "# Requirement\nVersion 1.0\n")
    fake.page(FEATURE + "/Requirement/Limits", "# Limits\nVersion 0.2\n")
    fake.page(FEATURE + "/Solution", "")
    fake.page(FEATURE + "/Solution/Upload design", "# Design\nVersion 0.3\n")
    return fake


ANALYSIS = {
    "test-analysis.md": "# Test analysis\n\nOpen questions: 2 of 3, in "
                        "[questions-and-answers.md](questions-and-answers.md).\n\n"
                        "![User journeys](journeys.svg)\n\n### 1. Upload\n",
    "questions-and-answers.md": "# Questions and answers\n\n### Q1. What is the limit?\n",
    "journeys.svg": "<svg xmlns='http://www.w3.org/2000/svg'><text>1</text></svg>",
    "journeys.json": '{"nodes": []}',
}
CASES = {
    "module": "Documents", "feature": "Document upload", "feature_slug": "document-upload",
    "common_preconditions": ["The tester is signed in as an employee. (Code Documents/Menu/menu.config)"],
    "topics": [{"label": "Upload", "uac": ["UAC 1.1"], "children": [{"label": "File type", "cases": [
        {"id": "TC01", "type": "positive", "priority": 1,
         "tags": ["functional", "smoke", "regression", "To Be Automated"],
         "title": "Verify a PDF is accepted", "uac": ["UAC 1.2", "UAC 1.1"],
         "preconditions": ["The employee has no upload yet. (Knowledge Documents brief BEH-019)"],
         "steps": [{"do": 'Open "My Documents".', "expect": "The page opens."},
                   {"do": "Choose a PDF & click Save.", "expect": "The file is saved.\nIt is listed."}]},
        {"id": "TC02", "type": "negative", "title": "Verify an XLSX file is refused", "preconditions": [],
         "steps": [{"do": "Choose an XLSX file.", "expect": 'The message "Wrong type" is shown.'}]}]}]}],
}
DESIGN = {
    "test-design.md": "# Test design\n\n![Test design mind map](test-cases.svg)\n\n"
                      "The test cases are in [test-cases.md](test-cases.md).\n",
    "test-cases.md": "# Test cases\n\nThe map of these test cases is in [test-design.md](test-design.md).\n",
    "test-cases.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
    "test-cases.json": json.dumps(CASES),
}


def write_stage(root, folder, files):
    (root / folder).mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / folder / name).write_bytes(text.encode("utf-8"))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "ws"
        self.fake = wiki_with_inputs()
        self.addCleanup(self.tmp.cleanup)

    def ok(self, argv, **extra):
        rc, out = run(self.fake, argv + ["--dir", str(self.root)], **extra)
        self.assertEqual(rc, 0, out)
        return out

    def fails(self, argv, **extra):
        rc, out = run(self.fake, argv + ["--dir", str(self.root)], **extra)
        self.assertEqual(rc, 1, out)
        return out

    def publish_both(self):
        self.ok(["setup", url(FEATURE)])
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.ok(["publish", "analysis", "--yes"])
        write_stage(self.root, "test-design", DESIGN)
        self.ok(["publish", "design", "--yes"])
        self.fake.writes.clear()

    def upload(self, *more):
        return ["upload", "--pbi", str(PBI)] + list(more)


class Formats(unittest.TestCase):
    def reg(self):
        return ws.new_registry({"organization": "https://dev.azure.com/PeoplesHR", "project": "HRM",
                                "wiki": "HRM.wiki", "feature_path": FEATURE, "feature_id": 9})

    def test_page_link_writes_spaces_as_dashes_and_dashes_as_2d(self):
        self.assertEqual(ws.page_link("/A B/Test-Design/Q (1)"), "/A-B/Test%2DDesign/Q-%281%29")

    def test_links_go_to_the_wiki_and_come_back_the_same(self):
        reg = self.reg()
        links = ws.stage_page_links(reg, "analysis")
        names = {"journeys.svg": "F9-journeys-v3.svg", "journeys.json": "F9-journeys-v1.json"}
        text = ANALYSIS["test-analysis.md"]
        sent = ws.to_wiki(text, links, names, ["journeys.json"])
        self.assertIn("![User journeys](/.attachments/F9-journeys-v3.svg)", sent)
        self.assertIn("](/HRMWiki/Feature-9-Upload/Test-Analysis/Questions-and-answers)", sent)
        self.assertTrue(sent.endswith("Data files: [journeys.json](/.attachments/F9-journeys-v1.json)\n"))
        back, found = ws.from_wiki(sent, reg, links)
        self.assertEqual(back, text)
        self.assertEqual(found, {"journeys.svg": ("F9-journeys-v3.svg", 3), "journeys.json": ("F9-journeys-v1.json", 1)})

    def test_a_file_name_with_a_dash_and_number_comes_back(self):
        reg = self.reg()
        sent = ws.to_wiki("![a](journeys-1.svg)\n", {}, {"journeys-1.svg": "F9-journeys-1-v2.svg"}, [])
        self.assertEqual(ws.from_wiki(sent, reg, {})[0], "![a](journeys-1.svg)\n")

    def test_an_attachment_named_with_another_key_is_taken_and_any_other_file_is_left_alone(self):
        # Another workspace of the feature may have named the files with a key that differs from this one's.
        text = "![a](/.attachments/F77-journeys-v1.svg) ![b](/.attachments/Fp0a1b2c3d-map-v2.svg)\n"
        self.assertEqual(ws.from_wiki(text, self.reg(), {}),
                         ("![a](journeys.svg) ![b](map.svg)\n", {"journeys.svg": ("F77-journeys-v1.svg", 1),
                                                                "map.svg": ("Fp0a1b2c3d-map-v2.svg", 2)}))
        text = "![a](/.attachments/Flow-chart-v2.png) ![b](/.attachments/screen-v1.png)\n"
        self.assertEqual(ws.from_wiki(text, self.reg(), {}), (text, {}))

    def test_steps_xml(self):
        xml = ws.steps_xml(CASES["topics"][0]["children"][0]["cases"][0]["steps"])
        self.assertTrue(xml.startswith('<steps id="0" last="3"><step id="2" type="ActionStep">'))
        self.assertIn('&lt;P&gt;Open "My Documents".&lt;/P&gt;', xml)
        self.assertIn("&lt;P&gt;Choose a PDF &amp;amp; click Save.&lt;/P&gt;", xml)
        self.assertIn("&lt;P&gt;The file is saved.&lt;BR/&gt;It is listed.&lt;/P&gt;", xml)
        self.assertTrue(xml.endswith("<description/></step></steps>"))
        self.assertNotIn("\n", xml)

    def test_prerequisites_drop_the_source_ending(self):
        got = ws.prerequisites_html(["Signed in. (Code a/b.cshtml)"], ["Has <2 uploads. (Knowledge Brief BEH-1)", ""])
        self.assertEqual(got, "<div>Signed in.</div><div>Has &lt;2 uploads.</div>")

    def test_tags_keep_their_order_and_a_name_cannot_split_one(self):
        case = {"tags": ["regression", "regression"], "priority": "1"}
        self.assertEqual(ws.case_tags(case, [144816, "Time, Attendance; Leave"]),
                         ["regression", "144816", "Time Attendance Leave"])
        # The tags of every test case come from the test design. Only a missing Module is filled in.
        # An Area slug from an earlier run is not a tag.
        design = {"module": "Leave", "feature_slug": "leave-request", "area_slug": "approval"}
        self.assertEqual(ws.common_tags(design, 7, "Leave Management"), [7, "Leave", "leave-request"])
        self.assertEqual(ws.common_tags({"feature_slug": "leave-request"}, 7, "Leave Management"),
                         [7, "Leave Management", "leave-request"])
        self.assertIsNone(ws.case_priority(case))
        self.assertEqual(ws.case_priority({"priority": 3}), 3)

    def test_area_match(self):
        self.assertTrue(ws.area_matches("HRM\\Gamma Guardians", "hrm/gamma guardians"))
        self.assertTrue(ws.area_matches("HRM\\Gamma Guardians\\Web", "HRM\\Gamma Guardians"))
        self.assertFalse(ws.area_matches("HRM\\Gamma", "HRM\\Gamma Guardians"))
        self.assertFalse(ws.area_matches("HRM\\Gamma Guardians", "HRM\\Gamma"))
        self.assertFalse(ws.area_matches("HRM", ""))

    def test_plan_ranking_and_default_name(self):
        plans = [{"id": 1, "areaPath": "HRM", "iteration": "HRM\\Sprint 4", "state": "Active"},
                 {"id": 2, "areaPath": "HRM\\G", "iteration": "HRM\\Sprint 9", "state": "Active"},
                 {"id": 3, "areaPath": "HRM\\G", "iteration": "HRM", "state": "Inactive"},
                 {"id": 4, "areaPath": "HRM\\G", "iteration": "HRM\\Sprint 4", "state": ""}]
        self.assertEqual([p["id"] for p in ws.rank_plans(plans, "HRM\\Sprint 4")], [4, 3, 2, 1])
        self.assertEqual(ws.default_plan_name("HRM\\Gamma Guardians"), "Gamma Guardians - Test Plan")
        self.assertEqual(ws.default_plan_name(""), "Test Plan")


class SetupAndPublish(Base):
    def test_setup_downloads_the_documents_and_starts_at_analysis(self):
        out = self.ok(["setup", url(FEATURE)])
        self.assertEqual(sorted(out["documents"]), ["requirement/Limits.md", "requirement/Upload requirement.md",
                                                    "solution/Upload design.md"])
        self.assertEqual((self.root / "solution/Upload design.md").read_text(encoding="utf-8"), "# Design\nVersion 0.3\n")
        self.assertEqual(out["next"], "analysis")
        self.assertEqual({k: v["state"] for k, v in out["stages"].items()},
                         {"analysis": "pending", "design": "pending", "upload": "pending"})
        self.assertFalse(out["requirement_only"])
        self.assertEqual(self.fake.writes, [])

    def test_setup_takes_a_page_url(self):
        pid = self.fake.pages[FEATURE][2]
        out = self.ok(["setup", "https://dev.azure.com/PeoplesHR/HRM/_wiki/wikis/HRM.wiki/%d/Feature-9-Upload" % pid])
        self.assertEqual(out["feature"], FEATURE)
        self.assertIn("not in the configured organization",
                      self.fails(["setup", "https://dev.azure.com/Other/HRM/_wiki/wikis/HRM.wiki/1/x"]))

    def step_page(self):
        """A feature page as the PD wiki has them: under 'Feature <number> ...', with a dash in its name."""
        step = "/HRMWiki/Feature 135592 Create Cycle/Step1 - Cycle Setup"
        self.fake.page("/HRMWiki/Feature 135592 Create Cycle", "")
        self.fake.page(step, "")
        self.fake.page(step + "/Requirement", "")
        self.fake.page(step + "/Requirement/User Story & UACs", "# Requirement\nVersion 1.0\n")
        return step

    def test_setup_takes_the_url_the_browser_shows_for_a_page_with_a_dash(self):
        step = self.step_page()
        out = self.ok(["setup", "https://dev.azure.com/PeoplesHR/HRM/_wiki/wikis/HRM.wiki?pagePath=/HRMWiki/"
                                "Feature%20135592%20Create%20Cycle/Step1%20%252D%20Cycle%20Setup&wikiVersion=GBwikiMaster"])
        self.assertEqual(out["feature"], step)

    def test_setup_takes_the_project_and_the_wiki_from_the_url(self):
        out = self.ok(["setup", url(FEATURE, "https://dev.azure.com/PeoplesHR/PHR-X/_wiki/wikis/PHR-X.wiki")])
        self.assertEqual(out["feature"], FEATURE)
        reg = json.loads((self.root / ws.REGISTRY).read_text(encoding="utf-8"))
        self.assertEqual((reg["wiki"]["project"], reg["wiki"]["wiki"]), ("PHR-X", "PHR-X.wiki"))
        # Every later step calls that project and that wiki.
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.ok(["publish", "analysis", "--yes"])
        self.assertEqual({path.split("/_apis/")[0] for _, path, _ in self.fake.writes if "/_apis/wiki/" in path},
                         {"/PHR-X"})
        self.assertTrue(all("/wikis/PHR-X.wiki/" in path for _, path, _ in self.fake.writes if "/_apis/wiki/" in path))

    def test_a_page_given_as_a_path_is_asked_for_as_its_url(self):
        self.assertIn("Give the feature page as its URL", self.fails(["setup", FEATURE]))
        self.assertFalse((self.root / ws.REGISTRY).exists())

    def test_two_pages_with_no_id_under_one_feature_page_get_a_key_each(self):
        step = self.step_page()
        sibling = "/HRMWiki/Feature 135592 Create Cycle/Geo Fencing Hot Fix"
        self.fake.page(sibling, "")
        self.fake.page(sibling + "/Requirement", "")
        self.fake.page(sibling + "/Requirement/Story", "# Requirement\n")
        self.fake.no_ids = True
        out = self.ok(["setup", url(step)])
        self.assertEqual(out["documents"], ["requirement/User Story & UACs.md"])
        other = Path(self.tmp.name) / "other"
        rc, out = run(self.fake, ["setup", url(sibling), "--dir", str(other)])
        self.assertEqual(rc, 0, out)
        # The number of the page above them is no key: the two pages would share it.
        keys = [self.key(), self.key(other)]
        self.assertRegex(keys[0], r"^p[0-9a-f]{8}$")
        self.assertRegex(keys[1], r"^p[0-9a-f]{8}$")
        self.assertNotEqual(keys[0], keys[1])
        for root in (self.root, other):
            write_stage(root, "test-analysis", ANALYSIS)
            rc, out = run(self.fake, ["publish", "analysis", "--yes", "--dir", str(root)])
            self.assertEqual(rc, 0, out)
        self.assertEqual(sorted(n for n in self.fake.attachments if n.endswith(".svg")),
                         sorted("F%s-journeys-v1.svg" % k for k in keys))

    def test_a_missing_page_says_so(self):
        self.assertIn("No wiki page at /HRMWiki/Nothing here in the wiki HRM.wiki of the project HRM",
                      self.fails(["setup", url("/HRMWiki/Nothing here")]))
        self.assertFalse((self.root / ws.REGISTRY).exists())

    def loose_page(self):
        """A feature page with no 'Feature <number>' page above it and no ID from Azure DevOps. The
        user stories are on the feature page itself, and an estimate is nested in the solution."""
        page = "/HRMWiki/PMS Revamp  - Phase 2/Reverse Submission"
        self.fake.page("/HRMWiki/PMS Revamp  - Phase 2", "")
        self.fake.page(page, "# User Story 1\n## UAC 1.1\n")
        self.fake.page(page + "/Solution Design", "# Solution design\n")
        self.fake.page(page + "/Solution Design/Effort Estimation", "# Effort\n")
        self.fake.no_ids = True
        return page

    def key(self, root=None):
        return json.loads(((root or self.root) / ws.REGISTRY).read_text(encoding="utf-8"))["wiki"]["feature_id"]

    def test_a_page_with_no_id_and_no_feature_number_gets_a_key_made_from_its_path(self):
        page = self.loose_page()
        out = self.ok(["setup", url(page), "--requirement", "."])
        key = self.key()
        self.assertRegex(key, r"^p[0-9a-f]{8}$")
        self.assertIn("Azure DevOps gave the feature page no ID. Its attachments are named with the key " + key,
                      out["notes"])
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.ok(["publish", "analysis", "--yes"])
        self.assertIn("F%s-journeys-v1.svg" % key, self.fake.attachments)
        # Setup again, with the page given, keeps the key and does not say it again.
        out = self.ok(["setup", url(page)])
        self.assertEqual(self.key(), key)
        self.assertEqual(out["stages"]["analysis"]["state"], "published")
        self.assertEqual([n for n in out["notes"] if "no ID" in n], [])
        # A new workspace of the same page makes the same key.
        other = Path(self.tmp.name) / "other"
        rc, out = run(self.fake, ["setup", url(page), "--dir", str(other)])
        self.assertEqual((rc, self.key(other), out["stages"]["analysis"]["state"]), (0, key, "published"))

    def test_the_feature_page_waits_when_no_page_is_a_requirement(self):
        page = self.loose_page()
        out = self.ok(["setup", url(page)])
        self.assertEqual([(u["page"], u["pages"], u["starts_with"]) for u in out["unsorted"]],
                         [(".", [], "# User Story 1\n## UAC 1.1")])
        self.assertEqual(sorted(out["documents"]), ["solution/Effort Estimation.md", "solution/Solution Design.md"])
        self.assertEqual(out["next"], "setup")
        # The feature page is the requirement, and the estimate nested in the solution is left out.
        out = self.ok(["setup", "--requirement", ".", "--leave-out", "Solution Design/Effort Estimation"])
        self.assertEqual((sorted(out["documents"]), out["unsorted"], out["next"]),
                         (["requirement/Reverse Submission.md", "solution/Solution Design.md"], [], "analysis"))
        self.assertIn("solution/Effort Estimation.md is no longer needed and was removed", out["notes"])
        self.assertEqual(self.fake.writes, [])

    def test_a_feature_page_with_no_text_and_no_requirement_page_stops(self):
        page = self.loose_page()
        self.fake.page(page, "")
        self.assertIn("No page under the feature page was taken as a requirement", self.fails(["setup", url(page)]))

    def test_a_workspace_with_another_key_finds_the_attachments_on_the_wiki(self):
        step = self.step_page()
        self.fake.no_ids = True
        self.ok(["setup", url(step)])
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.ok(["publish", "analysis", "--yes"])
        # The wiki gives the page an ID later, so a new workspace gets that ID as its key.
        self.fake.no_ids = False
        other = Path(self.tmp.name) / "other"
        rc, out = run(self.fake, ["setup", url(step), "--dir", str(other)])
        self.assertEqual(rc, 0, out)
        self.assertNotEqual(self.key(other), self.key())
        self.assertEqual(out["stages"]["analysis"]["state"], "published")
        for name in ANALYSIS:
            self.assertEqual((other / "test-analysis" / name).read_bytes(),
                             (self.root / "test-analysis" / name).read_bytes(), name)

    def test_the_key_stays_when_the_wiki_gives_the_page_an_id_after_an_upload(self):
        step = self.step_page()
        self.fake.no_ids = True
        self.ok(["setup", url(step)])
        key = self.key()
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.ok(["publish", "analysis", "--yes"])
        self.fake.no_ids = False
        out = self.ok(["setup", url(step)])
        self.assertEqual(self.key(), key)
        self.assertEqual(out["stages"]["analysis"]["state"], "published")

    def set_key(self, key):
        reg = json.loads((self.root / ws.REGISTRY).read_text(encoding="utf-8"))
        reg["wiki"]["feature_id"] = key
        (self.root / ws.REGISTRY).write_text(json.dumps(reg), encoding="utf-8")

    def test_a_workspace_with_the_number_of_the_page_above_takes_its_own_key_until_it_has_an_attachment(self):
        step = self.step_page()
        self.fake.no_ids = True
        self.ok(["setup", url(step)])
        own = self.key()
        # A workspace of an earlier version: its key is the number of the 'Feature <number>' page above.
        self.set_key(135592)
        out = self.ok(["setup"])
        self.assertEqual(self.key(), own)
        self.assertIn("The key in the attachment names changed from 135592 to %s. No attachment had the old one" % own,
                      out["notes"])
        self.assertEqual([n for n in self.ok(["setup"])["notes"] if "key" in n], [])
        # The publish step does the same, so the analysis step needs no setup before it.
        self.set_key(135592)
        write_stage(self.root, "test-analysis", ANALYSIS)
        note = "The key in the attachment names changed from 135592 to %s. No attachment had the old one" % own
        dry = self.ok(["publish", "analysis"])
        self.assertEqual(([a["name"] for a in dry["attachments"]], dry["notes"]),
                         (["F%s-journeys-v1.json" % own, "F%s-journeys-v1.svg" % own], [note]))
        self.assertEqual((self.key(), self.fake.writes), (135592, []))      # a dry run saves nothing
        out = self.ok(["publish", "analysis", "--yes"])
        self.assertEqual((self.key(), out["notes"]), (own, [note]))
        self.assertIn("F%s-journeys-v1.svg" % own, self.fake.attachments)
        # With an attachment on the wiki, the key stays, whatever it is.
        self.set_key(135592)
        write_stage(self.root, "test-analysis", dict(ANALYSIS, **{"journeys.svg": "<svg>changed</svg>"}))
        out = self.ok(["publish", "analysis", "--yes"])
        self.assertEqual((self.key(), out["notes"]), (135592, []))
        self.assertIn("F135592-journeys-v2.svg", self.fake.attachments)
        out = self.ok(["setup"])
        self.assertEqual(self.key(), 135592)
        self.assertEqual([n for n in out["notes"] if "key" in n], [])
        self.assertEqual(out["stages"]["analysis"]["state"], "published")

    def test_setup_downloads_the_pictures_and_files_a_document_links(self):
        page = FEATURE + "/Requirement/Limits"
        self.fake.attachments.update({"screen 1.png": b"PNG", "rules.pdf": b"PDF"})
        self.fake.page(page, "# Limits\nVersion 0.3\n![Screen](/.attachments/screen%201.png =400x)\n"
                             "[Rules](/.attachments/rules.pdf) ![Gone](/.attachments/gone.png) "
                             "![Logo](https://example.com/logo.png)\n")
        out = self.ok(["setup", url(FEATURE)])
        self.assertEqual(out["attachments"], ["requirement/attachments/rules.pdf",
                                              "requirement/attachments/screen 1.png"])
        self.assertEqual((self.root / "requirement/attachments/screen 1.png").read_bytes(), b"PNG")
        text = (self.root / "requirement/Limits.md").read_text(encoding="utf-8")
        self.assertIn("![Screen](attachments/screen%201.png =400x)", text)
        self.assertIn("[Rules](attachments/rules.pdf) ![Gone](/.attachments/gone.png)", text)
        notes = " | ".join(out["notes"])
        self.assertIn("gone.png is linked in %s, but the wiki does not hold it" % page, notes)
        self.assertIn("1 picture(s) in %s are kept outside the wiki" % page, notes)
        self.assertEqual(self.fake.writes, [])
        # A later setup reads no attachment again, and removes one the document no longer links.
        self.fake.attachments["screen 1.png"] = b"changed by hand"
        self.fake.page(page, "# Limits\nVersion 0.4\n![Screen](/.attachments/screen%201.png)\n")
        out = self.ok(["setup"])
        self.assertEqual(out["attachments"], ["requirement/attachments/screen 1.png"])
        self.assertEqual((self.root / "requirement/attachments/screen 1.png").read_bytes(), b"PNG")
        self.assertFalse((self.root / "requirement/attachments/rules.pdf").exists())
        self.assertIn("requirement/attachments/rules.pdf is no longer needed and was removed", out["notes"])

    def test_setup_downloads_files_linked_by_a_path_in_the_wiki_repository(self):
        page = FEATURE + "/Solution/Upload design"
        self.fake.files = {"/HRMWiki/Feature-9-Upload/Images/Flow 1.png": b"v1",
                           "/HRMWiki/Feature-9-Upload/Solution/journeys.svg": b"<svg/>"}
        self.fake.page(page, "# Design\nVersion 0.4\n![Flow](../Images/Flow%201.png)\n"
                             "[Journeys](journeys.svg) <img src=\"../Images/missing.png\">\n"
                             "[Limits](/HRMWiki/Feature-9-Upload/Requirement/Limits) [Top](#design) "
                             "[Other](Other-page.md) [Site](https://example.com/a.pdf)\n")
        out = self.ok(["setup", url(FEATURE)])
        self.assertEqual(out["attachments"], ["solution/attachments/Flow 1.png", "solution/attachments/journeys.svg"])
        text = (self.root / "solution/Upload design.md").read_text(encoding="utf-8")
        self.assertIn("![Flow](attachments/Flow%201.png)\n[Journeys](attachments/journeys.svg) "
                      "<img src=\"../Images/missing.png\">", text)
        self.assertIn("[Limits](/HRMWiki/Feature-9-Upload/Requirement/Limits) [Top](#design) "
                      "[Other](Other-page.md) [Site](https://example.com/a.pdf)", text)
        self.assertEqual([n for n in out["notes"] if "does not hold" in n],
                         ["../Images/missing.png is linked in %s, but the wiki does not hold it. "
                          "It was not downloaded" % page])
        # A file in the repository can change under its name, so it is read again at every setup.
        self.fake.files["/HRMWiki/Feature-9-Upload/Images/Flow 1.png"] = b"v2"
        self.ok(["setup"])
        self.assertEqual((self.root / "solution/attachments/Flow 1.png").read_bytes(), b"v2")

    def test_no_requirement_page_stops_and_no_solution_page_is_requirement_only(self):
        for p in [p for p in self.fake.pages if "/Solution" in p]:
            del self.fake.pages[p]
        self.assertTrue(self.ok(["setup", url(FEATURE)])["requirement_only"])
        self.assertFalse((self.root / "solution").exists())
        for p in [p for p in self.fake.pages if "/Requirement" in p]:
            del self.fake.pages[p]
        # Nothing is under the feature page now, so the page itself waits to be sorted.
        out = self.ok(["setup"])
        self.assertEqual([(u["page"], u["starts_with"]) for u in out["unsorted"]], [(".", "The feature")])
        self.assertEqual((out["next"], out["blocked"]["analysis"]), ("setup", "no requirement document yet: run setup"))
        self.assertIn("No page under the feature page was taken as a requirement",
                      self.fails(["setup", "--leave-out", "."]))
        out = self.ok(["setup", "--requirement", "."])
        self.assertEqual((out["documents"], out["unsorted"], out["next"]),
                         (["requirement/Feature 9 Upload.md"], [], "analysis"))

    def test_setup_downloads_nested_pages_into_the_one_folder(self):
        req = FEATURE + "/Requirement"
        self.fake.page(req + "/User Story 3", "")                       # a heading only
        self.fake.page(req + "/User Story 3/UACs", "# UACs of 3\n")
        self.fake.page(req + "/User Story 3/UACs/Notes", "# Notes\n")
        self.fake.page(req + "/User Story 4", "# Story 4\n")
        self.fake.page(req + "/User Story 4/UACs", "# UACs of 4\n")
        self.fake.page(req + "/User Story 4 - UACs", "# A page with the name a nested page gets\n")
        out = self.ok(["setup", url(FEATURE)])
        # A page keeps its own name. A page nested deeper has the names above it in front.
        self.assertEqual(sorted(out["documents"]), [
            "requirement/Limits.md", "requirement/Requirement - User Story 4 - UACs.md",
            "requirement/Upload requirement.md", "requirement/User Story 3 - UACs - Notes.md",
            "requirement/User Story 3 - UACs.md", "requirement/User Story 4 - UACs.md",
            "requirement/User Story 4.md", "solution/Upload design.md"])
        self.assertEqual((self.root / "requirement/User Story 4 - UACs.md").read_text(encoding="utf-8"), "# UACs of 4\n")
        self.assertEqual(out["unsorted"], [])
        self.assertEqual([n for n in out["notes"] if "no text" in n or "not downloaded" in n], [])
        self.assertEqual(out["sorted"], [{"page": "Requirement", "folder": "requirement", "by": "name"},
                                         {"page": "Solution", "folder": "solution", "by": "name"}])

    def test_a_page_no_name_sorts_waits_and_its_place_is_kept(self):
        self.fake.page(FEATURE + "/FRD", "")
        self.fake.page(FEATURE + "/FRD/Stories", "# User stories\n")
        # A test design page of an earlier feature, nested in the documents: never taken as one.
        self.fake.page(FEATURE + "/FRD/Test Design", "")
        self.fake.page(FEATURE + "/FRD/Test Design/Test cases", "# Old test cases\n")
        self.fake.page(FEATURE + "/Meeting notes", "# Notes of 3 May\n")
        self.fake.page(FEATURE + "/Docs", "")
        self.fake.page(FEATURE + "/Docs/Rules", "# Business rules\n")
        self.fake.page(FEATURE + "/Docs/Screens", "# Screen design\n")
        out = self.ok(["setup", url(FEATURE)])
        self.assertEqual([(u["page"], u["pages"], u["read_from"], u["starts_with"]) for u in out["unsorted"]],
                         [("Docs", ["Docs/Rules", "Docs/Screens"], "Docs/Rules", "# Business rules"),
                          ("FRD", ["FRD/Stories"], "FRD/Stories", "# User stories"),
                          ("Meeting notes", [], "Meeting notes", "# Notes of 3 May")])
        self.assertEqual(len(out["documents"]), 3)
        self.assertIn("3 page(s) under the feature page are not sorted yet", out["notes"])
        self.assertIn("No page Nope under the feature page", self.fails(["setup", "--solution", "Nope"]))
        self.assertIn("given two places", self.fails(["setup", "--solution", "FRD", "--leave-out", "frd"]))
        # A place covers the page and the pages under it. A place for a deeper page wins.
        out = self.ok(["setup", "--requirement", "frd", "--leave-out", "Meeting notes", "--leave-out", "Docs",
                       "--solution", FEATURE + "/Docs/Screens", "--requirement", "Docs/Rules"])
        documents = ["requirement/Limits.md", "requirement/Rules.md", "requirement/Stories.md",
                     "requirement/Upload requirement.md", "solution/Screens.md", "solution/Upload design.md"]
        self.assertEqual((sorted(out["documents"]), out["unsorted"]), (documents, []))
        self.assertIn({"page": "Docs", "folder": "left out", "by": "choice"}, out["sorted"])
        reg = json.loads((self.root / ws.REGISTRY).read_text(encoding="utf-8"))
        self.assertEqual(reg["sorting"], {"FRD": "requirement", "Meeting notes": "none", "Docs": "none",
                                          "Docs/Screens": "solution", "Docs/Rules": "requirement"})
        self.assertEqual(len([line for line in reg["ledger"] if "setup: sorted" in line]), 5)
        # A later setup sorts the same way, and only a new page waits.
        self.fake.page(FEATURE + "/Release plan", "# Plan\n")
        out = self.ok(["setup"])
        self.assertEqual((sorted(out["documents"]), [u["page"] for u in out["unsorted"]]), (documents, ["Release plan"]))
        self.assertEqual(self.fake.writes, [])

    def test_moving_a_page_to_the_other_folder_marks_what_is_written_as_stale(self):
        self.fake.page(FEATURE + "/Screens", "# Screen design\n")
        self.ok(["setup", url(FEATURE), "--requirement", "Screens"])
        self.assertTrue((self.root / "requirement/Screens.md").is_file())
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.ok(["publish", "analysis", "--yes"])
        out = self.ok(["setup", "--solution", "Screens"])
        self.assertFalse((self.root / "requirement/Screens.md").exists())
        self.assertTrue((self.root / "solution/Screens.md").is_file())
        self.assertIn("requirement/Screens.md is no longer needed and was removed", out["notes"])
        self.assertEqual(out["stages"]["analysis"]["state"], "stale")
        # The pages the command wrote are never taken as documents to sort.
        self.assertEqual(out["unsorted"], [])

    def test_dry_run_writes_nothing_and_yes_publishes_then_comments(self):
        self.ok(["setup", url(FEATURE)])
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.assertEqual(self.ok(["status"])["stages"]["analysis"]["state"], "drafted")
        dry = self.ok(["publish", "analysis", "--task", "700"])
        self.assertTrue(dry["dry_run"])
        self.assertEqual(self.fake.writes, [])
        self.assertEqual([p["action"] for p in dry["pages"]], ["create", "create"])
        self.assertEqual([a["action"] for a in dry["attachments"]], ["upload", "upload"])
        self.assertIn("Open questions: 2 of 3.", dry["comment"]["text"])
        self.assertEqual(self.ok(["status"])["stages"]["analysis"]["state"], "drafted")

        out = self.ok(["publish", "analysis", "--task", "700", "--yes"])
        self.assertEqual(out["status"]["stages"]["analysis"]["state"], "published")
        self.assertEqual(out["status"]["next"], "design")
        page = self.fake.pages[FEATURE + "/Test Analysis/Test analysis"][0]
        self.assertIn("](/.attachments/F%d-journeys-v1.svg)" % self.fake.pages[FEATURE][2], page)
        self.assertIn("Data files: [journeys.json]", page)
        self.assertIn("- [Test analysis](", self.fake.pages[FEATURE + "/Test Analysis"][0])
        self.assertEqual(len(self.fake.attachments), 2)
        self.assertEqual(self.fake.comments[0][0], 700)
        self.assertIn("<a href=", self.fake.comments[0][1])
        # The comment is the last write.
        self.assertTrue(self.fake.writes[-1][1].endswith("/comments"))

    def test_without_a_task_no_comment_is_posted(self):
        self.ok(["setup", url(FEATURE)])
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.assertIsNone(self.ok(["publish", "analysis"])["comment"])
        self.ok(["publish", "analysis", "--yes"])
        self.assertEqual(self.fake.comments, [])

    def test_design_waits_for_the_analysis(self):
        self.ok(["setup", url(FEATURE)])
        write_stage(self.root, "test-design", DESIGN)
        self.assertIn("publish it first", self.fails(["publish", "design"]))

    def test_a_local_only_workspace_uploads_nothing_until_uploads_are_turned_on(self):
        out = self.ok(["setup", url(FEATURE), "--no-upload"])
        self.assertTrue(out["local_only"])
        self.assertEqual(out["next"], "analysis")
        self.assertIn("not written yet", out["blocked"]["design"])
        write_stage(self.root, "test-analysis", ANALYSIS)
        out = self.ok(["status"])
        self.assertEqual((out["next"], sorted(out["blocked"])), ("design", ["upload"]))
        write_stage(self.root, "test-design", DESIGN)
        out = self.ok(["status"])
        self.assertEqual(out["next"], "nothing: the workspace is local only. Run setup --upload to turn uploads on")
        for argv in (["publish", "analysis"], ["publish", "design", "--yes"], self.upload("--module", "Documents")):
            self.assertIn("local only", self.fails(argv))
        self.assertTrue(self.ok(["setup"])["local_only"])
        self.assertEqual(self.fake.writes, [])
        # Uploads on: the written files go up in the usual order.
        out = self.ok(["setup", "--upload"])
        self.assertFalse(out["local_only"])
        self.assertEqual((out["next"], out["stages"]["analysis"]["state"], out["stages"]["design"]["state"]),
                         ("analysis", "drafted", "drafted"))
        self.assertIn("publish it first", self.fails(["publish", "design"]))
        self.ok(["publish", "analysis", "--yes"])
        self.ok(["publish", "design", "--yes"])
        self.assertEqual(self.ok(["status"])["next"], "upload")
        self.assertIn("not allowed with", self.fails(["setup", "--upload", "--no-upload"]))

    def test_a_fresh_folder_gets_the_same_files_back(self):
        self.publish_both()
        first = self.root
        self.root = Path(self.tmp.name) / "second"
        out = self.ok(["setup", url(FEATURE)])
        self.assertEqual(out["wiki_sync"], {"analysis": "download", "design": "download"})
        for folder, files in (("test-analysis", ANALYSIS), ("test-design", DESIGN)):
            for name in files:
                self.assertEqual((self.root / folder / name).read_bytes(), (first / folder / name).read_bytes(), name)
        self.assertEqual(out["stages"]["analysis"]["state"], "published")
        self.assertEqual(out["stages"]["design"]["state"], "published")
        self.assertEqual(out["next"], "upload")
        self.assertEqual(self.fake.writes, [])

    def test_unchanged_files_are_not_uploaded_again(self):
        self.publish_both()
        dry = self.ok(["publish", "analysis"])
        self.assertEqual([p["action"] for p in dry["pages"]], ["unchanged", "unchanged"])
        self.assertEqual([a["action"] for a in dry["attachments"]], ["keep", "keep"])
        self.assertFalse(self.ok(["publish", "analysis", "--yes"])["changed"])
        self.assertEqual(self.fake.writes, [])

    def test_a_changed_drawing_gets_a_new_attachment_and_makes_the_design_stale(self):
        self.publish_both()
        (self.root / "test-analysis/journeys.svg").write_text("<svg>2</svg>", encoding="utf-8")
        self.assertEqual(self.ok(["status"])["stages"]["analysis"]["state"], "drafted")
        self.ok(["publish", "analysis", "--yes"])
        fid = self.fake.pages[FEATURE][2]
        self.assertIn("F%d-journeys-v2.svg" % fid, self.fake.attachments)
        self.assertIn("journeys-v2.svg", self.fake.pages[FEATURE + "/Test Analysis/Test analysis"][0])
        st = self.ok(["status"])
        self.assertEqual(st["stages"]["design"]["state"], "stale")
        self.assertEqual(st["next"], "design")
        self.ok(["publish", "design", "--yes"])
        self.assertEqual(self.ok(["status"])["stages"]["design"]["state"], "published")

    def test_a_taken_attachment_name_moves_to_the_next_number(self):
        self.ok(["setup", url(FEATURE)])
        fid = self.fake.pages[FEATURE][2]
        self.fake.attachments["F%d-journeys-v1.svg" % fid] = b"someone else's"
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.ok(["publish", "analysis", "--yes"])
        self.assertEqual(self.fake.attachments["F%d-journeys-v1.svg" % fid], b"someone else's")
        self.assertIn("journeys-v2.svg", self.fake.pages[FEATURE + "/Test Analysis/Test analysis"][0])

    def test_a_taken_attachment_name_is_seen_whatever_status_the_wiki_gives(self):
        self.fake.clash = ("The wiki attachment creation failed with message : The path '/.attachments/a.svg' "
                           "specified in the add operation already exists. Please specify a new path.", 500)
        self.ok(["setup", url(FEATURE)])
        fid = self.fake.pages[FEATURE][2]
        self.fake.attachments["F%d-journeys-v1.svg" % fid] = b"another page's"
        write_stage(self.root, "test-analysis", ANALYSIS)
        self.ok(["publish", "analysis", "--yes"])
        self.assertEqual(self.fake.attachments["F%d-journeys-v1.svg" % fid], b"another page's")
        reg = json.loads((self.root / ws.REGISTRY).read_text(encoding="utf-8"))
        self.assertEqual({f: (r["name"], r["n"]) for f, r in reg["stages"]["analysis"]["attachments"].items()},
                         {"journeys.svg": ("F%d-journeys-v2.svg" % fid, 2),
                          "journeys.json": ("F%d-journeys-v1.json" % fid, 1)})
        # Any other refusal still stops the upload.
        self.fake.clash = ("The server is busy", 500)
        self.fake.attachments["F%d-journeys-v3.svg" % fid] = b"another page's"
        write_stage(self.root, "test-analysis", dict(ANALYSIS, **{"journeys.svg": "<svg>changed</svg>"}))
        self.assertIn("The server is busy", self.fails(["publish", "analysis", "--yes"]))

    def test_a_page_changed_on_the_wiki_is_never_overwritten(self):
        self.publish_both()
        path = FEATURE + "/Test Analysis/Questions and answers"
        self.fake.page(path, self.fake.pages[path][0] + "\nAnswer: 10 MB\n")
        (self.root / "test-analysis/test-analysis.md").write_text("# Changed here\n", encoding="utf-8")
        self.assertIn("changed on the wiki since it was read", self.fails(["publish", "analysis", "--yes"]))
        self.assertEqual(self.fake.writes, [])
        out = self.ok(["setup"])
        self.assertEqual(out["wiki_sync"]["analysis"], "conflict")
        self.assertIn("--prefer", out["conflicts"])
        self.assertEqual((self.root / "test-analysis/test-analysis.md").read_text(encoding="utf-8"), "# Changed here\n")
        self.assertEqual(self.ok(["setup", "--prefer", "wiki"])["wiki_sync"]["analysis"], "download")
        self.assertIn("Answer: 10 MB", (self.root / "test-analysis/questions-and-answers.md").read_text(encoding="utf-8"))
        self.assertEqual(self.ok(["status"])["stages"]["analysis"]["state"], "published")

    def test_an_answer_added_on_the_wiki_is_downloaded(self):
        self.publish_both()
        path = FEATURE + "/Test Analysis/Questions and answers"
        self.fake.page(path, self.fake.pages[path][0] + "\nAnswer: 10 MB\n")
        self.assertEqual(self.ok(["setup"])["wiki_sync"]["analysis"], "download")
        self.assertIn("Answer: 10 MB", (self.root / "test-analysis/questions-and-answers.md").read_text(encoding="utf-8"))

    def test_local_changes_are_kept_and_prefer_local_lets_them_be_published(self):
        self.publish_both()
        (self.root / "test-analysis/test-analysis.md").write_bytes(b"# Mine\n")
        self.assertEqual(self.ok(["setup"])["wiki_sync"]["analysis"], "keep")
        path = FEATURE + "/Test Analysis/Test analysis"
        self.fake.page(path, "edited on the wiki")
        self.assertEqual(self.ok(["setup", "--prefer", "local"])["wiki_sync"]["analysis"], "keep local")
        self.ok(["publish", "analysis", "--yes"])
        # The first page of a stage ends with the links to its data files.
        self.assertTrue(self.fake.pages[path][0].startswith("# Mine\n\n---\n\nData files: [journeys.json]("))

    def test_a_changed_requirement_makes_the_stages_stale(self):
        self.publish_both()
        self.fake.page(FEATURE + "/Requirement/Limits", "# Limits\nVersion 0.3\n")
        self.assertEqual(self.ok(["status", "--check-wiki"])["wiki_changed"], [FEATURE + "/Requirement/Limits"])
        out = self.ok(["setup"])
        self.assertEqual((self.root / "requirement/Limits.md").read_text(encoding="utf-8"), "# Limits\nVersion 0.3\n")
        self.assertEqual(out["stages"]["analysis"]["state"], "stale")
        self.assertEqual(out["stages"]["design"]["state"], "stale")
        self.assertEqual(out["next"], "analysis")
        self.ok(["publish", "analysis", "--yes"])
        self.assertEqual(self.ok(["status"])["stages"]["analysis"]["state"], "published")

    def test_sources_are_remembered(self):
        self.ok(["setup", url(FEATURE)])
        self.assertEqual(self.ok(["sources", "--code", "D:/product/src"]), {"code": "D:/product/src", "knowledge": None})
        self.assertEqual(self.ok(["sources", "--knowledge", "Product notes"])["code"], "D:/product/src")


class Upload(Base):
    def setUp(self):
        super().setUp()
        self.publish_both()

    def test_the_module_is_asked_for(self):
        self.assertIn("exactly as Azure DevOps lists it", self.fails(self.upload()))

    def test_the_names_given_at_setup_are_kept_and_the_module_is_not_asked_again(self):
        self.assertEqual(self.ok(["names", "--module", " Docs old ", "--feature", " Document upload "]),
                         {"module": "Docs old", "feature": "Document upload"})
        self.assertEqual(self.ok(["names", "--feature", ""])["feature"], None)
        self.ok(["names", "--feature", "Document upload"])
        self.assertEqual(self.ok(["status"])["names"], {"module": "Docs old", "feature": "Document upload"})
        self.assertEqual(self.fake.writes, [])
        # The Module field gets the workspace's Module, the tag the test design's, and the dry run says so.
        dry = self.ok(self.upload())
        self.assertEqual((dry["module"], dry["common_tags"][1]), ("Docs old", "Documents"))
        self.assertIn("names the Module Documents and the workspace Docs old", dry["notes"][0])

    def test_no_plan_and_no_suite_creates_both_then_the_linked_test_cases(self):
        dry = self.ok(self.upload("--module", "Documents"))
        self.assertTrue(dry["dry_run"])
        self.assertEqual(self.fake.writes, [])
        self.assertEqual(dry["plan"]["action"], "create")
        self.assertEqual(dry["plan"]["name"], "Gamma Guardians - Test Plan")
        self.assertEqual(dry["suite"]["action"], "create")
        self.assertEqual([c["id"] for c in dry["create"]], ["TC01", "TC02"])
        self.assertEqual([c["priority"] for c in dry["create"]], [1, None])
        self.assertEqual(dry["common_tags"], [str(PBI), "Documents", "document-upload"])
        self.assertEqual(dry["notes"], [])
        # Its own tags, one RTM tag for each UAC on the branches that lead to it, then the common tags.
        self.assertEqual(dry["create"][0]["tags"], ["functional", "smoke", "regression", "To Be Automated",
                                                    "RTM/UAC 1.1", "RTM/UAC 1.2"] + dry["common_tags"])
        self.assertEqual(dry["create"][1]["tags"], ["RTM/UAC 1.1"] + dry["common_tags"])

        out = self.ok(self.upload("--yes"), sleep=lambda s: None)
        plan = list(self.fake.plans.values())[0]
        self.assertEqual((plan["areaPath"], plan["iteration"]), (AREA, "HRM\\Sprint 4"))
        suite = list(self.fake.suites.values())[0]
        self.assertEqual((suite["suiteType"], suite["requirementId"], suite["parentSuite"]["id"]),
                         ("requirementTestSuite", PBI, plan["rootSuite"]["id"]))
        self.assertEqual(sorted(out["created"]), ["TC01", "TC02"])
        self.assertEqual(suite["cases"], [out["created"]["TC01"], out["created"]["TC02"]])
        self.assertEqual(out["added_to_suite_by_hand"], [])
        self.assertEqual(out["status"]["stages"]["upload"]["state"], "done")
        case = self.fake.items[out["created"]["TC01"]]
        # The title in Azure DevOps: Feature | Functional layer | Verify ...
        self.assertEqual(dry["create"][0]["title"], "Document upload | Upload | Verify a PDF is accepted")
        self.assertEqual(case["fields"]["System.Title"], "Document upload | Upload | Verify a PDF is accepted")
        self.assertEqual(case["fields"]["Custom.Module"], "Documents")
        self.assertEqual(case["fields"]["System.AreaPath"], AREA)
        self.assertEqual(case["fields"]["Custom.ListofPrerequisites"],
                         "<div>The tester is signed in as an employee.</div><div>The employee has no upload yet.</div>")
        self.assertEqual(case["fields"]["Microsoft.VSTS.Common.Priority"], 1)
        self.assertEqual(case["fields"]["System.Tags"],
                         "functional; smoke; regression; To Be Automated; RTM/UAC 1.1; RTM/UAC 1.2; "
                         "%d; Documents; document-upload" % PBI)
        self.assertNotIn("System.State", case["fields"])
        self.assertNotIn("Microsoft.VSTS.TCM.AutomationStatus", case["fields"])
        # A test case from an older design has no priority and no tags of its own.
        older = self.fake.items[out["created"]["TC02"]]
        self.assertNotIn("Microsoft.VSTS.Common.Priority", older["fields"])
        self.assertEqual(older["fields"]["System.Tags"],
                         "RTM/UAC 1.1; %d; Documents; document-upload" % PBI)
        self.assertEqual(case["patch"][-1]["value"]["rel"], "Microsoft.VSTS.Common.TestedBy-Reverse")
        self.assertRegex(out["ado_ids_text"], r"^TC01=\d+, TC02=\d+$")
        # The plan and the suite are made before the first test case.
        kinds = [w[1].rsplit("/", 1)[-1] for w in self.fake.writes]
        self.assertEqual(kinds, ["plans", "suites", "$Test Case", "$Test Case"])

        self.fake.writes.clear()
        again = self.ok(self.upload("--yes"), sleep=lambda s: None)
        self.assertEqual(again["created"], {})
        self.assertEqual(self.fake.writes, [])

    def test_a_plan_for_the_area_is_used_and_the_best_one_is_picked(self):
        self.fake.plans = {1: {"id": 1, "name": "HRM plan", "areaPath": "HRM", "iteration": "HRM", "state": "Active",
                               "rootSuite": {"id": 11}},
                           2: {"id": 2, "name": "Gamma plan", "areaPath": AREA, "iteration": "HRM\\Sprint 4",
                               "state": "Active", "rootSuite": {"id": 21}},
                           3: {"id": 3, "name": "Other team", "areaPath": "HRM\\Delta", "iteration": "HRM",
                               "state": "Active", "rootSuite": {"id": 31}}}
        dry = self.ok(self.upload("--module", "Documents"))
        self.assertEqual((dry["plan"]["id"], dry["plan"]["action"], dry["suite"]["action"]), (2, "exists", "create"))
        self.assertEqual([p["id"] for p in dry["other_plans_that_fit"]], [1])
        self.ok(self.upload("--yes"), sleep=lambda s: None)
        self.assertEqual(len(self.fake.plans), 3)
        self.assertEqual(list(self.fake.suites.values())[0]["planId"], 2)

    def test_plan_pins_another_plan(self):
        self.fake.plans = {1: {"id": 1, "name": "HRM plan", "areaPath": "HRM", "rootSuite": {"id": 11}},
                           2: {"id": 2, "name": "Gamma plan", "areaPath": AREA, "rootSuite": {"id": 21}}}
        self.assertEqual(self.ok(self.upload("--module", "Documents", "--plan", "1"))["plan"]["id"], 1)

    def test_a_suite_already_in_a_plan_is_used(self):
        self.fake.plans = {2: {"id": 2, "name": "Gamma plan", "areaPath": AREA, "rootSuite": {"id": 21}}}
        self.fake.suites = {40: {"id": 40, "planId": 2, "suiteType": "requirementTestSuite", "requirementId": PBI,
                                 "cases": []},
                            41: {"id": 41, "planId": 2, "suiteType": "staticTestSuite", "cases": []}}
        dry = self.ok(self.upload("--module", "Documents"))
        self.assertEqual((dry["plan"]["action"], dry["suite"]), ("exists", {"id": 40, "action": "exists"}))
        self.ok(self.upload("--yes"), sleep=lambda s: None)
        self.assertEqual(len(self.fake.suites), 2)
        self.assertEqual(len(self.fake.suites[40]["cases"]), 2)

    def test_a_suite_is_found_through_a_linked_test_case_and_a_same_title_is_not_created_twice(self):
        self.fake.plans = {7: {"id": 7, "name": "Sprint plan", "areaPath": "Elsewhere", "rootSuite": {"id": 71}}}
        self.fake.items[900] = {"id": 900, "fields": {"System.Title": "document upload | upload | verify a PDF is accepted"}}
        self.fake.items[PBI]["relations"].append(
            {"rel": "Microsoft.VSTS.Common.TestedBy-Forward", "url": "https://x/_apis/wit/workItems/900"})
        self.fake.suites = {70: {"id": 70, "planId": 7, "suiteType": "requirementTestSuite", "requirementId": PBI,
                                 "cases": [900]}}
        dry = self.ok(self.upload("--module", "Documents"))
        self.assertEqual((dry["plan"]["id"], dry["suite"]["id"]), (7, 70))
        self.assertEqual(dry["already_in_ado"], {"TC01": 900})
        self.assertEqual([c["id"] for c in dry["create"]], ["TC02"])

    def test_a_refused_suite_stops_before_any_test_case(self):
        self.fake.refuse_suite = True
        out = self.ok(self.upload("--module", "Documents", "--yes"), sleep=lambda s: None)
        self.assertTrue(out["refused"])
        self.assertIn("Manage test suites", out["message"])
        self.assertEqual(out["created"], {})
        self.assertEqual(len(self.fake.plans), 1)
        self.assertEqual(self.fake.created, 0)
        # The plan it made is used again, and --no-suite creates the linked test cases.
        self.fake.refuse_suite = False
        self.ok(self.upload("--yes"), sleep=lambda s: None)
        self.assertEqual(len(self.fake.plans), 1)
        self.assertEqual(len(list(self.fake.suites.values())[0]["cases"]), 2)

    def test_no_suite_creates_only_the_linked_test_cases(self):
        out = self.ok(self.upload("--module", "Documents", "--no-suite", "--yes"), sleep=lambda s: None)
        self.assertEqual((self.fake.plans, self.fake.suites), ({}, {}))
        self.assertEqual(len(out["created"]), 2)
        self.assertEqual(len(self.fake.items[PBI]["relations"]), 2)

    def test_a_stopped_upload_picks_up_without_creating_twice(self):
        self.fake.fail_create_at = 2
        msg = self.fails(self.upload("--module", "Documents", "--yes"), sleep=lambda s: None)
        self.assertIn("Stopped at TC02", msg)
        self.assertIn("The Module is not on the list", msg)
        self.assertEqual(self.ok(["status"])["stages"]["upload"]["state"], "stale")
        first = json.loads((self.root / ws.REGISTRY).read_text(encoding="utf-8"))["stages"]["upload"]["cases"]["TC01"]
        self.fake.fail_create_at = None
        out = self.ok(self.upload("--yes"), sleep=lambda s: None)
        self.assertEqual(list(out["created"]), ["TC02"])
        self.assertEqual(out["ado_ids"]["TC01"], first)
        self.assertEqual(len(self.fake.plans), 1)
        self.assertEqual(len(self.fake.suites), 1)

    def test_a_case_the_suite_did_not_pick_up_is_added_by_hand(self):
        self.fake.autofill = False
        out = self.ok(self.upload("--module", "Documents", "--yes"), sleep=lambda s: None)
        self.assertEqual(sorted(out["added_to_suite_by_hand"]), sorted(out["created"].values()))
        self.assertEqual(sorted(list(self.fake.suites.values())[0]["cases"]), sorted(out["created"].values()))

    def test_upload_waits_for_the_design(self):
        (self.root / "test-design/test-cases.md").write_text("# edited\n", encoding="utf-8")
        self.assertIn("publish it first", self.fails(self.upload("--module", "Documents")))

    def test_ids_written_by_the_design_skill_finish_the_stage_in_a_fresh_folder(self):
        out = self.ok(self.upload("--module", "Documents", "--yes"), sleep=lambda s: None)
        spec = json.loads(json.dumps(CASES))
        for c in spec["topics"][0]["children"][0]["cases"]:
            c["ado"] = out["ado_ids"][c["id"]]
        (self.root / "test-design/test-cases.json").write_text(json.dumps(spec), encoding="utf-8")
        self.ok(["publish", "design", "--yes"])
        self.root = Path(self.tmp.name) / "third"
        fresh = self.ok(["setup", url(FEATURE)])
        self.assertEqual(fresh["stages"]["upload"]["state"], "done")
        self.assertEqual(fresh["next"], "nothing: every stage is published")


class Titles(Base):
    def cases(self, spec):
        write_stage(self.root, "test-design", {"test-cases.json": json.dumps(spec)})
        return ws.read_cases(self.root)

    def test_a_test_case_takes_the_functional_layer_above_it_into_its_title(self):
        deep = {"label": "File type", "children": [{"label": "PDF", "cases": [
            {"id": "TC01", "title": "Verify a PDF is accepted"}]}]}
        spec = {"feature": "Document upload", "topics": [
            {"label": "Upload area", "children": [deep]},
            {"label": " File list ", "cases": [{"id": "TC02", "title": "Verify Remove deletes the file"}]}]}
        _, cases = self.cases(spec)
        # The layer is the first node on the way to the test case, not the scenario next to it.
        self.assertEqual([c["_title"] for c in cases],
                         ["Document upload | Upload area | Verify a PDF is accepted",
                          "Document upload | File list | Verify Remove deletes the file"])

    def test_an_area_in_a_test_design_from_an_earlier_run_is_not_used(self):
        _, cases = self.cases(dict(CASES, area="My Documents", area_slug="my-documents"))
        self.assertEqual(cases[0]["_title"], "Document upload | Upload | Verify a PDF is accepted")

    def test_an_area_in_a_registry_from_an_earlier_run_is_not_shown(self):
        self.ok(["setup", url(FEATURE)])
        path = self.root / ws.REGISTRY
        reg = json.loads(path.read_text(encoding="utf-8"))
        reg["area"] = "Hotfix"
        path.write_text(json.dumps(reg), encoding="utf-8")
        self.assertEqual(self.ok(["names", "--feature", "Geo Fencing"]), {"module": None, "feature": "Geo Fencing"})
        self.assertEqual(self.ok(["status"])["names"], {"module": None, "feature": "Geo Fencing"})


class Client(unittest.TestCase):
    def test_paging_follows_the_continuation_token(self):
        calls = []

        def opener(method, url, headers, body):
            calls.append(url)
            if "continuationToken=abc" in url:
                return j({"value": [{"id": 2}]})
            return j({"value": [{"id": 1}]}, headers={"x-ms-continuationtoken": "abc"})

        got = ado.get_paged("/HRM/_apis/testplan/plans", opener=opener, token_source=lambda: "T")
        self.assertEqual([g["id"] for g in got], [1, 2])
        self.assertEqual(len(calls), 2)

    def test_the_token_is_not_in_an_error(self):
        def opener(method, url, headers, body):
            return j({"message": "bad SECRET-T value"}, 400)

        with self.assertRaises(ado.AdoError) as cm:
            ado.plans("HRM", opener=opener, token_source=lambda: "SECRET-T")
        self.assertNotIn("SECRET-T", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
