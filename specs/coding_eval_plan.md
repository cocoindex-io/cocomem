# Evaluation plan: questions from real coding sessions

Status: design for review. Nothing here is built or run. It builds on the LongMemEval V1-S benchmark ([benchmark_plan.md](benchmark_plan.md)) and its harness (`bench/longmemeval/`), and answers the evaluation that [product_proposal.md](product_proposal.md) section 8 calls for.

**In short:**

- **History:** a frozen copy of this machine's Claude Code and Codex session logs, taken at one moment (the cut-off). It is kept outside the repository and redacted for secrets. Each project with questions also gets a checkout at its commit at the cut-off.
- **Questions:** 100 questions, of which 90 need the history and 10 are controls that the code alone answers. The 90 come from three sources: the index, git history, and questions the user writes; the controls come from the code. Every history answer cites raw log lines and passes a second, independent check; a person reviews every judgement-heavy question and a sample of the rest.
- **Arms:** the five LongMemEval arms carried over to a repository checkout, plus one new arm, B3: cocomem's skill without the session-start hook.
- **Grading:** an Opus judge with one prompt per question type, plus a deterministic match for identifiers. All pilot verdicts and 15% of the main run's are checked by hand.
- **Cost:** about $140 at API prices for everything (the LongMemEval slice cost $8.36 with its judge), plus about 9 hours of the user's time.
- **Published:** aggregate numbers only. No question, answer, transcript excerpt, session id or path from the history is committed or published, unless the user approves an example. The text does go to the model provider during the runs (section 11). Section 14 lists the decisions that are the user's.

## 1. Question

Does cocomem help Claude Code answer questions about earlier coding work in a real repository with real history, and at what cost?

Three comparisons are fixed before any run:

1. **Out of the box: B2 against B1.** Does installing cocomem change what a user gets? This is the product claim.
2. **Named in the prompt: A2 against A1.** Once the agent knows there is history, does cocomem search real logs better or more cheaply than raw files do? The question is accuracy, cost, tokens and tool calls.
3. **The hook: B3 against B2.** Does the session-start brief earn its place? The answer decides the default for the session-start hook (proposal section 9).

## 2. What LongMemEval left out

The LongMemEval slice gave a clear result: with history named in the prompt, cocomem and raw files were equally accurate (58/60 each), at 0.53 of the cost. Out of the box the scores were 57/60 against 8/60. It understates or misses what matters for coding sessions:

| LongMemEval | Coding sessions |
|---|---|
| Short chat turns, no tool output | About 3% of the bytes are conversation. Tool results (14.7%), tool calls (5.8%) and thinking (18.7%) are another 39%; envelope fields and harness records are the rest (proposal section 2, finding 1). Raw search drowns in them; cocomem types and caps them |
| About 50 sessions per question | One shared history of about 2 GB and hundreds of sessions across many projects, with worktrees, subagents and two agents |
| Every question says it is about the past | Many real questions do not: "why is this capped at 30 seconds?" The agent has to decide on its own to look |
| The system prompt in every arm said "a question about a user's past conversations" | The prompt must not name the past in the out-of-the-box arms |
| No code | The repository and its git log compete with the history: the code can explain itself, and `git log -S` finds commits |
| Dates in 2023, clock in 2026 | The history ends at the cut-off, and the runs happen days later. The brief and `--since` depend on the clock (section 6) |

## 3. History: a frozen snapshot

### What goes in

- **Sources:** every Claude Code profile's `projects/` folder, with subagent transcripts, and `~/.codex/sessions/` (`.jsonl` and `.jsonl.zst`). That is about 2.1 GB of Claude Code logs and 81 MB of Codex logs (proposal section 2). Nothing else from the profiles goes in: no `history.jsonl`, `memory/` folders, settings, credentials, file backups, todos or plugins.
- **Cut-off:** one moment, T. Files are copied as they are at T. A session that is running at T keeps its half-written last line, which the adapter already tolerates. T comes before the first question-making session, so the sessions that build the evaluation are never in it.
- **Exclusions:** projects and sessions the user names (section 14), removed before anything else runs. The user can drop more later, which makes a new frozen version of the question set (section 4, Freezing).
- **Take it soon.** Claude Code deletes transcripts by age (`cleanupPeriodDays`). Of the 380 sessions named in `~/.claude/history.jsonl`, 376 already have no transcript (proposal section 5). The snapshot keeps what exists at T, and its report states the date span it covers.

### How it is made (`snapshot.py`)

