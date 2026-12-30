"""Critical behaviour of coverage.py: the coverage it works out, the gaps it lists, escaping, and where it writes."""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import coverage  # noqa: E402

ANALYSIS = """# Test analysis

Module: Employee Documents. Feature: Document upload.

| Document | File | Version |
|---|---|---|
| Requirement | requirement/Requirement.md | V.1.0 |

Last run: 2026-12-02. Open questions: 1 of 1, in [questions-and-answers.md](questions-and-answers.md).

## User journeys

### 1. Upload a document

1. Open the page. (UAC 1.1)

#### Edge cases

| No. | Edge case | UACs | Derived or stated |
|---|---|---|---|
| EC1 | Going back keeps the file. | UAC 1.2 | Derived |
| EC2 | An empty list shows a message. | UAC 1.3 | Derived |

## UACs

| UAC | Wording in the requirement | On the diagram |
|---|---|---|
| UAC 1.1 | The page shows the upload area. | 1, step 1 |
| UAC 1.2 | A PDF file is accepted \\| up to 10 MB. | 1, step 2 |
| UAC 1.3 | Past uploads are listed. | Not drawn |

## Change history

| Date | Documents | What changed |
|---|---|---|
| 2026-12-02 | Requirement.md V.1.0 | First analysis. |
"""

QUESTIONS = """# Questions and answers

## Summary

| No. | Question | For | Status |
|---|---|---|---|
| Q1 | Which message is shown? | BA | Open |
| Q2 | Is DOC allowed? | BA | Closed |
"""


def design(title="Verify a PDF file is accepted"):
    return {
        "feature": "Document upload", "module": "Employee Documents",
        "uacs": ["UAC 1.1", "UAC 1.2", "UAC 1.3"],
        "documents": [{"source": "Requirement", "file": "requirement/Requirement.md", "version": "V.1.0"},
                      {"source": "Test analysis", "file": "test-analysis/test-analysis.md", "version": "Last run 2026-12-02"}],
        "topics": [{"label": "Upload area", "uac": ["UAC 1.1"], "children": [
            {"label": "File type", "uac": ["UAC 1.2"], "cases": [
                {"id": "TC01", "type": "positive", "priority": 1, "tags": ["smoke"], "title": title,
                 "steps": [{"do": "Open it.", "expect": "The page should open."}], "refs": ["Edge case EC1"],
                 "note": "Open question Q1. Not automated. It waits for Q1."}]}]}],
    }


class Coverage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "test-design").mkdir()
        (self.root / "test-analysis").mkdir()
        (self.root / "requirement").mkdir()
        (self.root / "test-analysis" / "test-analysis.md").write_text(ANALYSIS, encoding="utf-8")
        (self.root / "test-analysis" / "questions-and-answers.md").write_text(QUESTIONS, encoding="utf-8")
        (self.root / "requirement" / "Requirement.md").write_text(
            "* Out of scope: deleting files (formerly UAC 1.9, moved to another feature).\n\n"
            "### **UAC 1.1 - Show the upload area**\n\n- UAC 1.2: accepts.\n\n"
            "| UAC 1.3 | lists |\n|---|---|\n\nUAC 1.4 deletes.\n", encoding="utf-8")
        self.write_design(design())

    def tearDown(self):
        self.tmp.cleanup()

    def write_design(self, data):
        (self.root / "test-design" / "test-cases.json").write_text(json.dumps(data), encoding="utf-8")

    def run_it(self):
        return coverage.run(self.root, today="2026-12-16")

    def test_uacs_are_inherited_down_the_branches(self):
        res = self.run_it()
        self.assertNotIn("UAC 1.1", res["uncovered_uacs"])
        self.assertNotIn("UAC 1.2", res["uncovered_uacs"])

    def test_uncovered_uac_is_listed(self):
        res = self.run_it()
        self.assertIn("UAC 1.3", res["uncovered_uacs"])
        md = (self.root / "coverage-review" / "coverage-review.md").read_text(encoding="utf-8")
        self.assertIn("UAC 1.3: Past uploads are listed.", md)

    def test_uncovered_edge_case_is_listed(self):
        self.assertEqual(self.run_it()["uncovered_edge_cases"], ["EC2"])

    def test_requirement_label_missing_from_design_is_listed(self):
        # UAC 1.4 starts a line, so it is defined. UAC 1.9 is only mentioned mid-sentence, so it is not a gap.
        res = self.run_it()
        self.assertEqual(res["not_in_design"], ["UAC 1.4"])
        self.assertNotIn("UAC 1.9", res["uncovered_uacs"])

    def test_open_question_is_tied_to_its_case(self):
        self.assertEqual(self.run_it()["open_questions"], ["Q1"])
        md = (self.root / "coverage-review" / "coverage-review.md").read_text(encoding="utf-8")
        self.assertIn("| Q1 | Which message is shown? | BA | Open | TC01 |", md)

    def test_html_escapes_input_text(self):
        self.write_design(design(title="Verify <script>alert(1)</script> is refused"))
        self.run_it()
        page = (self.root / "coverage-review" / "coverage-review.html").read_text(encoding="utf-8")
        # The page has one script of its own (the light and dark switch). The title's must come out as text.
        self.assertNotIn("<script>alert(1)", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertEqual(page.count("<script>"), 1)

    def test_writes_only_its_own_folder(self):
        def snapshot():
            return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        before = snapshot()
        self.run_it()
        after = snapshot()
        self.assertEqual({p: b for p, b in after.items() if p in before}, before)
        new = sorted(p.relative_to(self.root).as_posix() for p in after if p not in before)
        self.assertEqual(new, ["coverage-review/coverage-review.html", "coverage-review/coverage-review.md"])

    def test_missing_input_exits_1(self):
        (self.root / "test-design" / "test-cases.json").unlink()
        out = io.StringIO()
        with redirect_stdout(out):
            code = coverage.main(["--dir", str(self.root)])
        self.assertEqual(code, 1)
        self.assertIn("test-design/test-cases.json", out.getvalue())
        self.assertFalse((self.root / "coverage-review").exists())


class BundledScriptsTest(unittest.TestCase):
    """The bundled download scripts are unchanged copies of the phx-test-case-generation command's."""

    def test_bundled_scripts_match_the_command(self):
        here = Path(__file__).resolve().parent.parent
        source = here.parent / "phx-test-case-generation" / "scripts"
        if not source.is_dir():
            self.skipTest("phx-test-case-generation is not installed beside this skill")
        for name in ("ado.py", "workspace.py", "ado-config.json"):
            self.assertEqual((here / "scripts" / name).read_bytes(), (source / name).read_bytes(), name)


if __name__ == "__main__":
    unittest.main()
