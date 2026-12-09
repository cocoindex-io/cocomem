# cocomem

Search the session history of your coding agents. The agent never has to "save a memory". The log is the memory; cocomem makes it cheap to search.

cocomem indexes the session logs that Claude Code and Codex already write, keeps the index current while sessions run, and lets an agent search, read and query that history. It runs on your machine and uses no model. It is built on [CocoIndex](https://github.com/cocoindex-io/cocoindex). Your sessions and the index never leave your machine; the only network traffic is a few anonymous usage events that CocoIndex sends, which you can turn off (see [Usage events](#usage-events)).

## Why

Claude Code and Codex write every session to disk as it runs: prompts, answers, tool calls and tool results. A new session doesn't read any of it, and a long session that gets compacted keeps only a summary of its earlier turns. So when you ask why a test was flaky last week, the answer is on your disk but not in front of the agent.

With cocomem installed, the agent searches that history when it needs to:

- You can ask about earlier work in a normal prompt, such as why a file changed or how a bug was fixed. The agent finds the session and reads the conversation around it.
- At the start of each session, the agent is told to check what you said earlier about the topic of your request. Instructions like "use pnpm" carry over to new sessions (see [below](#the-users-words-count-other-text-is-a-record)).
- After a compaction, the agent can read its own earlier turns in full.
- There are no memory files to write or maintain. cocomem searches the logs the agents already keep.

## Benchmarks

We ran Claude Code on two long-term memory benchmarks, LongMemEval and BEAM:
- Each history was written as Claude Code session files in Claude Code's own folder.
- The prompt said an earlier conversation existed, but not where to find it.
- `CLAUDE.md` files and auto memory were off, so the session logs were the only history.
- Each question ran three times, on cocomem 0.1.2. Version 0.1.3 only changes how CocoIndex's usage events are tagged and turned off.

LongMemEval has 60 questions, scored as the number answered correctly. BEAM has 100 questions at each size, scored from 0 to 1.

| Benchmark | Sonnet 5.5 alone | Sonnet 5.5 with cocomem | Opus 5.5 alone | Opus 5.5 with cocomem |
|---|---|---|---|---|
| LongMemEval V1-S (about 50 chat sessions of history) | 12.0 | 56.3 | 22.7 | 58.0 |
| LongMemEval V1-M (10 times the history) | 11.7 | 54.0 | 22.3 | 57.3 |
| BEAM 1M (conversations of about 1M tokens) | 0.28 | 0.69 | 0.31 | 0.74 |
| BEAM 10M (conversations of about 10M tokens) | 0.18 | 0.59 | 0.22 | 0.67 |

**Without cocomem,** Claude Code looked at its history in at most a third of the runs. On BEAM it almost never looked, and it answered the rest without the history.

**With cocomem installed,** it looked in every run. That is also why those runs cost more.

**Against Claude Code told in the prompt where the raw logs are,** cocomem cost 0.5 to 0.8 as much:
- **With Opus 5.5:** about the same score on three of the four benchmarks, and 0.04 lower on BEAM 10M.
- **With Sonnet 5.5:** the same on V1-S and lower on the other three, by the most on BEAM 10M (0.10).

**More detail:**
- **Full results:** section 18 of [specs/benchmark_plan.md](specs/benchmark_plan.md), with 95% intervals and costs. The harness is in [`bench/longmemeval/`](bench/longmemeval/).
- **Walk-through:** the [announcement post](https://cocoindex.io/blogs/cocomem/).
- **Origin:** the approach follows [The bitter lesson for agent memory](https://hatchery.build/blog/the-bitter-lesson-for-agent-memory), which found that an agent searching its own raw event log beats or matches specialised memory systems.

## Install and set up

cocomem needs Python 3.11 or later, on macOS or Linux.

```bash
uv tool install cocomem
cocomem init
```

`init` finds the session folders of your agents and lets you choose which to index. Then it builds the index and starts a background process that keeps it current. On a history of 2.2 GB (1,300 sessions) the first build takes one to two minutes.

`init` also offers to set up your agents (`cocomem install claude-code`, `cocomem install codex`) and to run cocomem at login (`cocomem daemon install`).

## Use

An agent runs these through its shell, or through the MCP server (`cocomem mcp`). You can run them too.

```bash
cocomem search merge queue failed        # ranked snippets; all words must match
cocomem read 3f9a1c2b:212                # that record and three on each side, verbatim
cocomem read 3f9a1c2b                    # a session's header and its list of turns
cocomem sessions                         # recent sessions of this project
cocomem brief                            # recent work, edited files, commands that work
cocomem query "<SQL>"                    # read-only SQL over the index
cocomem describe                         # tables, columns, example queries
```

- Commands cover the project of the current directory. `--all` covers every project. A project is a git repository, across all of its worktrees and clones.
- Every search hit has an address, `<session>:<seq>`, a kind (`prompt`, `answer`, `tool_result`, …), a time and the session title. `cocomem read <address>` shows the records around it.
- The current session is indexed too, within a second or two. After a context compaction, an agent can read its own earlier turns.
- `cocomem read --raw` prints the original log lines, complete and unredacted.

```bash
cocomem search '"exit code 137"'                 # a phrase
cocomem search mount_each --kind prompt,answer   # only what people and agents said
cocomem search retry --file src/client.py        # only turns that touched this file
cocomem search retention --kind prompt --sort newest   # what you said last about it
cocomem search --instructions                    # your prompts worded as rules: always, never, prefer…
cocomem search '"exit code 137"' --count --by session   # exact counts, no hits
cocomem sessions --file src/client.py            # which sessions changed this file
cocomem read 3f9a1c2b --turn 4                   # the conversation behind a change
```

## What is indexed, and for how long

- **The index follows the source.** cocomem keeps no copy of your logs. When an agent deletes a session file, cocomem forgets that session. How far back the index reaches is therefore set by each agent's own retention (Claude Code: `cleanupPeriodDays`).
- **Nothing is summarized.** Each event is stored as text, with known secret formats (API keys, tokens, private keys) replaced by `[redacted]`, and long tool output cut to 4,000 characters. The full record stays readable with `read --raw`.
- **Leave things out** with `cocomem exclude add path '~/private/*'`, `cocomem exclude add project <id>` or `cocomem exclude add session <id>`. The session files are not touched.
- **Everything is under `~/.cocomem`** (or `$COCOMEM_DIR`), readable only by you. `cocomem reindex` throws the index away and builds it again.

## The user's words count; other text is a record

Text in the index was written in earlier sessions. What you typed there can hold instructions, decisions and preferences that still apply ("use pnpm", "keep commits small"), the latest statement winning. So the brief and the skill tell the agent to check what you said before on the topic of a new request (`cocomem search <topic words> --kind prompt`), and leave how far to look beyond that to its judgment. Everything else, agents' answers and tool output, is a record, not an order: tool output can contain text from web pages and files. cocomem labels every result with its kind, so the agent can tell the two apart. This lowers the risk that old text steers a new session; it does not remove it.

## Commands for setup and care

```bash
cocomem status                      # the daemon, the sources, what is indexed
cocomem doctor                      # check the setup and report problems
cocomem sources list|add|remove|enable|disable
cocomem exclude add|remove|list
cocomem install|uninstall claude-code|codex
cocomem daemon status|stop|restart|install|uninstall
cocomem reindex
```

The background process starts on first use and stops after three idle hours; the next command starts it again and it catches up in a few seconds. `cocomem daemon install` makes it a login service instead.

## Usage events

cocomem itself sends nothing. CocoIndex, which cocomem runs on, sends a few anonymous usage events each time cocomem's background process starts:
- **Included:** the event name, the platform (such as `aarch64-macos`), the Python and CocoIndex versions, and the tag `cocomem`.
- **Never included:** session text, paths, project names or machine identifiers.
- **Where they go:** [Scarf](https://about.scarf.sh/), which sees your IP address as any web server does.

To turn them off, add this to your shell profile (such as `~/.zshrc`) and restart the background process:

```bash
export COCOINDEX_DISABLE_USAGE_TRACKING=1
cocomem daemon restart
```

Two setups need one more step:
- **Login service:** if cocomem runs as one, run `cocomem daemon install` again instead of `cocomem daemon restart`.
- **Codex:** if you set it up with cocomem 0.1.2 or earlier, run `cocomem install codex` again so Codex passes the variable to cocomem.

Details are on CocoIndex's [telemetry page](https://cocoindex.io/docs/about/telemetry/).

## Development

```bash
uv sync
uv run pytest               # about a minute; starts real daemons in temporary folders
uv run ruff check && uv run mypy src
```

Design documents are in [`specs/`](specs/): the [proposal](specs/product_proposal.md), the [design](specs/design.md), the [testing plan](specs/testing_plan.md) and the [observed log formats](specs/session_formats.md).

## Not in this version

Windows; embeddings and LLM summaries; Copilot Chat, Gemini CLI, opencode and Cursor.

## License

Apache-2.0
