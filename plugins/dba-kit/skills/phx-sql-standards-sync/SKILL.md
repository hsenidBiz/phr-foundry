---
name: phx-sql-standards-sync
description: "Use when the DBA has finished a new version of the PeoplesHR SQL standards (the NEW PHR-X standard, the OLD hSenid HRM standard, or the sql-standards-review skill) and wants it published, or asks to check that the copies are in sync. update mode pushes the DBA's local source files to phr-foundry (as a pull request) and to the PHR-X wiki (after the DBA says yes); check mode only reports whether every copy matches."
---

# Publish and check the SQL standards

The DBA's own local files are the **source of truth**. Their copies live in two places, and this skill keeps them matching the source:

| Source file (found by content, not by path) | phr-foundry copy | PHR-X wiki copies |
|---|---|---|
| NEW standard: first heading `# PeoplesHR SQL Standards` | `dba-kit/skills/phx-sql-standards-review/reference/NEW_SQL_Standards.md` | `/PHR-PRAgent-Context/HRM-DB/PeoplesHR-SQL-Standards`, plus the generated `/PHR-PRAgent-Context/HRM-DB/PeoplesHR-SQL-Standards-Rules` |
| OLD standard: first heading `# SQL Script Standards` | `…/reference/OLD_SQL_Standards.md` | `/PHR-PRAgent-Context/HRM-DB/SQL-Script-Standards` |
| Review skill: `SKILL.md` with `name: sql-standards-review` | `…/phx-sql-standards-review/SKILL.md` (the name becomes `phx-sql-standards-review`) | — |

All target paths are in `targets.json`, next to this file. The script `scripts/sync_standards.py` (standard library only) does every read, comparison and write. **Never copy, retype or "fix" the documents yourself:** a 75 KB standard must reach every target byte for byte.

Run the script as `python -I "<this skill folder>/scripts/sync_standards.py" <command> …`. It needs:
- `gh`, signed in with access to `hsenidBiz/phr-foundry`;
- `az login` for Azure DevOps, or `AZURE_DEVOPS_EXT_PAT` set.

## Hard rules

1. **Never change what a standard says.** The only changes the script makes are mechanical ones it applies to every publish:
   - the skill `name:` rewrite;
   - wiki pages lose `#anchor` links, which the wiki does not resolve;
   - wiki pages get a link to the Rules page.
2. **Never write to the wiki without the DBA's yes in this conversation.** Pass `--confirm-wiki` only after that yes, and only for the run it was given for.
3. **Never push to `main`, never merge, never approve.** phr-foundry changes go out as a pull request that a maintainer merges.
4. **Never create a fork, a branch on someone else's repository, or a wiki page outside `targets.json` on your own initiative.** If the script reports `BLOCKED` (for example, no push access and no fork), tell the DBA what it said and wait.
5. **Only `/PHR-PRAgent-Context/` is ever written on the wiki.** Never create, edit, move or delete anything under `/Manifesto/` or anywhere else outside `/PHR-PRAgent-Context/`, even when its content differs from the source or the DBA's request seems to cover it. The script enforces this with `ado.allowed_write_prefixes` in `targets.json` and refuses the whole update before writing anything if a target falls outside it. Never widen that list unless the DBA explicitly asks for it.
6. **A failed call is a stop.** If the script exits 3, report the error as given. Never retry another way (for example with the `az devops wiki` CLI, which loses characters on Windows) and never call a target in sync that was never read.

## Step 1: locate the source (both modes)

The source can be anywhere and named anything. Settle the three roles (`new`, `old`, `skill`) in this order:

1. **The DBA named files or a folder.** Use them. If they named a folder, run `locate <folder>` to pick out the roles.
2. **Saved from last time.** Run `recall`. If it lists paths that still exist, ask: "Use the same files as last time?", and show each path.
3. **Search.** Run `locate` (current folder) or `locate <root>`. It returns JSON candidates per role, with path, version and modified time. It skips `.git`, `node_modules` and the installed plugin cache (`~/.claude/plugins`).
   - **One candidate for a role:** show it and ask the DBA to confirm.
   - **Several candidates:** list them, newest first, with versions, and ask which one.
   - **None:** ask the DBA for the path.

The DBA may leave a role out ("only the NEW standard changed"). Skip it for this run and report it as **skipped**, never as in sync.

When the roles are confirmed, run `remember --new … --old … --skill …` (only the roles given). It saves the paths to `.sql-standards-sync.json` in the current folder, so the next run can offer them.

## Mode: check (read-only)

Use it when the DBA asks whether the standards are in sync, after an update, or when reviewing someone else's update.

```
python -I sync_standards.py check --new <path> --old <path> --skill <path>
```

With no source at all, `check` compares the wiki against phr-foundry `main`, which is the last reviewed version.

The script reports every target as one of:
- `IN SYNC` (cosmetic-only differences are noted);
- `DRIFT`, with lines to add and remove, plus rule IDs only in the source, only in the target, or worded differently;
- `MISSING`;
- `SKIPPED`.

It writes a unified diff for each drifting target to the temp folder and prints the path. If an open sync PR exists, it checks that branch as well as `main`. It exits 1 on any drift.

Report to the DBA:
1. one line per target with its status;
2. the rule IDs that differ;
3. any `content differs but both say version X` warning, which means the source changed without a version bump in Document Control;
4. the diff paths, for anyone who wants detail.

Do not paste whole diffs.

## Mode: update

1. **Validate.** Run `validate --new … --old … --skill …`.
   - `ERROR` lines stop the run: report them and let the DBA fix the source.
   - `warn` lines go to the DBA to accept or fix before publishing. Examples: a `[MUST]` rule missing from the Quick-Reference Checklist, a `§` reference to a section that doesn't exist, an ER group missing its separator, or a rule with no row in the review skill's tables.
2. **Preview.** Run `update … --dry-run`. Show the DBA:
   - the per-target status and rule-ID summary;
   - the planned wiki writes (create or update, per page);
   - the planned phr-foundry branch and pull request. Each sync bumps the `dba-kit` minor version, because installed users only get the change on a version bump.

   If the output contains `BLOCKED`, stop here and relay it.
3. **Ask for a yes.** The ask names every wiki page that will change and says that the phr-foundry PR will be opened or updated. Wiki pages keep their own history, so an edit can be reverted from the page's history in Azure DevOps.
4. **Publish.** After the yes, run `update … --confirm-wiki`, with exactly the same source files.
   - Wiki writes use the page's ETag. A page someone edited since the preview is refused (exit 3). Re-run the preview and ask again; never force it.
   - Then the script commits to the sync branch and opens the PR, or pushes to the one already open.
5. **Report.** Give the DBA:
   - the pages written, with links;
   - the PR link, noting that a maintainer must merge it;
   - the final `check` result, where phr-foundry `main` stays `DRIFT` until the PR is merged. That is expected.

Run with `--skip-wiki` or `--skip-foundry` when the DBA wants only one side updated.

## Notes

- The **Rules** page is generated from the NEW standard on every publish. It holds every `[MUST]` rule (retired rules dropped) as JSON `{id, level, category, section, summary}`, where `summary` is the rule's first sentence. Never edit it by hand: the next publish overwrites it.
- To change where copies go (a new wiki location, a renamed foundry folder), edit `targets.json`, not the script.
- `hrm-db-pr-review`-style DBA tooling with personal identities or local paths must never be published to phr-foundry, which is public.
