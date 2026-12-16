# phx-test-case-generation

A command that runs test analysis and test design for one feature, from the Azure DevOps wiki and back to it.

It joins two skills with Azure DevOps:

- `phx-test-analysis` draws the user journeys and writes the questions.
- `phx-test-design` writes the test cases and draws the mind map.

The skills work on local files only. The command does everything else: it downloads the documents, uploads the results, comments on the task, and creates the test cases under the PBI.

![The flow of the command](flow.svg)

## The four steps

| Step | Call | What it does |
|---|---|---|
| setup | `/qa-kit:phx-test-case-generation setup <wiki page URL>` | downloads the requirement and solution documents, nested pages included, with the pictures and files they link, and any test analysis and test design already on the wiki, into the workspace folder. Writes the registry. Asks once for the Module and the Feature, which both skills put at the top of their pages. |
| analysis | `/qa-kit:phx-test-case-generation analysis [--task <id>]` | runs the test analysis skill, asks you to review, uploads the pages and files after your yes, and comments on the task when one is given |
| design | `/qa-kit:phx-test-case-generation design [--task <id>]` | the same with the test design skill |
| upload | `/qa-kit:phx-test-case-generation upload --pbi <id>` | finds or creates the test plan and the suite of the PBI, creates the test cases with their priority and tags, links them to the PBI, and writes the ADO IDs back into the test design |

`/qa-kit:phx-test-case-generation` with no step shows where the feature stands and what comes next.

To work locally and upload nothing, start with `setup <wiki page URL> --no-upload`. The analysis and design steps then only write their files. `setup --upload` turns uploads on later, and the same steps upload what is already written, in the same order.

Add `--dir <folder>` to any call to name the workspace folder. It defaults to the current folder. `analysis` and `design` also take `draft` or `update`, `--code <folder>` and `--knowledge [<source>]`, which go to the skill.

## The workspace

```
<workspace>/
  phx-test-case-generation.json   the registry: the state of each stage and what was uploaded
  requirement/                    from the wiki, with attachments/ for the pictures and files the documents link
  solution/                       from the wiki, with its own attachments/
  test-analysis/                  test-analysis.md, questions-and-answers.md, journeys.svg, journeys.json
  test-design/                    test-design.md, test-cases.md, test-cases.svg, test-cases.json
```

## What you can rely on

- Nothing is written to Azure DevOps before you say yes. Every upload is shown first as a dry run.
- One yes covers one step.
- A page someone changed on the wiki is never overwritten. The command stops and tells you.
- The feature page, the requirement pages and the solution pages are never written.
- A test case is never created twice. A stopped upload picks up where it stopped.

## Files

| File | Holds |
|---|---|
| [SKILL.md](SKILL.md) | the command: its arguments, the four steps and the rules |
| `scripts/ado.py` | every call to Azure DevOps, through its REST API |
| `scripts/workspace.py` | the registry, the downloads, the uploads and the test cases |
| `scripts/ado-config.json` | the organization and two field names. The project and the wiki come from the page URL. |
| [references/registry.md](references/registry.md) | the registry and the states of a stage |
| [references/wiki-layout.md](references/wiki-layout.md) | the wiki pages, the attachments and the links |
| [references/test-cases.md](references/test-cases.md) | the upload step in detail |
| [references/comments.md](references/comments.md) | the task comments |
| [INSTALL.md](INSTALL.md) | Python, the Azure CLI, the sign-in, the access you need |
| `tests/` | the unit tests |

## Not in this version

- A picture kept outside the wiki, at a web address, is not downloaded. Setup says how many it left out.
- A page under the feature page that is not named `Requirement` or `Solution` is sorted by the skill itself, from its name and its opening lines, into `requirement/`, `solution/` or left out. It asks nothing and reports where each page went. Tell it when a page is in the wrong place.
- A test case already in Azure DevOps is not updated. A later change of its priority or tags is made there by hand.
