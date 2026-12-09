# Benchmark plan: LongMemEval V1 (S and M)

This plan covers LongMemEval V1-S and V1-M; both have run, V1-M on the same 60 questions with V1-S's harness (section 15). The section after the results says which benchmarks we run and why. BEAM has its own plan, [beam_plan.md](beam_plan.md).

## Main results: cocomem 0.1.2 from PyPI, three runs per cell (section 18)

**Setup.**
- cocomem 0.1.2, installed from PyPI.
- Sonnet 5.5 and Opus 5.5 at high effort.
- Three runs of every question, on four benchmarks: LongMemEval V1-S and V1-M (60 questions each) and the BEAM 1M and 10M slices (100 each).

**The comparison that matters is out of the box:** the history in Claude Code's own folder, nothing in the prompt about it. B1 has raw files only; B2 has cocomem installed.

| Benchmark, model | B1 raw files | B2 cocomem | B2 − B1 (95%) | B1 runs that looked at the history | Cost B2 / B1 |
|---|---|---|---|---|---|
| V1-S, Sonnet | 12.0 of 60 | 56.3 | +44.3 (+38.7 to +49.7) | 24 of 180 | 1.74 |
| V1-S, Opus | 22.7 | 58.0 | +35.3 (+28.7 to +41.7) | 56 of 180 | 1.51 |
| V1-M, Sonnet | 11.7 | 54.0 | +42.3 (+36.3 to +48.0) | 22 of 180 | 1.98 |
| V1-M, Opus | 22.3 | 57.3 | +35.0 (+29.0 to +41.0) | 55 of 180 | 1.88 |
| BEAM 1M, Sonnet | 0.283 | 0.693 | +0.411 (+0.340 to +0.484) | 0 of 300 | 6.31 |
| BEAM 1M, Opus | 0.313 | 0.739 | +0.426 (+0.361 to +0.494) | 14 of 300 | 5.38 |
| BEAM 10M, Sonnet | 0.183 | 0.589 | +0.406 (+0.355 to +0.474) | 0 of 300 | 6.69 |
| BEAM 10M, Opus | 0.220 | 0.673 | +0.453 (+0.400 to +0.517) | 9 of 300 | 6.11 |

- **Without cocomem, Claude Code seldom finds the history.** When it doesn't look, it answers from nothing.
- **With cocomem, every run looks.** B2 is ahead on every benchmark, with both models.
- **B2 costs more than B1, because B1 mostly reads nothing.** The cost ratios here are geometric means of paired per-question ratios; section 18 also gives ratios of medians and intervals.

**References: the history named in the prompt** (A1 raw files, A2 cocomem). Real use doesn't point the agent at the history; these show what out of the box could reach.
- **Cost:** cocomem costs 0.5 to 0.8 of an agent reading the named raw files.
- **Accuracy:**
  - level on V1-S with both models, and on V1-M and BEAM 1M with Opus;
  - behind on BEAM 10M, by 0.04 to 0.10 for B2;
  - behind with Sonnet on BEAM 1M (0.04) and on V1-M (2.3 questions).
- Section 18 has every number with its interval, the costs, and the checks. `bench/longmemeval/compare.py release-0.1.2` recomputes them.

## Earlier main results: three runs on cocomem `5d3b03a` (superseded by section 18)

