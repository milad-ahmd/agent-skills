# Where the numbers come from

Neither Claude Code nor Codex publishes a schema for its session logs. The fields below were **observed in real log files on 2026-12-09** (Claude Code desktop and VS Code entrypoints, Codex CLI rollouts from several versions). They can change in any release. The script skips any line it does not understand, so a format change lowers counts instead of crashing. If a number looks wrong after an update, inspect the field names (not the content) with `jq -c 'keys'` and adjust.

Items marked **heuristic** are choices made by this skill, not facts recorded in the logs.

## Claude Code: `~/.claude/projects/<encoded-cwd>/<sessionId>.jsonl`

- Location: `~/.claude/projects` observed. `CLAUDE_CONFIG_DIR` moving it is from memory of the Claude Code docs, not checked on 2026-12-09. Claude Code can delete old transcripts via the `cleanupPeriodDays` setting; its default was not verified (this machine kept logs older than 30 days without the setting), so an empty early month may be cleanup rather than a quiet month.
- Subagent transcripts: `<encoded-cwd>/<parent sessionId>/subagents/*.jsonl` (observed). Treated as side work: tools, models and tokens count; prompts and sessions do not.
- One JSON object per line. Only lines with `"type": "user"` or `"type": "assistant"` are read. Other types (`ai-title`, `custom-title`, `last-prompt`, `api-request`, `attachment`, `pr-link`, `mode` and more) are never read, because several hold prompt text or titles.
- Fields used (observed): `type`, `uuid`, `sessionId`, `timestamp` (ISO 8601 UTC with `Z`), `cwd`, `isSidechain`, `isMeta`, `isCompactSummary`, `message`.
- `message` on assistant lines: `id`, `model`, `content[]` blocks (`tool_use` with `name` and `input`), `usage` with `input_tokens`, `cache_creation_input_tokens`, `cache_read_input_tokens`, `output_tokens`.
- One assistant message is written as several lines (one per content block) that repeat the same `message.id` and the same `usage`. Usage and model are counted once per `message.id`.
- Resumed sessions copy earlier lines, with the same `uuid`, into a new file. Lines are deduplicated by `uuid` across all files.
- `model: "<synthetic>"` marks messages written by the client, not a model; skipped.
- Prompts: user lines whose `content` is a string or has `text` blocks. `<system-reminder>…</system-reminder>` blocks are stripped first. Text that then starts with `<` is injected by the client (`<task-notification>`, `<scheduled-task>`, `<local-command-stdout>`, `<bash-input>` and others) and is not a prompt.
- Slash commands: user text containing `<command-name>/name</command-name>` (observed).
- Skills: `tool_use` blocks named `Skill` with `input.skill` (observed).
- Interruptions: user text starting `[Request interrupted by user` (observed; there are two variants, with and without `for tool use`).
- Rejections: a `tool_result` whose content contains `doesn't want to proceed with this tool use` (observed).
- MCP tools are named `mcp__<server>__<tool>` (observed). All are grouped as `MCP` because server names can identify clients or employers.
- Project: the first `cwd` seen in each session, basename only (**heuristic**: `cwd` changes during a session when the agent changes directory).

## Codex CLI: `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`

- Location: `~/.codex/sessions` observed. `$CODEX_HOME` moving it is from memory of the Codex CLI docs, not checked on 2026-12-09.
- Current layout (observed): each line is `{"timestamp", "type", "payload"}` with `type` one of `session_meta`, `turn_context`, `response_item`, `event_msg`, `compacted`, `world_state`.
  - `session_meta.payload`: `id`, `cwd`, `parent_thread_id` (observed only on threads whose `source` is `subagent`; treated like Claude subagents: tools and tokens count, prompts and sessions do not). A forked file may repeat its parent's history, so tool calls there may be counted twice (**unverified**).
  - `turn_context.payload.model`: the model for that turn. Models are counted per turn.
  - `event_msg` with `payload.type == "user_message"`: what the user typed (`payload.message`). `response_item` user messages are not used, because they also carry injected environment and instruction blocks.
  - `response_item` with `payload.type` `function_call`, `custom_tool_call` or `local_shell_call`: tool calls by `name`.
  - `event_msg` `token_count`: `info.total_token_usage` is **cumulative** for the session (`input_tokens`, which already include `cached_input_tokens`, and `output_tokens`). The last one per file is used, never a sum. `info` can be `null`.
  - `event_msg` `turn_aborted`: counted as an interruption.
- Older layout (from memory of early Codex CLI releases, not checked on 2026-12-09 and not seen on this machine; supported defensively and tested only with a synthetic fixture): a header line `{"id", "timestamp", "instructions"}` followed by bare items such as `{"type": "message", "role": "user", "content": [{"type": "input_text", "text": …}]}`. Items have no timestamp, so the header time is used for all of them. User text starting with `<` is treated as injected context.
- One file is one session. A file is read as Codex if its first line has `payload`, a Codex `type`, or `id` plus `instructions`; otherwise as Claude Code.

## Heuristics

- **Human vs automated sessions**: a session with no typed prompt and no slash command is "automated" (scheduled tasks, loops, scripted runs). By default it is left out of sessions, hours, longest session, the charts, projects and the archetype; its tool calls, models and tokens still count, and the number of such sessions is reported. `--include-automated` puts them back with the old uncapped hours.
- **Hours**: per session, start at each human action (typed prompt or slash command) and keep the main-thread timestamps that follow it until the first gap over 30 minutes or the next `<scheduled-task>` trigger in that session. Agent work before the first prompt is dropped. Within what is kept, add each gap of 30 minutes or less and drop longer ones. (A first version kept everything between the first and last human prompt; on real logs, sessions resumed over weeks and scheduled tasks inside human sessions made that barely smaller than no cap.) The headline uses the union of all sessions, so parallel sessions are not double counted; the longest session uses the same rule on one session. With `--include-automated` the human-span cap is off and every main-thread line counts.
- **Local time**: hour, weekday, month, year and day boundaries use the machine's local timezone, not where the user was at the time.
- **Longest session**: reports `days`, the number of calendar days the session has kept activity on. One `sessionId` can be resumed for weeks, so a long total is often many short days, not one sitting.
- **Active days and streak**: days with at least one typed prompt or slash command (so automated sessions never add days).
- **Phrases**: a prompt counts once per phrase it contains; whole-word, case-insensitive, any whitespace between words. `no` matches "No." but not "know" or "nothing".
- **Archetype**: first match wins, in this order: First Contact (under 5 sessions), Night Owl (30%+ of prompts 22:00-05:00), Micromanager (interruptions plus rejections at least 10% of prompts), Delegator (25+ tool calls per prompt), Speedrunner (20+ sessions averaging 10 active minutes or less), Bug Hunter (15%+ of prompts with "fix it", "still broken", "doesn't work", "wtf" or "try again"), Polite One (15%+ with please or thanks), Weekend Warrior (35%+ on weekends), Streak Machine (14+ day streak), otherwise Pair Programmer.
- **Skipping old files**: files whose modification time is before the period start are not opened, because a file cannot hold lines newer than its last write.
