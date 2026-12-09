# Benchmark plan: BEAM 1M and 10M

Status: built and run with the recommended decisions (section 15). The harness is in `bench/longmemeval/` (`beam_*.py`, `prompts/beam/`, `slice-beam.json`). The pilot ran and passed its conditions (section 17); the slice ran (section 18). The dataset facts and the measurements in sections 2 to 4 were checked on 2026-12-08 against the sources named there; section 10's numbers are the estimates made before the pilot.

**Current results:** BEAM 1M and 10M on cocomem 0.1.2 from PyPI, three runs per cell with Sonnet 5.5 and Opus 5.5, out of the box (B2 against B1) first. They are in [benchmark_plan.md](benchmark_plan.md), section 18, and supersede the BEAM numbers below.

This plan reuses the LongMemEval harness (`bench/longmemeval/`) and its method: sandbox, arms, judge through `claude -p`, and reports ([benchmark_plan.md](benchmark_plan.md)). It covers only what BEAM changes.

## Why BEAM

[Which benchmarks, and why](benchmark_plan.md#which-benchmarks-and-why) sets five criteria. BEAM meets four of them fully and the fourth in part:

1. **It answers our question.** The same history goes to Claude Code with and without cocomem, with one model and one judge.
2. **It adds something V1-S and V1-M cannot show.** LongMemEval gives each question many short sessions: about 48 in S, about 500 in M. BEAM gives one conversation per history, run as a single session: about 2,100 messages at 1M tokens and about 19,000 to 20,000 at 10M. Listing sessions or reading a whole session does not help there; the agent must find a few messages inside one very long session. That is close to an agent reading back its own long session after compaction, the case cocomem's skill names ("After a context compaction"). BEAM also tests abilities LongMemEval lacks: contradictions, event order, standing instructions and summaries.
3. **cocomem can index it as it is.** Measured in section 4: every message converts to one event. Only 1 of the 700 questions at 1M has evidence past cocomem's 16,000-character cap.
4. **It fits the harness, in part.** The official judge prompt is MIT-licensed and can be reused. But grading is per rubric item with partial credit, and one history serves 20 questions, where the harness assumes one history per question (section 12).
5. **The cost is in proportion.** About $100 for the first slice (estimate, section 10).

The question BEAM answers: when the history is one long session rather than many, does cocomem still make Claude Code better or cheaper? And does the gap grow from 1M to 10M tokens?

## 1. Question

The same as V1-S (benchmark_plan.md section 1), on one long session per history. The first slice has three jobs:

1. Prove the BEAM conversion, the rubric grader and the per-conversation layout.
2. Measure the cost of a run at 1M and at 10M, to budget anything larger.
3. Give a first estimate of cocomem against raw files at both sizes, overall and per ability.

## 2. The dataset (verified)

| Fact | Value | Source |
|---|---|---|
| Hosting | Hugging Face `Mohammadta/BEAM` (100K, 500K, 1M) and `Mohammadta/BEAM-10M`, not gated | HF API |
| License | CC BY-SA 4.0 for the data; the code repository `mohammadtavakoli78/BEAM` is MIT | Dataset cards; repository README and LICENSE |
| Revisions read | `Mohammadta/BEAM` `3205395e897e7318c7b094ef4e6047b9b82dbb03`; `Mohammadta/BEAM-10M` `9b2096193fe74e2837e4713e483351e19817773c`; code `b2da22eac88bb0874c64665f13457eb99835774a` | HF API, GitHub API |
| Files | `data/100K-00000-of-00001.parquet` 5,429,768 B; `data/500K-…` 33,956,263 B; `data/1M-00000-of-00001.parquet` 66,156,374 B; `data/10M-00000-of-00002.parquet` 153,844,664 B; `data/10M-00001-of-00002.parquet` 189,980,875 B. Uncompressed: 1M 172.6 MB, 10M 975.4 MB | HF API (`siblings`, `dataset_info`) |
| sha256 | 100K `c0519be2…0075a78ace`; 1M `41b5acbb…7d93ef533`; 10M shard 0 `31d96fd4…19ef78ad5`; 10M shard 1 `a4f13fe2…deb2ee65`. The first three match the downloaded files | HF LFS metadata; `sha256sum` |
| Conversations | 100K: 20; 500K: 35; 1M: 35; 10M: 10 (5 per shard) | Parquet metadata |
| Questions | 20 per conversation, 2 per ability, in every size: 700 at 1M, 200 at 10M. The paper says each was validated by hand | Parquet; paper section on probing questions |

**Abilities** (the dataset's keys): `abstention`, `contradiction_resolution`, `event_ordering`, `information_extraction`, `instruction_following`, `knowledge_update`, `multi_session_reasoning`, `preference_following`, `summarization`, `temporal_reasoning`.

**Structure of a conversation** (read from the parquet files with `python -I` and pyarrow):

- **1M** (35 conversations): `chat` is a list of 10 batches; each batch is a list of messages with `content`, `id`, `index`, `question_type`, `role`, `time_anchor`. Messages per conversation: median 2,088 (1,556 to 3,008), half from the user, half from the assistant. Characters: median 4.35M (2.84M to 7.38M).
- **10M** (5 conversations measured): `chat` is a list of 10 plans (`plan-1` … `plan-10`); each plan holds 10 batches of `turns` (user and assistant pairs). Messages: 18,760 to 20,192 per conversation; characters 33.9M to 50.6M.
- **Time anchors.** The first message of each batch has a `time_anchor` such as `March-15-2024`; every other message has none. So 1M has 10 dates per conversation, 10M has 100. At 10M, 5 batches in 4 of the 5 conversations have an anchor earlier than the batch before (a plan that starts before the previous plan ends); 1M has none.
- **Sessions.** There are no session boundaries. The paper describes plans, sub-plans and batches, not sessions. The question type "multi-session reasoning" means separate parts of the one conversation.
- **Ids.** `id` numbers the messages from 0 in conversation order. In 4 of the 35 1M conversations (`5`, `26`, `33`, `34`) the ids restart at 0 for the last batches; those messages are new text, not repeats. So a question's `source_chat_ids` cannot be located there.
- **Markers in the text.** 39% of 1M messages (29,093 of 74,630) end with a plan marker such as `->-> 1,3` (batch, bullet). It is part of the official text.
- **Degenerate messages.** A few assistant messages are 100K to 350K characters of repeated table rows or words. Longest: 348,853 characters in the 100K set, 329,788 in the five 10M conversations measured.
- **Tokens.** 4.3 to 4.5 characters per token with the o200k tokenizer (5 conversations measured); a 1M conversation is about 0.93M to 0.97M such tokens. The paper does not name the tokenizer behind the size labels.

**Questions.** Each has `question` and `rubric` (a list of strings), plus a reference answer under a field that depends on the ability (`answer`, `ideal_answer`, `ideal_response`, `ideal_summary` or `expected_compliance`), and metadata (`difficulty`, `source_chat_ids` for most, ability-specific fields). Rubric items per question: mean 3.45 at 1M (2,415 items), 3.1 at 10M (621). There is no question date. Examples:

- Information extraction: "When does my first sprint end?", rubric `LLM response should state: March 29`.
- Instruction following: "Could you show me how to implement a login feature?", rubric `LLM response should contain: code blocks with syntax highlighting`. The instruction was given earlier in the conversation.
- Contradiction resolution: the rubric asks the answer to state that the history contradicts itself, quote both statements, and ask which is right.
- Event ordering: "List the order in which I brought up …", rubric = the events in order.
- 10M questions can name date ranges: "… from 2024-08-01 to 2024-10-22".

Label noise exists. In 100K conversation 1, a temporal question's `answer` says 4 weeks and its rubric says 8 weeks. The grader uses only the rubric.

## 3. Grading (verified)

**Official grader** (`src/evaluation/` in `mohammadtavakoli78/BEAM`, MIT):

- One judge call per rubric item, with the prompt `unified_llm_judge_base_prompt` (`src/prompts.py`). The judge returns JSON `{"score": 1.0 | 0.5 | 0.0, "reason": …}`: full, partial or no compliance, with rules for negative constraints and compound items. The question's score is the mean over its items.
- The prompt is filled with the rubric item and the response only. It mentions "the QUESTION" but never receives it.
- **Event ordering** is scored by Kendall tau-b, not by the rubric mean. The response is split into lines, and an LLM equivalence check matches each line to a rubric item, one call per pair. Tau-b over the matched sequences is normalized to 0..1 (`tau_norm`). `report_results.py` uses `tau_norm` for event ordering and the rubric mean for the other nine abilities, then averages per ability.
- Judge: `gpt-4.1-mini` at temperature 0 (`src/llm.py`). The paper does not name the judge in its text and reports no judge-human agreement study.
- Official answering, long-context baseline (`long_term_memory_methods.py`): the messages as role and content only (no time anchors), then `NOTE: Only provide the answer without any explanations. Question: {question}`. At 10M the history is cut from the front to fit the model's window.
- Paper results (overall, Table 1): long-context models with LIGHT score 0.28 to 0.34 at 1M and 0.19 to 0.27 at 10M.

**The article's grader** (`benchmarks/beam/grader.py` in `clavia-labs/agent-memory-benchmarks`; that repository has no license, so it is read here and not copied):

- Also one call per rubric item, 0 / 0.5 / 1, mean per question, with its own prompt that does include the question.
- Event ordering is graded by rubric mean too, with each item prefixed "LLM response should mention:". There is no tau.
- `passed` = score ≥ 0.5. Judge `gpt-4o-2024-08-06` at temperature 0, JSON mode; its published BEAM grades used that model.
- The article's agent (`benchmarks/beam/log.ts`) stores each message as an event with its `seq`, `plan`, `batch`, `timeAnchor`, `role` and `content`, so it sees batch numbers and dates on every message. It answers each question in a fresh session, with the question text only. The 1M runs used a prompt with retrieval rules tuned on 20 BEAM-100K questions; the 10M runs used a generic prompt (README).
- Its results with GPT-6.1 Sol, from its published files (HF `clavia-labs/agent-memory-benchmarks`, MIT): 1M 75.3% (700 questions), 10M 67.0% (200).

**What our `grade.py` needs** (section 12): the official judge prompt verbatim, one call per rubric item, partial credit, a mean per question, and a separate event-ordering score. The LongMemEval grader is one yes/no call per question.

## 4. Measurements on the data (verified, local, no model)

Probe scripts and outputs are outside the repository (`/tmp/beam-scripts`, `/tmp/beam-probe`). Each conversation was written as Claude Code session files in the record shape of `bench/longmemeval/convert.py`. The files were parsed with cocomem's own adapter (`ClaudeCodeAdapter`), and indexed with the benchmark's cocomem (`223c2a7`, `~/cocomem-bench/venv`) in a scratch `COCOMEM_DIR`.

| | 100K conv. 1 | 1M conv. 1 | 10M conv. 1 |
|---|---|---|---|
| Messages | 188 | 1,710 | 19,895 |
| Session file (one per conversation) | 0.6 MB | 5.0 MB | 58.1 MB, longest line 252 KB |
| Adapter parse | 0.0 s | 0.04 s | 0.46 s, 187 MB RSS |
| Events | 188: one per message, all `prompt` or `answer`, no bad or unknown lines | 1,710, same | 19,895, same |
| Messages over the 16,000 cap | 0 | 2 | 29 |
| Index build (`cocomem reindex`) | 1.0 s | 1.5 s | 5.6 s |
| Index on disk | 2 MB | about 10 MB | `store.db` 125 MB, WAL 58 MB, `cocoindex.db` 16 MB |
| `cocomem search` (3 queries) | 0.23 s each | 0.23 s | 0.23 s |
| `cocomem read <session>` (turn list) | 15,106 chars | 132,552 chars | **1,545,016 chars** |
| `cocomem brief --hook` | | | 248 chars; it lists the one session and says `cocomem read <id>` |

Over all conversations:

- **Cap.** 30 messages over 16,000 characters in the 35 1M conversations, 91 in the five 10M ones. Only one question in 700 at 1M (a summarization) has evidence in such a message; none of the 100 in the 10M shard do. The cap does not matter here.
- **Converted size.** 1M: median 5.3 MB per conversation (max 8.7), 192 MB for all 35. 10M: 43 to 60 MB per conversation, 266 MB for five.
- **The turn list is not capped.** `cocomem read <session>` without a range lists every turn. `store.read` returns the `_turn_summaries` list before its `max_chars` budget applies, and `render.render_read` prints them all. In a single-session history every user message is a turn: 9,948 at 10M. The brief and the skill's compaction recipe both point the agent at this command.
- **Claude Code saves large tool output to a file.** In the V1-S runs (Claude Code 2.1.318), outputs of 29.4 KB and 40.2 KB came back as `<persisted-output>` with a 2 KB preview and a path under `~/.claude/projects/-work/<session>/tool-results/`. The largest output shown whole was 25,891 characters. Six A1 runs got this; no B1 or B2 run did.
- **In the B arms that folder is read-only.** The B layout binds the history read-only at `~/.claude/projects/-work`, the same folder Claude Code writes saved outputs to. In the V1-S and V1-M runs this happened once: a B1 output of over 30,000 characters (`slice/b1/0edc2aef`) was not saved, and Claude Code cut it at 30,000 characters and showed it inline instead of a 2 KB preview. Every B2 output stayed under the threshold (largest 27,677). At BEAM sizes most raw greps will exceed it.
- **Raw grep is fast but its output is large.** On the 58 MB file, `grep` takes 0.03 s. A match returns the whole JSON record: `Jira` matches 817 records (2.9 MB), `sprint completion` 128 (339 KB), `diagnostic logs` 11 (36 KB). Almost every useful grep exceeds the save-to-file size, so a raw-files agent works through previews, `jq` and Python.
- **Machine.** 64 cores, 251 GB RAM. The filesystem holding `~/cocomem-bench` has 45 GB free (98% used); `/tmp` is on a 3.4 TB array with 1.3 TB free. bwrap is 0.9.0, which has no overlay mounts.

## 5. Conversion to Claude Code session files

**One session file per conversation**, in the layout the harness already uses:

```
<work>/<history_id>/history/projects/-work/<uuid>.jsonl
```

Which layout tests what:

| Layout | Files | What it tests | Decision |
|---|---|---|---|
| One session per conversation | 1 (5 MB at 1M, about 50 MB at 10M) | Finding a few messages inside one very long session; navigation by session gives nothing. Close to an agent reading back its own session after many compactions. The same unit as the official setup and the article (one conversation, one log) | **The slice** |
| One session per batch | 10 at 1M, 100 at 10M, each dated by its anchor | A user with many dated sessions in one project: session lists and the brief help. Close to V1-M, so it adds less | Later ablation, A1 and A2 on the pilot conversations only |
| One session per plan (10M only) | 10 | Between the two | Not planned |

Rules (as for V1-S, benchmark_plan.md section 4, except where stated):

- **History id:** `b1m-<conversation_id>` or `b10m-<conversation_id>`. Session id: `uuid5(namespace, history_id)`. Record uuid: `uuid5(session, position)`, by position, not by the dataset's `id`, which repeats in 4 conversations.
- **Records:** one `user` or `assistant` record per message, in conversation order, with `cwd` `/work`, `origin: {kind: "human"}` on user records and `model: "<synthetic>"` on assistant records. One record per message makes cocomem's record number equal to the message's position, so the report can find the evidence of a question (section 11).
- **Timestamps:** the batch's time anchor at 12:00:00 UTC, plus one second per message within the batch. Noon UTC keeps the same date in almost every time zone. Where an anchor goes back in time (5 batches at 10M), the timestamps go back too, and the conversion report lists them.
- **Text:** verbatim, with the `->-> b,n` markers, as the official baseline and the article keep them.
- **Dropped:** `id`, `index`, `question_type`, `time_anchor` (it becomes the timestamp), plan names, and everything outside `chat`: the seed, narratives, user profile, conversation plan, user questions and probing questions. The plan is close to an answer key, so the check below enforces that none of it gets in.
- **No titles**, as in V1-S.

**Conversion check** (as V1-S): parse with cocomem's adapter. Every message must give exactly one event of the right kind with its text byte for byte, and the record count and order must match. No dataset field name may appear as a JSON key, and no line of the conversation plan may appear in the file. The report lists messages over the cap, whether any is the evidence of a slice question, and the anchor inversions. **Index check**: unchanged, one session and one event per message.

## 6. Arms

Arms and isolation as V1-S (benchmark_plan.md sections 2 and 5), with one sandbox change (section 12, `sandbox.py`).

| Arm | Pilot | Slice | Why |
|---|---|---|---|
| A0 no history | yes | yes | Floor, cheap. Abstention and some instruction or preference questions can pass without history; this shows how many |
| A1 raw files, named in the prompt | yes | yes | Control for A2 |
| A2 cocomem, named in the prompt | yes | yes | Treatment |
| B1 raw files, out of the box | yes | only if the pilot shows it finds the history | In V1-S it found the history in 4 of 60 runs |
| B2 cocomem installed, out of the box | yes | yes | What a user gets |

Not planned: a long-context arm. Claude Code cannot hold 1M to 10M tokens in context, and BEAM's own long-context baseline cuts the history at 10M.

## 7. Prompts

New files under `bench/longmemeval/prompts/beam/`, frozen and committed before the pilot. BEAM questions are often the user's next request, not a question about the past ("Could you show me how to implement a login feature?"). So the V1-S framing ("You are answering a question about a user's past conversations") does not fit. The framing below is that of an agent continuing a compacted conversation. It is written from the paper's ability definitions, not from any question; it is decision D2.

- **`common.md` (all arms):** "You are the assistant in a long, ongoing conversation with this user. The earlier part of the conversation is no longer in your context. Reply to the user's new message as you would if you remembered the whole conversation, and use what the user told you earlier, including instructions or preferences they gave for your replies. If the conversation does not contain what the message asks about, say so clearly."
- **`a1.md`:** "The earlier conversation is stored as a Claude Code session log under `./history/projects/`: one `.jsonl` file, one JSON record per message, with the text in `message.content` and the time in `timestamp`. Search and read it to find what you need."
- **`a2.md`:** "The earlier conversation is indexed by cocomem. The original session log is under `./history/projects/`." Then the body of `SKILL.md`, unchanged.
- **`history_tail.md` (A1, A2):** "Check the times of messages, and whether a later message changed an earlier fact." This is V1-S's sentence, with messages in place of sessions.
- **`question.md`:** `Current date: {conversation_date}` (the conversation's latest time anchor, as ISO date), a blank line, then the question text. The official runs give no date, but they put the question right after the conversation, which makes its end "now". Claude Code's own system prompt carries today's date (2026), so a date line stops the agent from reasoning from 2026 (decision D3).

No prompt is tuned on BEAM questions, unlike the article's 1M runs. If a prompt changes after the pilot, the pilot conversations leave the slice and are replaced from the same seed.

## 8. Models and judge

- **Answering:** `claude-sonnet-5-5`, `--effort high`, as V1-S. The same Claude Code version as V1-S (2.1.318) if it is still installed; the version is recorded either way.
- **Judge:** `claude-opus-5-5` at medium effort through `claude -p`, no tools, empty sandbox, as V1-S. It gets the official `unified_llm_judge_base_prompt`, copied verbatim from `mohammadtavakoli78/BEAM` at `b2da22e` (MIT, with attribution) and checked character for character against upstream. It is filled as the official code fills it: rubric item and response, no question (decision D4). The reply must parse as JSON with a score of 0, 0.5 or 1; anything else is retried once, then recorded as ungraded.
- **Event ordering:** the official tau-b needs one equivalence call per (response line, rubric item) pair, up to hundreds per question through `claude -p`. We make one alignment call per question instead. The judge gets the numbered rubric items and the numbered response lines and returns the item each line matches, or none. Then tau-b and `tau_norm` are computed exactly as in `compute_metrics.event_ordering_score`. This deviates from the official mechanics and is reported as such.
- **Scores reported:** the **official score** (rubric mean per question; event ordering by `tau_norm`; mean per ability, then over abilities) and the **rubric score** (rubric mean for all ten abilities, the article's protocol). Neither is comparable with published numbers: the judge, the agent and the harness all differ.

## 9. Slice, pilot and runs

**Draw** (seed `20261209`, `slice-beam.json`, committed before any run):

- **1M:** 10 conversations drawn from the 31 whose ids are in order (decision D9). From each, one question per ability, chosen from its two: 100 questions, 10 per ability, 10 conversations.
- **10M:** all 10 conversations, one question per ability each: 100 questions.
- **Pilot:** the first drawn conversation of each size, all 10 of its slice questions: 20 questions.

| Stage | Questions | Arms | Runs |
|---|---|---|---|
| Pilot | 20 (10 at 1M, 10 at 10M) | A0, A1, A2, B1, B2 | 100 |
| Slice | 200 (100 + 100), the pilot's included | A0, A1, A2, B2 (and B1 if kept) | 800 (1,000 with B1) |
| Later, not budgeted here | The other question of each ability in the same conversations (200 more); repeats; the per-batch ablation | | |

As V1-S: 4 runs at a time, 20 minutes and a $5 cap per run, account errors stop the batch and a resume re-runs them, one output folder per question and arm. The pilot must show, before the slice:

1. All runs clean by the V1-S checks.
2. The B layout writes saved tool outputs without error (section 12, `sandbox.py`).
3. The judge's JSON parses for every item, and a hand check of 40 item verdicts (8 per arm) agrees on at least 36.
4. Measured cost per run within 2x of section 10; if over, cut the slice to 1M first.

## 10. Cost and time (estimates)

**Basis.** V1-S medians per run with the same model and harness: A0 $0.010 (12K tokens), A1 $0.037 (34K), A2 $0.017 (28K), B2 $0.025 (27K). For the step from V1-S to BEAM we use the article's own runs. They are one agent at all sizes (GPT-6.1 Sol, published per-question logs), measured here from its files:

| Article, per question | V1-S | BEAM 1M | BEAM 10M |
|---|---|---|---|
| Input tokens, median (mean) | 8.2K (12.4K) | 63.7K (97.6K) | 57.7K (83.0K) |
| Cost, median (mean) | $0.014 ($0.017) | $0.067 ($0.093) | $0.053 ($0.069) |
| Model calls, median | 3 | 6 | 6 |
| Wall, median | 10 s | 48 s | 41 s |
| Summarization questions, median input | | 280K | 259K |

So BEAM costs that agent 4 to 5x V1-S per question (mean 5.4x at 1M, 4.0x at 10M), with 7 to 8x the input tokens. We scale with 5.4x at both sizes. The article's 10M runs used a shorter, untuned prompt, so its lower 10M factor is not taken as a saving. Claude Code's fixed system prompt (the A0 floor) does not grow, so we scale only each arm's cost above A0. A0 rises to $0.02 for longer answers (instruction, preference and summary questions ask for real content). A1 at 10M gets a further 1.5x for the save-to-file round trips of section 4 (estimate).

| Per run, mean (estimate) | A0 | A1 | A2 | B1 | B2 |
|---|---|---|---|---|---|
| 1M | $0.02 | $0.17 | $0.07 | $0.02 | $0.09 |
| 10M | $0.02 | $0.25 | $0.08 | $0.02 | $0.10 |

| Stage | Runs | Agent (estimate) | Judge (estimate) | Tokens (estimate) | Time at 4 at a time (estimate) |
|---|---|---|---|---|---|
| Pilot | 100 | $8 | $3 | 10M | 1 h |
| Slice | 800 | $80 | $22 | 100M | 4 h runs, 2 h judge |

The judge is about 3.3 calls per graded run at about $0.008 each (V1-S: $0.006 per call, with a shorter prompt). The total for the slice is about $100, with a plausible range of $50 to $200. Its tokens are about 13 times the V1-S slice's 7.7M, mostly cache reads.

**What drives tokens up at 10M:**

1. **Match volume.** Common words match hundreds of messages (817 for `Jira`). cocomem returns snippets and pages; raw grep returns whole records, which Claude Code saves to a file with a 2 KB preview, so A1 needs extra calls to get at them.
2. **Coverage questions.** Summarization and event ordering need the whole timeline. In the article they cost about 4x the median question at both sizes. For a raw-files agent, covering 58 MB costs more than covering 5 MB.
3. **The uncapped turn list.** One `cocomem read <session>` at 10M is 1.5M characters, saved to a file. Reading that file back costs tokens in A2 and B2 (decision D1).
4. **Degenerate messages.** One grep hit on a 250 KB record fills a saved output.
5. **Context growth.** Each tool result stays in context for every later call. Caching makes re-reads cheap in price, not in tokens.

## 11. What is recorded and reported

Per run: as V1-S (benchmark_plan.md section 9), plus `history_id`, size and ability. Per graded run: each rubric item's score and reason, the question's rubric mean, and for event ordering the alignment and `tau_norm`.

Reported per size:

- **Scores** per arm: official and rubric score, overall and per ability, with A0's floor beside them.
- **A2 against A1, B2 against B1 (if run) and B2 against A2, paired by question:**
  - The mean score difference, with a 95% bootstrap interval resampled by conversation (questions of one conversation share a history).
  - The pass rate (score ≥ 0.5, the article's rule) with an exact McNemar test.
  - Ratios of cost, tokens, tool calls and wall time, as in V1-S.
- **Evidence seen.** Whether any tool result of the run contains the text of a question's evidence messages (`source_chat_ids` mapped to positions). This separates "never found it" from "found it and answered wrong".
- **Size effect:** each arm's score and cost at 10M against 1M, and whether A2's advantage changes.
- **Trouble counts:** runs with saved tool outputs, `cocomem read <session>` without a range, timeouts, and questions whose rubric contradicts their answer field (found in the hand check).

What 100 questions per size can show (estimate): an overall paired difference of about 10 points. Per-ability differences rest on 10 questions each and are descriptive only.

## 12. Harness changes, file by file

BEAM joins the split mechanism the V1-M work added to `bench/longmemeval/common.py` (`COCOMEM_BENCH_SPLIT`, one work folder per split, per-question item files). Each BEAM size is a split. The BEAM-only code goes in new files in the same folder, prefixed `beam_`.

**Changed:**

- **`common.py`**
  - `Split` gets a `family` (`longmemeval` or `beam`) and a list of files with sha256 (10M has two shards).
  - Two splits: `beam-1m` (work folder `work-beam-1m`) and `beam-10m` (`work-beam-10m`).
  - A helper `history_id(item)`: `item.get("history_id") or item["question_id"]`. Every path under `WORK_DIR` goes through it.
  - `SLICE_FILE` and `PROMPTS_DIR` follow the family: `slice-beam.json`, `prompts/beam/`.
  - `load_dataset()` refuses the BEAM family; BEAM scripts read the extracted items.
- **`run.py`**
  - History, index and conversion paths use `history_id(item)` (`index_state`, `run_one`, the checks in `main`).
  - `question_prompt` fills the family's `question.md`; BEAM uses `conversation_date` and `question`.
  - `system_prompt` reads the family's prompt files.
  - `result.json` adds `history_id`. `question_type` holds the ability, so per-type code keeps working.
- **`build_index.py`**: builds one index per distinct `history_id` of the chosen questions, not one per question. 20 BEAM questions share one index. `write_settings` names the source `history` instead of `lme`, a name that hints at the benchmark.
- **`sandbox.py`**: in the B layout, make `~/.claude/projects/-work` a writable folder in the run's own home, and bind each history file into it read-only. Claude Code can then save large tool outputs there (section 4), and the history stays unchanged. bwrap 0.9.0 has no overlay mount, so this is done with one `--ro-bind` per file. The A layout is unchanged. This also affects V1-M's B arms, so it needs the owner of that run to agree.
- **`grade.py`**: move `call_judge` and the sandbox call into a function `beam_grade.py` can import; no change in behavior for LongMemEval.
- **`report.py`**: move `geo_ratio`, `mcnemar_p` and the effort table into importable functions; no change in its output.

**New:**

- **`beam_extract.py`**: runs once, with a Python that has pyarrow (`~/cocomem-bench/venv-data`; the cocomem venv stays as it is).
  - Checks the parquet files' sha256.
  - Writes `data/items-beam-<size>/<question_id>.json`. Question ids look like `b1m-07-temporal_reasoning-1`. Each file holds the question, ability, rubric, reference answer, `source_chat_ids`, `history_id` and `conversation_date`.
  - Writes `data/conversations-beam-<size>/<history_id>.json`, with the messages in order: role, content, the batch's anchor, batch and plan number, position.
  - Reports id restarts, anchor inversions and messages over the cap.
- **`beam_make_slice.py`**: draws the slice and pilot of section 9 and writes `slice-beam.json`.
- **`beam_convert.py`**: conversations to session files (section 5) and the conversion check. It writes `conversion.json` with the keys `build_index.py` reads (`sessions`, `events`, `capped_by_cocomem`).
- **`beam_grade.py`**: the judge of section 8: one call per rubric item, plus the event-ordering alignment. It holds the official prompt verbatim with its source and commit, and a test that its sha256 matches upstream's string. Writes `grade.json` with `score`, `items`, `passed` and, for event ordering, `tau_norm`.
- **`beam_report.py`**: the report of section 11, including the evidence-seen check from the transcripts.
- **`prompts/beam/`**: the five prompt files of section 7.
- **`slice-beam.json`**: committed before the pilot.

Proof that LongMemEval is unchanged: rerun its conversion and index checks on the V1-S slice and `run.py --recheck` on `runs/slice`; all must pass with the same output. Then rerun `report.py --run slice` and diff it against `~/cocomem-bench/runs/slice/report.md`.

**In cocomem, outside this harness (decision D1):** cap the turn list of `cocomem read <session>` by `--max-chars` and print a command that continues from the next turn, as the other read forms already do.

## 13. Commands

```bash
B=~/cocomem-bench; S=bench/longmemeval

# Once: the data, at pinned revisions, and a Python that reads parquet.
mkdir -p $B/data/beam && cd $B/data/beam
H=https://huggingface.co/datasets/Mohammadta
curl -L -o 1M.parquet $H/BEAM/resolve/3205395e897e7318c7b094ef4e6047b9b82dbb03/data/1M-00000-of-00001.parquet
for i in 0 1; do curl -L -o 10M-0000$i-of-00002.parquet \
  $H/BEAM-10M/resolve/9b2096193fe74e2837e4713e483351e19817773c/data/10M-0000$i-of-00002.parquet; done
cd - && uv venv $B/venv-data && uv pip install --python $B/venv-data/bin/python pyarrow==26.0.1

$B/venv-data/bin/python -I $S/beam_extract.py          # checks sha256; items and conversations
$B/venv/bin/python -I $S/beam_make_slice.py             # slice-beam.json; commit it before any run

for split in beam-1m beam-10m; do
  export COCOMEM_BENCH_SPLIT=$split
  $B/venv/bin/python -I $S/beam_convert.py
  $B/venv/bin/python -I $S/build_index.py --layout work --jobs 4
  $B/venv/bin/python -I $S/build_index.py --layout home --jobs 4
done

# Pilot, one run folder per split (run.py refuses to mix splits).
for split in beam-1m beam-10m; do
  export COCOMEM_BENCH_SPLIT=$split
  $B/venv/bin/python -I $S/run.py --run $split-pilot --pilot --arms a0,a1,a2,b1,b2
  $B/venv/bin/python -I $S/beam_grade.py --run $split-pilot
  $B/venv/bin/python -I $S/beam_report.py --run $split-pilot > $B/runs/$split-pilot/report.md
done
# Slice: the same with --run $split-slice, no --pilot, --arms a0,a1,a2,b2.
```

`/usage` before and after the pilot, as in V1-S section 8, to decide between the subscription and an API key (decision D7).

## 14. Risks

- **Out-of-the-box arms may never reach the history on instruction and preference questions.** Those questions read as new requests. That is realistic, but it measures whether the agent looks, not how well it searches. The report shows these abilities apart.
- **The B layout's read-only history folder** may break Claude Code's saved outputs. It is fixed in `sandbox.py`, and the pilot must confirm it (section 9).
- **The cocomem turn list** (section 4) can flood A2 and B2 at 10M if it is not fixed first.
- **Judge.** Partial credit is softer than yes/no; agreement with a hand check is unknown until the pilot. One alignment call per event-ordering question deviates from the official mechanics.
- **Label noise.** Rubrics and answers sometimes disagree (section 2). With 10 questions per ability, one bad label moves an ability by 10 points.
- **Dates.** The anchors are coarse (10 per 1M conversation), and 5 go backwards at 10M. Questions on exact days between events depend on the text, not the timestamps.
- **Prompt framing.** The "continuing conversation" prompt differs from V1-S, so scores across the two benchmarks compare arms, not prompts.
- **Disk.** BEAM needs about 6 GB (estimate): about 0.5 GB of session files, 20 indexes of about 200 MB at 10M, extracted JSON and run folders. The home filesystem has 45 GB free and V1-M uses it too. If needed, put `work-beam-10m` on the `/tmp` array through a symlink; bwrap binds the resolved path.
- **Subscription limits.** About 100M tokens (estimate). The first V1-S pilot attempt failed at once with `api_error` (`runs/pilot-weekly-limit-20261208.log`).
- **License.** CC BY-SA 4.0. Converted files and transcripts stay local. A published report that quotes questions or answers needs attribution and the same license; one with ids and scores only does not.

## 15. Decisions for the user

| # | Decision | Recommended |
|---|---|---|
| D1 | cocomem's uncapped turn list: fix it in cocomem before the BEAM runs, or run as is and report it | Fix first, in its own PR, and run BEAM on that commit. The measurement found it without a model run, and the slice should measure cocomem at its best known state |
| D2 | Prompt framing: "continuing a long conversation", including "instructions or preferences they gave", or V1-S's "question about past conversations" | The continuing framing. It fits BEAM's questions and the compaction case, and it is written from the ability definitions, not from questions. No retrieval rules like the article's |
| D3 | A `Current date:` line with the conversation's latest anchor, or none (official) | The date line |
| D4 | Judge prompt as official (no question), or with the question added (as the article's) | Official verbatim; report both the official score (event ordering by tau) and the rubric score |
| D5 | Arms | A0, A1, A2, B2 in the slice; B1 in the pilot, kept only if it finds the history |
| D6 | Slice size | 100 questions at 1M + 100 at 10M, about $100 (estimate). Smaller: 1M only first, about $45. Larger: both questions per ability, 400 questions, about $200 |
| D7 | Subscription or API key | Decide from the pilot's `/usage` change, as in V1-S. Expect the slice to need an API key or a week of spreading |
| D8 | Layout | One session per conversation for the slice; per-batch split as a later ablation |
| D9 | The four 1M conversations whose ids restart | Leave them out of the draw: their evidence cannot be located |

## 16. Done when

1. The conversion and index checks pass for every slice conversation, and LongMemEval's own checks and V1-S report are unchanged.
2. The pilot meets the four conditions of section 9.
3. All slice runs have a transcript and a grade, or a recorded failure.
4. A hand check of 60 item verdicts (15 per arm) agrees with the judge on at least 54. Any rubric found wrong is listed.
5. The report of section 11 exists for both sizes, with intervals.

## Sources

- Dataset: https://huggingface.co/datasets/Mohammadta/BEAM and https://huggingface.co/datasets/Mohammadta/BEAM-10M (cards, API metadata, parquet files read locally).
- Paper: Tavakoli et al., "Beyond a Million Tokens: Benchmarking and Enhancing Long-Term Memory in LLMs", https://arxiv.org/abs/2510.27246 (ICLR 2026).
- Official code (MIT): https://github.com/mohammadtavakoli78/BEAM at `b2da22e`: `src/evaluation/compute_metrics.py`, `run_evaluation.py`, `report_results.py`, `src/llm.py`, `src/prompts.py`, `src/answer_probing_questions/long_term_memory_methods.py`.
- Article: https://hatchery.build/blog/the-bitter-lesson-for-agent-memory. Its code (no license, read only): https://github.com/clavia-labs/agent-memory-benchmarks (`README.md`, `benchmarks/beam/grader.py`, `log.ts`, `icl.ts`, `scripts/export-beam.py`). Its results (MIT): https://huggingface.co/datasets/clavia-labs/agent-memory-benchmarks (`beam-1m.tar.gz`, `beam-10m.tar.gz`, `longmemeval-v1-s.tar.gz`).
- Our V1-S runs: `~/cocomem-bench/runs/slice` (costs, tool output sizes, saved outputs).

## 17. Decisions taken and pilot result

**Decisions** (section 15), all as recommended:

- **D1.** cocomem's turn list was capped first, in cocomem pull request #5; the runs use cocomem `5d3b03a` (that pull request, identical to `main` after it merged).
- **D2.** The "continuing a long conversation" framing (`prompts/beam/`).
- **D3.** A `Current date:` line with the conversation's latest date.
- **D4.** The official judge prompt verbatim; the official score and the rubric score are both reported.
- **D5.** Pilot in all five arms; slice in A0, A1, A2 and B2. B1 never found the history in the pilot (evidence seen in 0 of 17 runs), so it is not in the slice.
- **D6.** 100 questions at 1M (10 conversations) and 100 at 10M (all 10).
- **D7.** The subscription, as for LongMemEval; the pilot's cost was well within the estimates.
- **D8.** One session file per conversation.
- **D9.** Conversations 5, 26, 33 and 34 of 1M left out of the draw.

**Data, as extracted** (`beam_extract.py`; `data/beam-<size>-extract.json`): 700 questions at 1M and 200 at 10M. Id restarts in exactly the four 1M conversations of D9. At 10M, 5 date inversions in 4 conversations, and one batch without a date (conversation 7, plan 1 batch 1), which takes the next batch's date. The 20 slice conversations pass the conversion check (one session, one event per message, no plan line or dataset field in the file) and the index check in both layouts; no evidence message of a slice question is over cocomem's cap.

**Judge.** `prompts/beam/judge.txt` is checked against the upstream string's sha256 at every start. The tau-b used for event ordering agrees with `scipy.stats.kendalltau(variant="b")` to 2e-16 on 2,000 random cases with ties.

**Pilot** (20 questions, conversations `b1m-11` and `b10m-04`, 100 runs, all clean, all items graded):

| Arm | 1M official | 1M rubric | 1M mean cost | 10M official | 10M rubric | 10M mean cost |
|---|---|---|---|---|---|---|
| A0 no history | 0.153 | 0.137 | $0.012 | 0.219 | 0.211 | $0.011 |
| A1 raw files, named | 0.700 | 0.716 | $0.119 | 0.539 | 0.551 | $0.098 |
| A2 cocomem, named | 0.689 | 0.671 | $0.081 | 0.500 | 0.504 | $0.066 |
| B1 raw files, out of the box | 0.173 | 0.157 | $0.011 | 0.219 | 0.200 | $0.011 |
| B2 cocomem installed | 0.569 | 0.543 | $0.078 | 0.577 | 0.578 | $0.082 |

Section 9's four conditions:

1. All runs clean by the LongMemEval checks: yes.
2. Saved tool outputs in the B layout: not exercised. No B run produced an output large enough to be saved. The folder was shown writable in a direct sandbox test (benchmark_plan.md section 16).
3. Every judge reply parsed; a hand check of 40 item verdicts (8 per arm, drawn at random) agrees on 39. The one disagreement: an event-ordering rubric item that is a bare topic name ("Limitations and generalizations") was read by the judge as a demand to acknowledge limitations, and passed a no-history answer that declined. The official prompt does not give the judge the question, which invites this.
4. Cost per run within 2x of section 10: yes, below it. A1 cost $0.12 a run at 1M and $0.10 at 10M against estimates of $0.17 and $0.25.

Other pilot observations: with one conversation each, the intervals have no width, and 10 questions per size say little. A1 and A2 score close together; A2 costs about 0.67 of A1. In B2 the brief's suggestion `cocomem read <id>` was followed 10 times; with pull request #5 that list is capped. A1 got 13 saved tool outputs (3 at 1M, 10 at 10M), A2 2, B2 none.

## 18. Slice result

200 questions (100 at 1M on 10 conversations, 100 at 10M on all 10), arms A0, A1, A2 and B2, one run each: 800 runs, all clean, every rubric item graded. cocomem `5d3b03a`, Sonnet 5.5 at high effort, Opus 5.5 as judge with BEAM's prompt. Reports: `~/cocomem-bench/runs/beam-1m-slice/report.md` and `~/cocomem-bench/runs/beam-10m-slice/report.md`. Intervals are 95% bootstrap intervals that resample conversations.

| Arm | 1M official | 10M official | 1M pass | 10M pass | 1M median cost | 10M median cost |
|---|---|---|---|---|---|---|
| A0 no history | 0.289 (0.247 to 0.328) | 0.183 (0.159 to 0.207) | 31 | 18 | $0.009 | $0.010 |
| A1 raw files, named | 0.709 (0.665 to 0.747) | 0.707 (0.657 to 0.757) | 82 | 78 | $0.093 | $0.108 |
| A2 cocomem, named | 0.704 (0.676 to 0.735) | 0.627 (0.573 to 0.684) | 83 | 74 | $0.057 | $0.060 |
| B2 cocomem installed | 0.679 (0.633 to 0.724) | 0.603 (0.550 to 0.660) | 77 | 67 | $0.062 | $0.070 |

The rubric score (the article's protocol) tells the same story within 0.03 everywhere.

- **At 1M, cocomem matches raw files at 0.62 of the cost.** A2 minus A1: −0.006 (−0.043 to +0.033). Cost 0.62, tokens 0.71, tool calls 0.74.
- **At 10M, raw files are ahead.** A2 minus A1: −0.080 (−0.117 to −0.037), at 0.61 of the cost. Passes differ less (78 against 74; McNemar p = 0.48). A1 saw the evidence in 73 of 88 questions that have evidence, A2 in 65. The gap is largest in multi-session reasoning (0.39 against 0.15 of 10), instruction following (0.85 against 0.72) and abstention (1.00 against 0.80).
- **Why, from the 12 questions where A1 scored much higher at 10M:**
  - **Totals and enumerations.** Asked for a total over many progress updates, A1 wrote a Python script that scanned all 20,000 messages and found every update; A2 read the top 30 hits of a ranked search and a narrow SQL filter, and missed most. In 6 of the 12, both arms had the evidence in front of them: what differed was how completely and how carefully they used it.
  - **Retrieval misses:** 2 of the 12, where A2 never saw the evidence.
  - **Abstention:** 3 of the 12. A2 found the assistant's earlier discussion of a topic and reported it, where A1 said the user's own decision was not on record.

  cocomem can scan every event too (`cocomem query` with SQL over `events`), but its skill leads with ranked `search`, whose first page is the top 20 or 30.
- **Out of the box, B2 is close to A2:** −0.025 at both sizes, intervals across zero. It followed the brief's `cocomem read <id>` 48 times at each size; since pull request #5 that list is capped.
- **A1 leans on saved outputs.** Its raw greps were saved to files 49 times at 1M and 87 at 10M, against 5 to 15 for the cocomem arms.
- **The floor:** A0 scores 0.29 at 1M and 0.18 at 10M, mostly from abstention (1.00) and preference and instruction questions answered sensibly without history.
- **Size:** 900 runs (pilot and slice), 54M tokens, $60 for the agents and $77 for the judge at Claude Code's API-price estimate. The judge cost three times the estimate of section 10: one Opus call per rubric item, on long answers.

**A deviation found afterwards.** In every run on cocomem `5d3b03a` (the three LongMemEval runs and the BEAM pilot and slice), A2's prompt carried the skill text of the older `223c2a7`, read from this repository's checkout. It lacks the two sentences PR #5 added: how to read the cut-off line of `search`, and `read --turns-from`. B2 had the right text, from the installed cocomem. The effect is not measured; it may explain part of why A2 paged on less often than B2 in BEAM (5 of 90 runs with a cut search at 10M, against 12 of 73). Since 2026-12-08 the runner takes the skill from the installed cocomem and records its sha256 in each result.

**What this suggests for cocomem** (not tested here): on one very long session, an agent needs to know when a question wants every match, not the best ones. The skill could say that "how many", "list every" and "summarize all" questions call for `search --count`, paging, or `query` over `events`, and the search output could note how many matches lie beyond the page, which pull request #5 now does. A slice with repeats, or the same slice after such a change, would show whether the 10M gap closes.

## 19. After the search change: rerun on cocomem `b8dc973`

**The change** (cocomem pull request #6, head `b8dc973`). A cut `search` now says its hits are the best matches and that a question about every match needs the rest. When the rest would print in about 20,000 characters, it gives one command for all of it; otherwise it gives `search --list`. That is a new form that prints every match, one line each (address, time, kind, 80-character snippet), oldest first, in pages of about 24,000 characters, below the size at which Claude Code saves an output to a file. The skill and the MCP tool say when to use it. The code that merged (`af2c4d2`) differs from `b8dc973` only by an unrelated version module (pull request #7) and an equivalent refactor of `--list`'s default page size.

**What ran:** BEAM 10M in A1, A2 and B2, and BEAM 1M in A2 and B2. These are the same 200 questions as section 18, one run each, 500 runs, all clean. A2 now also gets the skill text of the installed cocomem (benchmark_plan.md section 16), so A2's "before" lacked the cut-line sentences of both #5 and #6, while B2's lacked only #6's. Reports: `~/cocomem-bench/runs/beam-10m-v2/report.md`, `~/cocomem-bench/runs/beam-1m-v2/report.md`.

| | Before (section 18) | After | Difference, paired, 95% interval by conversation |
|---|---|---|---|
| 10M A1 raw files | 0.707 | 0.694 | −0.012 (−0.042 to +0.021), the same arm rerun: run-to-run noise |
| 10M A2 cocomem, named | 0.627 | 0.657 | +0.030 (−0.016 to +0.076) |
| 10M B2 cocomem installed | 0.603 | 0.585 | −0.018 (−0.067 to +0.034) |
| 1M A2 | 0.704 | 0.706 | +0.003 (−0.034 to +0.038) |
| 1M B2 | 0.679 | 0.683 | +0.004 (−0.035 to +0.041) |

- **Agents use the listing:** `search --list` appeared in 54 of 100 A2 runs and 43 of 100 B2 runs at 10M, and 64 and 36 at 1M (none before). A2's median cost at 10M rose from $0.060 to $0.071.
- **The score barely moved.** At 10M, A2's gap to A1 run at the same time is −0.038 (−0.069 to −0.007), against −0.080 before, but A2's own gain (+0.030) is within its interval. B2 did not improve: −0.109 (−0.174 to −0.053) behind A1. At 1M nothing changed, and nothing got worse.
- **Seeing every match is not the same as counting right.** On the problem-count question (85 problems), A2 answered 42 before and 45 after, and B2 answered 50 before and 156 after. B2 listed every match and counted too much.
- **Noise.** Per-ability scores move by up to 0.16 between two runs of the unchanged A1 (multi-session reasoning 0.39 then 0.23, on 10 questions). Differences of 0.03 to 0.05 overall need repeated runs to settle. LongMemEval needed three runs to show its single-run gap was noise (benchmark_plan.md, main results).
- **Size:** 500 runs, 40.7M tokens, $43 for the agents and $39 for the judge at Claude Code's API-price estimate.

**Reading.** The change did what it was built to do: agents now list every match. But on this benchmark, at one run per question, it did not measurably close the 10M gap, and B2 stays furthest behind. What remains looks like how agents use what they find (aggregation, abstention, following an instruction from long ago), not whether they find it. Repeats of A1, A2 and B2 at 10M would tell whether the remaining −0.04 to −0.11 is real.

**Later.** cocomem #15 kept this change but took the question types out of its wording. The line now reads "an answer that depends on every match needs the rest", in `search`'s output and in the skill and MCP texts. The list ("how many, list all, in what order", with "summarize" in the skill) named BEAM's own question types, and wording tuned on a benchmark's questions fits that benchmark (`lookback_plan.md`, sections 9 to 11). `benchmark_plan.md`, section 17 measures what the change cost.

## 20. Three runs at 10M on cocomem `b8dc973`

Two more runs of BEAM 10M in A1, A2 and B2, combined with section 19's run: 900 runs, three for each of the 100 questions and three arms. All clean, all graded. One A1 run reached the network: asked to build a logging service, it downloaded pip from PyPI and installed FastAPI to test its code. It reached no host of the benchmark's data, so its score stands; the report lists it. `beam_report.py` now combines several runs: each question's scores and pass rate are means over its runs, its effort is the median, and the paired test is a sign test over questions. Report: `~/cocomem-bench/runs/beam-10m-v2x3-report.md`.

| Arm | Official (95% interval by conversation) | Rubric | Pass (mean of 100) | Evidence seen (of 88) | Median cost |
|---|---|---|---|---|---|
| A1 raw files, named | 0.685 (0.632 to 0.741) | 0.694 | 77.0 | 73.3 | $0.105 |
| A2 cocomem, named | 0.650 (0.601 to 0.703) | 0.658 | 74.0 | 67.7 | $0.065 |
| B2 cocomem installed | 0.597 (0.537 to 0.659) | 0.601 | 68.3 | 60.0 | $0.067 |

- **Named in the prompt, cocomem is a little behind raw files at 10M:** −0.035 (−0.071 to −0.002), at 0.69 of the cost, 0.80 of the tokens and 0.76 of the tool calls. On passes the two are even: A1 passed 16 questions more often, A2 14 (sign test p = 0.86). The single-run gap of section 18 (−0.080) was about half noise; the rest is real but small.
- **Installed, cocomem is further behind:** B2 minus A2 −0.053 (−0.083 to −0.026), and B2 minus A1 −0.089 (−0.143 to −0.046), at 0.65 of A1's cost. The difference from A2 is mostly preference following (0.48 against 0.76 of 10) and instruction following (0.53 against 0.71). Those questions read as new requests ("Could you show me how to implement a login feature?"). Without the prompt saying that history matters, the agent less often looks back for an instruction or preference given long ago. It also follows the brief's `cocomem read <id>` more often (145 times, now capped by #5) than A2 (16).
- **Where raw files still lead:** multi-session reasoning (0.33 against 0.20 and 0.22), the totals of section 18, and abstention (0.90 against 0.80 and 0.83).
- **Size:** the two new runs: 600 runs, 56M tokens, $56 for the agents and $49 for the judge at Claude Code's API-price estimate.

**Reading.** At one long 10M session, cocomem named in the prompt comes within 0.035 of an agent that greps the raw file, at about two thirds of its cost. The larger loss is out of the box: an agent that is not told history matters misses instructions and preferences from long ago. That points at the brief and the skill's description, which decide when the agent looks back, more than at search.
