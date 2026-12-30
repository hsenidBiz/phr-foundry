# Sorting the pages

`workspace.py setup` downloads every page under a requirement or a solution page, at any depth, into `requirement/` or `solution/`. A sub-page of the feature page whose name starts with `Requirement` or `Solution`, in any case, is sorted by its name. Any other sub-page comes back under `unsorted`, with its path under the feature page (`page`), the pages under it (`pages`) and its opening lines (`starts_with`).

Sort each of these yourself. Ask the reviewer nothing. These rules are the `phx-test-case-generation` command's, so a folder set up by either command sorts the same way.

## Where a page goes

| The page | Goes to |
|---|---|
| says what the feature must do: user stories, UACs, acceptance criteria, business rules, scope, an FRD, BRD or PRD | `requirement/` |
| says how it is built or how it looks: a solution or technical design, architecture, data model, API, screen design, wireframes | `solution/` |
| is neither: meeting notes, plans, status, release notes, test pages, an index with no content of its own | left out |
| holds both kinds in its sub-pages | left out itself, and each sub-page gets its own place |
| could be either after reading it | the closer fit, marked as unsure in the report |

`Test Analysis` and `Test Design` are the stage pages. Setup never reads them as documents.

## How

1. Decide from the page's name and its opening lines. When they do not settle it, read the page: `ado.py wiki-page --project "<project>" --wiki "<wiki>" --path "<feature page path>/<page>"`. The project, the wiki and the feature page path are in the registry, under `wiki`.
2. Run setup again with one flag for each page: `workspace.py setup --requirement "<page>" --solution "<page>" --leave-out "<page>" --no-upload --dir "<folder>"`. Give the page as setup returned it in `page`. A flag can be given several times.
3. A place covers the page and every page under it. A place given to a deeper page wins over the one above it.
4. The page `.` is the feature page itself. It comes back when it has text and no page was taken as a requirement. Sort it the same way: `--requirement .` when it holds the user stories and UACs.
5. Then read the names in `documents`. A nested page that is plainly no requirement and no solution document, such as an effort estimate, a plan or meeting notes, is left out: `--leave-out "<sorted page>/<nested page>"`.
6. Report a table: the page, where it went, and why in a few words. Mark each page you were unsure about.

The places are saved in the registry. A later setup sorts the same way, and only a new page comes back under `unsorted`.
