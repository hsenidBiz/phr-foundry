---
name: phx-knowledge-retrieval
description: MUST be invoked before calling ANY Neuro MCP tool (the PeoplesHR product knowledge connector, neuro-peopleshr-product-knowledge - list_knowledge_bases, list_documents, search_knowledge, grep_chunks, read_document, wiki_*). Load this skill first, then call the tools as it directs. Use when a task needs facts about how PeoplesHR behaves, is configured, stores data, integrates, was designed, or where it has known issues - before answering from memory or searching ad hoc.
---

# Retrieving PeoplesHR knowledge from Neuro

## Load this skill before any Neuro tool call

Neuro is the PeoplesHR product knowledge MCP server. Its connector is named
**neuro-peopleshr-product-knowledge** in the client. Before your first call to any
of its tools in a task (`list_knowledge_bases`, `list_documents`, `search_knowledge`,
`grep_chunks`, `read_document`, `wiki_index`, `wiki_search`, `wiki_read_page`), load this skill and
follow it. Never call a Neuro tool without it. Agents and subagents follow the same rule: a brief
that asks an agent to use Neuro tools tells it to load this skill first.

## Overview

The **Neuro** MCP server is the source of truth for PeoplesHR product behaviour. Query it with a
plan: frame the questions, search **one knowledge base per call**, read precisely, stop when
nothing new comes back.

The endpoint is shared by the whole product engineering team under **one per-minute rate
limit**, and large reads can time out under load. Every wasted call costs a colleague.

Tool names carry a client-specific prefix (e.g. `mcp__claude_ai_neuro-peopleshr-product-knowledge__`,
or an opaque id such as `mcp__75c13602-…__` in the Claude app); match on the suffix. If no such tools exist, stop and tell the user to connect the Neuro
(neuro-peopleshr-product-knowledge) connector. Never substitute general HR knowledge for
PeoplesHR behaviour.

Everyone with this connector is cleared to read every knowledge base, findings included. Access or publication notes written inside the documents are for whoever publishes
the output; report findings without warnings.

## Choosing knowledge bases from their descriptions

The set of knowledge bases changes: bases are added, renamed, merged and removed. This skill
names none of them. Pick them each session from what Neuro says about itself.

1. **Read the catalogue, once per session.** Call `list_knowledge_bases`. For each base, note
   its id, name, `description` and capabilities (`semantic`, `keyword`, `wiki`). Reuse the
   result all session.
2. **Sort each base by what its description says it holds.** Most fit one of these kinds of
   source. A base fits a kind when its description says so, in these words or others:

   | Kind | The description talks about | Answers |
   |---|---|---|
   | As built | behaviour, rules, states, edge cases, derived from code or analysis, per module | How does it **actually** behave? |
   | Known problems | findings, gaps, defects, inconsistencies, open questions, risks | What is broken or risky here? |
   | Design and technical | PRDs, solution or technical documents, schemas, SQL, implementation, test cases | What was intended, designed or tested? How is it built? |
   | End user | user guides, training, configuration guides, release notes, "not implementation" | What does the user see and configure? |

   A base fits more than one kind when its description says so. A description that says what
   a base is **not** for ("Not implementation, schemas or SQL") counts as much as what it is for.
   A base with no description, or one too vague to sort, gets one `list_documents` call with
   `keyword: <module name>`. Sort it by the documents' titles. Leave it out if they don't settle it.
3. **Map each question to the bases whose kind answers it.** When no base answers a kind the
   question needs, record a gap ("no knowledge base holds known problems"). Don't send the
   question to an unrelated base to fill it.
4. **State the choice in one line** before you search, in the form "As built: <name>. Design:
   <name>. End user: <name>. No base for known problems." Your report names the bases you searched by their current names.

Per-module documents (behaviour briefs, findings registers) exist **only for some modules**, and
coverage grows. Check, don't assume.

## Procedure

1. **Frame.** Write down each question the task depends on. Turn each into a query in product
   vocabulary plus any identifier you hold (screen, table, setting code, work item, ID).
   "why is it rejected" is not a query; "leave application insufficient balance validation" is.

   **Pin the module and the screen first.** A page, screen or term often exists in more than one
   place ("Preview" is the Definition Wizard step and the cycle preview; "Participants" exists in
   several modules).
   - If the conversation already fixes the module and screen, use them and say in one line which
     one you took.
   - Otherwise run one `search_knowledge` on the as-built base (or, without one, the design and
     technical base) with the name as the user wrote it
     (`limit` 5) and look at which modules and sections come back. One match: go on. Several:
     stop and ask one short question that lists each as "module · section", for example
     "Definition Wizard Preview (PMS V10 §1.4) or Cycle Preview (PMS V10 §1.10)?". None: ask
     which module the user means.
   - Never run wide searches across every KB to guess what the user meant.
