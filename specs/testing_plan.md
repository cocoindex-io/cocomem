# cocomem v1 — Testing Plan

Design: [design.md](design.md).

## Test Infrastructure

**Framework.** pytest, with `pytest-asyncio` for the pipeline tests. Run with `uv run pytest`.

**Isolation.** A `cocomem_home` fixture sets `COCOMEM_DIR` to a temporary directory for each test, and a `sources` fixture creates temporary source roots. No test reads the developer's real `~/.claude*`, `~/.codex` or `~/.cocomem`.

**Fixtures.** `tests/fixtures/` holds small session files with invented content:

- `claude_code/<project>/<uuid>.jsonl`: a main session with two typed prompts, assistant text, thinking, `Bash`, `Edit`, `Read` and `Write` calls with results (one failing), a slash-command record, a system reminder in the user role, a compaction boundary with its summary, `ai-title`, `custom-title` and `pr-link` records, one record of an unknown type, one `api-request-blob` record that repeats a message, and one line that is not JSON.
- `claude_code/<project>/<uuid>/subagents/agent-<id>.jsonl`, with an `agent-name` record.
- `codex/2026/01/02/rollout-…-<uuid>.jsonl` and a `.jsonl.zst` copy: session header with git data, user and assistant messages, a reasoning summary, an `exec` call and a function call with outputs, `item_completed` records of type `CommandExecution` (one with exit code 0, one failed) and `FileChange` (one added file, one updated), and one line that is a bare number.

The field names and nesting follow [session_formats.md](session_formats.md). The implementer builds each fixture from that structure with invented values. Real content must not be committed. A helper `tests/builders.py` also builds session files in code, for tests that need many files or appends.

**Markers.**

- `daemon`: tests that start a real daemon process. They run in the default suite, each with its own `COCOMEM_DIR`, and stop the daemon in teardown.
- `slow`: the scale test. Excluded by default (`addopts = "-m 'not slow'"`).

**Daemon helper.** A `daemon` fixture starts the daemon through `client.connect_and_handshake()`, waits for phase `live`, and in teardown calls `client.stop_daemon()` and asserts that `daemon.pid` and `daemon.sock` are gone within 3 s.

**Code under test.** The suite runs against the working tree (`uv run`), and the daemon is started with `sys.executable -m cocomem`, so it is the same code.

## Test Cases

### Adapters and normalization

#### 1. `test_claude_code_main_session_rows`
- Action: parse and normalize the main-session fixture.
- Verify: event kinds in order; the reminder and the slash-command record are `injected`; the compaction summary is `summary`; two turns with the right `first_seq`, `last_seq`, `prompt` and `answer`; the custom title wins over the AI title; `n_unknown_records` is 1 and `n_bad_lines` is 1; the `api-request-blob` record produces no event; `seq` of each event is its physical line number, so the bad line leaves a gap; the `pr-link` record gives a `link` event and a `links` row at the same `seq`.

#### 2. `test_user_record_with_several_text_blocks`
- Setup: a main session and a subagent transcript, each with one user record that has two text blocks, followed by an answer.
- Verify: one turn, not two; `turns.prompt` is both texts in order; both blocks have that turn number; `n_prompts` is 1; the answer belongs to that turn.

#### 3. `test_claude_code_subagent_identity`
- Action: parse the subagent fixture.
- Verify: `session_id` is `<agent id>.<parent uuid>`; `parent_session_id` is the parent; user text is `task`, not `prompt`; `agent_name` comes from the `agent-name` record; `Adapter.session_id(path)` gives the same id without reading the file.

#### 4. `test_codex_session_rows`
- Action: parse the Codex fixture, plain and compressed.
- Verify: both give identical rows except `raw_path` and `raw_compressed`; the bare-number line is skipped and counted in `n_bad_lines`; the project comes from `git.repository_url`; each `CommandExecution` item gives one `command` event and one `commands` row at the same `seq` and `block`, with the text taken from `[bash, -lc, <text>]`, `ok` from `exit_code`, and `is_error` set on the failed one; the `exec` tool call gives a `tool_call` event and no `commands` row; the `FileChange` item gives one `file_change` event, a `write` touch for the added file and an `edit` touch for the updated one.

#### 5. `test_tool_pairing_and_commands`
- Verify, on the Claude Code fixture: each `tool_result` has the tool name of its call; the failing `Bash` call gives `commands.ok = 0`, a passing one 1, a call with no result NULL; `program` is `pytest` for `cd /repo && FOO=1 pytest -q`.