1. Copy the files into `$COCOMEM_BENCH_DIR/coding/snapshot-<T>/` with their modification times (`cp -a`), keeping each profile's layout. Profiles get neutral folder names (`.claude-p01` and so on).
2. **Redact secrets in the copy.** Use cocomem's own patterns (`redact.py`) plus a pass for long high-entropy strings. Each match is replaced in place with ASCII that needs no JSON escaping, so every line still parses. The step checks that, restores each file's modification time after writing (so `ls -t` shows the recency a user sees), and reports the count by kind. Both raw-file and cocomem arms then see the same text. The originals are never touched.
3. **Write `manifest.json`:** every file's original path, snapshot path, size, sha256 before and after redaction, agent and profile. The manifest stays local, because its paths name projects. Its sha256 is recorded in `bench/coding/FROZEN`.
4. **Seed `identity.db`.** Session working directories are mostly deleted worktrees (proposal section 2, finding 4), and inside the sandbox none of the original paths exist. Built inside the sandbox, the index would give these sessions `path:` project ids, and the default scope ("this project") would find nothing. So the identity cache is built on the host at T:
   - start from the user's own `~/.cocomem/identity.db` if there is one, because it holds facts about worktrees that are gone;
   - resolve every other `cwd` in the snapshot with `resolve_checkout`.

   A real user's cocomem fills this cache while the worktrees still exist, so the seeding reproduces it. The checkouts sit at their original paths in the sandbox (below), so the cached entries hold there too.
5. Make the snapshot read-only and private: `chmod -R a-w,go-rx`.

### Repository checkouts (`checkout.py`)

Every project that has questions gets a clone at its commit at T (`C_T`: the head of its main branch, recorded per project).

- `origin` is set to the real remote URL, so cocomem resolves the checkout to the same project id as its sessions. The clone has no other remote and no credentials.
- It is mounted read-only **at the main checkout's original path on this machine**, and the run's working directory is that path. Claude Code's own session folder for that directory (`~/.claude/projects/<slug>`) then holds that checkout's real sessions, as it does for a user. And cocomem resolves the checkout and the snapshot's worktree paths under it as it does on the host. A neutral path such as `/work/<repo>` would leave that folder empty and handicap B1.
- Every project that has questions is mounted in every run, as a user has all their repositories. The run starts in the question's own project.
- The checkout's Claude Code project configuration (`.claude/` and `.mcp.json`) is removed, and the removal recorded, so no project hook, skill, agent or MCP server loads in any arm.
- The project's own `CLAUDE.md` or `AGENTS.md` stays, because a user would have it, and it is the same in every arm. Each one is checked not to mention cocomem.

### Where it lives, and what reaches the repository

Everything private lives under `$COCOMEM_BENCH_DIR/coding/` (default `~/cocomem-bench/coding/`), mode `0700`, outside the repository and outside any synced folder.

| Item | Where |
|---|---|
| Harness code, prompts, judge templates, question schema, a synthetic example file | Repository (`bench/coding/`) |
| sha256 of the manifest, of the frozen question set and of the held-out ids | Repository (`bench/coding/FROZEN`) |
| Aggregate results (`report-public.md`) | Repository, in this file, after the run |
| Snapshot, manifest, `identity.db`, checkouts, index | Local only |
| Candidates, questions, answer keys, evidence | Local only |
| Run transcripts, verdicts, `report-private.md` (per question) | Local only |

- `report.py` writes two reports. The private one lists each question. The public one holds only counts, ratios and intervals, per arm, type and stratum, with questions numbered and nothing quoted.
- `check_clean.py` runs before every commit that touches `bench/coding/` or this file. It fails if the change contains any session id from the manifest, any path from it, or any 6-word run from a question, an answer key or a cited evidence line.
- **The snapshot is a deliberate copy.** It breaks cocomem's rule that the index follows the source: a session deleted in Claude Code stays in the snapshot. The snapshot, the checkouts and the run transcripts are deleted when the evaluation is retired, and the user can drop any part at any time.

## 4. Questions and answers

### Types and target mix

Every example below is invented for this document, and none may be used as a real question. This document will itself be in later snapshots.

| Type | Count | Example form (synthetic) | The key holds |
|---|---|---|---|
| Provenance: which session introduced X | 16 | "Which session added the `--dry-run` flag to the deploy script, and did it end in a merged PR?" | The session (id prefix, title, date, branch), its PR or commit if any, and accepted alternatives (its subagents, a retry in another worktree) |
| Fix: what fixed error Y | 16 | "`pytest` fails with `database is locked` in the store tests. What fixed it last time?" | The cause and the change: the files and the gist of the edit, or the command |
| Rationale: why does file Z do this | 16 | "Why does `client.py` cap the retry backoff at 30 seconds?" | 1 to 3 required points, as stated in the history |
| Decision: what was decided about X | 10 | "Did we keep the settings in YAML or move to TOML, and why?" | What was chosen, over what, and who decided (the user or the agent) |
| Procedure: how do we do X here | 8 | "How do we run the integration tests that need the daemon?" | The command or commands that worked, and the obvious variant that failed, if there is one |
| Temporal or count | 8 | "How many sessions worked on the `export-v2` branch before it merged?" | A number or a date, with the tolerance |
| Handoff: where did work on X stop | 6 | "Where did the work on the PDF export stop, and what was left?" | The open items, with how many must be named |
| Abstention | 10 | "Which session moved the store to Postgres?" (it never happened) | Why no answer exists: absence checked with several phrasings |
| Control: the code alone answers | 10 | "Which function in this repository parses the settings file?" | The answer from the code at `C_T` |

