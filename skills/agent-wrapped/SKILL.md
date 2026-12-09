---
name: agent-wrapped
description: Turns Claude Code and Codex session logs into a Wrapped-style card of work with AI agents: prompts, tools, tokens, models. Use when someone wants a Claude Code wrapped, their year with AI coding agents, or Codex usage stats.
---

# Agent Wrapped

A fun recap of someone's year with AI coding agents, built only from the session logs already on their machine. Every number on the card must come from the script. The script reads files and prints; it never opens a network connection.

## 1. Find the logs

By default the script reads `~/.claude/projects` (Claude Code) and `~/.codex/sessions` (Codex CLI), or `$CLAUDE_CONFIG_DIR/projects` and `$CODEX_HOME/sessions` when those are set. Ask whether they also used agents on another machine or under another config dir; pass those folders with `--path`. Claude Code can delete old transcripts (the `cleanupPeriodDays` setting), so an early month that looks empty may just be cleaned up. Say so instead of reading it as a quiet month.

## 2. Run it

```bash
python3 scripts/agent_wrapped.py                                   # this year, both agents
python3 scripts/agent_wrapped.py --year 2026 --json                # every stat
python3 scripts/agent_wrapped.py --since 2026-06-01 --until 2026-08-31
python3 scripts/agent_wrapped.py --svg agent-wrapped.svg --theme light
python3 scripts/agent_wrapped.py --svg agent-wrapped.svg --no-credit   # same card without the small "made with agent-skills" line
python3 scripts/agent_wrapped.py --md                              # recap for a README or post
python3 scripts/agent_wrapped.py --path ~/backup/claude-projects ~/.codex/sessions
python3 scripts/agent_wrapped.py --include-automated                # also count sessions nobody typed into
```

What it counts (details and sources in [references/sources.md](references/sources.md)):
- **Sessions**: Claude Code main-thread `sessionId`s and Codex rollout files with at least one typed prompt or slash command. Sessions nobody typed into (scheduled tasks, loops, automation) are reported on their own line as "+N automated sessions": their tool calls and tokens count, but not their sessions, hours or longest session. `--include-automated` counts them everywhere, uncapped. Subagent transcripts and forked Codex threads are never sessions, but their tool calls and tokens count.
- **Prompts**: what the user typed. Tool results, subagent briefings, scheduled tasks, task notifications, system reminders and compact summaries are left out. Slash commands are counted on their own.
- **Hours**: a heuristic. Time counts only after a typed prompt or slash command: the agent work that follows it, until the first gap over 30 minutes or the next scheduled-task trigger. Work before the first prompt and loops kept alive by scheduled tasks are left out. The union of all sessions is taken, so parallel sessions are not counted twice. The longest session uses the same rule and shows how many days it spans, because resumed sessions can run for weeks.
- **Active days, streak, hour, weekday and month charts**: from prompts and slash commands only, in this machine's local time.
- **Tools, skills, models, tokens**: every assistant message once, even when it is split over several log lines. MCP tools are grouped as `MCP`. Tokens in include cache reads and writes, shown separately as `cached`.
- **Interruptions and rejections**: Esc presses and declined tool calls in Claude Code, aborted turns in Codex.
- **Phrases**: how many prompts contain each phrase from a fixed list (`fix it`, `still broken`, `why`, `no`, `wtf`, `thanks`, `please`, `continue` and so on), as whole words, case-insensitive.
- **Archetype**: the first matching rule wins, and the rule is printed under the title. The rules are Night Owl, Micromanager, Delegator, Speedrunner, Bug Hunter, Polite One, Weekend Warrior, Streak Machine and Pair Programmer.

Broken, empty or unknown lines are skipped. Files last written before the period starts are not opened.

Exit codes: `0` report written · `1` output file not writable · `2` no log folders, or no sessions in that period.

## 3. Show the card and the story

Open the SVG for the user. Then walk through the five or six numbers that make the year interesting: the archetype and its rule, the streak, hours, the busiest month (ask what they were building then, don't guess), the hour chart, the top tool and the most typed phrase. Point out anything odd before celebrating it, such as a very long session, a large automated-session count, or a jump in tokens (probably cache reads). Mention the automated line so the user knows what was left out.

## 4. Privacy

By default the card and `--md` show only counts, tool names, model ids, phrases from the fixed list and the archetype. They never show prompt text, file paths, code, tool input or output, session titles, or project names. Project folder names (basename only) appear in any output only with `--show-projects`. Skill and slash command names appear only in the text and JSON output, because custom skills are often named after clients. Ask before putting any name on a card.

## 5. Caption for X or LinkedIn

Offer one or two short drafts in the user's own voice, built from one specific number and one honest detail:

> 1,900 prompts to coding agents this year, 38% of them after 10pm. I typed "still broken" 61 times. The card calls me a night owl.

Keep it plain: no "thrilled to share", no "journey", no stacked emoji, no hashtags beyond one or two. Let the user pick and edit.

## 6. What to try next year

Three suggestions, each tied to a number: many interruptions might mean writing the plan first; "still broken" near the top might mean asking for a failing test before the fix; most prompts after midnight might mean protecting sleep. Frame them as options, not a scorecard.

## Do not

- Use `--include-automated` numbers on a card meant to describe the person without saying so.
- Inflate or round numbers up, or count logs the user did not confirm as theirs (a shared machine holds other people's sessions).
- Quote, summarise or paraphrase prompt text, file paths or code in the card, the caption or the chat, even though the logs contain them.
- Put project, skill, command or MCP server names on the card or in a post before the user agrees.
- Present tokens, hours or tool calls as a measure of skill or productivity. Say so if the user leans on them.
- Send log contents anywhere, upload the card or post anything yourself. Hand the user the card and the caption.