#### 6. `test_file_touches_relative_paths`
- Setup: two sessions on the same repository, one with `cwd` at the main checkout and one in a linked worktree under `.claude/worktrees/task`, each editing `src/a.py` in its own checkout.
- Verify: both touches have `path = 'src/a.py'` and different `abs_path`; a file outside the checkout keeps its absolute path; `op` values are right for `Read`, `Edit`, `Write`.

#### 7. `test_caps_and_truncation`
- Verify: a 50,000-character tool result is stored as 4,000 characters with `truncated = 1`; a 50,000-character prompt as 16,000.

#### 8. `test_redaction`
- Verify: each secret format in the design is replaced in `events.text`, `turns.prompt`, `turns.answer`, `commands.command` and `sessions.title`; ordinary text that only resembles one (a UUID, a git hash) is unchanged; a private-key block that starts at character 3,900 of a 50,000-character tool result leaves no key material in the stored 4,000 characters; a key block with no end marker is redacted to the end.

#### 9. `test_echo_removal`
- Setup: a Claude Code `Bash` call `cocomem search x`; one with `cd /repo && cocomem read abc:1`; an MCP call to `mcp__cocomem__search`; a `Bash` call `/usr/local/bin/cocomem query "select 1"`; three Codex `exec` calls whose scripts hold the command in a double-quoted, a single-quoted and a backtick string (`run("cocomem search x")`), among other lines; and two calls that must not match: `echo cocomem is nice` and `my-cocomem search x`. Each has a result with a distinctive phrase.
- Verify: the results of all the cocomem calls are stored as `[cocomem output omitted]` and their phrases are not found by search; the calls themselves are stored; the results of the two other calls are stored unchanged.

#### 10. `test_half_written_last_line`
- Setup: a file whose last line has no newline and is not valid JSON.
- Verify: parsing succeeds and ignores that line, and it is not counted in `n_bad_lines`; after the line is completed, the record appears with the next `seq`. A file cut in the middle of a multi-byte character parses the same way.

### Project identity

#### 11. `test_resolve_worktree_to_main_repo`
- Setup: a git repository with a remote URL and a linked worktree, both in a temporary directory.
- Verify: both paths resolve to the same `project_id` from the normalized remote, and each has its own `checkout_root`; a repository with no remote gives `path:<main root>`; a `repo_url` argument sets the project and the checkout root still comes from git.

#### 12. `test_resolve_deleted_worktree_uses_cache_then_path_rule`
- Run 1: resolve a worktree path, then delete the worktree. Verify the cached project is returned.
- Run 2: with an empty cache, resolve a deleted `<root>/.claude/worktrees/x/sub` path. Verify the project is the repository at `<root>` and `checkout_root` is `<root>/.claude/worktrees/x`.
- Run 3: a path with no existing ancestor repository gives `path:<cwd>` and is not written to the cache.

#### 13. `test_remote_url_normalization`
- Verify: `git@github.com:Owner/Repo.git`, `https://github.com/Owner/Repo`, and `ssh://git@github.com/Owner/Repo.git` give the same id.

### Store and schema

#### 14. `test_fts_triggers_follow_connector_writes`
- Action: run the pipeline on one file; change the file so one event's text changes and one event disappears; run again.
- Verify: `events_fts MATCH` finds new text, does not find removed or replaced text, and `INSERT INTO events_fts(events_fts) VALUES('integrity-check')` passes after each run.

#### 15. `test_rebuild_on_schema_version_change`
- Run 1: build. Run 2: start with a different `SCHEMA_VERSION` (monkeypatched).
- Verify: both stores are rebuilt, row counts match run 1, `identity.db` is untouched, and the `store.db` file was not deleted (same inode).

#### 16. `test_rebuild_when_stores_do_not_match`
- Three variants: `store.db` deleted; `cocoindex.db/` deleted; `store_id` values differ.
- Verify: each start rebuilds and ends with complete rows. Without the check, the first variant would leave an empty store that CocoIndex believes is complete.

#### 17. `test_rebuild_with_readers`
- Setup: a built store.
- Verify:
  - A reader that has begun its read transaction and read the version keeps getting the old rows for every later query, while a rebuild commits in between. It does not raise.
  - A reader that begins after the reset sees the new schema, with no rows or some rows, and does not raise.
  - Schema change between two reader statements: with the read transaction, the second statement still sees the old schema. (Without the transaction it fails with "no such column"; the test asserts the transaction is in effect by checking `connection.in_transaction` after the version read.)
  - With `meta.schema_version` set to another value, a read command prints the "being rebuilt" message and exits 3.

