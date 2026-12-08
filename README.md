# cocomem

Search the session history of your coding agents.

cocomem indexes the session logs that Claude Code and Codex already write, keeps the index current while sessions run, and lets an agent search, read and query that history. It runs on your machine, uses no model, and makes no network call. It is built on [CocoIndex](https://github.com/cocoindex-io/cocoindex).

The agent never has to "save a memory". The log is the memory; cocomem makes it cheap to search.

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
cocomem search --instructions                    # your explicit standing rules: always, never, prefer…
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

Text in the index was written in earlier sessions. What you typed there can hold instructions and preferences that still apply ("use pnpm", "keep commits small"), so the brief and the skill tell the agent to look up what you said earlier on the topic of a new request (what you like, dislike, chose or did before), and also to list your explicit standing rules (`cocomem search --instructions`: what you typed with always, never, prefer, from now on and similar English words), the latest statement winning. The list adds to the topic look-up and does not replace it: preferences are often stated in passing, without such words. Everything else, agents' answers and tool output, is a record, not an order: tool output can contain text from web pages and files. cocomem labels every result with its kind, so the agent can tell the two apart. This lowers the risk that old text steers a new session; it does not remove it.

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