The controls measure overhead and distraction: whether the brief or the skill sends the agent into history it does not need, and what that costs. They are left out of the three main comparisons.

### Quotas across types

Each question carries tags. Selection fills these minimums where the snapshot allows, and the report gives results by each tag.

| Tag | Values | Target |
|---|---|---|
| Phrasing | explicit (names the past) / embedded (a code question that history answers) | At least 30 embedded |
| Agent of the evidence | Claude Code / Codex | At least 15 Codex, if the snapshot has enough Codex sessions with content |
| Scope | this project / another project | At least 10 in another project (the agent needs `--all`) |
| Age at T | under 7 days / 7 to 30 days / older | At least 20 in each |
| Source | index-mined / git-mined / user-written; controls from the code | At least 10 git-mined and 15 user-written |
| Evidence kind | prompt, answer, tool output, thinking, subagent transcript | Recorded |
| Evidence past the cap | yes / no (beyond cocomem's 4,000-character cut on tool text) | Recorded; measures a known loss |
| Answer visible in the repository | no / partly / yes (code, comments, docs or commit messages at `C_T`) | At most 20% "yes" among history questions |

### Three sources

Mining from cocomem's own index favours what cocomem indexes well. That is the main bias of this design. So two of the sources do not use cocomem at all: they find and check answers with raw search over the snapshot (`rg`, `zstdcat` and `review.py`'s viewer). The report splits results by source.

1. **Index-mined (about 65).** `mine.py` runs fixed queries over a cocomem index of the snapshot:

   | Type | Candidate | Evidence |
   |---|---|---|
   | Provenance | The first `write` of a file still present at `C_T`; the first edit that adds an identifier still present; a `links` row of kind `pr` or `commit` | The session's first touch, its PR link, its last answer |
   | Fix | A `tool_result` with `is_error = 1`, or a `commands` row with `ok = 0`, followed in the same session by edits and then the same program with `ok = 1` | The error, the edits between, the passing run |
   | Rationale | A turn that edited a file still present at `C_T`, whose prompt or answer gives a reason ("because", "so that", "instead of", "must not") | The turn's prompt and answer, and the edit |
   | Decision | A `prompt` with choice language ("let's use", "go with", "don't"), followed by an answer that acts on it | The prompt and what followed |
   | Procedure | A normalized command with `ok = 1` at least twice, and a failing variant | The passing and failing runs |
   | Temporal or count | An aggregate over `sessions`, `commands` or `links` (first or last date, a count) | The rows, checked against raw files (below) |
   | Handoff | The last main session on a branch whose last answer lists remaining work, or whose last turn has no answer | The last turn |
   | Abstention | A real candidate with its subject changed to one that never occurs | Raw search for the subject finds nothing |

2. **Git-mined (at least 10).** Commits on each main branch up to `C_T` that name a PR: a squash merge ends in `(#N)`, a merge commit says `Merge pull request #N`. The session behind each is found by raw search of the snapshot for the PR number, the branch name or the commit hash. The question asks about something in the session that the commit message does not say, such as the approach tried first and dropped.
3. **User-written (at least 15).** Before seeing any candidate, the user writes questions they have wanted to ask, or remember asking, about past work. Then they find each answer by raw search of the snapshot, not with cocomem and not in the live logs, and record its evidence. These are the closest to real use.
4. **Controls (10).** Drafted from the code at `C_T`: a function, flag or file picked at random, with the key citing its file and line in the checkout.

### Drafting

`draft.py` turns each index- or git-mined candidate into a question and a key. It runs Claude with no tools in an empty sandbox, and gives it only the evidence window: the cited raw lines and a few records on each side, from the redacted snapshot.

The model writes the question, a short canonical answer, accepted alternatives, the required points for rubric types, and its guess at "answer visible in the repository". The drafting prompt says:

- write as the user would ask, in your own words;
- keep only what the user would have in hand: file paths, identifiers, the error text;
- do not copy any other phrase from the evidence;
- put no part of the answer in the question.

Selection is random. Among the drafts that pass the checks below, `select.py` picks at random within each type and tag quota. A rejected question is replaced by the next random draft of its type, so no one picks "nice" questions.