#### 18. `test_rebuild_is_redone_after_a_crash`
- Action: start a rebuild and kill the daemon after step 2 (patched hook); start again.
- Verify: the marker is still there after the kill; the second start finishes the rebuild and removes it; rows are complete.

### Pipeline

#### 19. `test_initial_build_and_no_change_run`
- Action: build over fixtures from both agents; run again.
- Verify: row counts per table; the second run processes no file.

#### 20. `test_append_updates_only_that_session`
- Action: append two records to one session; update.
- Verify: new events and an updated `sessions.last_event_at` for it; rows of other sessions have the same rowids as before.

#### 21. `test_deleted_file_removes_rows`
- Verify: after a session file is deleted and an update runs, no table has rows for it and FTS does not find its text.

#### 22. `test_codex_compression_keeps_rows`
- Each case runs in catch-up mode (an update after each step) and with a live daemon:
  - (a) `x.jsonl` exists; `x.jsonl.zst` appears; `x.jsonl` is removed.
  - (b) Both changes happen before one update.
  - (c) Cold start with both files present; then `x.jsonl` is removed. No file is touched after that and the daemon is not restarted.
  - (d) `x.jsonl.zst` exists; `x.jsonl` appears and grows; `x.jsonl` is removed.
  - (e) The file moves from `sessions/` to `archived_sessions/`, with a moment when both exist.
- Verify: after every step the session has its full set of rows exactly once, `sessions.raw_path` names a file that exists, and `read --raw` works. Only one component exists for the session id.

#### 23. `test_missing_source_root_keeps_rows`
- Run 1: build with two sources. Run 2: rename one source root away; update. Run 3: rename it back; update.
- Verify: after run 2 the rows of both sources are present and the error is reported; after run 3 nothing was rebuilt for unchanged files.

#### 24. `test_parse_failure_is_isolated`
- Setup: one file that makes the adapter raise (patched).
- Verify: other files are indexed; the failure is listed with its path; the bad file's earlier rows stay.

#### 25. `test_exclusions`
- Action: build; add an `exclude.projects` entry; update; remove it; update. Same for `exclude.paths` and `exclude.sessions`.
- Verify: the excluded sessions' rows disappear and come back.

#### 26. `test_ingest_fingerprint_reruns_all_files`
- Verify: `INGEST_FINGERPRINT` changes when the text of `normalize.py`, `redact.py`, `model.py` or an adapter module changes (computed over copies), and not when another module changes.
- Action: build; patch the redactor to also redact a marker word and patch the fingerprint; update.
- Verify: every file ran again and the marker word is gone from every stored text.

#### 27. `test_same_session_in_two_sources`
- Setup: two sources that both hold a file for the same session id, with different content and different lengths.
- Verify: there are two `sessions` rows, one for each source, and every row of the other tables matches the file of its own source: no row of one source has text from the other. The same holds when the second copy is created while the daemon is live, and after each file grows in turn.
- Verify: `status` and `doctor` list the id as present in two sources; `read <prefix>` exits 2 and lists both with their sources; `read <prefix> --source <name>` reads one.

#### 28. `test_overlapping_roots_are_rejected`
- Verify: settings with a root that equals, contains, or symlinks into another root fail to load with a message that names both. Two sources with the same name also fail.

#### 29. `test_live_append_is_searchable` (marker `daemon`)
- Action: with the daemon live, append a record with a unique word; poll `search` for it.
- Verify: found within 2 s. A new session file created under a watched root is also found.

### Read side

#### 30. `test_search_query_forms`
- Verify: plain words are an AND; a quoted phrase matches only adjacent words; `foo*` matches by prefix; a query with `-`, `:`, `(` or `"` alone does not raise; `--fts` passes syntax through.

#### 31. `test_search_or_fallback`
- Verify: when no row has all terms, results for any term are returned and the output says the search was widened.

#### 32. `test_search_ranking_and_filters`
- Setup: the same word in a `prompt`, a `tool_result` and an `injected` event.
- Verify: order is prompt, tool result, injected. `--kind`, `--since`, `--session`, `--tool`, `--file` and `--project` each narrow as specified; a scoped search with no hit reports hits in other projects. Paging: with 150 matching events, of which the 100 best by `bm25` are `injected` and the other 50 are `prompt`, pages of 10 from offset 0 to 140 return 150 distinct hits, with all prompts first. `--offset 995 -n 10` is refused with the message about narrowing the query. With two sources that hold identical copies of a session (equal scores and times), the pages return every hit of both exactly once.

