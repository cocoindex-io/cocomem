# cocomem for Claude

This plugin adds the **cocomem** skill to Claude. The skill teaches Claude to search and read the history of past coding-agent sessions on this machine (Claude Code, Codex, Gemini CLI, opencode and Cursor) with the `cocomem` command: what you asked and decided earlier, why a file was changed, how something was fixed before, which commands work in a project, and where unfinished work stopped.

## What it runs

The skill runs the `cocomem` command line tool, which must already be set up on this machine. [The cocomem README](https://github.com/cocoindex-io/cocomem#readme) explains how to get it and how `cocomem init` chooses which session logs to index. The tool reads the session logs that coding agents already write to disk and keeps a SQLite full-text index beside them. Everything stays on the machine: nothing is uploaded, no model or embedding service is called, and no network connection is made.

This plugin holds no hooks, servers or scripts, only the skill. The same repository also offers a Claude Code plugin with two hooks, a brief of recent work at session start and a pointer after a context compaction, which `cocomem install claude-code` or the repository's own marketplace sets up; the cocomem README covers both. Use one or the other, not both.

## License

Apache-2.0, the same as cocomem. The skill text here is the one shipped in the cocomem package.