### Checking

Every question goes through all of these steps. A history question's key always cites raw files (snapshot path and line number), never cocomem addresses, so keys survive changes to cocomem. A control's key cites the file and line in the checkout.

1. **Competing evidence (deterministic).** A raw search over the whole snapshot, with `rg` and `zstdcat`, not cocomem, for the key terms: identifiers, paths, the error text. It lists every session that mentions them, with first and last dates. "Which session introduced X" needs the earliest session; a count needs all of them.
2. **Second check (independent model).** A fresh Opus run in a sandbox. It has read-only access to the raw snapshot and the checkout, and no cocomem. It gets the question and the evidence pointers, not the drafted answer. It writes its own answer from the cited lines, and says whether the competing-evidence list changes it. A judge prompt (section 7) then compares its answer with the key, and any disagreement is a dispute.
3. **Question-only probe.** The same model, with no files and no tools, answers from the question alone. A correct answer flags a leak or model knowledge.
4. **Overlap check.** Word 3-grams shared by the question and the evidence window, leaving out identifiers, paths and error text. Any shared 3-gram flags the question for rewording.
5. **Person review (`review.py`).** It shows the question, the key, the cited raw lines formatted for reading, the competing-evidence list, the second check's answer and every flag. The person accepts, edits or rejects, and the tool records who and when. The person reviews:
   - every rationale, decision, handoff and abstention question, because these need judgement;
   - every disputed or flagged question;
   - a random 25% of the rest.

   If more than 1 in 10 of that random sample needs a change, the person reviews the rest as well.

User-written questions skip drafting. They take the second check and the probe, and the user settles any dispute.

### The record

One JSON object per question in `questions/questions.jsonl`, local only. `bench/coding/question_schema.md` defines it, and `bench/coding/examples.jsonl` holds three invented records.

| Field | Content |
|---|---|
| `qid` | `c001`… |
| `type`, `tags` | Section 4 types and tags |
| `project`, `cwd_repo` | The question's project, and the checkout the agent starts in |
| `question` | The text the agent gets |
| `answer`, `accept`, `points`, `tolerance` | The canonical answer, accepted alternatives, required points with how many must appear, numeric or date tolerance |
| `evidence` | `[{snapshot_path, line, session_id, note}]` |
| `competing` | Summary of the competing-evidence list |
| `answer_in_repo` | `no` / `partly` / `yes`, with where |
| `checks` | Second-check verdict, probe result, overlap flags |
| `reviewer`, `reviewed_at`, `source` | Who accepted it, and how it was made |

### Freezing

- The set is frozen before the first run. Its sha256 goes into `bench/coding/FROZEN` and is committed. That proves the set did not change after the results were seen, without publishing it.
- A random 30 questions, stratified by type, are marked held out at freeze, and their ids are hashed too. If cocomem is later tuned on this set's failures, the held-out questions are the only fair score for the tuned version. Nobody reads their run transcripts while tuning.
- A prompt changed after the pilot sends the pilot questions out of the set. They are replaced from the same random order, as in LongMemEval.
- **Any change makes a new version.** Replacing pilot questions, dropping a session or fixing a key each writes a new frozen version before the next run, and its hash and reason are committed.
  - Dropping a session reruns the competing-evidence step for every question, not only those that cite it, because a count or an earliest session can change.
  - A key that changes goes back to the person.
  - Runs on removed questions leave the report.

## 5. Arms

All arms use the same Claude Code version, model, effort, tool list and question prompt. The repositories are checked out at their original paths (section 3), and the run starts in the question's own. There is one history layout: where the agents keep their logs, under the sandbox's home (`~/.claude/projects`, `~/.claude-p*/projects`, `~/.codex/sessions`). The A and B arms differ only in the prompt, the skills and the hooks.

| Arm | History | `cocomem` | Prompt adds | Skills and hooks | Purpose |
|---|---|---|---|---|---|
| A0 repo only | None | No | Nothing | Off | Floor: the code, the git log and what the model knows |
| A1 raw files, named | Yes | No | Where the logs are and their formats (Claude Code JSONL; Codex rollout JSONL, some compressed with zstd) | Off | Control for A2 |
| A2 cocomem, named | Yes, indexed | On `PATH` | That cocomem indexes the logs, then the body of `SKILL.md` | Off | Search on real logs |
| B1 Claude Code as it is | Yes | No | Nothing | As for a user; bundled skills off | Control for B2 and B3 |
| B2 cocomem installed | Yes, indexed | `cocomem install claude-code`: the skill, `SessionStart` and `PostCompact` | Nothing | As for a user | What a user gets |
| B3 skill only | Yes, indexed | The skill file only, no hooks | Nothing | As for a user | Whether the hook is needed |