#### 33. `test_read_windows_and_raw`
- Verify: `read S:5` prints records 2–8; `--turn`, `--from/--to` and `--kind` select as specified; `--raw` prints the original lines, unredacted, including a line that is not JSON and a line that produced no event;
- Continuation, by running exactly the command that each output prints until none is printed: from `read S --from 0` on a session whose first record has five blocks of 16,000 characters, the whole session is printed and no record twice; from `read S:0` on the same session, only lines 0–3; from `read S --from 10 --to 20`, exactly records 10–20; from `read S --turn 2`, exactly that turn; from `read S --from 10 --to 20 --raw`, exactly those raw lines, and every page is raw;
- A Codex `commands` row's `seq`, given to `read S:<seq> --around 0`, shows the `command` event of that record;
- Also: with the raw file deleted, `--raw` reports that and exits non-zero. A compressed Codex file also works with `--raw`.

#### 34. `test_partial_session_snapshots`
- Setup: a store built by hand to hold the states a reader can see between two table commits: events for a session with no `sessions` row; a `sessions` row whose counts are behind its events; a `turns` row whose `last_seq` is behind the events.
- Verify: `search`, `read`, `sessions` and `brief` do not raise; the events with no `sessions` row are not returned.

#### 35. `test_session_prefix_resolution`
- Verify: a unique prefix resolves; an ambiguous prefix lists the candidates and exits non-zero; an agent-id prefix resolves a subagent.

#### 36. `test_query_is_read_only_and_bounded`
- Verify: `INSERT`, `DELETE`, `ATTACH`, `PRAGMA journal_mode=DELETE`, and two statements in one call are refused; a query that would run for a long time (a large cross join) stops at the time limit; output is cut at `--limit`.

#### 37. `test_brief_sections`
- Setup: sessions with edits, passing and failing commands, a pull-request link, and one session whose last turn has no answer.
- Verify: each part lists the expected rows; the first line is the history notice; every item has a session address; a title of 500 characters is cut to 120; `--hook` output is at most 1,500 characters.

#### 38. `test_describe_matches_schema`
- Verify: every table and column in `sqlite_master` appears in `describe`, and every example query in it runs.

### Daemon

All have the marker `daemon`.

#### 39. `test_auto_start_and_status`
- Action: with no daemon, call `ensure_ready`.
- Verify: a daemon is running, `daemon.pid` matches, phase reaches `live`, `Status` reports the sources and counts.

#### 40. `test_two_clients_start_one_daemon`
- Action: start 8 client processes at the same moment.
- Verify: all succeed, exactly one daemon process exists, and they report the same `instance_id`. A client whose own child lost the start lock and exited 0 does not raise.

#### 41. `test_stop_is_fast_and_clean`
- Action: `stop_daemon()` while live, and again during the first scan of a large source.
- Verify: returns within 3 s without SIGKILL; pid and socket files are gone; `last_exit` holds the `instance_id`; the process is gone; `daemon.lock` can be taken.

#### 42. `test_version_mismatch_restarts_on_first_contact`
- Setup: a daemon that reports another version (patched `__version__` through an environment variable read only in tests).
- Verify: a new client replaces it. A client that had already reached a matching daemon and then meets a mismatch raises `DaemonVersionError`.

#### 43. `test_settings_change_restarts`
- Action: edit `settings.yml` to disable one source; run a read command.
- Verify: the daemon's `instance_id` changed, and that source's rows are gone. With 4 read commands started at once after the edit, the daemon restarts once.

#### 44. `test_crash_detection_and_loop_limit`
- Action: SIGKILL the daemon; call the client.
- Verify: it restarts with a warning that names the log. With a daemon patched to exit at start, the client raises after 3 attempts and does not loop.

#### 45. `test_stale_socket_and_pid_files`
- Setup: leftover `daemon.sock` and `daemon.pid` from a dead process.
- Verify: the next client starts a daemon normally.

#### 46. `test_supervised_mode`
- Setup: `daemon.supervised: true` in `settings.yml`, no environment variable, no daemon.
- Verify: the client does not start one and times out with a clear message; the same with only `COCOMEM_DAEMON_SUPERVISED=1`. With a supervisor loop (a helper that restarts the daemon when it exits), a settings change leads to a new daemon that the client reaches, and the client never removes the new daemon's pid or socket file; the supervised daemon does not idle-stop.