Three runs of every question and arm, cocomem `5d3b03a` (pull request #5), Sonnet 5.5 at high effort, Opus 5.5 as judge; 1,440 runs, all clean. Accuracy is the mean over the three runs, as questions right out of 57 answerable (all 3 abstention questions pass in every arm), with a 95% bootstrap interval. Cost is each question's median over its runs, then the median over questions. Method: section 16. Reports: `~/cocomem-bench/runs/s-r123-report.md` and `~/cocomem-bench/runs/m-r123-report.md`.

| Arm | V1-S right | V1-M right | V1-S median cost | V1-M median cost |
|---|---|---|---|---|
| A0 no history | 2.0 (0.0 to 5.0) | – | $0.007 | – |
| A1 raw files, named in the prompt | 53.3 (49.7 to 56.0) | 53.3 (50.0 to 56.0) | $0.033 | $0.044 |
| A2 cocomem, named in the prompt | 54.0 (51.0 to 56.3) | 52.0 (48.3 to 55.0) | $0.016 | $0.024 |
| B1 raw files, out of the box | 8.3 (5.0 to 12.3) | – | $0.007 | – |
| B2 cocomem installed, out of the box | 53.7 (50.3 to 56.3) | 49.3 (45.0 to 53.0) | $0.020 | $0.023 |

- **Named in the prompt, cocomem matches raw files on accuracy at half the cost.** A2 minus A1: +0.7 questions on V1-S (95% interval −2.0 to +3.7) and −1.3 on V1-M (−3.3 to +0.3; sign test p = 0.38). A2's cost is 0.51 of A1's on V1-S (0.45 to 0.57) and 0.48 on V1-M (0.42 to 0.53); its tool calls are 0.55 on both.
- **Ten times the history did not open a gap either way.** On V1-M the arms differ on five questions, and only one consistently: `d3ab962e`, where A2 missed in all three runs and A1 in one. The second hike is written as a "trail", which none of A2's searches matched; the new next-page line did not help, because the hit was never in the list. The other four differ by one run in three.
- **Out of the box, cocomem is what makes the history usable.** B2 minus B1 on V1-S: +45.3 questions (+40.0 to +50.3). B1 found the history in 19 of 180 runs.
- **B2 trails A2 slightly on V1-M** (49.3 against 52.0), mostly on preference questions (7.0 against 8.3 of 10). Its runs also disagree more often (10 questions split, against 7). Without the history named in the prompt, the agent is less consistent about using it on questions that do not ask about the past outright.
- **Run-to-run noise is real.** A1's single run on V1-S scored 55 of 57; its three-run mean is 53.3. In each arm, 3 to 16 questions got different verdicts across runs.
- **Judge.** I hand-checked the verdicts behind the one consistent V1-M difference and one split question (9 verdicts). One is wrong: a strict fail on a preference answer that uses both items the rubric names (`0a34ad58`, A2, run 3).
- **Size:** 45.7M tokens, $37 for the agents and $9 for the judge at Claude Code's API-price estimate; about 70 minutes at 6 runs at a time.

**A deviation found afterwards.** In every run on cocomem `5d3b03a` (the three LongMemEval runs and the BEAM pilot and slice), A2's prompt carried the skill text of the older `223c2a7`, read from this repository's checkout. It lacks the two sentences PR #5 added: how to read the cut-off line of `search`, and `read --turns-from`. B2 had the right text, from the installed cocomem. The effect is not measured; it may explain part of why A2 paged on less often than B2 in BEAM (5 of 90 runs with a cut search at 10M, against 12 of 73). Since 2026-12-08 the runner takes the skill from the installed cocomem and records its sha256 in each result.

The single runs below used cocomem `223c2a7` and, in the B arms, the read-only history folder (section 16). Their numbers stand as recorded, but the table above supersedes them.

## V1-S status and results (single run)

Status: the harness is built (`bench/longmemeval/`), and all 60 slice questions are converted, indexed for both history layouts, and pass both checks. The pilot and the slice ran on 2026-12-08 in all five arms (section 2), with cocomem `223c2a7`. Reports: `~/cocomem-bench/runs/pilot/report.md` and `~/cocomem-bench/runs/slice/report.md`. The main results (three runs on a fixed cocomem commit) are in the section above; this section is the first, single run.

**Slice result** (60 questions × 5 arms = 300 runs, all clean; 57 answerable questions and 3 abstention questions):

| Arm | Right (judge) | Median cost (estimate) | Median tokens | Median tool calls | Median wall |
|---|---|---|---|---|---|
| A0 no history | 5/60 | $0.010 | 12,324 | 2 | 5 s |
| A1 raw files, named in the prompt | 58/60 | $0.037 | 34,424 | 4 | 10 s |
| A2 cocomem, named in the prompt | 58/60 | $0.017 | 28,341 | 2 | 6 s |
| B1 raw files, out of the box | 8/60 | $0.010 | 13,828 | 2 | 4 s |
| B2 cocomem installed, out of the box | 57/60 | $0.025 | 27,034 | 3 | 7 s |

- **Named in the prompt, A2 against A1:** the same accuracy (one question each that only that arm got right; McNemar p = 1.0). A2 used 0.53 of the cost (95% interval 0.47 to 0.60), 0.73 of the tokens (0.67 to 0.80), 0.54 of the tool calls (0.48 to 0.60) and 0.65 of the wall time (0.61 to 0.70), over 60 pairs. A2 made only `cocomem` calls; A1 used Grep, grep, Python and `jq` on the JSONL files, and its tool output was about twice A2's (median 11.8K characters against 5.5K).
- **Out of the box, B2 against B1:** 57 against 8 (49 questions only B2 got right, none only B1; McNemar p < 0.001). In 56 of 60 runs B1 never found the history; in the other 4 it listed `~/.claude`, found the session files and answered 3 of them right. B2's brief ran in all 60 runs, but the agent loaded the cocomem skill in only 8: the brief, not the skill, is what led it to `cocomem`.
- **The no-history passes are general knowledge.** A0's two answerable passes ask what the assistant "said" about a Borges quote and an omelette recipe; the model answered from memory while saying it had no record, which LongMemEval's rule counts as correct. All 3 abstention questions pass in every arm.
- **The history arms' misses.** One question (`7024f17c`, "last week") all three miss the same way: the expected answer counts a jog that they place in the week before. A1 missed a second hike that A2 found (`d3ab962e`). B2 found but did not use a stated hotel preference (`0edc2aef`).
- **Judge.** A hand check of 51 verdicts, at least 10 per arm and weighted towards the odd cases, agrees on 49. Both disagreements are lenient passes on near-identical answers (`caf03d32` in B2, `830ce83f` in A2); with them corrected, A2 has 57/60 and B2 56/60, still within noise of A1.
- **Size:** 7.7M tokens, $6.54 (Claude Code's estimate at API prices) for the 300 runs and $1.82 for the judge; about 10 minutes at 4 runs at a time.

**Pilot result** (6 questions, one per type, 30 runs, all clean):

| Arm | Right | Median cost (estimate) | Median tokens | Median tool calls | Median wall |
|---|---|---|---|---|---|
| A0 no history | 0/6 | $0.012 | 12,487 | 2 | 6 s |
| A1 raw files, named in the prompt | 6/6 | $0.037 | 46,486 | 4 | 11 s |
| A2 cocomem, named in the prompt | 6/6 | $0.022 | 28,174 | 2 | 6 s |
| B1 raw files, out of the box | 0/6 | $0.009 | 13,802 | 1 | 4 s |
| B2 cocomem installed, out of the box | 6/6 | $0.016 | 27,300 | 2 | 8 s |

- A2 against A1, paired, as geometric means: cost 0.57 (95% interval 0.47 to 0.72), tokens 0.66 (0.45 to 0.90), tool calls 0.49 (0.34 to 0.66), wall time 0.62 (0.49 to 0.77). Six pairs only.
- B2 against B1: 6 questions right against 0 (exact McNemar p = 0.031). B1 never looked in `~/.claude/projects`: it searched the empty working directory and said it had no record. B2 is the more expensive arm there only because B1 gives up.
- In A2 all 13 tool calls were `cocomem`, and in B2 14 of 15 (the other is the Skill tool); no cocomem run read the raw files.
- B2's session-start brief ran every time. It lists recent sessions, which have no titles in this data, so it mostly tells the agent that cocomem exists.
- A0 and B1 answered "I can't tell" every time and never guessed, so there is no sign that the model knows the benchmark.
- A hand check agrees with all 30 judge verdicts.
- Size: about 0.54M tokens and $0.48 (Claude Code's estimate at API prices) per 18 runs, plus $0.15 for the judge.
- The history arms named in the prompt got every pilot question right, so A2 against A1 may show little accuracy difference (a ceiling). The cost difference is the likelier result there.
- A harness fault found and fixed in the pilot: an index rebuilt during a run made `cocomem` report "not set up" mid-run. Index builds now leave a marker; a run will not start on an index being built, and a run whose index changed during it is set aside and redone. The six affected B2 runs were redone.

cocomem under test: `223c2a7` (main after PR #2), installed in the benchmark's own environment and recorded in every cocomem-arm result.

## Which benchmarks, and why

The article that prompted this work ([The bitter lesson for agent memory](https://hatchery.build/blog/the-bitter-lesson-for-agent-memory)) runs five benchmarks, to place one memory system against others on public leaderboards. Our question is different: does cocomem make Claude Code better or cheaper at using its own history, compared with Claude Code alone (section 1)? So we choose benchmarks by these criteria:

1. **It answers our question.** It can compare Claude Code with and without cocomem on the same history, with the same model and judge. A leaderboard position alone does not count.
2. **It adds something the benchmarks already run cannot show.** For example, more history, a different shape of history, or memory the agent must decide to use without being asked.
3. **cocomem can index it as it is.** Its history is text that converts to Claude Code session files without loss that matters. cocomem indexes text only.
4. **It fits the harness.** Questions or tasks can run through headless Claude Code in the sandbox, and there is an official grader or judge prompt we may reuse.
5. **The cost is in proportion.** The effort to build and the price to run are worth what it can show.

| Benchmark | What it adds | Criteria not met | Decision |
|---|---|---|---|
| LongMemEval V1-S | The base case: about 48 chat sessions per question, a public dataset (MIT) and an official judge | None | **Done** (results above) |
| LongMemEval V1-M | The same questions with about ten times the history (1.5M tokens per question). Tests whether cocomem's advantage grows with history size. Pairs question by question with V1-S | None | **Done** (section 15 and the main results): the cost ratio holds; accuracy is level |
| BEAM, 1M and 10M tokens | One very long conversation instead of many sessions, up to 10M tokens. Close to an agent reading back its own long session after compaction | 4 in part: rubric grading, and the conversion needs work | **Done** ([beam_plan.md](beam_plan.md), sections 18 to 20): level at 1M; at 10M, over three runs, cocomem named in the prompt is 0.035 behind raw files at 0.69 of the cost, and cocomem installed 0.089 behind |
| Continual Learning Bench | Tasks, not questions: the agent is never told to look at its history, so it tests whether cocomem gets used unprompted | 4: it has its own agent loop, which would need Claude Code plugged in | **Deferred.** The coding-session evaluation below covers this question first |
| DolphinBench | A public leaderboard with Mem0, Supermemory and others | 1 and 4: a comparable score needs its own harness and OpenAI models | **Not planned**, unless a leaderboard placement is wanted |
| LongMemEval V2 | Web and enterprise agent trajectories | 3: its trajectories rely on screenshots | **Not planned** |

All of these are chat or agent histories, not coding sessions, and their questions say they are about the past. The evaluation that fits cocomem's use best is one built from real coding-agent history, as [product_proposal.md](product_proposal.md) section 8 asks for. It meets criteria 1 to 3 by construction and is being designed separately.

## 1. Question

Does adding cocomem to Claude Code make it better or cheaper at answering questions from past sessions, compared with Claude Code reading the same session files with its built-in tools?

This slice does not try to answer that with confidence. It has three jobs:

1. Prove the harness: conversion, isolation, grading.
2. Measure the cost of one run, so a full run can be budgeted.
3. Give a first estimate of the effect, to decide whether a full run is worth it and on which split.

## 2. Arms

All arms use the same Claude Code version, model, effort and question prompt. The arms come in two setups (`ARM_SPECS` in `bench/longmemeval/run.py`).

**Named in the prompt (A).** The history is at `/work/history`, and the system prompt says where it is and what the files hold. Hooks and skills are off. This measures how well each tool searches, once the agent knows there is history to search.

| Arm | History on disk | `cocomem` | Prompt adds | Purpose |
|---|---|---|---|---|
| A0 no history | None | No | Nothing | Floor. Also shows how much the model answers from memorized benchmark data or by guessing |
| A1 raw files | Session files | No | Where the files are and their format | Control for A2 |
| A2 cocomem | The same files, indexed | On `PATH` | That cocomem indexes them, and the text of its skill | Treatment |

**Out of the box (B).** The history is where Claude Code keeps its own sessions for `/work`: `~/.claude/projects/-work/`. The prompt says nothing about it. Skills and hooks work as for a user; Claude Code's bundled skills are off in both arms, and its two plugin skills (`doctor`, `plugin-authoring`) remain in both. The Skill tool is added to the tools. This measures what a user gets: whether the agent finds the history at all, and then how well it searches.

| Arm | History on disk | `cocomem` | Purpose |
|---|---|---|---|
| B1 raw files | Session files, in Claude Code's own folder | No | Control for B2: Claude Code as it is |
| B2 cocomem installed | The same files, indexed | `cocomem install claude-code` runs before each run: the skill, and the `SessionStart` and `PostCompact` hooks | Treatment: Claude Code with cocomem as a user sets it up |

The cocomem arms keep the raw files readable. A cocomem user still has them, and `cocomem read --raw` needs them. The transcripts show how often the agent falls back to Grep or Read.

The cocomem arms use the CLI, not the MCP server. The CLI is what `cocomem install claude-code` sets up.

## 3. Data

- **Source:** `longmemeval_s_cleaned.json` from the Hugging Face dataset `xiaowu0162/longmemeval-cleaned` (277 MB, MIT, not gated). 500 questions. Each question carries its own history: `haystack_sessions`, `haystack_session_ids`, `haystack_dates`.
- **Slice:** 60 questions, 10 per `question_type` (six types), drawn with seed `20261208` (`bench/longmemeval/slice.json`, committed before any run). The pilot is the first question drawn of each type: 6 questions.
- **Abstention questions** (`question_id` ends in `_abs`) keep whatever share the draw gives them and are reported separately: 3 in the slice. A0 can pass them by saying "I don't know".
- **Dataset file:** sha256 `d6f21ea9…a3c442`, checked when the slice is drawn.

## 4. Conversion to Claude Code session files

One file per history session, in the layout the Claude Code adapter reads (`src/cocomem/adapters/claude_code.py`):

```
<work>/<question_id>/history/projects/<cwd-slug>/<uuid>.jsonl
```

- **Session id:** `uuid5(namespace, "<question_id>/<index>/<haystack_session_id>")`. The adapter requires a UUID file name. The index is part of the name because 13 questions repeat a session id. This also hides the original ids, which do mark the sessions that hold the answer (`answer_280352e9`).
- **Records:** one `user` or `assistant` record per turn, with `uuid`, `parentUuid`, `sessionId`, `timestamp`, `cwd` and `message`. User turns carry `origin: {kind: "human"}`. Assistant turns use `model: "<synthetic>"`, which the adapter ignores.
- **Timestamps:** the session's `haystack_dates` value, read as UTC, plus one second per turn.
- **`cwd`:** `/work`, the directory the agent runs in inside the sandbox, the same for every question. Default scope ("this project") then covers exactly that question's history.
- **Dropped:** every field other than role and content, in particular the per-turn `has_answer` flag.
- **No titles.** The dataset has none, and writing them would need a model. `cocomem sessions` lists sessions without titles.

Known losses, measured on the slice:

- **Cap:** cocomem cuts prompts and answers at 16,000 characters. Three turns in the slice are longer, none of them in a session that holds the answer. The raw files keep them whole.
- **Redaction:** cocomem replaces text that looks like a secret. Two events in pilot question `91b15a6e` were redacted. The report of each index lists the count.
- **Leading `<` or `[`:** PR #2 removed this loss. All 5 such turns in the slice index as prompts.

**Conversion check (passed for all 60).** Each written file is parsed with cocomem's own adapter; every non-blank turn must give exactly one event of the right kind with the turn's text, byte for byte; session counts must match; no dataset field name or original session id may appear in a file. **Index check (passed for the 6 pilot questions; the other 54 are building).** The built index must hold one session per history session, one event per non-blank turn and nothing else, and the number of cut events must equal the cap count above.

## 5. Isolation

The pilot runs on the user's Claude subscription. `--bare` cannot be used: it reads neither the subscription login nor the long-lived token from `claude setup-token`. Isolation is built from a sandbox and separate switches instead.

**The sandbox** (`bench/longmemeval/sandbox.py`). Every agent run, judge call and index build runs under `bwrap` with an empty root. It gets the system folders read-only, the network, and only these folders of its own:

| Path inside | What it is |
|---|---|
| `/work` | The working directory: empty and writable. In A1 and A2 the question's history is mounted read-only at `/work/history` |
| `/home/agent` | A fresh home, with Claude Code's configuration at `/home/agent/.claude`. Nothing from the user's profile is in it |
| `/opt/claude/bin/claude` | The Claude Code program, read-only |
| `/cocomem` and `/opt/cocomem/bin` | A2 only: the question's index, and `cocomem` on `PATH` |

The dataset, the other questions' histories and the user's home are not mounted, so a run cannot read the answers on disk. The environment is cleared and set from a fixed list.

**Switches on Claude Code.** `claude -p` with:

- Empty configuration folder, so no user setting, plugin, hook, skill, memory or `CLAUDE.md` exists to load.
- `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1` and `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`, in case Claude Code looks elsewhere.
- `--strict-mcp-config` in every arm. In the A arms also `--settings '{"disableAllHooks": true}'` and `--disable-slash-commands`; in the B arms `--settings '{"disableBundledSkills": true}'` instead, so that hooks and installed skills work as for a user.
- `--no-session-persistence`: no session file is written, so a run can never enter a history.
- `--tools Bash,Read,Grep,Glob` and the same list in `--allowedTools`; the B arms add `Skill`. No web tools.
- `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1`.
- Authentication: `CLAUDE_CODE_OAUTH_TOKEN`, read from a file the user writes (section 14). Copying the user's login file instead could make a token refresh in a sandbox sign out their own sessions.

**Verified on every run.** Claude Code's init event must report exactly the arm's tools, no MCP server, exactly the arm's skills (none in the A arms; `doctor` and `plugin-authoring` in B1; those and `cocomem` in B2), no plugin other than its three built-in ones (`agents-md`, `privacy`, `plugin-authoring`, the same in every arm), no API key source, cwd `/work`, and the requested model. In B2 the `SessionStart` hook must have run; in every other arm no hook may run. A run fails its checks if a part of a Bash command runs a network program (`curl`, `wget`, `ssh` and the like), fetches packages (`pip install`, `npm install`, `uv add` and the like), or names a URL of a data host (Hugging Face, GitHub): the sandbox has the network, for the model API. The check looks at the program each part of a command runs, not at words in it, because questions about software put "pip install" and URLs into search terms and code. A file tool reading outside `/work`, `/cocomem`, the run's own home or `/tmp` is recorded as a note, not a problem, because the sandbox mounts no data anywhere else. Such a read finds nothing (`/root` does not exist there) or only the run's own folders (`/home` holds only `/home/agent`).

**Index (A2).** `COCOMEM_DIR=/cocomem`, with one source: `/work/history/projects`. Built inside the same sandbox layout, so every path in it is the agent's path. The daemon is stopped after the first scan; the agent then runs with `COCOMEM_NO_DAEMON=1`, so read commands work on the store as it is, nothing runs in the background, and the index cannot change during the run.

**Hook and brief in B2 only.** In the A arms cocomem's hooks are not installed and skills are not discovered; A2 gets the text of cocomem's `SKILL.md` in its system prompt instead. In B2, `cocomem install claude-code` adds the skill and the `SessionStart` hook (`cocomem brief --hook`), and the brief runs at the start of each run.

## 6. Prompts

Frozen in `bench/longmemeval/prompts/` and committed before the first run. The question prompt is the same in all arms and has the shape the article's runner uses:

```
Current date: {question_date}

Question: {question}
```

Appended system prompt (`--append-system-prompt-file`):

- **All arms:** "You are answering a question about a user's past conversations with an assistant. Answer concisely and directly. If you do not have enough information to answer, say so clearly."
- **A1 adds:** "The past conversations are stored as Claude Code session logs under `./history/projects/`: one `.jsonl` file per session, one JSON record per line, with the text in `message.content` and the time in `timestamp`. Search and read them to find the evidence. Check session dates, and check whether a later session updated an earlier fact."
- **A2 adds:** "The past conversations are indexed by cocomem. The original session logs are under `./history/projects/`." Then the body of `SKILL.md`, unchanged, then the same last sentence as A1.

No prompt is tuned on benchmark questions. If a prompt has to change after the pilot, the pilot's questions leave the slice and are replaced from the same seed.

## 7. Models

- **Answering:** `claude-sonnet-5-5`, `--effort high`, all arms. High effort matches the article. A mid-tier model is the likeliest to show a gap; a later run on `claude-opus-5-5` tests whether the gap closes with a stronger model, which is what the article would predict.
- **Judge:** `claude-opus-5-5` at medium effort, run through `claude -p` on the subscription, in an empty sandbox with no tools. It gets the yes/no prompts of the benchmark's own grader (`src/evaluation/evaluate_qa.py` in `xiaowu0162/LongMemEval`, MIT), one per question type, copied verbatim and checked character for character against upstream. `claude -p` offers no temperature setting, so the official `temperature: 0` is not reproduced. The published LongMemEval numbers use `gpt-4o-2024-08-06` as judge, so our scores are not comparable with published ones; they would not be in any case, because the harness differs.

## 8. Runs

| Stage | Runs | Purpose |
|---|---|---|
| Pilot | 6 questions (one per type) × 3 arms = 18 | Shake out the harness; measure tokens, time and subscription use per run |
| Slice | 60 questions × 3 arms = 180, the pilot's 18 included | The result |
| Repeats | Superseded by section 16: three runs of every question and arm, on both splits | How often the same question flips between runs, and accuracy with an interval |

The pilot runs 3 at a time, each with a 20-minute limit and a cost cap of $5 on Claude Code's own estimate (`--max-budget-usd`; whether it applies on a subscription is not documented, so the time limit is the backstop). A run that hits a limit, or errors, counts as wrong and is reported in its own column. The exception is an account error (a usage limit, a login or billing failure): it says nothing about the question, so the run is kept only as an `attempt-*` folder, the batch stops, and the next start runs it again. Runs are resumable: one output folder per question and arm.

**Subscription or API key for the slice**, decided from the pilot:

- Note the subscription's usage before and after the pilot (`/usage` in Claude Code), and scale the change by 260/18 (about 14 times) for the slice and the repeats, plus the judge.
- If that fits in the weekly allowance with room for the user's own work, run the slice on the subscription, spread over days if needed.
- If not, or if the pilot hit rate limits, run the slice on an API key, where it can also run more in parallel. The pilot's cost estimates give the price.

## 9. What is recorded

Per run, from `--output-format stream-json`: the final answer, the full transcript, input, output and cached tokens, cost, turns, wall time, and every tool call with its tool name and the size of its result. Per run after grading: the judge's verdict and raw reply.

Reported:

- **Accuracy** per arm, overall and by question type, with abstention questions apart.
- **A2 against A1, paired by question:** the count of questions where only one arm is right, with an exact McNemar test; the ratio of tokens, cost, tool calls and wall time, with a bootstrap interval.
- **In A2:** the share of tool calls that are `cocomem`, and the share of questions answered without touching the raw files.
- **Flip rate** from the repeats.

## 10. What 60 questions can and cannot show

Sixty paired questions detect an accuracy difference only if it is large, roughly 15 points or more. A smaller difference will look like a tie. Cost, tokens and tool calls are continuous and paired, so the slice has much more power there. Expect the slice to give a cost result and an accuracy estimate with a wide interval.

What follows from each outcome:

| Slice outcome | Next step |
|---|---|
| A2 clearly more accurate | Full V1-S (500 questions) to firm up the number |
| Accuracy tied, A2 cheaper | The claim is cost. Go to V1-M, where each question has about ten times the history and ranking should matter more |
| Tied on both | Read the A2 transcripts for what the tools failed to give, before spending more |
| A0 scores well on answerable questions | The model knows the benchmark or the harness leaks. Stop and find out which |

## 11. Limits

- **Chat, not coding.** These histories are short text turns. Real coding logs have long tool outputs, which hurt Grep more than they hurt cocomem. The slice may understate cocomem's advantage.
- **Prompt fairness.** A2 gets a page of tool documentation and A1 gets three sentences. That mirrors real use, but it is a difference besides the tool.
- **Dates.** History is dated 2023 and the clock says 2026, so relative filters such as `--since 14d` find nothing. The question prompt gives the benchmark's date.
- **One model, one benchmark.** No claim beyond that.

## 12. Code layout

A new top-level folder, outside the package and not shipped in the wheel. The scripts read a downloaded dataset, so they run with `python -I`, using the benchmark's own Python (which has cocomem installed):

```
bench/longmemeval/
  common.py       paths, splits, history layouts and shared helpers
  make_slice.py   draw the slice and the pilot on S -> slice.json
  extract_items.py  a split's slice questions -> one file each, checked against S
  convert.py      dataset -> session files, and the conversion check (--check-only)
  build_index.py  session files -> one cocomem index per question and layout, and the
                  index check (--layout work|home, --jobs N)
  sandbox.py      the bwrap sandbox
  run.py          question x arm -> transcript, answer, usage, checks
  grade.py        answer -> verdict
  report.py       tables and tests, as Markdown
  compare.py      paired comparisons across arms, models and cocomem versions; recomputes
                  the numbers the plans report (compare.py --list)
  comparisons.json  the run folders behind each cell, and the reports compare.py prints
  prompts/        the frozen prompts
  slice.json      the 60 question ids, the pilot and the seed
```

Everything else lives under `$COCOMEM_BENCH_DIR` (default `~/cocomem-bench`): `data/` (the datasets, and `items-<split>/` with the slice's questions), `venv/` (cocomem at the commit under test), `work/<question_id>/` for S and `work-m/<question_id>/` for M (history, indexes and check reports), `runs/<run>/<arm>/<question_id>/` (transcript, result, grade). The S slice needs well under 1 GB; the M slice about 3 GB.

Every script works on one split, chosen with `COCOMEM_BENCH_SPLIT` (`s` by default, or `m`). A run records its split, and `run.py` refuses to add runs of another split to it.

```bash
B=~/cocomem-bench; S=bench/longmemeval
$B/venv/bin/python -I $S/run.py --run pilot --pilot
$B/venv/bin/python -I $S/grade.py --run pilot
$B/venv/bin/python -I $S/report.py --run pilot > $B/runs/pilot/report.md

# V1-M, once: the questions, the session files, the indexes for both layouts
export COCOMEM_BENCH_SPLIT=m
$B/venv/bin/python -I $S/extract_items.py
$B/venv/bin/python -I $S/convert.py
$B/venv/bin/python -I $S/build_index.py --layout work --jobs 8
$B/venv/bin/python -I $S/build_index.py --layout home --jobs 8
$B/venv/bin/python -I $S/run.py --run m-slice --arms a1,a2,b2 --concurrency 4
```

**The cocomem under test comes from PyPI** since the 0.1.2 grid (section 18). Install it, then rebuild both layouts of every split you run:

```bash
uv pip install --python $B/venv/bin/python --reinstall-package cocomem cocomem==0.1.2
```

Each run of a cocomem arm records:
- `cocomem_version`;
- `cocomem_source`: "pypi" when installed from the index, otherwise the local source it was built from;
- `skill_sha256`: the skill text the arm sees, in its prompt (A2) or installed (B2).

Earlier runs installed cocomem from a checkout of this repository.

## 13. Done when

1. The conversion check passes for all 60 questions.
2. No run read a path outside its work directory or reached the network other than the model API.
   - **Index builds did, before the 0.1.2 grid.** CocoIndex's release builds send anonymous usage events when an index updates, unless `COCOINDEX_DISABLE_USAGE_TRACKING=1` is set.
   - Traced on 2026-12-09:
     - a build in the sandbox connected six times to outside addresses, and none with the variable set;
     - `cocomem search`, `sessions` and `brief` connected to nothing, so the agents' runs were not affected.
   - The sandbox now sets the variable wherever cocomem runs, index builds included. The 0.1.2 grid (section 18) ran with it set for every process in the sandbox.
3. All 260 runs have a transcript and a verdict, or a recorded failure.
4. A hand check of 30 verdicts, 10 per arm, agrees with the judge on at least 28.
5. The report in section 9 exists, with the intervals.

## 14. Needed before building

- **A subscription token**, which only the user can make. In a terminal on this machine:

  ```bash
  claude setup-token          # approve in the browser; it prints a token valid for one year
  install -m 600 /dev/null ~/cocomem-bench/oauth-token
  $EDITOR ~/cocomem-bench/oauth-token   # paste the token, save
  ```

  The runner reads the token from that file, refuses it if others can read it, and passes it only into the sandbox's environment. It is never printed or written to a result.
- **The subscription's usage before the pilot**, from `/usage`, to size the slice afterwards (section 8).

## 15. LongMemEval V1-M

**Why.** V1-S has about 48 sessions per question; real histories have hundreds or thousands. V1-M asks the same questions over about ten times the history, so it tests whether cocomem's advantage grows with history size (section "Which benchmarks, and why").

**Data.** `longmemeval_m_cleaned.json` from the same Hugging Face dataset (2.7 GB, sha256 `9d79e552…ee495f`). The slice is the same 60 question ids as on S, so the two splits pair up question by question. `extract_items.py` checks that each question, its type, its answer and the sessions that hold the answer are the same as in S. The question's date is not: M dates 9 of the 60 questions to another day, to fit its longer history, and the runs use M's dates. Per question: median 476 sessions and 4,890 turns (S: 48 and 500).

**Conversion and indexes.** Unchanged from S. All 60 questions pass the conversion check. 17 turns exceed cocomem's 16,000-character cap, none in a session that holds the answer. Each index takes about 11 s to build and 25 MB on disk; all 120 (60 questions, two layouts) pass the index check.

**Arms.** A1, A2 and B2. A0 and B1 measure whether the agent finds the history at all, which history size does not change, so they are not rerun.

**Pilot** (6 questions × 3 arms, all clean): A1 6/6, A2 6/6, B2 5/6. Median cost per question: A1 $0.050, A2 $0.031, B2 $0.040 (on S: $0.037, $0.017, $0.025). A2 against A1: cost 0.49 (95% interval 0.28 to 0.70), tokens 0.59, tool calls 0.59. Report: `~/cocomem-bench/runs/m-pilot/report.md`.

**Slice result** (60 questions × 3 arms = 180 runs, all clean; report `~/cocomem-bench/runs/m-slice/report.md`):

| Arm | Right (judge) | On S | Median cost (estimate) | Median tokens | Median tool calls | Median tool output |
|---|---|---|---|---|---|---|
| A1 raw files, named in the prompt | 56/60 | 58/60 | $0.046 | 42,840 | 4 | 13.1K chars |
| A2 cocomem, named in the prompt | 53/60 | 58/60 | $0.025 | 30,708 | 2 | 8.9K chars |
| B2 cocomem installed, out of the box | 51/60 | 57/60 | $0.029 | 29,612 | 3 | 8.2K chars |

- **Cost:** the same ratio as on S. A2 used 0.51 of A1's cost (95% interval 0.46 to 0.58), 0.68 of the tokens (0.61 to 0.75), 0.59 of the tool calls (0.53 to 0.66) and 0.63 of the wall time, over 60 pairs. Ten times the history raised each arm's cost by a third or less.
- **Accuracy:** A1 is slightly ahead, against the hypothesis that cocomem's advantage grows with history. Five questions only A1 got right and two only A2 (McNemar p = 0.45), so this may be noise. Reading the five:
  - Three are the same evidence read differently (`778164c6`, `830ce83f`, `gpt4_e414231f`): both arms found it, and A2 drew the wrong conclusion. Repeats would show whether these flip.
  - Two are retrieval misses that come with more history:
    - `d3ab962e`: the second hike's prompt says "trail", not "hike". A2's searches (`hike`, `hiking miles`, which needs both words) never matched it, and a 14-mile distractor that only M has filled the results. A1's `grep mile` found it.
    - `gpt4_8279ba03`: A2 filtered that day's prompts with `LIKE '%bought%'`-style terms and missed "just got a smoker today", then settled on a distractor that says "a kitchen appliance".
- **cocomem output:** in `d3ab962e`, `cocomem search hike -n 20` matched 48 events and did say so (`Hits 1-20 of 48. Next page: --offset 20`). But the agent ran two searches in one command, so that line sat in the middle of the output, and it named a flag rather than a command. The agent did not page on. (An earlier version of this note said the line was missing; it was not.)
- **B2:** the brief ran in all 60 runs and the skill was loaded in 8, as on S; no run read the raw files.
- **Judge:** I checked the ten verdicts behind the five questions only A1 got right, and agree with all ten.
- **Size:** 7.6M tokens, $6.78 (estimate) for the 180 runs and $1.16 for the judge.
- **Large tool outputs:** Claude Code saves a tool output over about 30,000 characters to `~/.claude/projects/-work/<session>/tool-results/` and shows a 2 KB preview. In the B arms that folder is the read-only history mount. Across both splits, one output was affected: a B1 run on S, whose output was cut at 30,000 characters instead of saved. No B2 output reached the threshold. BEAM needs a fix for this ([beam_plan.md](beam_plan.md), section 12).

## 16. Three runs on a fixed cocomem commit

**Why.** One run per question cannot tell a real difference from run-to-run noise: on V1-M, three of the five questions only A1 got right were the same evidence read differently, which may flip on another run. And the benchmarks found three problems, two in cocomem and one in the harness, which the runs should not carry.

**Fixes before the runs.**

1. `cocomem search`'s line for a cut result list named a flag (`Next page: --offset 20`), not a command, and was easy to miss when an agent ran two searches at once (section 15). It now ends with the whole command for the next page, with the query and every filter.
2. `cocomem read <session>` lists every turn without a cap ([beam_plan.md](beam_plan.md), section 4). It now keeps the turn list within `--max-chars` and continues with `--turns-from`.

Both are in cocomem pull request #5. The runs use its head commit, `5d3b03a`, installed before it merged.
3. In the B arms, the history folder was mounted read-only, and it is where Claude Code saves tool outputs over about 30,000 characters. The folder is now writable and each session file is mounted read-only on its own (`Layout.bind_files`, `Sandbox.history_files`). The paths are unchanged, so the indexes stay valid.

**Runs.** On the fixed commit, with the indexes rebuilt: three runs of every question and arm, as separate runs `s-r1` to `s-r3` (V1-S, all five arms, 900 runs) and `m-r1` to `m-r3` (V1-M, A1, A2 and B2, 540 runs). The single runs above stay as they are; they used cocomem `223c2a7`.

**How three runs are combined** (`report.py --run s-r1,s-r2,s-r3`):

- Each question and arm gets a pass rate: 0, 1/3, 2/3 or 1. An arm's accuracy is the mean pass rate over questions, with a 95% bootstrap interval over questions. This uses every run; a majority vote, the median of three yes/no verdicts, throws away the difference between 2/3 and 3/3. The report shows the majority-vote count beside it, and how many questions' runs disagree.
- Cost, tokens, tool calls and wall time: each question's median over its three runs, so one runaway run does not move the result.
- Paired comparison: the mean difference in pass rate with a bootstrap interval, an exact sign test over the questions whose pass rates differ, and the effort ratios as geometric means over questions.
- Each answer is judged once. The hand checks found the judge's errors to be lenient passes on borderline answers (2 in 51), which is small next to the run-to-run spread.

**Size** (estimate, from the single runs): about 23M tokens, $20 for V1-S and $20 for V1-M at Claude Code's API-price estimate, plus about $9 for the judge; about an hour of running at 4 runs at a time.

**Result.** See "Main results" at the top. Three reads outside the run's folders were noted (`/home` twice, `/root/.claude` once, all in arms without cocomem); none found anything beyond the run's own history.

## 17. Opus 5.5 beside Sonnet 5.5, on cocomem `main`

**Why.** Every result above used Sonnet 5.5 as the answering model. This section adds Opus 5.5, the stronger model, at the same high effort.

**What ran:** one run per arm on cocomem `49ba85e` (`main` with #15), 1,300 runs in all.
- **Opus:**
  - V1-S: all five arms.
  - V1-M: a1 and a2.
  - BEAM 1M: a0, a1 and a2.
  - BEAM 10M: a1 and a2.
- **Sonnet:** a2 on all four benchmarks, and b2 on V1-S, so that every cocomem arm runs on the same cocomem in both models.
- **Reused:**
  - **Arms without cocomem (a0, a1, b1):** Sonnet's earlier runs: three runs each on V1-S, V1-M and BEAM 10M, one run on BEAM 1M.
  - **B2 on V1-M and BEAM, both models:** the runs on #15's head `b46e69a` from the look-back round (`specs/lookback_plan.md`, section 11). That head has the same code as `49ba85e`.
- **Judges:** as before.
- **Recomputing:** `bench/longmemeval/compare.py opus-17` recomputes every number in this section from the run folders. `comparisons.json` names the runs behind each cell. The intervals in the differences table are its own (seed 0, 5,000 resamples, as `beam_report.py`); a first version of this section used another seed, and some interval ends differ from it by up to one question on LongMemEval and 0.002 on BEAM.

**Checks.**
- All 1,300 runs pass their checks except three on BEAM 10M preference questions, where Opus ran `pip install` (fastapi, numpy) to build what was asked. That breaks the no-package-fetch rule but reaches no data host. Their scores are kept.
- Rebuilding the indexes on `main` changed the fingerprints of the 120 V1-S indexes and V1-M's 60 A-layout indexes. Those were last built before the harness renamed its source from `lme` to `history`. Row by row, the only difference is that label; every history's events are now identical in both layouts.
- Sonnet's earlier V1-S and V1-M cocomem runs saw the old label. The cocomem arms here were rerun, so this comparison does not depend on it.

**Accuracy.**
- LongMemEval: answerable questions right, of 57. Every arm in both models also got all 3 abstention questions right.
- BEAM: mean official score over the 100 slice questions.

| Arm | V1-S Sonnet | V1-S Opus | V1-M Sonnet | V1-M Opus | 1M Sonnet | 1M Opus | 10M Sonnet | 10M Opus |
|---|---|---|---|---|---|---|---|---|
| a0 no history | 2.0 | 3 | | | 0.289 | 0.283 | | |
| a1 raw files, named | 53.3 | 55 | 53.3 | 55 | 0.709 | 0.738 | 0.685 | 0.713 |
| a2 cocomem, named | 55 | 54 | 54 | 55 | 0.676 | 0.737 | 0.619 | 0.661 |
| b1 raw files, out of the box | 8.3 | 24 | | | | | | |
| b2 cocomem installed | 54 | 55 | 52 | 54 | 0.681 | 0.737 | 0.634 | 0.713 |

**Median cost per run** (Claude Code's estimate):

| Arm | V1-S Sonnet | V1-S Opus | V1-M Sonnet | V1-M Opus | 1M Sonnet | 1M Opus | 10M Sonnet | 10M Opus |
|---|---|---|---|---|---|---|---|---|
| a1 | $0.033 | $0.056 | $0.042 | $0.065 | $0.093 | $0.188 | $0.104 | $0.258 |
| a2 | $0.019 | $0.041 | $0.021 | $0.047 | $0.057 | $0.118 | $0.062 | $0.125 |
| b2 | $0.023 | $0.050 | $0.027 | $0.067 | $0.055 | $0.138 | $0.059 | $0.127 |

**cocomem against raw files,** paired by question. The 95% intervals are resampled by question on LongMemEval (in questions of 60) and by conversation on BEAM.

| | Sonnet a2 − a1 | Sonnet b2 − a1 | Opus a2 − a1 | Opus b2 − a1 |
|---|---|---|---|---|
| V1-S | +1.7 (−0.3 to +4.3) | +0.7 (−2.3 to +3.3) | −1.0 (−3.0 to 0.0) | 0.0 (−3.0 to +3.0) |
| V1-M | +0.7 (−3.0 to +4.3) | −1.3 (−4.3 to +1.3) | 0.0 (−3.0 to +3.0) | −1.0 (−4.0 to +2.0) |
| BEAM 1M | −0.033 (−0.060 to −0.005) | −0.029 (−0.052 to −0.004) | −0.001 (−0.051 to +0.051) | −0.001 (−0.040 to +0.037) |
| BEAM 10M | −0.066 (−0.093 to −0.042) | −0.051 (−0.095 to −0.005) | −0.052 (−0.113 to +0.006) | +0.001 (−0.058 to +0.053) |

**What it shows.**
- **With Opus, installed cocomem matches raw files everywhere.** On BEAM 10M it scores 0.713 against 0.713 at about half the cost ($0.127 against $0.258). With Sonnet it trails raw files on BEAM by 0.03 to 0.05.
- **Opus gains most where the search is harder.** The cocomem arms rise 0.04 to 0.08 on BEAM, against 0.03 for raw files.
- **cocomem named in the prompt (a2) still trails raw files on BEAM 10M with Opus,** by 0.052. Installed cocomem (b2) does not. By question type, a2's losses are in contradiction resolution, instruction following and temporal reasoning. b2 differs from a2 in two ways: the session-start brief tells the agent to look up earlier requests, and the history sits where Claude Code keeps it.
- **Out of the box, Opus looks through Claude Code's history folder on its own more often than Sonnet:** b1 scores 24 of 57 against 8.3. Installing cocomem still adds 31 questions with Opus, against 45.7 with Sonnet.
- **Sonnet's a2 on BEAM 10M dropped a little from `b8dc973` to `main`:** 0.619 against 0.657, 0.658 and 0.635 in the earlier three runs; −0.031 (−0.057 to −0.003) against their mean. See below.

**Why Sonnet's a2 dropped, and why it is accepted.**

The skill text a2 reads in its prompt changed in between (#10, #12, #13 and #15). One change was made on purpose to avoid fitting the benchmark: #15 took the question types out of the "rest of the matches" line. Both `search`'s output ("a question about every match (how many, list all, in what order)") and the skill (which added "summarize") became "an answer that depends on every match needs the rest". The list named BEAM's own question types (`lookback_plan.md`, section 10).

The runs show the nudge got weaker, mostly on questions that do not need every match. A search counts as cut when its output ends with the "Hits 1-10 of 71" line, in any of its forms.

| Sonnet a2 runs where a search was cut | `b8dc973` (three runs) | `main` (one run) |
|---|---|---|
| Then fetched the rest: multi-session, event-ordering and summary questions | 26 of 35 (74%) | 9 of 13 (69%) |
| Then fetched the rest: other question types | 102 of 196 (52%) | 25 of 63 (40%) |

The loss is on those other questions too:
- **Multi-session, event-ordering and summary questions:** a2 scores 0.461 before and 0.468 after: +0.007 (−0.062 to +0.099).
- **Other question types:** it drops 0.047 (−0.083 to −0.005), most on information extraction (0.72 to 0.65) and preference following (0.76 to 0.65). These are 10 questions each, from one run.
- **The likely mechanism:**
  - The old line pushed the agent to get the rest after any cut search.
  - The new one ties the rest to answers that depend on every match.
  - On other questions, Sonnet now stops at the best hits more often, and that is where it lost.
- **Other causes:** other skill changes in the same span, such as the look-up of the user's earlier prompts, may also play a part, and one run leaves room for noise.

Either way, it is the cost of keeping benchmark-shaped wording out of cocomem's guidance, and it is accepted. There is no Opus run of a2 on `b8dc973`, so whether Opus shows the same drop is not known.

## 18. cocomem 0.1.2 from PyPI: three runs per cell, out of the box first

**Why.** The numbers should describe what a user installs and gets by default, so:
- **The release:** everything here runs on the latest PyPI release, cocomem 0.1.2.
- **Run count:** every arm reported has three runs.
- **The comparison that matters:** out of the box, the history sits in Claude Code's own folder and nothing in the prompt points to it. The pair to compare is B2 (cocomem installed) against B1 (raw files).
- **The references:** A1 and A2 tell the agent where the history is, which real use does not. They show what out of the box could reach, nothing more.

**What ran.**
- **cocomem:**
  - 0.1.2, installed from PyPI (the wheel's sha256 is `62fe102e…`, built from `f8d5975`).
  - Every installed file was checked against the published wheel's record.
  - Every cocomem run records version 0.1.2, source "pypi", and the skill's sha256 `54bfd530…`.
- **Models:** Sonnet 5.5 and Opus 5.5 at high effort. Judges as before: Opus 5.5 at medium effort, with LongMemEval's and BEAM's official prompts.
- **Questions:**
  - LongMemEval V1-S and V1-M: 60 each, 57 answerable and 3 abstention.
  - The BEAM 1M and 10M slices: 100 each, 10 conversations.
- **Runs:**
  - B1, B2 and A2: three fresh runs each.
  - A1, which has no cocomem in it: earlier runs reused and topped up to three. Sonnet on V1-S, V1-M and BEAM 10M already had three (sections 16 and 20). Sonnet on 1M and Opus everywhere had one, and got two more each.
  - A0, the floor: shown only from earlier runs, three on Sonnet V1-S and one elsewhere.
  - In all, 6,600 new runs, including a 16-run pilot that counts as part of the first round.
- **Size:** 328M tokens; $500 for the agents and $377 for the judges at Claude Code's API-price estimate; 03:58 to 09:55 UTC on 2026-12-09, grading included. No account limit was hit.
- **Indexes and network:** every index was rebuilt on 0.1.2, with fingerprints identical to `main`'s builds. CocoIndex's usage events were off in every sandbox (section 13).
- **Recomputing:** `bench/longmemeval/compare.py release-0.1.2` recomputes every number in this section.

**How to read the numbers.**
- **Scores:**
  - LongMemEval: questions right out of 60, the mean over three runs. Every arm got all 3 abstention questions right in every run.
  - BEAM: the mean official score over the slice.
- **Intervals:** 95%, resampling questions on LongMemEval and conversations on BEAM (seed 0, 5,000 resamples). A difference is paired by question.
- **Median cost:** Claude Code's per-run cost estimate, taken as the median over all runs of a cell.
- **Cost ratios,** given two ways:
  - the geometric mean of per-question ratios (each question's mean cost over its runs), with an interval resampled like the scores';
  - the ratio of the two cells' medians.

### Out of the box: B2, cocomem installed, against B1, raw files

| Benchmark, model | B1 | B2 | B2 − B1 | Runs that looked at the history, B1 / B2 | Median cost, B1 / B2 | Cost B2 / B1: geometric mean of paired ratios; ratio of medians |
|---|---|---|---|---|---|---|
| V1-S, Sonnet | 12.0 (7.3 to 17.3) | 56.3 (53.3 to 58.7) | +44.3 (+38.7 to +49.7) | 24 / 180 of 180 | $0.008 / $0.020 | 1.74 (1.41 to 2.14); 2.52 |
| V1-S, Opus | 22.7 (16.7 to 29.0) | 58.0 (55.3 to 60.0) | +35.3 (+28.7 to +41.7) | 56 / 180 of 180 | $0.016 / $0.049 | 1.51 (1.18 to 1.91); 3.02 |
| V1-M, Sonnet | 11.7 (7.0 to 16.7) | 54.0 (49.7 to 58.0) | +42.3 (+36.3 to +48.0) | 22 / 180 of 180 | $0.008 / $0.025 | 1.98 (1.54 to 2.51); 3.30 |
| V1-M, Opus | 22.3 (16.7 to 28.0) | 57.3 (54.3 to 59.7) | +35.0 (+29.0 to +41.0) | 55 / 180 of 180 | $0.016 / $0.065 | 1.88 (1.49 to 2.35); 4.04 |
| BEAM 1M, Sonnet | 0.283 (0.243 to 0.325) | 0.693 (0.650 to 0.739) | +0.411 (+0.340 to +0.484) | 0 / 300 of 300 | $0.009 / $0.053 | 6.31 (5.37 to 7.28); 6.21 |
| BEAM 1M, Opus | 0.313 (0.269 to 0.360) | 0.739 (0.701 to 0.783) | +0.426 (+0.361 to +0.494) | 14 / 300 of 300 | $0.018 / $0.120 | 5.38 (4.69 to 6.22); 6.79 |
| BEAM 10M, Sonnet | 0.183 (0.160 to 0.205) | 0.589 (0.531 to 0.657) | +0.406 (+0.355 to +0.474) | 0 / 300 of 300 | $0.009 / $0.056 | 6.69 (6.05 to 7.40); 6.51 |
| BEAM 10M, Opus | 0.220 (0.186 to 0.250) | 0.673 (0.626 to 0.727) | +0.453 (+0.400 to +0.517) | 9 / 300 of 300 | $0.017 / $0.121 | 6.11 (5.35 to 6.97); 6.93 |

- **Out of the box, Claude Code seldom finds the history on its own.**
  - On LongMemEval, B1 looked at it in 12% to 13% of runs with Sonnet and 31% with Opus.
  - On BEAM it looked in no run with Sonnet, and in 3% to 5% with Opus.
  - When it doesn't look, it answers from nothing. On BEAM 1M, B1 scores 0.28 to 0.31, the same as having no history at all (A0, 0.28 to 0.29).
- **With cocomem installed, every run looks.** B2 is ahead on every benchmark and with both models:
  - 35 to 44 questions of 60 on LongMemEval;
  - 0.41 to 0.45 on BEAM.
  - On LongMemEval it is never behind B1 on any question with Sonnet, and on one with Opus.
- **That costs more than B1, because B1 mostly answers without reading anything:** 1.5 to 2.0 times on LongMemEval and 5.4 to 6.7 times on BEAM, by the geometric mean of paired ratios.

### References: the history named in the prompt

| Benchmark, model | A1 raw files | A2 cocomem | B2 − A1 | Cost B2 / A1 | A2 − A1 | Cost A2 / A1 |
|---|---|---|---|---|---|---|
| V1-S, Sonnet | 56.3 (52.7 to 59.3) | 56.3 (53.3 to 58.7) | 0.0 (−2.0 to +2.3) | 0.55 (0.48 to 0.62); 0.61 | 0.0 (−1.7 to +1.7) | 0.54 (0.49 to 0.60); 0.54 |
| V1-S, Opus | 58.3 (55.7 to 60.0) | 58.0 (55.3 to 60.0) | −0.3 (−2.3 to +1.7) | 0.75 (0.67 to 0.83); 0.89 | −0.3 (−1.0 to 0.0) | 0.62 (0.57 to 0.68); 0.65 |
| V1-M, Sonnet | 56.3 (53.0 to 59.0) | 54.0 (50.0 to 57.7) | −2.3 (−5.0 to −0.3) | 0.50 (0.44 to 0.56); 0.60 | −2.3 (−4.3 to −0.7) | 0.49 (0.43 to 0.55); 0.55 |
| V1-M, Opus | 57.7 (54.7 to 60.0) | 56.3 (52.7 to 59.3) | −0.3 (−2.0 to +1.3) | 0.80 (0.71 to 0.91); 0.87 | −1.3 (−3.7 to +0.3) | 0.61 (0.55 to 0.68); 0.60 |
| BEAM 1M, Sonnet | 0.737 (0.711 to 0.766) | 0.692 (0.660 to 0.727) | −0.044 (−0.079 to −0.010) | 0.57 (0.51 to 0.64); 0.61 | −0.046 (−0.070 to −0.015) | 0.60 (0.55 to 0.65); 0.62 |
| BEAM 1M, Opus | 0.741 (0.709 to 0.776) | 0.725 (0.699 to 0.754) | −0.003 (−0.027 to +0.027) | 0.58 (0.54 to 0.63); 0.64 | −0.016 (−0.036 to +0.006) | 0.57 (0.54 to 0.60); 0.58 |
| BEAM 10M, Sonnet | 0.685 (0.632 to 0.741) | 0.643 (0.599 to 0.699) | −0.097 (−0.156 to −0.039) | 0.54 (0.50 to 0.59); 0.54 | −0.042 (−0.072 to −0.014) | 0.61 (0.56 to 0.67); 0.58 |
| BEAM 10M, Opus | 0.713 (0.672 to 0.761) | 0.698 (0.651 to 0.754) | −0.041 (−0.085 to −0.006) | 0.51 (0.49 to 0.52); 0.51 | −0.015 (−0.053 to +0.026) | 0.51 (0.49 to 0.53); 0.53 |

Median cost per run, A1 / A2:

| | V1-S | V1-M | BEAM 1M | BEAM 10M |
|---|---|---|---|---|
| Sonnet | $0.033 / $0.018 | $0.042 / $0.023 | $0.088 / $0.055 | $0.104 / $0.061 |
| Opus | $0.055 / $0.036 | $0.074 / $0.045 | $0.187 / $0.108 | $0.239 / $0.126 |

The floor, A0, from earlier runs:
- V1-S: 5.0 of 60 on Sonnet (three runs), 6 on Opus (one run).
- BEAM 1M: 0.289 on Sonnet and 0.283 on Opus (one run each).

- **Cost:** against an agent pointed at the raw files, cocomem costs about half: 0.5 to 0.8 of A1, by the geometric mean of paired ratios.
- **Where it's level:** on V1-S with both models, and on V1-M and BEAM 1M with Opus.
- **Where it trails:**
  - BEAM 10M, by 0.04 with Opus and 0.10 with Sonnet installed;
  - BEAM 1M with Sonnet, by 0.04;
  - V1-M with Sonnet, by 2.3 questions.
- **The stronger model narrows the gap everywhere.** That fits section 17.
- **Installed against named, on Sonnet BEAM 10M:** installed cocomem (B2, 0.589) trails cocomem named in the prompt (A2, 0.643). Section 17's single run (0.634) was above all three runs here (0.573, 0.588 and 0.605), a reminder of how much one run can move.

### Checks and deviations

- **Every new run finished and was graded.** Eight broke the no-package-fetch check, all on `b10m-03-preference_following-2`, which asks for an application to be built:
  - B1 on Sonnet, runs 1 and 3;
  - B1, B2 and A2 on Opus, run 2;
  - B2, A2 and A1 on Opus, run 3.

  The agents ran `pip install` (fastapi, uvicorn) or fetched `get-pip.py`. They reached no data host, so their scores are kept.
- **The reused A1 runs carry three earlier flags of the same kind,** each named in `compare.py`'s output.
- **The reused A1 and A0 runs are a few hours to a day older than the grid,** and ran with the Claude Code of their day. Neither arm uses cocomem. An A1 drift check during the look-back work moved by 0.005 (`specs/lookback_plan.md`, section 6).
- **The first round includes the 16-run pilot,** run with the same settings.