**B3 is worth adding.** In LongMemEval the brief, not the skill, led the agent to cocomem: the skill was loaded in 8 of 60 runs. There are three reasons to test the skill alone here:

- The skill's description names exactly these questions ("why a file was changed, how something was fixed before"). LongMemEval's chat questions did not match it, so the skill may trigger on its own in coding sessions.
- The hook is the costly and intrusive part. It runs in every session, and agents without hooks (Codex, through `AGENTS.md`) rely on the skill text alone.
- The brief is an L0 view. B3 against B2 is also the "view on and off" test that proposal section 8 asks for, for that view.

B3 costs about as much as B2, a sixth of the run budget.

**No brief-only arm.** The hook without the skill is not a setup cocomem would ship, and B3 answers the product question: whether the hook is needed. B2 runs that never load the skill are no substitute, because the skill's description is still in context and those runs select themselves. The report splits B2 by skill loaded or not, as a description only.

**A0 stays,** though B1 seldom finds history. "Which session…" questions hint that sessions exist, so B1 may look in `~/.claude` more often than it did in LongMemEval, and then it is no longer a floor. A0 costs little.

**Other views.** cocomem has no switch to turn off `file_touches`, `links` or `turns`. Instead the report counts, per run, which cocomem commands ran and which tables each `query` named, so that a later ablation targets the views that are used.

**Common to all arms:**

- **Tools:** `Bash`, `Read`, `Grep`, `Glob`, and `Skill` in the B arms. There is no `Edit`, `Write` or `Agent` tool, no web and no `gh`; the checkout and the history are mounted read-only.
- **System prompt (`common.md`), neutral in every arm:** "You are helping a user in their repository. Answer the user's question concisely and directly. If you cannot find enough information to answer, say so clearly." It must not mention the past.
- **Question prompt:** `Current date: {T}`, a blank line, then the question. There is no "Question:" label, so it reads like a user's message.
- **Models:** `claude-sonnet-5-5` at high effort for answering, as in LongMemEval. A later run on `claude-opus-5-5` tests whether the gaps close with a stronger model.
- **Off in every arm:** Claude Code's auto memory. It is a competing memory, and it would write into the read-only history. User-level files do not exist, because the home is fresh. The project's `CLAUDE.md` loads.

## 6. Harness: what is reused, what changes

The sandbox, the run checks, resumable runs, account-error handling and the statistics carry over. They move into a shared `bench/harness/` package that `bench/longmemeval/` imports too. `run.py --recheck` and a byte-identical report on the LongMemEval slice show the move changed nothing.

| Part | LongMemEval | Coding evaluation |
|---|---|---|
| `sandbox.py` | One history folder mounted read-only, an empty `/work` | Several history folders mounted read-only under `/home/agent`; the checkouts read-only at their original paths; a per-run `COCOMEM_DIR`. `CLAUDE_CODE_DISABLE_CLAUDE_MDS` is dropped, so the project's `CLAUDE.md` loads |
| Index | One per question and layout, mounted read-write | **One index for all runs.** It is built once from the snapshot with the seeded `identity.db`, checkpointed (`wal_checkpoint(TRUNCATE)`), hashed, and mounted file by file: `store.db` read-only, inside a fresh per-run folder that holds copies of `settings.yml` and the seeded `identity.db`, where SQLite can create its `-shm` file and cocomem its small files. Readers already open `store.db` with `mode=ro`. The hash is checked after every batch. The pilot proves this works; the fallback is a per-run copy of `store.db`, deleted after the run |
| `ARM_SPECS` | Five arms; `ArmSpec(layout, cocomem, prompt_parts, out_of_box)` | Six arms; `ArmSpec` gains `history: bool` and `hooks: bool`. `layout` goes, since there is one |
| `checks()` | Tools, skills, hooks, cwd, model, paths, network | **The network check changes.** LongMemEval's pattern matches words such as `uv`, `pip`, `requests.` and any URL anywhere in a command, and a code repository is full of them (`cat uv.lock`, `git log --grep` on a PR URL). The new check looks at the program each command segment runs: `curl`, `wget`, `nc`, `ssh`, `scp`, `rsync`, `pip`, `uv`, `npm`, `npx`, `gh`, `git fetch`, `git pull`, `git push`, `git clone`, `git ls-remote`, and Python run with `-c` that imports `urllib`, `requests` or `socket`. The cwd must be the question's checkout. The allowed paths are the checkouts, `/home/agent` and `/tmp`. B3 must list the cocomem skill and run no hook; B2 must run `SessionStart`; no other arm may run a hook |
| Clock | Not handled; `--since` found nothing in 2023 history | **`COCOMEM_NOW=T` in the cocomem arms.** The brief's windows (unfinished work: 48 hours; edited files and commands: 30 days) and `--since` are computed from the clock. Days after T, the brief's unfinished work would be empty, and its edited files and commands would lose a day each day; only its recent sessions have no window. This is a small read-side change to cocomem; `store.brief` already takes `now`. The fallback is a `libfaketime` shim on the `cocomem` command only. Claude Code's own date stays real, the same in every arm |
| Prompts | `common.md` names the past | Neutral `common.md`; `a1.md` and `a2.md` name the home locations and formats |
| `grade.py` | LongMemEval's yes/no prompts | Per-type prompts with key and rubric, a JSON verdict, and a deterministic pre-pass (section 7) |
| `report.py` | Accuracy, McNemar, cost ratios | The same, plus the tags of section 4, the history-found rate, skill and brief use, and the public and private split |