#### 47. `test_supervised_reindex_and_stop`
- Setup: supervised mode with the supervisor helper set to restart the daemon with no delay.
- Action: `cocomem reindex`.
- Verify: the `rebuild` marker existed before the old daemon stopped (recorded by a hook); the new daemon rebuilt; the command returned only after a handshake with a different `store_id`; the marker is gone.
- Verify: `cocomem daemon stop` leaves the daemon running, prints the login-service message and exits 2; `cocomem daemon restart` gives a new `instance_id`.

#### 48. `test_stop_does_not_touch_a_replacement`
- `Stop` with another daemon's `instance_id` gets `WrongInstance`, and the daemon keeps running.
- Race 1: instance A exits and B starts between the client's handshake with A and its `Stop`. Verify B answers `WrongInstance`, keeps running, and `stop_daemon(A)` returns.
- Race 2: A does not answer `Stop` (patched), and B replaces it during the client's wait. Verify the client sends no signal to B's pid.
- In every case the client removes no file: `daemon.pid` and `daemon.sock` are B's at the end.
- A daemon killed with SIGKILL leaves stale files; `stop_daemon` returns because `daemon.lock` can be taken; the next daemon starts normally.

#### 49. `test_idle_stop_and_heartbeat`
- Setup: idle timeout set to 2 s through settings (the option accepts fractions in tests).
- Verify: the daemon exits by itself and writes `last_exit`; with heartbeats every 0.5 s it stays up; it does not exit during the first scan.

#### 50. `test_reads_work_without_daemon`
- Setup: an existing store; daemon start patched to fail.
- Verify: `search` returns results, prints a warning, and exits 0. With `COCOMEM_NO_DAEMON=1` there is no warning and no start attempt.

#### 51. `test_long_socket_path`
- Setup: `COCOMEM_DIR` deep enough to exceed the socket path limit.
- Verify: the daemon starts and clients connect through the fallback path; the fallback directory has mode `0700`.

#### 52. `test_permissions`
- Verify: after `init`, `COCOMEM_DIR` has mode `0700` and `store.db`, `identity.db`, `daemon.log`, `settings.yml` have mode `0600`; a directory created earlier with mode `0755` is corrected.

### CLI, MCP and integrations

#### 53. `test_not_set_up`
- Verify: `search`, `read`, `sessions`, `query`, `brief`, `status` exit 2 with the setup message; `doctor` and `--help` work; `brief --hook` and `hook post-compact` print nothing and exit 0.

#### 54. `test_init_yes_end_to_end` (marker `daemon`)
- Setup: fake Claude Code and Codex roots through `CLAUDE_CONFIG_DIR` and `CODEX_HOME`.
- Action: `cocomem init --yes`, then `search`, `sessions`, `read`, `brief`, `query`, `describe`.
- Verify: settings list both sources; each command returns rows from the fixtures; a second `init --yes` changes nothing.

#### 55. `test_discovery`
- Setup: a home directory with `~/.claude`, `~/.claude-x`, a symlink `~/.claude-y -> ~/.claude-x`, and `~/.codex`.
- Verify: three sources (the symlink is not listed twice); counts are right.

#### 56. `test_sources_and_exclude_commands`
- Verify: each subcommand edits `settings.yml` as specified and keeps unknown keys and comments that the loader supports keeping.

#### 57. `test_mcp_tools`
- Action: start `cocomem mcp` over stdio with an MCP client; list tools; call each.
- Verify: six tools; each returns the same text as its command; a call before setup returns the setup message as a tool error.

#### 58. `test_install_claude_code_is_reversible`
- Setup: a profile directory with a `settings.json` that already has other hooks.
- Action: install twice, then uninstall.
- Verify: after install, the skill file and two hooks exist once each and the other hooks are intact; a `.bak` exists; after uninstall the file equals the original.

#### 59. `test_install_codex_is_reversible`
- Verify: the same for `config.toml` and `AGENTS.md`.

### Scale

#### 60. `test_scale_build_and_append` (marker `slow`)
- Setup: 1,000 generated session files, 300,000 events in total, the largest 50 MB.
- Verify: full build under 120 s on CI hardware; a no-change scan under 5 s; one append to the largest file is searchable within 2 s; the FTS integrity check passes.
