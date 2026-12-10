# Session file formats

Reference for the adapters in [design.md](design.md), section 4. It records the structure of real session logs: field names and value types only, taken from samples written by Claude Code and Codex in late 2026, and by Gemini CLI, opencode, Cursor and VS Code in 2026 (each section says what it was checked against). It contains no session content. None of these formats is documented by its vendor, so treat this as observed, not guaranteed. Adapters must ignore fields and record types they do not know.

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

## Gemini CLI

Observed in session files written by Gemini CLI in 2026, and checked against its source (`packages/core/src/services/chatRecordingService.ts` and `chatRecordingTypes.ts`). Field names and value types only.

**Location.** `<Gemini home>/tmp/<project>/chats/`. The Gemini home is `~/.gemini`, or `$GEMINI_CLI_HOME/.gemini`. `<project>` is the project's short name, with a `.project_root` file that holds the project path, or, in older versions, the SHA-256 (hex) of the project path. `<Gemini home>/projects.json` is `{projects: {<path>: <short name>}}`. After the move to short names the same session files can be in both folders. `tmp/bin/` holds tools, not sessions.

| File | What it is |
|---|---|
| `chats/session-<YYYY-MM-DDTHH-MM>-<first 8 characters of the session id>.jsonl` | A main session. With a collision the name has `-<n>` before the short id |
| `chats/<parent session id>/<session id>.jsonl` | A subagent's session |
| `chats/session-<...>.json` | The older form: one JSON document. When such a session is resumed, Gemini CLI writes it again as `<name>.jsonl` next to it |
| `*.jsonl.unreadable-<ms>`, `*.jsonl.tmp-<pid>` | Kept or temporary copies; not sessions |

cocomem names a session by its file name without the extension, so both forms and both folders give one session, and prefers the `.jsonl` form in the named folder. The session id stored is the log's `sessionId`, when the file name holds its first characters.

**The header.** `{sessionId, projectHash, startTime, lastUpdated, kind?, summary?, directories?: [str], memoryScratchpad?}`. `projectHash` is the SHA-256 of the project path. `kind` is `main` or `subagent`; older files have none. `summary` is a short title Gemini CLI writes. `directories` (the workspace folders) is set for a subagent. The log does not hold the working directory; cocomem takes it from `.project_root`, from `projects.json` by the hash, or from `directories[0]`.

**The document form.** The header fields and `messages: [message]`. The whole file is written again on each change, so a read can see half a file.

**The log form.** One JSON object per line, appended to. The first line is the header. Then:

| Line | Meaning |
|---|---|
| A message (has `id` and `type`) | A new message, or a message again in full after it changed: it replaces the earlier one in its place |
| `{$set: {...}}` | Changes header fields. With `messages`, replaces every message |
| `{$patch: {id?, content?, toolCalls?: [{id, result}], updates?: [{id, content?, toolCalls?}], removeIds?: [str], orderIds?: [str]}}` | Changes the content or tool results of messages, removes messages, or moves the listed ones to the end in that order |
| `{$rewindTo: <message id>}` | Removes that message and every message after it (all of them when the id is unknown) |

`decode` replays the log as Gemini CLI does when it loads a session, and gives line 0 the header and each later line one message as it is at the end. `read --raw` shows these lines.

**Messages.** `{id, timestamp, type, content, displayContent?}`. `content` and `displayContent` are a string or a list of parts (`{text}`; other parts, such as `inlineData`, have no text).

| `type` | Use in cocomem |
|---|---|
| `user` | A prompt, or a task in a subagent's session. When `displayContent` is there, it is what the user typed (a slash command such as `/generate '...'`) and `content` is the prompt the CLI sent for it: an `injected` block |
| `gemini` | `content` is the answer. Also `thoughts: [{subject, description, timestamp}]` (each a `thinking` block), `toolCalls`, `tokens: {input, output, cached, thoughts?, tool?, total}`, `model` |
| `info`, `error`, `warning` | Notes the UI showed. Known, not used |

Any other `type` counts as unknown.

