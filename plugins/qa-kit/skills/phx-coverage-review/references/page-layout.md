# The coverage review page

`coverage.py` writes `coverage-review/coverage-review.md` and a self-contained `coverage-review/coverage-review.html` with the same content. Both are written again on every run.

The HTML looks like the `phx-page-view` pages: the same colours, fonts and light and dark themes. It has three columns:

- **Header:** pills for UACs covered, edge cases covered, test cases, open questions and warnings.
- **Left:** the sections, then every UAC with its number of test cases. A UAC with none is marked red, and a UAC covered by positive test cases only is marked amber.
- **Middle:** the page itself.
- **Right:** "Needs a look", with the gaps and open questions as cards that link to their UAC.

Its one script is the light and dark switch. The choice is remembered under the same `phx-theme` key as the other views. The page makes no network calls.

## Where each fact comes from

| Fact | From |
|---|---|
| Test cases, their kind, priority, ADO ID, title, expected results and note | `test-design/test-cases.json` |
| The UACs a test case covers | the `uac` of each branch on the way from the root of the mind map down to the test case, plus the test case's own `uac`. This is the rule the test design uses for its `RTM/` tags. |
| UAC wording and order | the `## UACs` table of `test-analysis/test-analysis.md` |
| Edge cases | the `#### Edge cases` tables under each journey in `test-analysis.md` |
| Journeys | the `###` headings under `## User journeys` in `test-analysis.md` |
| Which edge case a test case covers | `Edge case EC7` in the test case's `refs` |
| Open questions | the `## Summary` table of `test-analysis/questions-and-answers.md`, every row whose status is not `Closed` |
| UAC labels in the requirement | every `UAC n.n` label that `requirement/*.md` defines: one that starts a heading, a list item, a table's first cell or a line. A label mentioned mid-sentence, such as "formerly UAC 3.3, moved to another feature", is not counted. A requirement that defines no label this way has every mention counted instead. |

## Sections, in order

1. **Header.** The Module, Feature and date. Any `--warning` given, such as a design that isn't published or is stale on the wiki. The inputs the test design was built from, taken from `documents` in `test-cases.json`.
   - An **Out of date** line for each input whose version in the test design differs from the document table in `test-analysis.md`.
   - An **Out of date** line when the test analysis was run after the date the test design records.
2. **Summary.** Counts of UACs (covered and not), edge cases covered, test cases by kind, test cases with a note, and open questions.
3. **Gaps.** Each list appears only when it is not empty. "None found." when all are empty.

   | List | Means |
   |---|---|
   | UACs with no test case | no test case covers the UAC through its branches or its own `uac` |
   | UAC labels in the requirement that the test design does not list | a label in `requirement/*.md` that is missing from `uacs` in `test-cases.json`. The requirement may have changed, or a label may have been missed. |
   | Edge cases with no test case | no test case names the edge case's label in `refs` |
   | UACs covered by positive test cases only | every test case of the UAC is `positive`. This is a prompt to check whether a refusal or limit is missing. It is not an error. |
   | Smoke test cases | there are fewer `smoke` test cases than journeys in the test analysis |

4. **UAC by UAC.** One block per UAC, in the order of the analysis's UAC table, then any other label in the design or the requirement.
   - The UAC's full wording.
   - Each test case that covers it: id, full title (Feature, functional layer, then "Verify ..."), kind, priority and ADO ID, then its expected results only, numbered by step.
   - The test case's note, without its `Not automated.` part, which says nothing about coverage.

   A test case covering several UACs shows under each of them.
5. **Open questions.** Each open question with its owner and status, and the test cases whose note names it.

## What is left out on purpose

These are left out because they don't help the reviewer judge coverage: the actions of each step, pre-conditions, techniques and their reasons, tags, sources and references other than edge cases, the change history, and the mind map.
