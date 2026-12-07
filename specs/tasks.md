# cocomem v1 — Task List

> Design and context: see [design.md](design.md) | Testing scenarios: see [testing_plan.md](testing_plan.md)
>
> **For agents:** Mark a task as done by changing `[ ]` to `[X]` after completing it.

## A. Skeleton and API surface

- [X] **A1.** Create the package, `pyproject.toml` (dependencies, entry point, ruff, mypy, pytest with markers), `paths.py` (with the permission rules), and a Typer app that declares every command with a "not implemented" body.
  - `pyproject.toml`, `src/cocomem/__init__.py`, `src/cocomem/paths.py`, `src/cocomem/cli.py`
- [X] **A2.** Add the row types, `RawSession` / `RawRecord` / `RawBlock`, the `Adapter` protocol, `SourceSpec`, `ExcludeSpec`, the daemon protocol types, and function signatures of `normalize`, `resolve_checkout`, `ensure_store`, `build_app`, the `store.py` queries and the client functions, all as stubs.
  - `src/cocomem/model.py`, `adapters/base.py`, `settings.py`, `daemon/protocol.py`, and stub modules
- [X] **A3.** Tests of the CocoIndex behavior the design relies on, in `tests/test_cocoindex_assumptions.py`: rows written through a `managed_by=USER` table fire FTS triggers and keep rowids on update; a missing source folder keeps its rows; `app.update(live=True)` picks up an append and can be cancelled cleanly; a `LiveMapView` wrapper that changes the key of `walk_dir`'s items (the shape of `SessionFiles`) keeps one component through add, remove and move of files. These were checked by hand on CocoIndex 1.3.1. Report any result that contradicts the design before continuing.
  - `tests/test_cocoindex_assumptions.py`

## B. Test infrastructure and tests

- [X] **B1.** Fixtures and builders: session files for Claude Code (main, subagent) and Codex (plain, compressed), with the structure in `specs/session_formats.md` and invented content; `tests/builders.py`; the `cocomem_home`, `sources` and `daemon` fixtures.
  - `tests/fixtures/`, `tests/builders.py`, `tests/conftest.py`
- [X] **B2.** Tests 1–10 (adapters and normalization) and 11–13 (project identity).
  - `tests/test_adapters.py`, `tests/test_normalize.py`, `tests/test_identity.py`
- [X] **B3.** Tests 14–29 (store, schema, pipeline).
  - `tests/test_schema.py`, `tests/test_pipeline.py`
- [X] **B4.** Tests 30–38 (read side).
  - `tests/test_store.py`
- [X] **B5.** Tests 39–52 (daemon).
  - `tests/test_daemon.py`
- [ ] **B6.** Tests 53–59 (CLI, MCP, integrations) and 60 (scale, marker `slow`).
  - `tests/test_cli.py`, `tests/test_mcp.py`, `tests/test_integrations.py`, `tests/test_scale.py`

## C. Index: adapters, schema, pipeline

- [X] **C1.** Schema registry, DDL, FTS table and triggers, indexes, `projects` view, `SCHEMA_VERSION`, `ensure_store` with the rebuild sequence and its marker.
  - `src/cocomem/schema.py`
- [X] **C2.** Redaction patterns.
  - `src/cocomem/redact.py`
- [X] **C3.** Shared line rules (`seq`, unfinished last line, bad lines) and the Claude Code adapter, including `session_id` from the path.
  - `src/cocomem/adapters/base.py`, `src/cocomem/adapters/claude_code.py`
- [X] **C4.** Codex adapter, including `.jsonl.zst`, its path matcher over `sessions/` and `archived_sessions/`, and `command` and `file_change` blocks from `item_completed` records.
  - `src/cocomem/adapters/codex.py`
- [X] **C5.** Normalizer: turns (one for each prompt-bearing record), tool pairing, file touches, commands, links, echo removal by input text, redaction then caps.
  - `src/cocomem/normalize.py`
- [X] **C6.** Project identity and checkout root with the `identity.db` cache.
  - `src/cocomem/identity.py`