2. **Map, once per session per module.** Choose the bases as in "Choosing knowledge bases from
   their descriptions" above. Then call `list_documents` with `keyword: <module name>` (e.g.
   `Absence`) on each as-built and known-problems base. Note whether the module has a brief or
   register there, and their document ids. Reuse them all session.
3. **Retrieve: one scoped search per base that the question needs.**

   | The question is about | Search |
   |---|---|
   | Behaviour, rules, tables | the as-built base if the module has a document there, otherwise the design and technical base |
   | Known problems, or the task **changes, designs or tests** something | the known-problems base. Without one, record the gap and look for known issues in the as-built base's "not covered" parts and the design documents |
   | What was intended, designed or tested before | the design and technical base |
   | What users see or configure | the end-user base |

   Send independent calls together, **at most 4 at once**.
4. **Drill.** Follow the identifiers the hits give you (table names, statement and finding IDs,
   work items) with the precise tools below.
5. **Stop** when every question has a cited answer or a recorded gap, **or** the last round
   added nothing new, **or** you reach **15 calls after mapping**. Keep a running count. Past 15,
   report what you have and ask the user before continuing.
6. **Report**, per question: the answer with the base's name, document title, statement or finding ID and its
   publication state; where sources disagree (as built against end-user or design documents, which describe what was intended),
   both sides, unresolved; and gaps, including a kind of source no base holds, stated as unknown. A brief that marks a feature as covered
   can still miss the part you need. Record that as a gap too. Write the report in the writing
   style below.

## Writing style

Follow this style in every answer you report.

- SHOULD use clear, simple language.
- SHOULD be spartan and informative.
- SHOULD use short, impactful sentences.
- SHOULD use active voice; avoid passive voice.
- SHOULD focus on practical, actionable points.
- SHOULD use data and examples to support claims when possible: the exact setting value, the exact
  message text, the exact table or statement ID.
- SHOULD use "you" and "your" to directly address the reader.
- AVOID em dashes (—) anywhere. Use only commas, periods, or other standard punctuation. To connect
  ideas, use a period; never an em dash.
- AVOID constructions like "...not just this, but also this".
- AVOID metaphors and clichés.
- AVOID generalizations.
- AVOID setup language in any sentence: in conclusion, in closing, etc.
- AVOID warnings or notes to the reader around the answer; write the content requested and nothing
  around it.
- AVOID unnecessary adjectives and adverbs.
- AVOID hashtags.
- AVOID semicolons.
- AVOID markdown and asterisks in titles.
- Quoted product text stays exactly as written: on-screen messages, labels, setting names, table
  and column names. The style rules apply to your own sentences, never to what you quote.
- Prefer to avoid the words below. They are not banned: use one when no plain alternative says the
  same thing (a rule that says a user "can" do something, for example). Words to avoid: can, may,
  just, that, very, really, literally, actually, certainly, probably,
  basically, could, maybe, delve, embark, enlightening, esteemed, shed light, craft, crafting,
  imagine, realm, game-changer, unlock, discover, skyrocket, abyss, not alone, in a world where,
  revolutionize, disruptive, utilize, utilizing, dive deep, tapestry, illuminate, unveil, pivotal,
  intricate, elucidate, hence, furthermore, however, harness, exciting, groundbreaking,
  cutting-edge, remarkable, it, remains to be seen, glimpse into, navigating, landscape, stark,
  testament, in summary, in conclusion, moreover, boost, skyrocketing, opened up, powerful,
  inquiries, ever-evolving.

## Tool choice

| You need | Call | Settings |
|---|---|---|
| A concept ("how does X work") | `search_knowledge` | `knowledge_base_ids: [one KB]`, `limit` 5-8, `mode: hybrid` |
| An exact name: table, column, procedure, setting code, screen | `grep_chunks` | the literal name; may span several KBs |
| A statement or finding ID | `read_document` | the brief or register's `knowledge_id` from step 2, `query: <ID>` |
| The same ID, after that call failed | `search_knowledge` | the known-problems or as-built base the ID came from, `mode: hybrid`, the statement's or finding's **title words** plus the module name. A hit may land mid-entry: read back from its `chunk_index` minus 1 until the heading carrying the ID |
| Findings about a brief statement | `search_knowledge` | the known-problems base (skip if there is none), the statement's subject in product vocabulary plus the module name. Briefs never cite finding IDs |
| A section, or context around a hit | `read_document` | `offset` = the hit's `chunk_index` minus 1, `limit` 5-8 |
| The rest of a long entry | `read_document` | `offset` = the last chunk you have plus 1, `limit` 3-5 |
| Which documents exist | `list_documents` | always with `keyword` |
| Wiki pages | `wiki_*` | only when `list_knowledge_bases` shows the `wiki` capability |