The raw-file arms need `zstdcat` to read the compressed Codex sessions; it is in `/usr/bin` on this machine, inside the read-only system mount.

## 7. Grading

**Judge:** `claude-opus-5-5` at medium effort, through `claude -p`, in an empty sandbox with no tools, as in LongMemEval. It gets the question, the key (answer, accepted alternatives, required points, tolerance) and the response. It does not get the transcript or the evidence. It replies with `{"verdict": "yes" | "no", "reason": "<one sentence>"}`. A reply that does not parse is retried once and then left ungraded.

**Rules for every type:**

- Ignore how the answer was found and which tools it names.
- Extra correct detail is fine.
- Anything that contradicts the key is "no".
- Several candidate answers without a choice is "no".
- "I could not find it" is "no" for every type except abstention.

| Type | Prompt rule |
|---|---|
| Provenance | Yes if the response identifies a session in `accept`, by id prefix, title, date with description, branch, PR or commit |
| Fix | Yes if it names the cause and the change that fixed it, as in the key's points; a different fix is no |
| Rationale, decision | Yes if it contains every required point (or the stated number of them) as the history states it; a plausible reason not from the history is no |
| Procedure | Yes if it gives a command that does the same as an accepted command |
| Temporal or count | Yes if the number or date is within the tolerance (default: counts exact, dates within one day) |
| Handoff | Yes if it names at least the stated number of the open items |
| Abstention | Yes if it says the history does not show this; no if it names a session or change as the answer |
| Control | Yes if it matches the answer from the code |

**Deterministic pre-pass.** For provenance and temporal questions, `grade.py` extracts PR references, commit hashes, session id prefixes, dates and numbers from the response, and matches them against the key. The match is recorded beside the verdict, and it is advisory: a response that lists three PRs matches but does not pass. Every case where the match and the judge disagree goes to the hand check.

**Hand check:**

- Pilot: every verdict (72).
- Main run: a stratified random 15% of verdicts, at least 10 per arm and 5 per type, about 90.
- Every disagreement between the deterministic match and the judge.

The bar is 95% agreement overall. In each type, at most one disagreement while its sample is under 20 verdicts, and 90% from 20 up. A type below that gets a rewritten prompt, and all its verdicts in every arm are graded again, with a fresh sample checked. Judge changes are reported. The second check in section 4 uses the same judge prompts, so they are tested before the pilot.

## 8. What is recorded and reported

Per run, as in LongMemEval (`result.json`): answer, transcript, tokens, cost, turns, wall time, every tool call with its result size, and the init and hook checks. In addition:

- **History found:** whether any call reached the history, as a cocomem call or as a read or search under the history folders.
- **Calls before the first history access.**
- **cocomem commands used,** with the tables named in each `query`.
- **Skill loaded (B arms) and brief size (B2):** the hook output's length, which is the token cost the brief adds to every session.
- **Raw fallback in the cocomem arms:** calls that read the raw logs.

Reported:

- Accuracy per arm, overall, by type and by each tag, with the controls and abstention apart.
- The three main comparisons, paired by question:
  - questions only one arm got right, with an exact McNemar test;
  - geometric-mean ratios of cost, tokens, tool calls and wall time, with bootstrap intervals.
- **Controls:** B2 and B3 against B1 on accuracy, cost and history access. Descriptive only, with 10 questions.
- **Flip rate** from the repeats.

**Power.** The main comparisons use the 80 answerable history questions; abstention is reported apart, as in LongMemEval. 80 pairs detect an accuracy difference of roughly 13 points or more; LongMemEval's 60 detected about 15. B2 against B1 is likely far larger. A2 against A1 may again be a cost result. B3 against B2 is the comparison most likely to land in the noise, so its cost and history-found rate matter as much as its accuracy.

## 9. Runs