- [X] **C7.** Settings load and save (with the checks for overlapping roots and source names), discovery, and the report of session ids that are in more than one source.
  - `src/cocomem/settings.py`, `src/cocomem/discovery.py`
- [X] **C8.** The CocoIndex app and `build_app`, with the `SessionFiles` feed keyed by session id, `INGEST_FINGERPRINT`, and the exception handler that records failures.
  - `src/cocomem/pipeline.py`

## D. Read side

- [X] **D1.** Read-only connection and one read transaction per call, the schema check and the "being rebuilt" result, session prefix resolution with `--source`, project scope.
  - `src/cocomem/store.py`
- [X] **D2.** `search`: query building, fallback, ranking over the fixed window of 1,000, filters, snippets.
  - `src/cocomem/store.py`
- [X] **D3.** `read` (ranges as line numbers, continuation command that keeps the range and mode, `--raw` by counting lines), `sessions`, `query` (authorizer, time limit), `describe`, `brief`.
  - `src/cocomem/store.py`
- [X] **D4.** Text and JSON rendering.
  - `src/cocomem/render.py`

## E. Daemon

- [X] **E1.** Server: lock, pid file with `instance_id`, start sequence, socket and accept thread, request handlers, phase tracking, idle stop, stop order, logging.
  - `src/cocomem/daemon/server.py`
- [X] **E2.** Client: `connect_and_handshake` with auto-start, version and settings checks, restart under `client.lock`, vanished-daemon handling, crash limit, supervised mode from settings or environment; `ensure_ready`, `status`, `stop_daemon(instance)` with `Stop(instance_id)` and the lock-based liveness check.
  - `src/cocomem/daemon/client.py`
- [X] **E3.** Login service: launchd agent and systemd user unit; `daemon install` and `daemon uninstall`, which set and clear `daemon.supervised`.
  - `src/cocomem/daemon/service.py`

## F. CLI, MCP, integrations

- [X] **F1.** Read commands: `search`, `read`, `sessions`, `query`, `describe`, `brief`, with the not-set-up behavior.
  - `src/cocomem/cli.py`
- [X] **F2.** `init` (interactive and `--yes`), `sources`, `exclude`, `reindex` (marker before stop), `status`, `doctor`, `daemon status|stop|restart|install|uninstall`.
  - `src/cocomem/cli.py`
- [X] **F3.** MCP server with six tools and the heartbeat.
  - `src/cocomem/mcp_server.py`
- [X] **F4.** Skill text; Claude Code install and uninstall (skill, hooks), after checking the current hook configuration format in the Claude Code documentation; `hook post-compact`.
  - `src/cocomem/integrations/claude_code.py`, `src/cocomem/integrations/skill/SKILL.md`
- [X] **F5.** Codex install and uninstall (MCP entry, AGENTS.md section), after checking the current Codex configuration format.
  - `src/cocomem/integrations/codex.py`
- [X] **F6.** README.
  - `README.md`

## G. Build and test

- [X] **G1.** `uv run ruff check`, `uv run ruff format --check`, `uv run mypy src`.
- [ ] **G2.** `uv run pytest` (default suite), then `uv run pytest -m slow`.
- [ ] **G3.** Run against the real history on the development machine with a temporary `COCOMEM_DIR`: `init --yes`, then check the four performance targets in the design and ten real questions. Record the numbers in the pull request. Do not commit any real session content.

## H. Cleanup

- [ ] **H1.** Search for task-tracking artifacts leaked into code using the regex `(//|#) [A-Z][0-9]+:` and clean up each match:
    - If the text after the prefix has no lasting value as a code comment (e.g. which just describes the task step) → **remove the entire line**.
    - If the text after the prefix is a meaningful section header or explanation → **strip only the prefix**, keeping the rest.
  Also remove any temporary scaffolding or TODO notes added during implementation that are no longer relevant.
- [X] **H2.** Decide whether `tests/test_cocoindex_assumptions.py` stays as a guard against CocoIndex changes or is folded into the pipeline tests.
