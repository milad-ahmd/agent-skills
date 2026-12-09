---
name: shell-wrapped
description: Turns zsh, bash or fish history files into terminal habits: top commands, typos like gti, sudo and rm -rf counts, favourite flag, with secrets redacted and a shareable image. Use when asked for shell wrapped, terminal stats, or most-used commands.
---

# Shell Wrapped

A fun recap of someone's terminal, built only from their own shell history. Every number on the card must come from the script. History files hold secrets, so the script redacts every line as it reads it and the card shows command names and counts, never command lines.

## 1. Find the history file

Ask which shell they use. `$HISTFILE` is a shell variable and is usually not exported, so the script often cannot see it. Without `--file` it picks the default file for `$SHELL` (`~/.zsh_history`, `~/.bash_history`, `~/.local/share/fish/fish_history`), else every default file that exists. It prints which files it read. If they set `HISTFILE` somewhere else, ask for the path and pass `--file`.

## 2. Run it

```bash
python3 scripts/shell_wrapped.py                                   # default history for $SHELL
python3 scripts/shell_wrapped.py --file ~/.zsh_history --year 2026 --json   # every stat
python3 scripts/shell_wrapped.py --svg shell.svg --theme light
python3 scripts/shell_wrapped.py --svg shell.svg --no-credit       # same card without the small "made with agent-skills" line
python3 scripts/shell_wrapped.py --md                              # recap for a README or post
python3 scripts/shell_wrapped.py --show-lines                      # adds redacted full lines, local text/JSON only
```

Formats are detected from the content: zsh with `EXTENDED_HISTORY` (`: <epoch>:<secs>;cmd`), plain zsh, bash (with `#<epoch>` lines when `HISTTIMEFORMAT` was set), and fish (`- cmd:` / `when:`). Multi-line commands are joined. zsh's metafied bytes are decoded.

What it counts: commands and unique lines; top 10 commands by first word, with `sudo`, `time`, `env` and `FOO=bar` prefixes skipped and every pipeline stage counted; top git subcommands; typos (a known list like `gti`, `sl`, `cd..`, `pyhton`, plus anything one edit away from a top-20 command that is used at least 5 times as often, labelled as a guess); `sudo` and `rm -rf` counts; longest command length; favourite flag; and an archetype with its rule (`:wq` typed into the shell makes you The Vim Prisoner).

Timestamps: plain zsh and plain bash history have none. Then the hour, weekday and "after midnight" stats are hidden, `--year` cannot filter, and the output says so. Say it to the user too, and tell them how to turn timestamps on (`setopt EXTENDED_HISTORY` in zsh, `HISTTIMEFORMAT` in bash) if they want them next year. Without timestamps the card covers the whole file, not a year. History files are also capped (`HISTSIZE`/`SAVEHIST`), so "whole history" may be only the last few thousand commands.

Exit codes: `0` report written · `1` history file unreadable or output file not writable · `2` no history file found, or no commands in it (or in that year).

## 3. Show the card and the story

Open the SVG for the user, then walk through the numbers that make it fun: the archetype and its rule, the top command, the typo of the year, the `rm -rf` count, the hour chart if there is one. Ask before reading anything into a number: 400 `sudo` calls might be a server they run.

## 4. Privacy

Every line is redacted as it is parsed: AWS keys, GitHub, OpenAI-style `sk-`, Slack and JWT tokens, long hex or base64 strings, `KEY=value` and `export` values, `-p`/`--password`/`--token`/`--secret` arguments, `user:pass@` in URLs and `Authorization` or key headers. Redaction over-redacts on purpose (`mkdir -p dir` loses `dir`). Command names that look like a pasted token or a path become `(other)`; paths are reduced to their last part.

The card, `--md` and default `--json` hold command names and counts only. Full lines appear only with `--show-lines`, only in local text and JSON, and still redacted. Pattern-based redaction cannot catch every secret: before the user shares anything, have them look at the card, and never paste `--show-lines` output into a post or a chat with someone else. The script never touches the network.

## 5. Caption for X or LinkedIn

Offer one or two short drafts in the user's own voice, built from one specific number and one honest detail:

> 14,212 commands this year. 1,031 of them were `git status`. I don't trust anything, apparently.

Keep it plain: no "thrilled to share", no stacked emoji, one or two hashtags at most. Let the user pick and edit.

## Do not

- Read, print or quote raw history lines, in chat or anywhere else. Work from the script's output.
- Put command lines, paths, hostnames or arguments on the card or in a post. Command names and counts only.
- Inflate numbers or invent time stats when the history has no timestamps.
- Copy a real history file into a repo, a gist, a test fixture or a bug report.
- Send any history data over the network, or post anything yourself. Hand the user the card and the caption.
