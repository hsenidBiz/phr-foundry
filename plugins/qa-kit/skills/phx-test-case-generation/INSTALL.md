# Installing phx-test-case-generation

Do these steps once per PC.

## What you need

- Python 3 on the `PATH` (`python --version`). The scripts use only Python's standard library. Nothing is installed with `pip`.
- The Azure CLI (`az`). It is used for one thing: handing over a short-lived sign-in token.
- The `qa-kit` plugin from the `phr-foundry` marketplace: `claude plugin install qa-kit@phr-foundry`. It ships this command and the skills it runs.

## Sign in

1. Sign in with your work account: `az login`. When that account is not your default, name its tenant: `az login --tenant <tenant>`.
2. Check it from this skill's folder: `python scripts/ado.py whoami`. It prints your name.

`Sign in first: run az login` means the Azure CLI is missing or not signed in. A refused sign-in means Azure DevOps did not accept the account.

## Settings

`scripts/ado-config.json`:

| Setting | Holds |
|---|---|
| `organization` | the Azure DevOps organization. Only this host is called, over HTTPS. The environment variable `PHX_ADO_ORG` overrides it. |
| `module_field`, `prerequisites_field` | the reference names of the Module and pre-conditions fields of a test case in your organization |

The file names no project and no wiki. Setup takes them from the URL of the feature page, and the upload step uses the project of the PBI. So one setup of the skill works for every project of the organization.

## How Azure DevOps is reached

Every call is a direct call to the Azure DevOps REST API, made by `scripts/ado.py`. No MCP server and no `az boards` or `az devops` command is used. No personal access token is used.

`ado.py` asks the Azure CLI for a fresh token on each call and holds it in memory only. The token is never printed, logged or written to a file.

## Access you need in Azure DevOps

| To do this | You need |
|---|---|
| setup, analysis, design | read and write on the project wiki, and permission to comment on the task |
| upload | permission to create test cases in the PBI's area |
| upload, with a plan and a suite | the Basic + Test Plans access level, and "Manage test plans" and "Manage test suites" on the area |

Without the Test Plans access, the upload step can still create the test cases and link them to the PBI. It asks first.

## Tests

From this skill's folder: `python -m unittest discover -s tests -v`

The tests run offline against a fake Azure DevOps held in memory. They call nothing on the network.
