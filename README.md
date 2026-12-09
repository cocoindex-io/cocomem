# cocomem

Search the session history of your coding agents. The agent never has to "save a memory". The log is the memory; cocomem makes it cheap to search.

cocomem indexes the session logs that Claude Code and Codex already write, keeps the index current while sessions run, and lets an agent search, read and query that history. It runs on your machine and uses no model. It is built on [CocoIndex](https://github.com/cocoindex-io/cocoindex). Your sessions and the index never leave your machine; the only network traffic is a few anonymous usage events that CocoIndex sends, which you can turn off (see [Usage events](#usage-events)).

## Why

Claude Code and Codex write every session to disk while it runs: each prompt, answer, tool call and tool result. A new session reads none of it, and a long session that gets compacted keeps only a summary of its own earlier turns. Several things are left on disk where the agent doesn't see them:

- why a test was flaky last week;
- what you decided about a design;
- the command that finally worked.

With cocomem, the agent finds them itself:

- **Ask about past work in an ordinary prompt.** Ask why a file changed or how something was fixed before. The agent searches its earlier sessions and reads the conversation around what it finds; nobody has to dig up or paste an old transcript.
- **What you said before still counts.** At the start of each session the agent is told to check what you said earlier on the topic of a new request. So "use pnpm" or "keep commits small" from last week still applies (see [below](#the-users-words-count-other-text-is-a-record)).
- **Compaction loses less.** After a compaction, the agent can read back its own earlier turns, word for word.
- **Nothing to curate.** There are no memory files to write or prune. Extracting memories decides what matters before anyone knows the question; searching the full log decides when the question comes.

## Does it help?

We ran Claude Code on two long-term memory benchmarks, LongMemEval and BEAM, set up as a user gets it out of the box:

- each history is written as Claude Code session files in Claude Code's own folder;
- the prompt says an earlier conversation exists, but not where;
- `CLAUDE.md` files and auto memory are off, so the logs are the only history.

Every question ran three times, on cocomem 0.1.2; 0.1.3 changes only how CocoIndex's usage events are tagged and turned off. LongMemEval has 60 questions, and its scores are questions right; BEAM has 100 questions at each size, scored from 0 to 1.

| Benchmark | Sonnet 5.5 alone | Sonnet 5.5 with cocomem | Opus 5.5 alone | Opus 5.5 with cocomem |
|---|---|---|---|---|
| LongMemEval V1-S (about 50 chat sessions of history) | 12.0 | 56.3 | 22.7 | 58.0 |
| LongMemEval V1-M (10× the history) | 11.7 | 54.0 | 22.3 | 57.3 |
| BEAM 1M (conversations of about 1M tokens) | 0.28 | 0.69 | 0.31 | 0.74 |
| BEAM 10M (conversations of about 10M tokens) | 0.18 | 0.59 | 0.22 | 0.67 |

- **Alone, Claude Code seldom looks.** It looked at its history in at most a third of the runs, and almost never on BEAM's long conversations. The rest it answered from nothing.
- **With cocomem installed, it looked in every run.** That is also why it costs more than going without: it reads history the agent otherwise skips.
- **Against an agent told where the raw logs are,** cocomem costs 0.5 to 0.8 as much.
  - With Opus 5.5 it scores about the same on three of the four benchmarks, and 0.04 lower on BEAM 10M.
  - With Sonnet 5.5 it is level on V1-S and behind on the other three, most on BEAM 10M (0.10).

**Where to read more:**

- **The full results:** [specs/benchmark_plan.md](specs/benchmark_plan.md), section 18, has the setup, every number with its 95% interval and cost, and the checks. The harness is in [`bench/longmemeval/`](bench/longmemeval/).
- **The walk-through:** the [announcement post](https://cocoindex.io/blogs/cocomem/).
- **The idea:** it comes from [The bitter lesson for agent memory](https://hatchery.build/blog/the-bitter-lesson-for-agent-memory), which found that an agent searching its own raw event log beats or matches specialised memory systems.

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

## Usage events

cocomem sends nothing of its own. CocoIndex, which it is built on, sends anonymous usage events through [Scarf](https://about.scarf.sh/) from its release builds, which are what PyPI has: a few each time the cocomem daemon starts (`init`, `app_create`, `app_update`). An event carries its name, the platform (such as `aarch64-macos`), the Python version and the tag `cocomem`; the address it is sent to names the CocoIndex package and its version. No session text, path, project name or machine identifier is sent. Scarf sees the request's IP address, as any web server does. CocoIndex's [telemetry page](https://cocoindex.io/docs/about/telemetry/) has the details.

To turn the events off, set `COCOINDEX_DISABLE_USAGE_TRACKING` to any value other than empty or `0`, then restart the daemon:

```bash
export COCOINDEX_DISABLE_USAGE_TRACKING=1   # in your shell profile, such as ~/.zshrc
cocomem daemon restart
```

The daemon takes the variable from the program that starts it, which is whichever cocomem command or agent needs it first. So set it where every program you start gets it, such as your shell profile, not in one terminal. Two cases differ:

- **A login service** (`cocomem daemon install`) gets the variable from the shell that installs it. After you set it, run `cocomem daemon install` again instead of `cocomem daemon restart`.
- **Codex** gives an MCP server only a few of its variables. The entry that `cocomem install codex` writes passes this one on. An entry written by cocomem 0.1.2 or earlier does not: run `cocomem install codex` again, and it updates the entry.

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
