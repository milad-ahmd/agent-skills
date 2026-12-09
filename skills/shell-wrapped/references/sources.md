# Sources

The history formats `scripts/shell_wrapped.py` reads, and where each rule comes from (checked December 2026). Rules marked **heuristic** are not in the official docs; they come from how the shells write files in practice.

## zsh

| Rule | Source |
|---|---|
| `EXTENDED_HISTORY` saves `: <beginning time>:<elapsed seconds>;<command>`, time in seconds since the epoch | zsh manual, Options, History: https://zsh.sourceforge.io/Doc/Release/Options.html#History |
| Without `EXTENDED_HISTORY` each line is just the command, with no time | same page (the option is off by default) |
| A multi-line command is written with a backslash at the end of each line but the last | **heuristic**, observed in zsh history files |
| Bytes 0x83 to 0xa2 (and a few control bytes) are stored "metafied": 0x83 followed by the byte XOR 0x20 | **heuristic**, from zsh's source (`Src/utils.c`, `metafy`); not in the user manual |

## bash

| Rule | Source |
|---|---|
| With `HISTTIMEFORMAT` set, each entry is preceded by the history comment character followed by the timestamp (`#1700000000`) | Bash Reference Manual, Bash History Facilities: https://www.gnu.org/software/bash/manual/html_node/Bash-History-Facilities.html |
| When timestamps are present they delimit entries, so multi-line entries are possible | same page |
| Without timestamps every line is one entry | same page; multi-line commands are then saved as one line or split, depending on `cmdhist`/`lithist` |
| A timestamp line must be `#` and 9 or more digits | **heuristic**: the manual says "followed immediately by a digit"; 9+ digits keeps `#1 todo` comments out |

## fish

| Rule | Source |
|---|---|
| History lives in `$XDG_DATA_HOME/fish/fish_history` (usually `~/.local/share/fish/fish_history`) | fish docs, `history` command: https://fishshell.com/docs/current/cmds/history.html |
| The file is YAML-like: `- cmd: <command>`, then `  when: <epoch>`, then an optional `  paths:` list | **heuristic**: not documented as a format; observed in fish 3.x files |
| In `cmd:` a newline is stored as `\n` and a backslash as `\\` | **heuristic**, same |

## Stats and redaction

| Rule | Source |
|---|---|
| Typo list (`gti`, `sl`, `cd..`, `pyhton`, `claer`, `grpe`, ...) and the "one edit from a top-20 command, used 5x more" rule | **heuristic** |
| Secret shapes: AWS `AKIA`/`ASIA` + 16, `ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_`, `github_pat_`, `sk-`, `xox[abposr]-`, JWT `eyJ...`, hex or base64 of 32+ chars | **heuristic**, the common prefixes secret scanners look for; not an exhaustive list |
| "After midnight" means 00:00 to 04:59 local time | **heuristic** |