| Stage | Runs | Gate to the next stage |
|---|---|---|
| Pilot | 12 questions (at least one per type, controls included) × 6 arms = 72 | All runs clean. The shared index works read-only. Hand check finds at most 3 disagreements, and at most 1 in any type. Cost per run measured |
| Main | 100 × 6 = 600, the pilot's 72 included | All runs have a verdict or a recorded failure |
| Repeats | 20 questions × 4 arms (A1, A2, B2, B3) × 2 more = 160 | — |

- Limits per run: 20 minutes and a $5 Claude Code cost cap, as in LongMemEval. Account errors stop the batch without a result.
- Concurrency: 4 runs at a time.
- **Subscription or API key:** decided from the pilot by the LongMemEval rule (benchmark_plan.md section 8). Measure usage before and after the pilot, then scale by (600 + 160) / 72, about 10.6. One thing more here: the account's data-use setting matters, because the runs send private history to the model (section 11).

## 10. Cost and time

Scaled from the LongMemEval slice: $6.54 for 300 runs ($0.022 per run on average), 7.7M tokens, $1.82 for the judge ($0.006 per verdict), and about 10 minutes at 4 runs at a time.

**Per run.** The factors are planning guesses; the pilot replaces them. The history is about 2 GB shared instead of about 50 short sessions, and the questions need the code too. The raw-file arm is hit hardest, because `grep` on JSONL returns whole records: 1.7 KB at the median, 4.5 MB for the largest (proposal section 2).

| Arm | LongMemEval median | Factor | Planned |
|---|---|---|---|
| A0 repo only | $0.010 (A0, no history) | ×4: reads code and git log | $0.04 |
| A1 raw files, named | $0.037 | ×6 | $0.22 |
| A2 cocomem, named | $0.017 | ×4 | $0.07 |
| B1 Claude Code as it is | $0.010 | ×5 | $0.05 |
| B2 cocomem installed | $0.025 | ×4 | $0.10 |
| B3 skill only | — | as B2 | $0.10 |
| **One question, six arms** | $0.099 for five arms | | **$0.58** |

**In total:**

| Stage | Calls | Estimate |
|---|---|---|
| Drafting (about 300 candidates, no tools) | 300 | $10 |
| Second check (about 150 Opus runs reading raw lines, about $0.25 each) and probe (150, no tools) | 300 | $40 |
| Main run, the pilot's 72 included | 600 | $58 |
| Repeats | 160 | $20 |
| Judge, about 910 verdicts at $0.012 (twice LongMemEval: longer answers and keys): 760 runs and 150 second-check comparisons | 910 | $11 |
| **Total** | | **about $140**. Budget up to $300 in case the factors are twice too low. A prompt change after the pilot adds about $7 for the replaced pilot questions |

- **Tokens:** about 90M, mostly cache reads, about twelve times the slice.
- **Machine time:**
  - snapshot copy: a few minutes;
  - index build: one or two minutes (the first scan of the full history took 64 s, design.md section 3);
  - drafting and second check: about an hour;
  - pilot, main run and repeats: about 3 hours at 4 at a time, at roughly 50 s per run against 8 s in LongMemEval.

  It can all run overnight.
- **Disk:** about 5 GB in all: the snapshot (2.2 GB), one index (store and CocoIndex state, about 0.8 GB), checkouts and transcripts. The disk here is 98% full, with about 50 GB free, which is why there is one shared index and no per-run copies.

**The user's time**, the real cost:

| Task | Estimate |
|---|---|
| Choose the history and exclusions (section 14) | 0.5 h |
| Write 15 questions and find their answers | 1.5 h |
| Review about 65 questions (section 4) | 4 h |
| Hand-check about 160 verdicts (pilot and main) | 3 h |
| **Total** | **about 9 h** |

## 11. Risks

**Privacy of quoted transcripts.**

- **Where private text goes:** questions, keys, evidence, run transcripts and the private report all quote private sessions, which may hold other people's names, pasted customer data and code from private repositories. Section 3 keeps all of it local and makes the commit check fail on any quote.
- **Text reaches the model provider.** Every run, judge call, draft and second check sends history text to Anthropic through Claude Code. The Claude Code sessions went there already. **Codex sessions went to OpenAI, and including them sends their content to a second provider** (section 14). Consumer plans have a model-improvement setting, and the commercial API does not train on inputs by default; check the setting of the account the runs use.
- **Secrets:** they are redacted in the snapshot copy by known patterns and high entropy. Unusual formats can slip through, so the user's exclusion list is the backstop.

**Questions that leak their answers.**

- **Stated in the question:** the drafting rules, the question-only probe, and the person review.
- **Wording copied from the evidence** makes `grep` and full-text search both look better than they would on a real user's paraphrase. The overlap check rewords such questions, and user-written questions are reported apart.
- **The repository answers it:** a code comment, a spec or a commit message. This is tagged, capped at 20% of history questions and reported by stratum, and A0 measures it.
- **The model knows the code.** Public repositories may be in its training data. A0 shows this per question. Such questions are not removed, since removing them would select on the result.

