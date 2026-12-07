# cocomem: product shape proposal

Status: proposal for review. Nothing here is built yet.

## 1. What we build

cocomem turns the session logs that coding agents already write into a memory that any agent can search, read, and query with SQL. It runs locally, stays current while sessions run, and needs no model or API key for its base function.

The agent never has to "save a memory". The log is the memory. cocomem makes it cheap to search.

### Principles

These follow from [The Bitter Lesson for Agent Memory](https://hatchery.build/blog/the-bitter-lesson-for-agent-memory) and from what the logs on this machine look like (section 2).

1. **The log is the source of truth.** We do not extract facts or summarize at ingest. Every derived row points back to a position in a session (`session:seq`).
2. **The agent does the retrieval.** We give it search, read, and SQL, and it iterates. We do not inject top-k results into its context. The article's result is that this matches or beats specialized memory systems, and improves as models improve.
3. **Derived views are caches.** A view exists only to reduce the number of search steps. It can be rebuilt, it cites its sources, and it can be deleted without loss.
4. **Deterministic first.** The base index uses no model and no network. Embeddings and LLM summaries are separate, optional levels.
5. **Local and private.** Data leaves the machine only if the user turns on a remote model.
6. **The index follows the source.** When a session is deleted where it lives, everything derived from it is deleted too. cocomem keeps no copy.

The article names three layers. We use the same names in this document:

| Layer | Article's definition | In cocomem |
|---|---|---|
| L2 | The lossless event log | Raw transcripts, plus a normalized `events` table with pointers into them |
| L1 | Index: pointers into the log, one step away | Full-text index, per-turn and per-file tables, session digests, embeddings |
| L0 | Hot cache: ready-made answers, zero steps | Project brief, handoff, file history card |

The article proposes this hierarchy but does not build it. That is the product. CocoIndex fits because L1 and L0 are derived data that must stay consistent with a log that grows all day.

## 2. What the session logs look like

I inspected the agent data on this machine. Numbers come from throwaway scripts; where a number is from a sample, the sample is stated.

### Sources found

| Agent | Location | Storage shape | Volume here |
|---|---|---|---|
| Claude Code | `~/.claude*/projects/<cwd-slug>/<session>.jsonl`, subagents in `<session>/subagents/*.jsonl` with a `.meta.json` | Append-only JSONL | 15 profile directories, 1,097 files, 2.1 GB |
| Codex | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl` | Append-only JSONL, each line `{timestamp, ordinal, type, payload}`. Older sessions are compressed in place to `.jsonl.zst` | 296 files, 81 MB: 13 `.jsonl`, 203 `.jsonl.zst`, 80 legacy `.json` |
| Copilot Chat (VS Code) | `…/Code/User/workspaceStorage/*/chatSessions/*.jsonl` | JSONL | 112 files |
| Gemini CLI | `~/.gemini/tmp/<project>/chats/*.json` | One JSON document per session, rewritten on change | 27 files |
| opencode | `~/.local/share/opencode/opencode.db` | SQLite (`session`, `message`, `part`) | 11 sessions |
| Cursor | `…/Cursor/User/globalStorage/state.vscdb` | SQLite key-value (`composerData:*`, `bubbleId:*`) | 280 MB, 667 composers |
| Windsurf | `~/.codeium/windsurf/cascade` | Not inspected | — |

Three storage shapes matter for the engine: append-only files, whole files that are rewritten, and another application's live SQLite database.

### Findings that shape the design

1. **About 3% of the bytes are conversation.** In a sample of 150 Claude Code files, user text is 1.7% of bytes and assistant text 1.1%. Tool results are 14.7%, tool calls 5.8%, and thinking blocks 18.7% (mostly signature: 446 visible characters against 3,708 signature characters per block on average). The rest is envelope fields and harness records, of which there are more than 40 types. We must normalize to a typed event stream and index text, not envelopes.
2. **Half of the "user" messages are not from the user.** In a sample of 120 sessions: 659 typed prompts, 565 synthetic messages (task notifications, system reminders), 163 slash-command records. Typed prompts are the highest-value slice and they are small: median 2 per session, 90th percentile 13, median length 183 characters.
3. **Sessions form trees.** 595 of the 1,097 Claude Code files are subagent transcripts. Codex records `parent_thread_id`, opencode records `parent_id`.
4. **The working directory is not the project.** 262 of 281 distinct working directories are worktree paths, and only 76 of the 281 still exist. A path rule (strip the worktree suffix) reduces them to 25 roots, and `git remote` reduces those to 13 repositories. Three repositories hold 427 of 502 main sessions. Codex stores `git.repository_url` in the session header; Claude Code stores only `cwd` and `gitBranch`. So we must resolve project identity when we first see a session, and keep it, because the worktree will be gone later.
5. **Full-text indexing of everything is nearly free.** A prototype over all 2.1 GB of Claude Code sessions (plain Python and SQLite, no CocoIndex):
   - 580K records become 256K events and 297 MB of text, with tool input and output capped at 4,000 characters each.
   - Parse and insert: 11.5 s, single thread. JSON parsing runs at 246 MB/s.
   - FTS5 index (`unicode61`): 111 MB, built in 5 s. Table plus index is 484 MB.
   - Queries: 2–9 ms for selective terms; 285 ms for a term with 100K matches.
   - The trigram tokenizer costs 7 times more (756 MB, 42 s). It should not be the default.
6. **Embedding everything is not free.** 297 MB of text is roughly 75M tokens. The prose subset (prompts and assistant text) is 43 MB, about one seventh.
7. **Live load is small, and so are the files.** 5 files changed in the last hour and 82 in the last week. Per Claude Code file:

   | | Median | 90th pct. | 99th pct. | Maximum |
   |---|---|---|---|---|
   | Size | 0.8 MB | 4.8 MB | 14.7 MB | 52 MB |
   | Records (lines) | 181 | 1,474 | 4,517 | 6,164 |
   | Event rows to index | 120 | 721 | 2,186 | 3,019 |

   Main sessions are larger than subagent transcripts: median 686 records against 82. A record is 1.7 KB at the median and 4.5 MB at the largest.
8. **Formats change often.** The 120-session sample contains 29 Claude Code versions. Adapters must tolerate unknown record types and report them.

Much useful structure needs no model. 75% of tool calls in the sample are `Bash`, and `Edit`, `Write` and `Read` carry file paths. Claude Code also writes `ai-title`, `custom-title` and `pr-link` records, so titles and pull-request links come for free.

## 3. User flow

### Install and set up

```
$ uv tool install cocomem
$ cocomem init

Found agent sessions on this machine:
  [x] Claude Code    15 profiles (~/.claude, ~/.claude-*)    1,097 sessions   2.1 GB
  [x] Codex          ~/.codex/sessions                         296 sessions    81 MB
  [x] Copilot Chat   VS Code workspace storage                 112 sessions
  [x] Gemini CLI     ~/.gemini/tmp                              27 sessions
  [x] opencode       ~/.local/share/opencode/opencode.db        11 sessions
  [ ] Cursor         state.vscdb (experimental)                667 sessions

Semantic search (embeddings)?                 (•) off   ( ) local model   ( ) API
Session summaries (LLM)?                      (•) off   ( ) on
Set up agents:   [x] Claude Code (skill + hooks)   [x] Codex (AGENTS.md + MCP)
Run in the background at login?               [Y/n]

Indexed 1,543 sessions.
Try:  cocomem search "merge queue"
```

- Discovery checks the known locations for each agent, including multiple Claude Code profile directories. All found sources are selected by default.
- The base level needs no model, so `init` ends with a working search. A full build of every Claude Code session here, through CocoIndex, took 25 s (section 7, item 7).
- `init` and `doctor` show each agent's own retention setting, because that setting decides how far back the memory goes (section 5).
- `init` is safe to run again. It also works without a terminal, taking the defaults.

### Day to day

The user does nothing. A background daemon watches the selected folders and keeps the index current. Agents query it through the CLI or MCP.

### Commands

```
cocomem search <query> [--project P | --all] [--kind …] [--since 7d] [--session S] [--file PATH] [-n 10] [--json]
cocomem read <session>[:seq] [--around N | --turn T | --from A --to B] [--kind …] [--raw]
cocomem sessions [--project P | --all] [--since …] [--branch B] [--file PATH] [--agent A]
cocomem query "<SQL>"            read-only SQL over the tables in section 5
cocomem describe                 schema, column descriptions, example queries
cocomem brief [--project P]      the project brief (section 5, L0)

cocomem status | doctor
cocomem sources list | add | remove
cocomem exclude <session | project | path>      stop indexing it and drop its derived rows; the source is not touched
cocomem install <agent>          skill, hooks, MCP entry for one agent
cocomem mcp                      MCP server on stdio
cocomem daemon start | stop | status | install | uninstall
```

### Settings

One settings file and one store per user, under `~/.cocomem/`. This differs from cocoindex-code, which keeps a store per project. Sessions belong to the user, and questions often cross projects, so the project is a query filter and not a separate index.

## 4. Agent interface

### Tools

The CLI and the MCP server expose the same six operations. The first five match the tools the article evaluated: `sessions_search`, `sessions_read`, `sessions_list` and `sessions_query`, plus `describe` from its single-session setup.

| Operation | Input | Output |
|---|---|---|
| `search` | Query text; filters for project, kind, time, session, file | Ranked snippets. Each has an address `session:seq`, kind, time, project, and session title |
| `read` | An address or a range | The verbatim events in that window. `--raw` returns the original record, without the size cap |
| `sessions` | Filters for project, time, branch, file, agent | One line per session: title, time span, branch, pull request, counts |
| `query` | A SQL `SELECT` | Rows. Read-only connection, time limit, row limit |
| `describe` | — | Tables, columns, and example queries |
| `brief` | Project (default: the current one) | The project brief |

Design choices:

- **Default scope is the current project**, resolved from the working directory. `--all` widens it.
- **Every hit carries enough to decide whether to open it**: kind, session title, time. The article calls this information scent and reports that agents give up early without it.
- **Addresses are stable.** `seq` is the record's position in the log, so an address stays valid as the session grows. Views and agent notes can cite it.
- **The current session is indexed too.** After context compaction, the agent can read its own earlier turns verbatim.
- **Output is compact text by default.** `--json` is for programs.

Example:

```
$ cocomem search "merge queue kicked PR" --since 30d
3f9a1c:212  answer       Nov 28  cocoindex  "Fix flaky target sweep test"
            …the merge queue removed the PR because the merge-group run hit the same…
3f9a1c:198  tool_result  Nov 28  cocoindex  (gh run view)
            …X ci-gate  merge_group  failed in 4m12s…
a07e55:31   prompt       Nov 12  cocoindex-code  "Move CI to merge queue"
            …set up the merge queue for this repo and make ci-gate the only required…

$ cocomem read 3f9a1c:212 --around 5
$ cocomem query "select path, count(*) n from file_touches where op='edit' and session_id like '3f9a1c%' group by 1 order by n desc"
```

### CLI first, MCP second

cocoindex-code now recommends its skill over its MCP server. I propose the same here:

- The **CLI plus a skill file** is the main path. It works in any agent that has a shell.
- **MCP** is a thin wrapper over the same code, for agents without a shell.
- **Hooks** are optional and inject pointers, not content:
  - At session start: the project brief, kept short.
  - After compaction: one line that says the earlier turns of this session are readable with `cocomem read`.

### Guardrails

- **Provenance on every hit.** A snippet from a tool result may be text from a web page. The agent must see that it is not the user's words.
- **No echo.** Output of cocomem's own tool calls is not indexed. Otherwise each search would copy old snippets into the log, and they would be found again.
- **Secrets.** Transcripts contain tokens and keys. We redact known secret formats in indexed text, and never send unredacted text to a remote model.
- **Exclusions.** The user can exclude sessions, projects or paths. An excluded session loses its derived rows; its source file is not touched. To delete a session for good, delete it in the agent, and the index follows.

## 5. Indexes and views

### Levels of work

| Level | Uses | Runs | Default |
|---|---|---|---|
| 0 | Parsing only | Always, within seconds of a change | On |
| 1 | Embedding model (local or API) | In the background, newest sessions first | Off; offered in `init` |
| 2 | LLM | Only for sessions that have gone quiet, within a budget | Off |

### L2: the log

| Table | One row per | Main columns |
|---|---|---|
| `projects` | Repository | `project_id` (normalized git remote, or root path if none), `name`, `roots` |
| `sessions` | Session or subagent thread | `session_id`, `agent`, `profile`, `parent_session_id`, `project_id`, `cwd`, `branch`, `title`, `started_at`, `last_event_at`, `model`, counts, `raw_path` |
| `events` | Content block | `session_id`, `seq`, `turn`, `ts`, `kind`, `tool`, `text` (capped), `is_error`, `raw_offset`, `raw_len` |

`kind` is one of `prompt` (typed by the user), `answer`, `thinking`, `tool_call`, `tool_result`, `injected` (reminders, notifications, hook output), and `summary` (compaction summaries). This classification is the main value of normalization. Finding 2 shows why: without it, half of what looks like user input is machine text.

`raw_offset` and `raw_len` point into the raw file, so `read --raw` can return the full original record.

**Retention follows the source.** cocomem keeps no copy of the raw files. When a session file is deleted, its rows are deleted. This is CocoIndex's normal behavior, and it gives the user one place to control retention: the agent.

- Claude Code deletes transcripts by age. Its `cleanupPeriodDays` setting is documented as "how many days Claude Code keeps transcripts before deleting them". Here, 376 of the 380 sessions named in `~/.claude/history.jsonl` no longer have a transcript. So the memory reaches back as far as this setting allows, and `init` should show it.
- Codex does not delete, as far as its documentation says. It compresses older sessions in place.

Two events look like deletion and are not:

- **A file that moves or changes form.** `x.jsonl` becomes `x.jsonl.zst`. The session is keyed by its id, not its path, and the adapter reads both forms, so the rows stay.
- **A source folder that is missing**, such as an unmounted volume. CocoIndex already treats this as an error and keeps the rows (tested: `walk_dir` raises "Path is not a directory"). The product reports the error for that source and continues with the others.

### L1: indexes (all level 0 unless marked)

| View | Question it answers | Derived from |
|---|---|---|
| `events_fts` | "Where did we talk about X?" | FTS5 over `events.text`, ranked, with snippets |
| `turns` | "What was asked, and what was the final answer?" | Events grouped from one typed prompt to the next: prompt, final answer, tool-call count, files edited, duration |
| `file_touches` | "Which sessions changed this file, and why?" | Paths in `Edit`, `Write`, `Read` and patch tool calls, made repository-relative |
| `commands` | "How do we run tests here? Which command failed?" | Shell tool calls: command, program, exit status, duration |
| `links` | "Which session produced this pull request or commit?" | `pr-link` records, `gh` and `git` output, fetched URLs |
| `session_digest` | "What was this session about, and how did it end?" | Level 0: title, first prompt, last answer, files, links. Level 2 adds an LLM summary with citations |
| `turn_vec` (level 1) | Queries that share no words with the text | Embedding of each turn's prompt and final answer, in sqlite-vec |

`file_touches` joined to `turns` gives the conversation behind a change. `git blame` gives the commit; this gives the reason.

Embeddings cover turns, not tool output. That is the prose seventh of the text (finding 6), and it is where a query in different words is most likely to matter. `search` merges full-text and vector results when level 1 is on.

### L0: ready-made answers

| View | Content | How |
|---|---|---|
| Project brief | Recent sessions with outcome and pull request; unfinished work; most-edited files; commands that work, with success counts; recurring failures | SQL over the L1 tables, run at read time |
| Handoff | For the last session on this branch: last prompt, last answer, open to-do items | SQL at read time |
| File card | For one path: each turn that edited it, with the prompt that led there | SQL at read time |
| Synthesized brief (level 2) | Decisions, conventions, and corrections the user has repeated, each with citations | LLM over session digests, on the schedule below |

The first three need no materialization: at this scale, SQLite answers them in milliseconds. They are always current, with no model call.

**No append ever triggers an LLM call.** Level 2 runs on two slower clocks:

- A session digest is computed when the session has been quiet for a set time (for example 15 minutes), and again only if the session resumes and goes quiet again.
- The synthesized brief for a project is recomputed at most once a day, and only if one of its digests changed. A request for a stale brief can also trigger it.

On this machine that is 4 to 5 main sessions a day across 13 repositories.

Level 2 is optional for a reason. The article measured that consolidated wikis help weaker models and add nothing for stronger ones. In its one worked example, a model that relied on the wiki picked the wrong column. Synthesized views must stay small, cited, and never the only path to an answer.

**Later: let usage size the cache.** The agent's own cocomem calls appear in the logs we index. We can measure which searches were followed by which reads, and materialize what is asked for often. The article describes L0 as "sized by access frequency"; this is the signal for it.

## 6. Architecture

```
 agent logs              capture                   index (CocoIndex app, in daemon)        serve
┌────────────────┐   ┌──────────────────┐   ┌────────────────────────────────────┐   ┌──────────────┐
│ Claude Code    │   │ adapter per agent│   │ session component                  │   │ CLI          │
│ Codex          │──▶│ session identity │──▶│  ├ events (+FTS), touches, cmds    │──▶│ MCP (stdio)  │──▶ agents
│ Copilot, Gemini│   │ project identity │   │  │   (in segments, if needed)      │   │ hooks        │
│ opencode,Cursor│   └──────────────────┘   │  ├ sessions, turns, links rows     │   └──────┬───────┘
└────────────────┘        watchdog          │  ├ turn components (memoized)      │          │ read-only
                                            │  │   └ embedding        (level 1)   │          ▼
                                            │  └ digest, when quiet    (level 2)   │──▶ ~/.cocomem/store.db
                                            │ project brief, daily     (level 2)   │     (SQLite, WAL)
                                            └────────────────────────────────────┘
```

- **Adapters** turn each agent's format into the normalized event stream. Unknown record types are counted and shown by `doctor`, not dropped silently.
- **One CocoIndex app** runs in the daemon. Each session file is one memoized component.
  - **A file that did not change costs nothing.** Its component is a memo hit and declares no rows. A run over all 1,098 files with no change took 0.4 s.
  - **A file that grew runs again and declares all of its rows.** Most are unchanged, at about 16 µs each. With reading and parsing, one append costs 0.08 s for a median session and 0.3 s for the largest (section 7, item 3). That is enough for the first release.
  - **Turns own the costly work**, such as an embedding. Each turn is a child component, memoized on its content, so only the last turn runs again.
  - **Segments are an option for large sessions.** They split a file's rows over child components, so only the last part runs again (section 7, item 3).
- **One SQLite database** in WAL mode holds every table. CocoIndex's own state (LMDB) sits next to it.
- **Readers do not go through the daemon.** The CLI and the MCP server open the database read-only. Search, read and SQL need no round trip. The daemon is needed only to write, and to embed a query when level 1 is on.
- **The daemon is the single writer.** CocoIndex allows its state store to be opened once per process, and does not support several processes on one store. The daemon starts on first use, or at login if the user chose that. Catch-up after downtime is cheap, because the sources are durable logs.

### What to take from cocoindex-code

| Keep | Change |
|---|---|
| Thin client and background daemon; msgpack over a Unix socket; version handshake; auto-start; crash marker | One store per user, not one per project with a registry |
| `init` that tests the chosen model; `doctor` | Live watching, not an index run before each search |
| Skill and hooks as the main agent path | Full-text and SQL first; vectors optional. No model in the base install |
| Global YAML settings; daemon restart when the settings file changes | |
| | No legacy entry points or environment variables |

## 7. Improvements needed in CocoIndex

Checked against the CocoIndex repository at commit `7df4cc55` (latest tag v1.3.0). The standard to meet: on the cheap path, CocoIndex should cost about what a hand-written tailer costs (work proportional to the new bytes), while it keeps memoization for the expensive path.

### Needed for the first release

1. **FTS5 and secondary indexes in the SQLite target.**
   The connector has tables, rows, and sqlite-vec (`Vec0TableDef`), but no full-text index, no plain index, and no hook for custom SQL. LanceDB has `declare_fts_index` and Postgres has `declare_sql_command_attachment`. Proposal: `Fts5TableDef` (external-content FTS5 over a managed table, with tokenizer choice), `declare_index`, and a SQL attachment like the Postgres one.
   Until then: the product creates the FTS table and triggers itself, outside CocoIndex.

2. **Debounce and concurrent dispatch in the `localfs` live watcher.**
   `walk_dir(live=True)` handles one event at a time and waits for that component to finish before it takes the next (`connectors/localfs/_source.py`, `await handle.ready()` after each `subscriber.update`). There is no time-based debounce. For us, one busy session reprocesses on every write, and one slow component delays every other session. Proposal: a `debounce` option (per path, trailing edge, with a maximum wait), and dispatch that does not wait for each event in turn. The engine already merges queued updates for the same path.

### Growing files

3. **Segments: process a growing file in parts.**

   *Today.* A `File` is memoized on `(mtime, hash of the whole content)` (`resources/file.py`). When one line is added, the component runs again, and every row is declared again and compared. The cost follows the number of rows in the file.

   *Approach.* Split the file into segments by bytes, cut at record boundaries. Each segment is a memoized child component that owns its rows.
   - A segment ends at the first record separator at or after `segment start + target size`.
   - The last segment is open. It ends at the last separator in the file, so a half-written record is in no segment yet.
   - When the file grows, the earlier segments hold the same bytes and are memo hits. Only the open segment runs again.

   *Three properties of the rule.*
   - **It depends only on the file's bytes.** A live run and a run from scratch produce the same segments, so memoized work is never orphaned. A rule such as "the bytes that arrived since the last run" would make the keys depend on timing.
   - **It cannot cut a record, in a file with one record per line.** JSON does not allow a raw newline inside a string; it is written as the two characters `\n`. So in JSONL every newline byte is a record boundary. A newline byte also cannot fall inside a multi-byte UTF-8 character. Checked here: all 580,358 Claude Code lines and all 2,779 Codex lines parse as JSON on their own, and every file ends with a newline. A file that holds one pretty-printed JSON document (Gemini, legacy Codex) is not a record log. It is rewritten whole, and is processed as one component.
   - **It is not a batch.** Nothing waits for a segment to fill. The open segment is processed on every update, whatever its size. The target size limits how much is processed *again*: the rows of the open segment are declared again on each update, until the segment is sealed. In the replays below, each appended record was in the database after the next update.

   A record longer than the target size makes a longer segment. The longest record here is 4.5 MB.

   *Turns.* A turn cannot be the segment, because it does not bound the work: the median session has two typed prompts, so one turn is about half of the file. Each segment returns a small summary, such as its record count and the prompts it found. The file's component passes the running record count to the next segment, assembles turns from the summaries, and mounts a memoized component per turn for costly work.

   *Proposed API, first form.*

   ```python
   # cocoindex.resources.file
   class FileLike:
       async def segments(self, *, target_size: int = 1 << 20,
                          record_sep: bytes = b"\n") -> list[FileSegment]: ...

   class FileSegment:
       index: int      # 0, 1, 2, ...  Use it as the component key.
       start: int      # byte offset of the first record
       end: int        # byte offset after the last record
       sealed: bool    # False only for the last segment
       async def read(self) -> bytes: ...
       async def records(self) -> list[tuple[int, bytes]]: ...   # (byte offset, record)
       # Memo key: (file path, index). Memo state: (start, content fingerprint).
   ```

   ```python
   @coco.fn(memo=True)
   async def process_segment(seg: FileSegment, first_ordinal: int, events) -> SegmentOut:
       for offset, line in await seg.records():
           ...                                   # parse, then events.declare_row(...)
       return SegmentOut(records=n, prompts=found)

   @coco.fn(memo=True)
   async def process_session(file: localfs.File, events, turns) -> None:
       ordinal, prompts = 0, []
       for seg in await file.segments():
           out = await coco.use_mount(coco.component_subpath("seg", seg.index),
                                      process_segment, seg, ordinal, events)
           ordinal += out.records
           prompts += out.prompts
       await coco.mount_each(coco.component_subpath("turn"), process_turn,
                             turns_from(prompts, ordinal), turns)

   files = localfs.walk_dir(root, recursive=True, live=True)
   await coco.mount_each(process_session, files.items(), events, turns)
   ```

   This form is correct for any file, because each segment is validated by its content. If bytes change in the middle of a file, the segments from that point run again. It still reads and hashes the whole file on each update.

   *Proposed API, second form: do not read the sealed part.*

   ```python
   # cocoindex.connectors.localfs
   def walk_dir(..., append_only: bool = False,          # items() yields AppendOnlyFile
                segment_size: int = 1 << 20, record_sep: bytes = b"\n") -> DirWalker: ...

   class AppendOnlyFile(File):
       async def segments(self) -> list[FileSegment]: ...
   ```

   - The file is memoized on its identity, size and mtime. The whole content is not hashed.
   - Its memo state stores the end offsets of the sealed segments, and a hash of the 4 KB before the last one. Each run checks that hash and reads only the bytes after it.
   - A sealed segment inside the checked part is valid without being read.
   - If the file shrinks, is replaced, or fails the check, every segment is validated by content, as in the first form.
   - This form trusts that bytes before the last sealed offset do not change in place. The first form needs no such trust.

   *Measured on three real sessions.* CocoIndex 1.3.1 with the SQLite target, on Python 3.13. Each number is the median time of one update after one record is appended, over 20 appends. Both forms were built on documented extension points only: `__coco_memo_key__`, `__coco_memo_state__`, `use_mount`, `mount_each`.

   | Session | Records / event rows | One component | `File.segments()` | `append_only=True` | First build: one component / segments |
   |---|---|---|---|---|---|
   | Median main session, 2.6 MB | 666 / 350 | 0.08 s | 0.07 s | 0.08 s | 0.16 s / 0.20 s |
   | Most records, 21.7 MB | 6,144 / 2,212 | 0.19 s | 0.12 s | 0.06 s | 0.32 s / 0.77 s |
   | Largest, 51.9 MB | 5,371 / 2,426 | 0.30 s | 0.18 s | 0.07 s | 0.43 s / 1.4 s |

   - In the two segmented forms, each update ran one segment and one turn again. Every result matched a count made from scratch.
   - These cases were also correct: the file replaced by an identical copy (no segment ran again), and the first record removed (every segment ran again).
   - An update with no change takes about 0.02 s. An update that writes anything takes at least 0.06 s.
   - Segments make the first build slower. Each segment component adds about 20 ms when the segments are mounted one after another.

   *What this means for the order of work.* One component per file is fast enough for the first release: at most 0.3 s for one append, under a debounce of 1 to 2 s. Its cost is now mostly reading, hashing and parsing the file, not rows. `append_only=True` removes that and keeps the cost near 0.07 s at any size. Both forms can wait until large sessions show a need.

   *A correction.* Earlier versions of this item reported 1 to 5 s for one component. Those runs used free-threaded Python 3.14, which is about 30 times slower for each row (item 7).

### Scheduling

4. **Priority, order, and settling.**
   - Live updates must run ahead of backfill.
   - Backfill should go newest first.
   - A costly function on a growing input should run after the input has been quiet for a set time, not on every change. Today this needs a periodic `auto_refresh` pass that selects quiet sessions. A `settle=` option on the function would say it directly. Level 2 depends on this (section 5).

### Later

5. **Keyed reduce: a view that depends on many components.**
   There is no group-by or collect primitive, and each target state has one owning component. The only view that needs one is the synthesized project brief, and it runs at most once a day for each project (section 5). At that rate the existing tools are enough: the root collects digests with `use_mount`, groups them in memory, and mounts one memoized component per project. An engine primitive is worth building only if level 2 survives the evaluation in section 8.

6. **Polling sources with a watermark; SQLite as a source.**
   opencode and Cursor keep sessions in their own live SQLite databases. Only Postgres has a table source today. Needed for the later adapters, not for the first release.

### Free-threaded Python

7. **Target states are about 30 times slower on free-threaded Python 3.14.**
   One component that declares rows into the SQLite target, CocoIndex 1.3.1, same machine:

   | Cost for each row | Python 3.12 and 3.13 | Python 3.14 free-threaded |
   |---|---|---|
   | New row | 55 µs | 930 µs |
   | Unchanged row, declared again | 16 µs | 450 to 700 µs |
   | Changed row | 45 µs | 1,400 to 1,700 µs |

   - The cost does not depend on the row's size: 200-byte and 4,000-byte rows gave the same numbers.
   - A native stack sample on 3.14 shows where the time goes. A `tokio-rt-worker` thread in the CocoIndex core spends 84% of its samples in `PyGILState_Release`, which calls `PyThreadState_Clear`, which calls `mi_heap_collect_ex`. The Python side of the run is small: 2,000 `declare_row` calls took 27 ms.
   - My reading, not confirmed in the Rust source: a worker thread attaches to Python and releases it again for each target state. On the free-threaded build, each release destroys the thread state and collects its memory heap. Keeping the thread state for the life of the worker thread, or making one attachment for a batch of target states, should remove the cost.
   - On this machine `uv` selects free-threaded 3.14 by default. Until this is fixed, the product must require a standard build.

   On standard Python the engine cost is small. A full build of all 1,098 Claude Code sessions through CocoIndex, with one memoized component per file, took 24.6 s for 301,163 rows on Python 3.13. Plain Python and SQLite took 11.5 s. A second run with no change took 0.4 s.

   One thing to look at: after that build the target database was 471 MB and CocoIndex's own state was 320 MB.

Small fix: `programming_guide/live_mode.mdx` says the watcher uses `watchfiles`; the code and `pyproject.toml` use `watchdog`.

## 8. Phases

| Phase | Content | Exit test |
|---|---|---|
| M0 | Claude Code and Codex adapters; level 0 tables and FTS; `search`, `read`, `sessions`, `query`, `describe`; catch-up indexing only | Full build under one minute on standard Python (25 s in the first test). Real questions about this machine's history get answered |
| M1 | Daemon and live mode; `init`; `exclude`; skill, hooks, MCP; project brief | An append is searchable within about 3 s. A second machine sets up in one command |
| M2 | Level 1 embeddings and merged search; Copilot, Gemini, opencode, Cursor adapters | Vector search finds answers that full-text misses, on the question set |
| M3 | Level 2 digests and synthesized brief, on the slow schedule in section 5 | Each view is kept only if it improves the question set |

**Evaluation.** The article's benchmarks test chat memory. We need a set for coding sessions: questions drawn from real history with known answers ("which session introduced X", "what fixed error Y", "why does file Z do this"). For each, measure accuracy, tool calls, and tokens, with each view on and off. A view that does not reduce steps or raise accuracy is removed.

## 9. Decisions for you

Decided: retention follows the source, and cocomem keeps no copy (section 5).

| Decision | My recommendation |
|---|---|
| Embeddings in the first release? | No. Ship full-text and SQL first; add embeddings in M2 for turns only |
| First adapters | Claude Code and Codex. Together they hold 2.2 GB here, and both are append-only JSONL |
| Session-start hook on by default? | Yes, with the deterministic brief only, and short |
| Order of the CocoIndex work | Items 1 and 2 before M1. Item 7 soon, because a default `uv` install can land on free-threaded Python. Item 3 later, if large sessions need it |
| Name of the command | `cocomem`; a short alias is open |

## 10. Risks

- **Undocumented formats.** Cursor and Windsurf store sessions in formats with no stated contract. Adapters for them stay marked experimental, with fixture tests per agent version.
- **Trust.** A tool that reads every agent log must be clearly local. Level 0 makes no network calls; anything remote is an explicit choice.
- **Old content as instructions.** Recalled tool output can carry injected text into a new session. Provenance labels reduce this risk but do not remove it.
- **Free-threaded Python.** CocoIndex is about 30 times slower for each row there (section 7, item 7). The product must require a standard build until this is fixed, or a first index takes minutes.
- **Short memory by default.** Memory reaches back only as far as each agent keeps its logs. If an agent's default is short, users will see less than they expect until they raise it.
