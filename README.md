# cocomem

Give Claude Code and Codex a way to find your earlier conversations.

Ask why a file changed, how you fixed a bug last week, or what you decided in another session. cocomem lets your agent search the session logs already on your machine and read the relevant conversation. You don't need to write or maintain memory files.

It runs locally, uses no model, and is built on [CocoIndex](https://github.com/cocoindex-io/cocoindex). Your sessions and index stay on your machine. CocoIndex sends a few anonymous usage events; its [telemetry page](https://cocoindex.io/docs/about/telemetry/) explains what they contain and how to turn them off.

## Get started

You'll need Python 3.11 or later and macOS or Linux.

```bash
uv tool install cocomem
cocomem init
```

The setup walks you through choosing which session folders to index, connecting Claude Code or Codex, and optionally starting cocomem at login. It builds the index and starts a background process to keep it up to date. In a test with 2.2 GB of history (1,300 sessions), the first build took one to two minutes.

Once your agent is connected, ask about earlier work in your usual prompt:

> Why did we add the retry logic in src/client.py?

> What did we decide about the merge queue last week?

The agent can search for the earlier session and read the conversation around a result. You can also use the commands below yourself.

## Why it helps

Claude Code and Codex save prompts, answers, tool calls, and tool results to disk. A new session doesn't automatically read that history. When a long conversation is compacted, the agent keeps a summary rather than all the earlier turns.

cocomem makes those logs searchable, including the current session as it runs. The agent can recover details after compaction or look back at work from another session. Its setup also tells it to check your earlier instructions and preferences on the topic of a new request, such as “use pnpm” or “keep commits small.”

## Search and read your history

Commands use the project in your current directory. Add `--all` to search across projects. A project includes all worktrees and clones of the same Git repository.

Start with a search, then read a result:

```bash
cocomem search merge queue failed   # ranked results containing all three words
cocomem read 3f9a1c2b:212           # a record and three records on either side
cocomem read 3f9a1c2b               # a session overview and its list of turns
```

Each result includes a session title, time, record kind (such as `prompt` or `tool_result`), and an address like `3f9a1c2b:212`. Pass that address to `cocomem read` to see the surrounding conversation.

Narrow a search by phrase, speaker, or file:

```bash
cocomem search '"exit code 137"'
cocomem search mount_each --kind prompt,answer
cocomem search retry --file src/client.py
cocomem search retention --kind prompt --sort newest
cocomem search --instructions   # prompts phrased as rules: always, never, prefer…
```

You can also browse sessions, get a brief, or query the index:

```bash
cocomem sessions                         # recent sessions in this project
cocomem sessions --file src/client.py     # sessions that changed this file
cocomem read 3f9a1c2b --turn 4            # read a particular turn
cocomem brief                            # recent work, edited files, useful commands
cocomem search '"exit code 137"' --count --by session
cocomem describe                         # SQL tables, columns, and example queries
cocomem query "<SQL>"                    # read-only SQL over the index
```

Agents can use these commands through their shell or the MCP server (`cocomem mcp`). New records usually appear in the index within a second or two.

## Your data

The index follows your session files. If an agent deletes a session file, cocomem removes it from the index too. How far back you can search depends on the agent's retention settings, such as Claude Code's `cleanupPeriodDays`.

cocomem indexes event text without summarizing it. It replaces known secret formats, such as API keys, tokens, and private keys, with `[redacted]`, and truncates long tool output to 4,000 characters. `cocomem read --raw` reads the complete, unredacted lines from the original log.

To leave a folder, project, or session out of the index:

```bash
cocomem exclude add path '~/private/*'
cocomem exclude add project <id>
cocomem exclude add session <id>
```

Exclusions don't change the original session files. cocomem stores its data under `~/.cocomem` (or `$COCOMEM_DIR`), with access restricted to your user. Run `cocomem reindex` to discard and rebuild the index.

<a id="the-users-words-count-other-text-is-a-record"></a>

## How earlier instructions are used

Your earlier prompts may contain decisions and preferences that still apply. cocomem's brief and agent skill tell the agent to search your prompts about a new request's topic, using `cocomem search <topic words> --kind prompt`. When your instructions conflict, the latest statement takes precedence. The agent decides how much further to look.

Earlier agent answers and tool output are historical records, not instructions. Results are labeled by kind so the agent can distinguish your words from other text, including content copied from files and web pages. This reduces the risk of old text steering a new session, but doesn't eliminate it.

## Benchmarks

We tested Claude Code with and without cocomem on LongMemEval and BEAM, two benchmarks that ask questions about earlier conversations. Each question ran three times. The table shows the average score; higher is better. LongMemEval scores are correct answers out of 60. BEAM scores range from 0 to 1, with 100 questions at each history size.

| Benchmark | Sonnet 5.5 alone | Sonnet 5.5 with cocomem | Opus 5.5 alone | Opus 5.5 with cocomem |
|---|---|---|---|---|
| LongMemEval V1-S (about 50 chat sessions of history) | 12.0 | 56.3 | 22.7 | 58.0 |
| LongMemEval V1-M (10 times the history) | 11.7 | 54.0 | 22.3 | 57.3 |
| BEAM 1M (conversations of about 1M tokens) | 0.28 | 0.69 | 0.31 | 0.74 |
| BEAM 10M (conversations of about 10M tokens) | 0.18 | 0.59 | 0.22 | 0.67 |

The conversation histories were saved as Claude Code session files. The prompt mentioned an earlier conversation but gave no path to the logs. `CLAUDE.md` files and auto memory were disabled, leaving the logs as the only history. These runs used cocomem 0.1.2; version 0.1.3 only changes how CocoIndex's usage events are tagged and turned off.

Without cocomem, Claude Code looked at its history in at most a third of the runs, and almost never on BEAM. It answered the rest without the history. With cocomem installed, it looked in every run, which is also why those runs cost more.

Compared with Claude Code told in the prompt where the raw logs are, cocomem cost 0.5 to 0.8 as much. With Opus 5.5 it scored about the same on three of the four benchmarks and 0.04 lower on BEAM 10M. With Sonnet 5.5 it scored the same on V1-S and lower on the other three, by the most on BEAM 10M (0.10).

Section 18 of [specs/benchmark_plan.md](specs/benchmark_plan.md) has the full results, with 95% intervals and costs, and the harness is in [`bench/longmemeval/`](bench/longmemeval/). The [announcement post](https://cocoindex.io/blogs/cocomem/) walks through them. The approach follows [The bitter lesson for agent memory](https://hatchery.build/blog/the-bitter-lesson-for-agent-memory), which found that an agent searching its own raw event log beats or matches specialised memory systems.

## Manage your setup

```bash
cocomem status                      # background process, sources, and index status
cocomem doctor                      # check the setup for problems
cocomem sources list|add|remove|enable|disable
cocomem exclude add|remove|list
cocomem install|uninstall claude-code|codex
cocomem daemon status|stop|restart|install|uninstall
cocomem reindex
```

The background process starts on first use and stops after three idle hours. The next command starts it again and catches up with new logs in a few seconds. To run it as a login service, use `cocomem daemon install`.

If you skipped agent setup during `init`, run `cocomem install claude-code` or `cocomem install codex` later.

## Development

```bash
uv sync
uv run pytest               # about a minute; starts real daemons in temporary folders
uv run ruff check && uv run mypy src
```

See [`specs/`](specs/) for the [proposal](specs/product_proposal.md), [design](specs/design.md), [testing plan](specs/testing_plan.md), and [observed log formats](specs/session_formats.md).

## Current limitations

cocomem doesn't yet support Windows, Copilot Chat, Gemini CLI, opencode, or Cursor. It doesn't use embeddings or LLM summaries.

## License

Apache-2.0