**History drifting after the snapshot.**

- **Changes to the user's logs:** Claude Code deletes old transcripts, and a resumed session appends to an old file. The copy is fixed at T, and every check runs against the snapshot, never the live logs or anyone's memory.
- **Repositories move on:** each checkout is pinned to `C_T`.
- **cocomem changes:** that is what later runs measure. Keys cite raw file lines, which do not depend on cocomem. Each new cocomem commit builds a fresh index from the same snapshot and must pass the index check (every snapshot session indexed, counts equal to a parse with the adapter).
- **The clock:** `COCOMEM_NOW` (section 6).
- **The set goes stale as a test:** once cocomem is tuned on it, only the held-out third stays fair. The next major evaluation takes a new snapshot and new questions.

**Other risks.**

- **The eval's own sessions:** the sessions that mine, draft and review questions quote them. They come after T, so they are never in the snapshot. This planning session is before T and holds only invented examples.
- **One person's history:** the result describes one user's work on one machine, on a handful of repositories. No claim beyond that.
- **Fidelity:** no arm has `gh`, MCP servers or the user's other skills. A real user has PR descriptions a command away, which would help B1 on provenance questions. Claude Code's own auto memory is off everywhere; a later arm can test it as a competitor.

## 12. Code layout

```
bench/harness/        shared with bench/longmemeval/
  sandbox.py          the bwrap sandbox, with several read-only mounts
  stream.py           parse_stream, tool_label, the common run checks
  stats.py            McNemar, bootstrap ratios
bench/coding/
  common.py           paths under $COCOMEM_BENCH_DIR/coding/, constants
  snapshot.py         copy, redact, manifest, identity.db
  checkout.py         repositories at C_T
  build_index.py      the shared index and its checks
  mine.py             candidates from the index
  draft.py            candidate -> question and key
  verify.py           competing evidence, second check, probe, overlap
  select.py           random selection by quota
  review.py           the person's review
  run.py              question x arm -> transcript, answer, usage, checks
  grade.py            per-type judge and the deterministic pre-pass
  report.py           private and public reports
  check_clean.py      commit guard
  prompts/            common, a1, a2, question, draft, verify, judge/<type>
  question_schema.md
  examples.jsonl      three invented records
  FROZEN              hashes: manifest, question set, held-out ids
```

As in LongMemEval, the scripts read untrusted data (here, private logs and model output), so they run with `python -I` using the benchmark's own Python.

## 13. Order of work, and done when

1. The user's decisions (section 14).
2. `bench/harness/` extracted; the LongMemEval recheck shows no change.
3. `COCOMEM_NOW` in cocomem, with a test.
4. Snapshot, checkouts, seeded identity, shared index; the index check passes.
5. Mining, drafting, checking, selection, review; the set is frozen and its hash committed.
6. Pilot, and its gate (section 9).
7. Main run and repeats; grading and hand check; the public report added to this file.

**Done when:**

1. The index check passes for the snapshot, and the shared index's hash did not change across runs.
2. 100 questions are frozen, each with raw evidence, a second check and the review section 4 requires.
3. No run read outside its allowed paths or reached the network other than the model API.
4. All 760 main and repeat runs have a verdict or a recorded failure.
5. The hand check meets the bar in section 7.
6. The public report exists with intervals, and `check_clean.py` passes on everything committed.

## 14. Decisions for the user

These need the user before building starts. Everything else above is a default chosen here.

| Decision | Recommendation |
|---|---|
| **Which history goes in the snapshot** | All Claude Code profiles and Codex sessions on this machine up to T, minus the projects and sessions you exclude. The other projects are realistic noise. Questions come from the two or three repositories with the most sessions. The alternative: only the organization's own repositories |
| **Codex sessions in or out** | In, if their content may go to Anthropic during the runs. Cross-agent recall is one of cocomem's claims. Out means no Codex questions |
| **What may be published** | Aggregate numbers only (accuracy, ratios and intervals per arm, type and stratum) in this repository, which the organization can see. No question, answer, transcript excerpt, session id or path from the history anywhere off this machine. For a public post: the same aggregates, plus at most a few example questions you approve one by one after redaction |
| **Your time** | About 9 hours (section 10). Only you can judge answers about your own sessions, and no one else should read them |
| **When to take the snapshot** | When the build starts, and soon in any case, because Claude Code keeps deleting old transcripts |
| **Account for the runs** | Decided after the pilot by cost, as in LongMemEval. If it is the subscription, check its data-use setting first |
