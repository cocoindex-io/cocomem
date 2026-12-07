# Session file formats

Reference for the adapters in [design.md](design.md), section 4. It records the structure of real session files: field names and value types only, taken from a sample of files written by Claude Code and Codex in late 2026. It contains no session content. Neither format is documented by its vendor, so treat this as observed, not guaranteed. Adapters must ignore fields and record types they do not know.

## Claude Code

**Location.** `<profile>/projects/<cwd-slug>/<session-uuid>.jsonl`. Subagent transcripts: `<profile>/projects/<cwd-slug>/<session-uuid>/subagents/agent-<agent-id>.jsonl`, and `.../subagents/workflows/<wf-id>/agent-<agent-id>.jsonl`. Next to a subagent file there may be `agent-<agent-id>.meta.json` with `{agentType, description, name, toolUseId, spawnDepth, ...}`.

**Framing.** One JSON object per line. Files are appended to. Every file in the sample ends with a newline and every line parses.

**Record types.** The top-level `type` field. Only `user` and `assistant` records carry conversation content.

| Type | Use in cocomem |
|---|---|
| `user`, `assistant` | Events |
| `custom-title` `{customTitle, sessionId}` | Session title (wins over `ai-title`) |
| `ai-title` `{aiTitle, sessionId}` | Session title |
| `pr-link` `{prNumber: int, prUrl, prRepository, timestamp, sessionId}` | A `link` event and a link of kind `pr`. The same record repeats many times in one file; only the first one of each pull request gives an event |
| `agent-name` `{agentName, sessionId}` | `sessions.agent_name` |
| `system` (subtypes `compact_boundary`, `stop_hook_summary`, `informational`, `api_error`, `local_command`, `turn_duration`) | Not used |
| `attachment` (about 40 subtypes in `attachment.type`, such as `hook_success`, `total_tokens_reminder`, `skill_listing`, `instructions`) | Not used |
| `api-request`, `api-request-blob`, `api-request-shape` | **Must be skipped.** They repeat message content that is already in `user` and `assistant` records |
| `last-prompt`, `queue-operation`, `mode`, `permission-mode`, `atis-latch`, `bridge-session`, `session-owner`, `frame-link`, `tools-used`, `file-history-snapshot`, `file-history-delta`, `cost-state`, `data-flow-records`, `data-flow-incomplete`, `artifact-comment-monitor`, `artifact-autoreact-ledger`, `started`, `result`, `derived-from`, `summary`, and types that start with `reduce-` | Known, not used |

Any other type counts as unknown.

**Common fields of `user` and `assistant` records.** `uuid`, `parentUuid`, `timestamp` (ISO 8601, UTC), `sessionId`, `cwd`, `gitBranch`, `version`, `isSidechain` (true in subagent transcripts), `entrypoint`, `userType`, `message`. In a subagent transcript, `sessionId` is the parent's id and `agentId` is the agent's id.

**`assistant` record.** `message` is `{id, role, model, content: [block], stop_reason, usage, ...}`. Blocks:

- `{type: "text", text}`
- `{type: "thinking", thinking, signature}`. `thinking` is often empty; `signature` is opaque and long.
- `{type: "tool_use", id, name, input: {...}}`

**`user` record.** `message.content` is a string, or a list of blocks:

- `{type: "text", text}`
- `{type: "tool_result", tool_use_id, content: str | [{type: "text", text} | {type: "image", ...}], is_error?: bool}`. `is_error` is absent on about a quarter of results; treat absent as false.
- `{type: "image", source: {...}}`. Skip.

Flags on a `user` record that decide the event kind:

| Signal | Meaning |
|---|---|
| `isCompactSummary: true` | The summary written by context compaction |
| `isMeta: true` | Written by the harness |
| `origin: {kind}` | `human` for typed input. `peer` for a message from another agent. Other kinds seen: `task-notification`, `coordinator`. Older records have no `origin`, and neither has a message that came through the SDK |
| `promptSource` | `typed` for typed input, `system` for text the harness sent. It may be absent |

**Text of a `user` record.** When the fields above do not decide, the text does. The harness often puts its own text in front of what the user typed, in the same string. So only the start of the text is harness text:

- A closed block `<tag ...>...</tag>` at the start, when the tag is one the harness writes: `system-reminder`, `ide_opened_file`, `ide_selection`, `command-name`, `command-message`, `command-args`, `local-command-stdout`, `local-command-stderr`, `local-command-caveat`, `task-notification`, `side-sessions-event`, `ci-monitor-event`, `create-pr-command`. Several can follow one another.
- A paragraph at the start that begins with `[Referenced session:`. It ends at the first blank line. Several can follow one another.

What follows these is the user's text, with three exceptions:

| The rest of the text | Meaning |
|---|---|
| Empty | The record holds only harness text |
| Starts with `[Message from session:` | A message another session sent |
| Starts with `[Request interrupted by` | A note of the harness |

Any other tag, and any other text in brackets (`[Image: ...]`, for example), is text the user typed.

**Slash commands.** A command the user typed is stored as wrappers with no text after them: `<command-name>/name</command-name>`, `<command-message>name</command-message>` and, when the command has arguments, `<command-args>args</command-args>`. cocomem stores the command as the prompt `/name args`.