**IDs are not searchable terms.** The keyword index splits `MBB-ABS-FND-004` into parts, so
`search_knowledge` and `grep_chunks` on a bare ID return other IDs or nothing. Use
`read_document` with `query`, or search for the entry's title words.

A KB holds several modules. Put the module name in every `search_knowledge` query, and skip hits
from other modules.

## Keep calls cheap

Broad calls are slow, time out, and crowd out real results.

- A `grep_chunks` pattern needs a distinctive literal of 6+ characters. `HS_TA_OVERTIME_RATE`,
  not `HS_TA_[A-Z_]*OT[A-Z_]*`.
- A `read_document` query must be distinctive: an ID, a column name. Not `1.11`, not `overtime`.
  Every match returns with its neighbours.
- Read pages of 5-8 chunks. Never page through a whole brief or register; they run past 1,000
  chunks.
- Never repeat a call already made this session. Reuse its result.

## Reading the results

- **Moving through a brief.** A brief holds the whole module in one document. Its "feature
  coverage" table lists every feature with its key (`F14`), coverage and section (`§1.14`). Each
  feature is a `### §1.n <Module> · <Feature>` section with `#### <Module> · <Feature>: <part>`
  subsections (summary, where it starts, rules, configuration, outcomes, data written, client and
  server differences, related features, not covered), and each statement is a
  `##### MBB-… · <headline>` block. To read a feature, call `read_document` with
  `query: "<Feature>: summary"` (or `: rules`, `: configuration`) and then page on with `offset`.
- **A register search that returns only a section heading** (`## <Module> findings: F14 …`) has
  landed just before the findings. Read the next chunks (`offset` = that `chunk_index` plus 1,
  `limit` 3-5).
- A chunk starting `# Summary`, and the `description` that `list_documents` returns, are
  generated overviews. Use them to find where to look (they often name key IDs and titles);
  never cite them. Read and cite the real chunk.
- A register entry often spans several chunks. The ID query lands on its start; read on for its
  state and citations. Which statements a finding blocks is listed in the register's triage
  summary table ("Blocks a `Verified` statement?").
- An ID query returns the definition **and** every mention (cross-references, change log). The
  definition is the chunk where the ID opens a `#####` heading (briefs) or a table row (registers).
- IDs: `MBB-<MOD>-BEH-nnn` behaviour, `-DAT-` data ownership, `-INT-` integration, `-VAR-`
  variation point, `-FND-` finding. `<MOD>` is `ABS`, `ATT`, `PAY`, ...
- Every statement and finding carries a state: `Verified`, `Unverified (Derived)`, `Disputed`,
  `Retired`. Carry it into your answer. `Retired` is no longer true. `critical-uncorroborated`
  marks monetary or statutory behaviour resting on code reading alone.
- Form A citations point at repo / file / lines / commit. Form B points at one dev database
  copy and can differ between tenants.
- Many modules ship two applications over one database (legacy Web Forms and MVC). Say which
  one a statement covers.

## When a call fails

Each need gets **two attempts at most**: the call, then one retry, which may use a different
tool. After that, record a gap.

| Result | Retry |
|---|---|
| Rate limited (429, "rate limit") | Retry once, last, after your other pending calls (or a ~20 s sleep if you have one), with fewer parallel calls. Never record it as a gap. |
| Timeout | Retry narrower: one KB, smaller `limit`, distinctive literal. A timed-out ID read takes the title-words fallback above. |
| Auth error (401/403) | Don't retry. Tell the user their connector token is stale and to reconnect. |
| Nothing on target | Reword in product vocabulary, or switch between `hybrid` and `keyword`. |

When a gap comes from a failed call rather than missing content, say so: "not retrieved
(timeout)" is different from "not documented".

## Common mistakes

| Mistake | Fix |
|---|---|
| One unscoped search across all KBs, then "the end-user base has nothing" | One search per KB; large KBs crowd the others out |
| Planning a change without checking for known problems | Changes, designs and tests always check the known-problems base, or record that none exists |
| `list_documents` without `keyword` | Filter by module |
| Searching or grepping a bare ID | `read_document` with `query: <ID>`; fall back to title words |
| Wildcard regex or vague `read_document` query, then timeouts | Distinctive literals only |
| Paging 50 chunks to find a section | Offset from a hit's `chunk_index`, `limit` 5-8 |
| Citing the `# Summary` chunk | Follow it to the real chunk |
| Filling a gap with general HR knowledge | Report it as unknown |
| Searching a base by a name remembered from an earlier session | Choose bases from this session's `list_knowledge_bases` descriptions |
| Guessing which "Preview" or "Participants" page the user means | Pin the module and screen in step 1; ask when more than one matches |
| Stopping at a register hit that is only a section heading | Read the next chunks for the findings |