**Tool calls.** `{id, name, args: {...}, status, timestamp, result?, resultDisplay?, displayName?, description?, renderOutputAsMarkdown?, agentId?}`. `status` is `success`, `error` or `cancelled` once the call is done. `result` is a list of parts; the `functionResponse` part is `{id, name, response: {output?: str, error?: str}}`. `resultDisplay` is the text the UI showed, or an object (a subagent's progress: `{isSubagentProgress, agentName, recentActivity, state, result, terminateReason}`).

| Tool | Input fields | cocomem |
|---|---|---|
| `run_shell_command` | `command`, `description?`, `dir_path?`, `is_background?` | A command |
| `read_file` | `file_path` (older: `absolute_path`), `start_line?`, `end_line?` | A read |
| `write_file` | `file_path`, `content` | A write |
| `replace` | `file_path`, `old_string`, `new_string`, `instruction?`, `allow_multiple?` | An edit |
| `read_many_files` | `include: [path or glob]`, `exclude?` | A read of each entry that is not a glob |
| `list_directory`, `glob`, `grep_search`, `google_web_search`, `web_fetch`, `write_todos`, `activate_skill`, `ask_user`, `invoke_agent`, `get_internal_docs`, ... | | Tool calls only |
| MCP tools | Named `mcp_<server>_<tool>` | Tool calls; `mcp_cocomem_*` output is not stored |

A subagent can also be called as a tool named after it (`cli_help`, for example).

## opencode

**Location.** One SQLite database for all sessions: `opencode.db` in opencode's data folder, `$XDG_DATA_HOME/opencode`, by default `~/.local/share/opencode` on Linux and macOS alike (opencode uses the XDG folders on every platform). A release channel other than `latest` and `beta` writes `opencode-<channel>.db` next to it; `OPENCODE_DB` can name another file. A source root is one database file. Observed with opencode 1.3 (sessions written by 1.2.10 to 1.2.25 and migrated). Older versions kept JSON files under `storage/session`, `storage/message` and `storage/part`; opencode migrates them into the database, and the sample has no such folders left (only `storage/migration` and `storage/session_diff`).

**Framing.** The database is in WAL mode and opencode writes it while it runs. cocomem opens it read-only (not immutable, which would miss the write-ahead log) and never writes to it. It exports one session as JSON Lines, and `seq` counts those lines:

1. `{type: "session", session: {...}}`: the session row's columns `id`, `project_id`, `workspace_id`, `parent_id`, `slug`, `directory`, `title`, `version`, `share_url`, `time_created`, `time_updated`, `time_compacting`, `time_archived`, and the project's `worktree` and `vcs` as `project_worktree`, `project_vcs`. The diff summary, revert state and permission rules are left out.
2. Each message, ordered by `(time_created, id)`: `{type: "message", id, time_created, time_updated, data}`, followed by its parts ordered by `id` (the order opencode reads them in): `{type: "part", id, message_id, time_created, time_updated, data}`. `data` is the parsed JSON of the column, or the text when it is not JSON.

A session's version, for change detection, is the session's `time_updated` with the count and latest `time_updated` of its messages and of its parts: one grouped query per table.

**Tables.** Times are epoch milliseconds.

| Table | Columns used |
|---|---|
| `project` | `id`, `worktree` (the checkout), `vcs` (`git`) |
| `session` | `id` (`ses_…`), `project_id`, `parent_id` (set for a subagent session), `directory` (the working directory), `title`, `version` (opencode version), `time_created`, `time_updated` |
| `message` | `id` (`msg_…`), `session_id`, `time_created`, `time_updated`, `data` |
| `part` | `id` (`prt_…`, ascending in time), `message_id`, `session_id`, `time_created`, `time_updated`, `data` |

Also present, not used: `session_share`, `workspace`, `permission`, `todo`, `account`, `account_state`, `control_account`, `__drizzle_migrations`.

**Message `data`.** `role` is `user` or `assistant`.

- `user`: `{role, time: {created}, agent?, model?: {providerID, modelID}, summary?: {diffs}, ...}`. No field says who sent it.
- `assistant`: `{role, time: {created, completed?}, parentID, modelID, providerID, mode, agent, path: {cwd, root}, summary?: bool, cost, tokens: {...}, finish?, error?: {name, data}}`. `summary: true` marks the message that holds a compaction summary (its `agent` is `compaction`). `agent` is `build` or `plan` in a main session, and the subagent's name (`general`, `explore`, ...) in a subagent session.

**Part `data`.** `type` decides.

| Type | Fields | Use in cocomem |
|---|---|---|
| `text` | `text`, `synthetic?`, `ignored?`, `time?: {start, end?}`, `metadata?` | In a user message: a `prompt` (a `task` in a subagent session), or `injected` when `synthetic` or `ignored` is true (text opencode added). In an assistant message: an `answer`, or a `summary` in a message with `summary: true` |
| `reasoning` | `text`, `time`, `metadata?` (a provider signature) | `thinking`; often empty |
| `tool` | `callID`, `tool`, `state`, `metadata?` | A `tool_call` and, once it ran, a `tool_result`; see below |
| `patch` | `hash`, `files: [absolute path]` | Files of the worktree that changed during the step; see below |
| `subtask` | `prompt`, `description`, `agent`, `model?`, `command?` | `injected`: a command that runs a subagent |
| `step-start`, `step-finish` (`reason`, `cost`, `tokens`, `snapshot?`), `snapshot`, `file` (an attachment: `mime`, `url`, `filename?`, `source?`), `agent` (an `@agent` mention), `retry`, `compaction` (`auto`, `overflow?`; in the user message that asks for a compaction) | | Known, not used |

Any other type counts as unknown.

**Tool parts.** One part holds the call and its result. `state.status` is `pending`, `running`, `completed` or `error`; `state.input` is the call's input; a completed call has `output` (text), `title`, `metadata`, `time: {start, end}`; a failed one has `error` (text). Tool names and their input fields:

| Tool | Input fields | Use |
|---|---|---|
| `bash` | `command`, `description`, `timeout?`, `workdir?` | The shell command |
| `read` | `filePath`, `offset?`, `limit?` | A file read |
| `edit` | `filePath`, `oldString`, `newString`, `replaceAll?` | A file edit |
| `multiedit` | `filePath`, `edits: [{filePath, oldString, newString, replaceAll?}]` | A file edit |
| `write` | `filePath`, `content` | A file write |
| `apply_patch` (older: `patch`) | `patchText` | The files in `state.metadata.files: [{filePath, type: add \| update \| delete \| move, movePath?}]`, or else in the patch's `*** Add/Update/Delete File:` and `*** Move to:` headers |
| `task` | `description`, `prompt`, `subagent_type`, `command?` | Starts a subagent session whose `parent_id` is this session |
| `glob`, `grep`, `list`, `webfetch`, `websearch`, `codesearch`, `todowrite`, `skill`, `lsp`, `question`, `batch` | | Other tools |
| MCP tools | Named `<server>_<tool>`, for example `cocomem_search` | |

Paths are usually absolute; a relative one is relative to the session's directory.

**Patch parts.** opencode takes a snapshot of the whole worktree at each step, and a `patch` part lists every file that changed during the step: the step's own edits, but also changes the user or another program made meanwhile. In the sample, steps that only read files have patch parts too. So cocomem takes a patch part's files as changes only in a step that ran a `bash` command, and only those the step's file tools did not name.

**Who started a session.** A session with a `parent_id` was started by an agent (the `task` tool). Any other session counts as started by the user once it has a typed text part.

**Titles.** Until opencode generates a title, a session has `New session - <ISO time>` (`Child session - <ISO time>` for a subagent session). cocomem leaves such a title out.

## Cursor

Observed in one Cursor install on macOS in late 2026: 667 chat records, of which 364 have messages, and about 14,700 message records. Field names and types only.

**Location.** All chats of the editor's agent are in one SQLite database: `<user folder>/globalStorage/state.vscdb`, where the user folder is `~/Library/Application Support/Cursor/User` on macOS and `~/.config/Cursor/User` on Linux. Cursor writes this database all the time, for UI state as well as chats, and keeps it in WAL mode. cocomem opens it read-only (not immutable, so it sees the WAL).

**Tables.** `cursorDiskKV (key TEXT UNIQUE, value BLOB)` holds the chats. `ItemTable` has the same shape and holds editor state. `composerHeaders (composerId PRIMARY KEY, workspaceId, createdAt, lastUpdatedAt, isArchived, isSubagent, recency, checkpointAt, value)` exists but was empty in the sample; cocomem reads only its `workspaceId`, when there is one. Values are JSON text. About 160 values are SQL NULL; a few are not valid JSON.

| Key | Value |
|---|---|
| `composerData:<composer id>` | One chat ("composer") |
| `bubbleId:<composer id>:<bubble id>` | One message ("bubble") of a chat. Both ids are UUIDs, so the key has a fixed length |
| `checkpointId:...`, `codeBlockDiff:...`, `agentKv:...`, `composerVirtualRowHeights:...`, others | Not used |

**Chat record.** Common fields: `composerId`, `_v` (int; absent on the oldest chats), `name` (title; absent on unnamed chats), `createdAt` and `lastUpdatedAt` (epoch ms), `status`, `modelConfig: {modelName, maxMode}`, `subagentInfo: {parentComposerId, ...}` (a chat another chat started), `gitWorktree: {worktreePath, commitHash, branchName}`, `createdOnBranch`, `committedToBranch`, `latestConversationSummary: {summary: {summary, truncationLastBubbleIdInclusive, clientShouldStartSendingFromInclusiveBubbleId, previousConversationSummaryBubbleId, includesToolResults}, lastBubbleId}`, and many fields of editor state (`codeBlockData`, `originalFileStates`, `context`, `capabilities`, `conversationState`, ...).

Two layouts:

- **Inline** (no `_v`, or `_v` 1): the messages are in `conversation: [bubble]`.
- **Separate** (`_v` 3 and later): `fullConversationHeadersOnly: [{bubbleId, type, serverBubbleId?}]` gives the order, and each message is under its own `bubbleId:` key. A header may name a bubble that has no key.

A chat with no message in either place is a draft or an empty chat.

**Message record.** `bubbleId`, `type` (1 user, 2 assistant), `text`, `_v`, and many context fields (`attachedCodeChunks`, `relevantFiles`, `cursorRules`, `lints`, `images`, ...). Used:

| Field | Use |
|---|---|
| `text` | Type 1: what the user typed; no harness text was seen in it. Type 2: the answer |
| `thinking: {text, signature}` | Visible reasoning. Bubbles with `capabilityType` 30 hold only this |
| `toolFormerData` | One tool call and its result; see below. Bubbles with `capabilityType` 15 hold one |
| `createdAt` | ISO 8601 UTC with ms, on about two thirds of the bubbles |
| `timingInfo: {clientStartTime, clientRpcSendTime, clientSettleTime, clientEndTime}` | Epoch ms; the time of a bubble with no `createdAt` |
| `workspaceUris: [file URI]` | The workspace folders of the editor; the chat's working directory |
| `lastTerminalCwd` | Last directory of the terminal tool |
| `modelInfo: {modelName}` | Model of an assistant bubble |
| `cachedConversationSummary: {summary, ...}` (sometimes a string), `conversationSummary` (string) | A compaction summary |

**Tool calls.** `toolFormerData` is `{tool: int, toolCallId, status, name, rawArgs, params, result, error?, userDecision?, toolIndex, modelCallId, additionalData}`. `rawArgs` (the model's arguments), `params` (Cursor's own form) and `result` are JSON inside JSON strings. `status` is `completed`, `error`, `cancelled` or `loading`. About a fifth of the `toolFormerData` values have only `additionalData` and no name; they are not tool calls.

| `name` | Arguments used | Meaning |
|---|---|---|
| `run_terminal_cmd` | `rawArgs.command` | Shell; `result: {output, exitCodeV2, ...}` |
| `run_terminal_command_v2` | `params.command`, `params.cwd` | Shell; `result: {output, exitCode, rejected?}` |
| `read_file`, `read_file_v2` | `target_file`, `path`, `targetFile`, `relativeWorkspacePath`, `effectiveUri` | Read; `result.contents` |
| `search_replace`, `edit_file`, `edit_file_v2`, `apply_patch`, `MultiEdit`, `edit_file_v2_apply_patch` | `file_path`, `target_file`, `relativeWorkspacePath` | Edit; `result.rejected` when the user refused it |
| `write` | `file_path`, `relativeWorkspacePath` | Write |
| `delete_file` | `target_file` | Delete |
| `grep`, `rg`, `ripgrep_raw_search`, `grep_search`, `codebase_search`, `semantic_search_full`, `glob_file_search`, `file_search`, `list_dir`, `list_dir_v2`, `read_lints`, `todo_write`, `web_search`, `create_diagram` | | Other tools |

Paths may be relative to the workspace. No MCP tool call was in the sample; cocomem assumes the form `mcp_<server>_<tool>`.

**Working directory.** Not on the chat record. In order: `gitWorktree.worktreePath`; the first `file://` URI of a bubble's `workspaceUris`; the workspace of the chat in `composerHeaders.workspaceId`; the workspace whose own database lists the chat; `lastTerminalCwd`. Per-workspace databases are `<user folder>/workspaceStorage/<hash>/state.vscdb`, with `ItemTable` key `composer.composerData` = `{allComposers: [{composerId, name, createdAt, lastUpdatedAt, ...}], selectedComposerId, composerDataVersion}`, and `workspace.json` next to it: `{folder: file URI}` or, for a multi-root workspace, `{workspace: file URI of a .code-workspace file}`. One of these databases in the sample could not be opened.

**Export.** cocomem writes a chat as JSON Lines: line 0 is the chat record without its bulky fields, with the folder found in workspaceStorage as `cocomemWorkspace`; then one line per bubble in the order of the conversation, a bubble with no key as `{bubbleId, type, missing: true}`. `read --raw` shows these lines.

**Changes.** A chat's version is the length and `lastUpdatedAt` of its record and the number of its bubble keys, counted from the key index without reading the bubbles. Listing the sample took about 60 ms.

**Other stores.** The Cursor CLI (`~/.cursor/chats/*/*/store.db`) and `~/.cursor/projects/*/agent-transcripts/` were absent or empty in the sample and are not read.

## GitHub Copilot Chat (VS Code)

**Location.** A VS Code user folder: `~/Library/Application Support/Code/User` on macOS, `$XDG_CONFIG_HOME/Code/User` on Linux, `%APPDATA%\Code\User` on Windows (`Code - Insiders` for Insiders). Sessions of a window with a folder or workspace: `workspaceStorage/<hash>/chatSessions/<session-uuid>.jsonl`. Sessions of a window with no folder: `globalStorage/emptyWindowChatSessions/<session-uuid>.jsonl`. Older versions wrote `<session-uuid>.json` in the same folders. `workspaceStorage/<hash>/workspace.json` is `{folder: <file URI>}` or `{workspace: <file URI of a .code-workspace file>}`. The `.code-workspace` file has `folders: [{path} | {uri}]`, where `path` is relative to the file. On the machine that was checked, 14 of 98 session ids appear in two `workspaceStorage` folders.

**Framing of `.jsonl`.** A mutation log of one JSON object, the session state. One entry per line, `{kind, k?, v?, i?}`:

| `kind` | Meaning |
|---|---|
| `0` | The whole state in `v`. Only the first line |
| `1` | Set the value at the path `k` (strings and array indexes) to `v` |
| `2` | Push the items of the array `v`, if any, onto the array at `k`. When `i` is given, cut the array to `i` items first |
| `3` | Delete the value at `k` |

VS Code writes whole lines. A string longer than about 1M characters is replaced by a marker that starts with `[VS Code: value truncated for persistence`. cocomem replays the log, then writes line 0 as the state without `requests` and line `n` as request `n - 1`. A `.json` file is the same state as one document.

**Session state.** `version` (3), `sessionId`, `creationDate` (epoch ms), `customTitle?`, `initialLocation` (`panel`, ...), `responderUsername`, `requesterUsername?` (older), `requests: [request]`, `pendingRequests`, `inputState: {inputText, attachments, mode: {id, kind}, selectedModel: {identifier, metadata}, selections, ...}` (the unsent input), `hasPendingEdits`, `workingDirectory?` (a URI string), `repoData?`, `sessionCostInfo?`.

**Request.** `requestId`, `timestamp` (epoch ms), `message: {text, parts}`, `variableData: {variables: [entry]}`, `modelId` (such as `copilot/gpt-4.1`), `modeInfo?`, `agent?`, `isSystemInitiated?` (true: the editor sent the text, not the user), `response: [part]`, `responseId?`, `result?: {errorDetails?, metadata?, timings?}`, `modelState?: {value, completedAt?}`, `followups`, `contentReferences`, `codeCitations`, `editedFileEvents?: [{uri, eventKind}]`, token counts, `elapsedMs`, `origin?`. `variableData.variables` entries have `kind`. `promptText` (`value`: instruction text that the editor attached) and `promptFile` (`value`: the URI of a prompt or instructions file) are harness text. `file`, `image`, `symbol`, `paste` and the others are context the user attached.

**Response parts.** A part with no `kind` is a markdown string `{value, isTrusted, supportThemeIcons?, ...}`. A streamed answer is several of them in a row. Other parts have `kind`:

| `kind` | Use in cocomem |
|---|---|
| `markdownContent` `{content: {value}}` | Answer |
| `thinking` `{value: str \| [str], id?, metadata?}` | Thinking |
| `toolInvocationSerialized` | A tool call, and its result. See below |
| `textEditGroup`, `notebookEditGroup` `{uri, edits: [[TextEdit]], done?, state?}` | A `file_change` of the file at `uri` |
| `autoModeResolution`, `clearToPreviousToolInvocation`, `codeblockUri`, `command`, `confirmation`, `disabledClaudeHooks`, `elicitationSerialized`, `extensions`, `externalEdit`, `hook`, `info`, `inlineReference`, `markdownVuln`, `mcpServersStarting`, `multiDiffData`, `planReview`, `progressMessage`, `progressTaskSerialized`, `pullRequest`, `questionCarousel`, `systemNotification`, `treeData`, `undoStop`, `warning`, `workspaceEdit` | Known, not used |

Any other `kind` makes the request an unknown record.

**Tool invocation.** `toolId`, `toolCallId`, `invocationMessage` and `pastTenseMessage` (string or markdown string), `isConfirmed`, `isComplete`, `source: {type: internal | extension | mcp | user | external | agent-host-mcp, label, serverLabel?}`, `toolSpecificData?`, `resultDetails?`, `resultError?`, `startedAt?` and `completedAt?` (epoch ms), `generatedTitle?`, `subAgentInvocationId?`, `presentation`. The tool input is kept only in some forms:

- `toolSpecificData.kind == "terminal"`: `commandLine: {original, userEdited?, toolEdited?}`, `cwd?`, `terminalCommandOutput?: {text, truncated?, lineCount?}`, `terminalCommandState?: {exitCode?, duration?}`. The command that ran is `toolEdited`, else `userEdited`, else `original`.
- `toolSpecificData.kind == "input"`: `rawInput`, the input the user confirmed.
- `resultDetails: {input: <JSON string>, output: [{type: "embed", value, isText?} | {type: "ref", uri}], isError?}`: MCP and extension tools.
- `resultDetails: [URI | {uri, range}]`: the files a tool used, such as the files it read.

Other `toolSpecificData` kinds: `extensions`, `pullRequest`, `todoList`, `subagent`, `simpleToolInvocation {input, output}`, `search`, `resources {values}`, and a few more.

**Tool ids.** Copilot's tools have two names, the one the model sees and the id of the tool. `toolId` is the id, such as `copilot_readFile`, `copilot_createFile`, `copilot_replaceString`, `copilot_multiReplaceString` (`replacements: [{filePath, ...}]`), `copilot_insertEdit`, `copilot_applyPatch` (`input`: a patch with `*** Add|Update|Delete File: <path>` lines) and `copilot_editNotebook`. VS Code's own terminal tool is `run_in_terminal`. MCP tools are `mcp_<server>_<tool>`, where `<server>` is the server's name in lower case, with every run of characters other than `[a-z0-9_.-]` replaced by `_`. cocomem names them `mcp__<server>__<tool>`.

**URIs.** A serialized URI is `{$mid, scheme, path, fsPath?, external?, authority?, query?, fragment?}`. A string URI is `file:///...`. Only the `file` and `vscode-remote` schemes give a path.