A `user` record with tool results also has `toolUseResult`, a structured copy of the result (for `Bash`: `{stdout, stderr, interrupted, isImage, noOutputExpected}`; for `Edit`: `{filePath, oldString, newString, originalFile, structuredPatch, ...}`). cocomem reads the `tool_result` block, not this copy, with one exception: for a `Bash` call that changed files, `toolUseResult` may have `bashEditDiff: {files: [{filePath, hunks: [...]}], moreFiles: int, changedFiles: [str]}`. The changed files are the union of `files[].filePath` and `changedFiles`. This is the only record of a file that a shell command edited.

**Who started a session.** A subagent transcript is started by an agent. For a main session, the first record that holds a prompt says that the user started it when it has `origin.kind == "human"` or `promptSource == "typed"`. Without either, the log does not say.

**Tool inputs used for extraction.**

| Tool | Input fields |
|---|---|
| `Bash` | `command`, `description`, `timeout?` |
| `Read` | `file_path`, `offset?`, `limit?` |
| `Edit` | `file_path`, `old_string`, `new_string`, `replace_all?` |
| `Write` | `file_path`, `content` |
| `NotebookEdit` | `notebook_path`, ... |
| MCP tools | Name is `mcp__<server>__<tool>` |

## Codex

**Location.** `<codex home>/sessions/YYYY/MM/DD/rollout-<YYYY-MM-DDTHH-MM-SS>-<uuid>.jsonl`. Older sessions are compressed in place to `.jsonl.zst`. `<codex home>/archived_sessions/` has the same layout. Files named `rollout-<date>-<uuid>.json` directly under `sessions/` are a 2025 format and are not indexed.

**Framing.** One JSON value per line. A few lines are bare numbers, not objects; skip them. Each object is `{timestamp, type, payload, ordinal?}`.

**Record types.** `type`, and `payload.type` where the payload has one.

| Type | Payload fields used |
|---|---|
| `session_meta` | `id`, `timestamp`, `cwd`, `git?: {branch, commit_hash, repository_url}`, `parent_thread_id?`, `forked_from_id?`, `agent_nickname?`, `thread_source?`, `originator`, `cli_version` |
| `turn_context` | `cwd`, `model` |
| `response_item` / `message` | `role` (`user`, `assistant`, `developer`), `content: [{type: "input_text" \| "output_text", text}]` |
| `response_item` / `reasoning` | `summary: [{type, text}]` (often empty); `encrypted_content` is opaque |
| `response_item` / `function_call` | `name`, `namespace?`, `arguments` (a JSON string), `call_id` |
| `response_item` / `function_call_output` | `call_id`, `output: str \| [{type, text}]` |
| `response_item` / `custom_tool_call` | `name` (for example `exec`), `input` (a string), `call_id` |
| `response_item` / `custom_tool_call_output` | `call_id`, `output: str \| [{type, text}]` |
| `response_item` / `agent_message` | `author: str`, `recipient: str`, `content: [{type: "input_text", text} \| {type: "encrypted_content", ...}]`. A message one agent sent to another. Only the `input_text` items are readable |
| `event_msg` / `item_completed` | `item`, with `item.type` one of `CommandExecution`, `FileChange`, `McpToolCall`, `UserMessage`, `AgentMessage`, `Reasoning`, `Extension`, `SubAgentActivity`, `WebSearch`, `ContextCompaction`. See below. Mid-2026 files have no `CommandExecution` items, so those sessions give no `commands` rows |
| `event_msg` / `task_started`, `task_complete`, `turn_aborted`, `token_count`, `thread_settings_applied` | Not used. `task_complete.last_agent_message` repeats the final assistant message |
| `compacted` | `message`: the summary that replaced earlier turns in the model's context. Also `replacement_history`, `window_number`. Seen in mid-2026 files |
| `token_usage_record`, `world_state`, `inter_agent_communication_metadata`, `response_item` / `additional_tools`, `response_item` / `configuration_update`, `response_item` / `tool_search_call`, `response_item` / `tool_search_output` | Known, not used |

**User messages.** A `message` with role `user` holds typed input, with harness text in front of it in some records. The rule is the one of Claude Code: closed blocks at the start with a tag the harness writes, and `[Referenced session:` paragraphs, are harness text, and the rest is the user's. The tags are `environment_context`, `recommended_plugins`, `skill`, `guardian_tool_descriptions`, `turn_aborted`, `subagent_notification`, `user_instructions`. A rest that starts with `[Message from session:` is a message another session sent. Role `developer` is harness text and is skipped.

**Who started a thread.** `session_meta.thread_source` is `user` for a thread the user started. A thread with `parent_thread_id`, or with `thread_source` `subagent` or `guardian_review`, was started by an agent. A header may have no `thread_source`; then the log does not say.

**Completion items.** `event_msg` / `item_completed` records repeat what happened in a structured form. cocomem uses two types:

- `CommandExecution`: `{id, process_id, command: [str], cwd, parsed_cmd: [...], source, status: "completed" | "failed", aggregated_output, exit_code: int, duration}`. In the sample, `command` is always three elements: a shell path, `-lc` (rarely `-c`), and the command text. `id` starts with `exec-`.
- `FileChange`: `{id, changes: {<absolute path>: {type, content?, ...}}, status, stdout, stderr}`. `type` is `add` for a new file, `update` for a changed one and `delete` for a removed one. `status` is `completed` when the change was applied; any other value means it was not.

**No link between tool calls and completion items.** In the sample, no `CommandExecution` id equals a `call_id` of a tool call. The `exec` tool's `input` is a multi-line script, not one command. So cocomem takes commands and file changes from the completion items, as events of kind `command` and `file_change`, and does not pair them with tool calls.
