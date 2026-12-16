# qa-kit

PeoplesHR tooling for **QA engineers**, packaged as a Claude Code plugin and
distributed through the [`phr-foundry`](../../README.md) marketplace.

It takes one feature from its Azure DevOps wiki page to test cases under its PBI,
and gives a reviewer a coverage page to check those cases against the UACs.

## Skills

| Skill | What it does |
| --- | --- |
| `phx-test-case-generation` | **The QA's command.** Runs test analysis and test design for one feature, in four steps: `setup` downloads the feature's requirement and solution pages from the wiki into a local workspace, `analysis` and `design` run the two skills below and upload their pages after one yes, and `upload` creates the test plan, the suite and the test cases under the PBI. Typed only by a person. |
| `phx-test-analysis` | Draws the feature's user journeys with every step tied to a UAC, and writes the gaps and conflicts as questions for the BA and the Solution Engineer. Works on local files only. Run by the command, or on its own in a feature folder. |
| `phx-test-design` | Applies the test design techniques to the UACs, draws the test cases on a mind map, and writes each case with its pre-conditions, steps, expected results, priority and tags. Works on local files only. Run by the command, or on its own in a feature folder. |
| `phx-coverage-review` | **The reviewer's command.** Downloads a feature's published requirement, test analysis and test design (read only), then builds `coverage-review.md` and `.html`: UAC by UAC, the cases that cover it with their expected results, and every gap. Gives no verdict. Typed only by a person. |

Invoke them with the plugin prefix:

```text
/qa-kit:phx-test-case-generation setup <feature wiki page URL>
/qa-kit:phx-test-case-generation analysis --task <id>
/qa-kit:phx-test-case-generation design --task <id>
/qa-kit:phx-test-case-generation upload --pbi <id>
/qa-kit:phx-coverage-review <feature wiki page URL> --dir <folder>
```

`phx-test-analysis` and `phx-test-design` can also be invoked directly
(`/qa-kit:phx-test-analysis`, `/qa-kit:phx-test-design`) or loaded by Claude when you
ask for test analysis or test design in a feature folder. They then work on local
files and upload nothing.

The command's steps, the workspace layout and its rules are in
[`skills/phx-test-case-generation/README.md`](skills/phx-test-case-generation/README.md).

## Prerequisites

Nothing here is an MCP server. Azure DevOps is reached only through the Python scripts
bundled with the two commands, which call its REST API directly:

- **Python 3** on the `PATH`. The scripts use only the standard library.
- **The Azure CLI**, signed in with your work account: `az login`. The scripts ask it
  for a short-lived token on each call and never print or store it. No personal access
  token is used.
- **Access in Azure DevOps**: read and write on the project wiki, permission to comment
  on tasks, and to create test cases. To create a test plan and suite you also need the
  Basic + Test Plans access level.

Check the sign-in from a skill's folder with `python scripts/ado.py whoami`. Full setup:
[`skills/phx-test-case-generation/INSTALL.md`](skills/phx-test-case-generation/INSTALL.md).

The organization is set in each command's `scripts/ado-config.json`
(`https://dev.azure.com/PeoplesHR`); the environment variable `PHX_ADO_ORG` overrides
it. The project and the wiki come from the page URL you give.

`phx-coverage-review` bundles unchanged copies of `phx-test-case-generation`'s
`ado.py`, `workspace.py` and `ado-config.json`. When those change, copy them into
`skills/phx-coverage-review/scripts/` again; its test checks they match.

## Safety

- Nothing is written to Azure DevOps before you say yes to a dry run. One yes covers
  one step.
- The feature page, the requirement pages and the solution pages are never written.
- `phx-coverage-review` never writes to Azure DevOps.

## Tests

From the plugin folder:

```shell
python -m unittest discover -s skills/phx-test-case-generation/tests -v
python -m unittest discover -s skills/phx-coverage-review/tests -v
```

They run offline against a fake Azure DevOps held in memory.

## Install

```shell
claude plugin marketplace add https://github.com/hsenidBiz/phr-foundry
claude plugin install qa-kit@phr-foundry
claude plugin install org-standards@phr-foundry
```

`org-standards` is optional. The analysis and design skills can look up how the
product behaves today from a knowledge source you name with `--knowledge`, such as the
weknora-peopleshr-product-knowledge connector that `org-standards`'
`phx-product-context` also uses. Safe alongside every other `phr-foundry` plugin.

## Notes

- **Versioned by semver** in `plugin.json` (currently `1.0.0`); bump it on each
  release that should reach users. See the root
  [README](../../README.md#versioning-manual-semver-in-pluginjson).
- Four skills, no MCP server: no agents, no hooks.
