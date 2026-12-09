#!/usr/bin/env python3
"""Your terminal in review, from your own shell history: top commands, git subcommands, typos, sudo
and rm -rf counts, a shareable SVG card and a short markdown recap. Stdlib only, read-only, offline.

Usage: python3 shell_wrapped.py [--file PATH ...] [--year YYYY] [--json] [--md] [--svg card.svg]
                                [--theme dark|light] [--no-credit] [--show-lines]
  --file PATH    history file to read (repeatable). Default: $HISTFILE if exported, else the first of
                 ~/.zsh_history, ~/.zhistory, ~/.bash_history, fish_history that matches $SHELL, else
                 every one of them that exists.
  --year YYYY    only commands run in that year. Needs timestamps (zsh EXTENDED_HISTORY, bash
                 HISTTIMEFORMAT, fish): without them the whole file is used and the output says so.
  --json         all stats as JSON on stdout
  --md           a short markdown recap on stdout (command names and counts only)
  --svg FILE     write a 1200x630 card (dark by default, --theme light)
  --no-credit    leave the "made with agent-skills" line off the card
  --show-lines   add redacted full command lines (longest, most repeated) to the text and JSON output.
                 Never on the card or in --md.

Formats: zsh extended (": <epoch>:<secs>;cmd"), plain zsh, bash (optional "#<epoch>" lines), fish
("- cmd: ..." / "  when: ..."). Detected from the content. Every line is redacted as it is parsed
(tokens, keys, KEY=value, password flags, URL credentials, auth headers), so no output path sees the
raw text. The card, --md and default JSON hold command names and counts only.

Exit codes: 0 report written
            1 a history file could not be read or an output file could not be written
            2 no history file found, or no commands in it (or in that year)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import sys
from collections import Counter
from xml.sax.saxutils import escape

TZ = None  # local time; tests pin it to UTC
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MIDNIGHT = set(range(0, 5))  # 00:00-04:59 local
PREFIXES = {"sudo", "doas", "time", "nohup", "noglob", "command", "builtin", "exec", "env", "nice"}
CONTAINERS = {"docker", "docker-compose", "podman", "kubectl", "k9s", "helm", "minikube", "kind", "colima"}
PACKAGES = {"npm", "npx", "pnpm", "yarn", "bun", "pip", "pip3", "brew", "cargo", "apt", "apt-get", "uv",
            "poetry", "gem", "go", "composer"}
VIM_QUIT = {":q", ":q!", ":wq", ":wq!", ":x", ":qa", ":qa!", ":w"}
KNOWN_TYPOS = {"gti": "git", "gut": "git", "got": "git", "gi": "git", "igt": "git", "tig": None,
               "sl": "ls", "sls": "ls", "cd..": "cd", "cd-": "cd", "pyhton": "python", "pyton": "python",
               "pytohn": "python", "pyhton3": "python3", "claer": "clear", "cler": "clear", "clera": "clear",
               "grpe": "grep", "gerp": "grep", "suod": "sudo", "sduo": "sudo", "mkdri": "mkdir",
               "mdkir": "mkdir", "nmp": "npm", "npmi": "npm", "ndoe": "node", "dokcer": "docker",
               "docekr": "docker", "kubeclt": "kubectl", "kubctl": "kubectl", "vmi": "vim", "ivm": "vim",
               "cta": "cat", "exti": "exit", "eixt": "exit", "brwe": "brew", "maek": "make", "amke": "make"}
KNOWN_TYPOS = {k: v for k, v in KNOWN_TYPOS.items() if v}
# Real commands one edit away from another common one; never called typos by the heuristic.
REAL = set("cd ls rm cp mv ln du df ps gh go git npm npx pnpm yarn bun node nvm make cat tac man mkdir rmdir less "
           "more head tail vi vim nvim code ssh scp top htop kill pip pip3 python python3 ruby rake rails cargo "
           "rustc curl wget tar zip unzip sed awk grep egrep fgrep find fd rg ag jq yq echo env export source which "
           "where type open touch chmod chown sudo brew apt yum dnf docker podman kubectl helm terraform tf aws "
           "gcloud az history clear exit tmux screen diff sort uniq wc tr cut xargs tee date cal bat exa eza lsd "
           "z j fzf nc dig host ping ip ifconfig sh bash zsh fish dc bc uv up ll la l k g gs ga gc gd gp gl gco "
           "tig nano ed od id dd pwd set unset alias fg bg jobs wait test true false read pod node npm uvx bunx "
           "pip2 java javac mvn gradle swift xcodebuild deno php lua perl go1 git-lfs vite next nx tsc ts-node".split())
NAME_OK = re.compile(r"^[A-Za-z0-9_.+:@%,~-]{1,30}$")
FLAG_OK = re.compile(r"^(-[A-Za-z0-9]{1,5}|--[a-z][a-z0-9-]{1,30})$")

# ---------------------------------------------------------------- redaction

R = "[REDACTED]"
SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN[A-Z ]*PRIVATE KEY-----.*?(-----END[A-Z ]*PRIVATE KEY-----|$)", re.S), R),
    (re.compile(r"(?i)(authorization\s*:\s*)(?:(bearer|basic|token|digest)\s+)?[^\s'\"]+"), r"\1\2 " + R),
    (re.compile(r"(?i)\b([\w-]*(?:api[-_]?key|token|secret|auth|password|cookie)[\w-]*\s*:\s*)[^\s'\"]+"), r"\1" + R),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s:@'\"]+:[^/\s@'\"]*@"), r"\1" + R + "@"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), R),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), R),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), R),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"), R),
    (re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}"), R),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"), R),
    # password-ish flags, both "--token X" and "--token=X"; -p also means port or parents, over-redacting is fine
    (re.compile(r"(?i)(\s-(?:p|P|u)\s+|\s--?(?:password|passwd|pass|pwd|token|secret|api-?key|key|auth|"
                r"client-secret|access-key|secret-key)(?:=|\s+))(\"[^\"]*\"|'[^']*'|\S+)"), r"\1" + R),
    (re.compile(r"(?i)(\b(?:mysql|mariadb|mysqldump|mysqladmin)\b[^\n]*?\s-p)([^\s-]\S*)"), r"\1" + R),
    (re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)=(\"[^\"]*\"|'[^']*'|\S+)"), r"\1=" + R),
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), R),
    (re.compile(r"(?=[A-Za-z0-9+/_-]*[0-9])(?=[A-Za-z0-9+/_-]*[A-Za-z])[A-Za-z0-9+/_-]{32,}={0,2}"), R),
]


def redact(text):
    for pat, repl in SECRET_PATTERNS:
        text = pat.sub(repl, text)
    return text


def safe_name(word):
    """A command or subcommand name fit for the card: basename, short, no secret-looking shape."""
    word = word.rsplit("/", 1)[-1] if "/" in word and not word.endswith("/") else word
    if not NAME_OK.match(word) or R in redact(word):
        return "(other)"
    if len(word) >= 16 and re.search(r"\d", word) and re.search(r"[A-Za-z]", word):
        return "(other)"  # a pasted token is the classic leak: long, letters and digits
    return word


# ---------------------------------------------------------------- parsing

ZSH_EXT = re.compile(r"^: (\d+):\d+;(.*)$")
BASH_TS = re.compile(r"^#(\d{9,})$")


def unmetafy(raw):
    """zsh stores bytes 0x83-0xa2 etc. as 0x83 followed by byte^0x20 ("metafied")."""
    if b"\x83" not in raw:
        return raw
    out, i = bytearray(), 0
    while i < len(raw):
        b = raw[i]
        if b == 0x83 and i + 1 < len(raw):
            out.append(raw[i + 1] ^ 0x20)
            i += 2
        else:
            out.append(b)
            i += 1
    return bytes(out)


def detect(path, raw):
    head = raw[:4096].decode("utf-8", "replace")
    first = next((l for l in head.splitlines() if l.strip()), "")
    if "fish" in os.path.basename(path) or first.startswith("- cmd:"):
        return "fish"
    if re.search(r"(?m)^: \d+:\d+;", raw.decode("utf-8", "replace")):
        return "zsh"
    if "zsh" in os.path.basename(path) or "zhistory" in os.path.basename(path):
        return "zsh"
    return "bash"


def parse_zsh(text):
    entries, cont = [], False  # [ts or None, cmd]
    for line in text.split("\n"):
        m = ZSH_EXT.match(line)
        if cont and entries:  # a trailing backslash continues the command on the next line
            entries[-1][1] = entries[-1][1][:-1] + "\n" + line
        elif m:
            entries.append([int(m.group(1)), m.group(2)])
        elif entries and entries[-1][0] is not None:  # extended file: a stray line belongs to the last command
            entries[-1][1] += "\n" + line
        elif line:
            entries.append([None, line])
        cont = line.endswith("\\")
    return [(ts, cmd.rstrip("\n")) for ts, cmd in entries if cmd.strip()]


def parse_bash(text):
    """Once a "#<epoch>" line is seen, lines up to the next one form one (multi-line) entry."""
    entries, ts, seen = [], None, False
    for line in text.split("\n"):
        m = BASH_TS.match(line)
        if m:
            ts, seen = int(m.group(1)), True
            entries.append([ts, None])
        elif not line.strip():
            continue
        elif seen and entries and entries[-1][0] == ts:
            entries[-1][1] = line if entries[-1][1] is None else entries[-1][1] + "\n" + line
        else:
            entries.append([None, line])
    return [(t, cmd) for t, cmd in entries if cmd]


def parse_fish(text):
    entries = []
    for line in text.split("\n"):
        if line.startswith("- cmd: "):
            cmd = re.sub(r"\\(.)", lambda m: "\n" if m.group(1) == "n" else m.group(1), line[7:])
            entries.append([None, cmd])
        elif line.startswith("  when: ") and entries and line[8:].strip().isdigit():
            entries[-1][0] = int(line[8:].strip())
    return [(ts, cmd) for ts, cmd in entries if cmd.strip()]


def read_history(path):
    """Returns (format, [(epoch or None, redacted command, raw length)])."""
    with open(path, "rb") as fh:
        raw = fh.read()
    fmt = detect(path, raw)
    if fmt == "zsh":
        raw = unmetafy(raw)
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
    parsed = {"zsh": parse_zsh, "bash": parse_bash, "fish": parse_fish}[fmt](text)
    return fmt, [(ts, redact(cmd), len(cmd)) for ts, cmd in parsed]


def default_files(env=None):
    env = os.environ if env is None else env
    if env.get("HISTFILE"):
        return [os.path.expanduser(env["HISTFILE"])]
    home = os.path.expanduser("~") if env is os.environ else env.get("HOME", os.path.expanduser("~"))
    data = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    known = {"zsh": [os.path.join(home, ".zsh_history"), os.path.join(home, ".zhistory")],
             "bash": [os.path.join(home, ".bash_history")],
             "fish": [os.path.join(data, "fish", "fish_history")]}
    shell = os.path.basename(env.get("SHELL", ""))
    for path in known.get(shell, []):
        if os.path.isfile(path):
            return [path]
    return [p for paths in known.values() for p in paths if os.path.isfile(p)]


# ---------------------------------------------------------------- splitting commands

def stages(cmd):
    """Split on | || && ; & and newlines outside quotes. Heredoc bodies are not tracked."""
    # shortcut: heredoc bodies and $( ) substitutions count as stages, fine for a top-10 list
    out, cur, quote, i = [], [], None, 0
    while i < len(cmd):
        c = cmd[i]
        if quote:
            cur.append(c)
            if c == "\\" and quote == '"' and i + 1 < len(cmd):
                cur.append(cmd[i + 1])
                i += 1
            elif c == quote:
                quote = None
        elif c == "\\" and i + 1 < len(cmd):
            cur.append(cmd[i:i + 2])
            i += 1
        elif c in "'\"":
            quote = c
            cur.append(c)
        elif c == "&" and (cmd[i - 1:i] in ("<", ">") or cmd[i + 1:i + 2] == ">"):
            cur.append(c)  # 2>&1 and &> are redirections, not separators
        elif c in "|;&\n":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return [s.strip() for s in out if s.strip()]


def words(stage):
    try:
        return shlex.split(stage, comments=False)
    except ValueError:  # unbalanced quotes
        return stage.split()


def command_of(stage):
    """(name, sudo?, args) for one stage: env assignments and sudo-like prefixes skipped."""
    toks, sudo = words(stage), False
    while toks:
        t = toks[0]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t):
            toks = toks[1:]
        elif t in PREFIXES:
            sudo = sudo or t in ("sudo", "doas")
            toks = toks[1:]
            # shortcut: prefix flags are skipped, but a flag's argument (sudo -u root) becomes the name
            while toks and toks[0].startswith("-"):
                toks = toks[1:]
        else:
            break
    if not toks or toks[0].startswith("#"):  # empty, or a comment line
        return None, sudo, []
    return toks[0], sudo, toks[1:]


def git_sub(args):
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-C", "-c", "--git-dir", "--work-tree", "--namespace"):
            i += 2
        elif a.startswith("-"):
            i += 1
        else:
            return a
    return None


def is_rm_rf(name, args):
    if name != "rm":
        return False
    letters = "".join(a[1:] for a in args if a.startswith("-") and not a.startswith("--"))
    longs = {a for a in args if a.startswith("--")}
    rec = "r" in letters or "R" in letters or "--recursive" in longs
    force = "f" in letters or "--force" in longs
    return rec and force


def osa(a, b):
    """Edit distance counting an adjacent swap as one edit (gti -> git)."""
    d = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) + 1):
        d[i][0] = i
    for j in range(len(b) + 1):
        d[0][j] = j
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            cost = a[i - 1] != b[j - 1]
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[len(a)][len(b)]


# ---------------------------------------------------------------- stats

def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def compute(entries, year=None):
    """entries: [(epoch or None, redacted cmd, raw length)]."""
    notes = []
    timed = [e for e in entries if e[0] is not None]
    if year is not None:
        if timed:
            entries = [e for e in timed if dt.datetime.fromtimestamp(e[0], TZ).year == year]
        else:
            notes.append("no timestamps in this history, so --year %d cannot be applied: showing all of it" % year)
            year = None
    timed = [e for e in entries if e[0] is not None]
    if not timed:
        notes.append("no timestamps in this history: time-of-day stats are hidden")
    elif len(timed) < len(entries):
        notes.append("%d of %d commands have timestamps; time stats use those only" % (len(timed), len(entries)))

    names, gits, flags, lines = Counter(), Counter(), Counter(), Counter()
    sudo = rmrf = vim = 0
    for _, cmd, _ in entries:
        lines[cmd.strip()] += 1
        for st in stages(cmd):
            name, su, args = command_of(st)
            sudo += su
            if name is None:
                continue
            if name in VIM_QUIT:
                vim += 1
            rmrf += is_rm_rf(name, args)
            name = safe_name(name)
            names[name] += 1
            if name == "git":
                sub = git_sub(args)
                if sub:
                    gits[safe_name(sub)] += 1
            for a in args:
                f = a.split("=", 1)[0]
                if FLAG_OK.match(f) and not (f.startswith("-p") and len(f) > 2 and not f.startswith("--")):
                    flags[f] += 1
    total = len(entries)
    stage_total = sum(names.values())
    hours, weekdays = [0] * 24, [0] * 7
    for ts, _, _ in timed:
        w = dt.datetime.fromtimestamp(ts, TZ)
        hours[w.hour] += 1
        weekdays[w.weekday()] += 1
    top20 = [n for n, _ in names.most_common(20) if n != "(other)"]
    typos = Counter()
    labels = {}
    for n, c in names.items():
        if n in KNOWN_TYPOS:
            typos[n] += c
            labels[n] = (KNOWN_TYPOS[n], "known typo")
        elif n not in REAL and len(n) >= 3 and n != "(other)":
            for t in top20:  # a typo is rare next to what it was meant to be
                if len(t) >= 3 and names[t] >= 5 * c and osa(n, t) == 1:
                    typos[n] += c
                    labels[n] = (t, "one edit from a top-20 command (heuristic)")
                    break
    stats = {
        "year": year, "commands": total, "unique_commands": len(lines),
        "pipeline_stages": stage_total,
        "top_commands": [{"command": k, "count": v, "pct": pct(v, stage_total)} for k, v in names.most_common(10)],
        "distinct_commands": len(names),
        "git_subcommands": [{"subcommand": k, "count": v} for k, v in gits.most_common(5)],
        "typos": [{"typed": k, "meant": labels[k][0], "count": v, "why": labels[k][1]} for k, v in typos.most_common(5)],
        "typo_count": sum(typos.values()),
        "sudo": sudo, "rm_rf": rmrf, "vim_quits_in_shell": vim,
        "longest_command_chars": max((e[2] for e in entries), default=0),
        "favourite_flag": ({"flag": flags.most_common(1)[0][0], "count": flags.most_common(1)[0][1]}
                           if flags else None),
        "timestamps": len(timed),
        "notes": notes,
    }
    if timed:
        stats.update({
            "hours": hours, "weekdays": weekdays,
            "after_midnight_pct": pct(sum(hours[h] for h in MIDNIGHT), len(timed)),
            "busiest_hour": max(range(24), key=lambda h: (hours[h], -h)),
            "busiest_weekday": DAYS[max(range(7), key=lambda d: (weekdays[d], -d))],
            "first": dt.datetime.fromtimestamp(min(e[0] for e in timed), TZ).date().isoformat(),
            "last": dt.datetime.fromtimestamp(max(e[0] for e in timed), TZ).date().isoformat(),
        })
    stats["archetype"] = archetype(stats, names)
    return stats


def archetype(s, names):
    """First matching rule wins; the rule text is shown next to the title."""
    n = s["pipeline_stages"] or 1

    def share(group):
        return pct(sum(names[x] for x in group), n)

    if s["vim_quits_in_shell"]:
        return {"name": "The Vim Prisoner", "rule": "typed a Vim quit like :wq into the shell %d times" % s["vim_quits_in_shell"]}
    if s["commands"] < 20:
        return {"name": "The Fresh Shell", "rule": "fewer than 20 commands in this history"}
    rules = [
        (share({"git"}) >= 25, "The Git Goblin", "git is %.0f%% of everything you ran" % share({"git"})),
        (share(CONTAINERS) >= 15, "The Container Captain", "%.0f%% docker, kubectl and friends" % share(CONTAINERS)),
        (s.get("after_midnight_pct", 0) >= 20, "The Midnight Hacker", "%.0f%% of commands between 00:00 and 05:00" % s.get("after_midnight_pct", 0)),
        (pct(s["sudo"], n) >= 10, "The Root Wrangler", "sudo on %.0f%% of commands" % pct(s["sudo"], n)),
        (share(PACKAGES) >= 20, "The Package Juggler", "%.0f%% npm, pip, brew, cargo and co." % share(PACKAGES)),
        (share({"cd", "ls", "ll", "la", "pwd", "z", "j"}) >= 35, "The Wanderer",
         "%.0f%% of commands are cd, ls or pwd" % share({"cd", "ls", "ll", "la", "pwd", "z", "j"})),
        (pct(s["typo_count"], n) >= 2, "The Speed Typist", "%d typos made it to Enter" % s["typo_count"]),
    ]
    for hit, name, rule in rules:
        if hit:
            return {"name": name, "rule": rule}
    return {"name": "The Steady Operator", "rule": "no single habit dominated your terminal"}


def show_lines(stats, entries):
    """Redacted full lines; only for the local text and JSON output with --show-lines."""
    longest = max(entries, key=lambda e: e[2])
    repeated = Counter(e[1].strip() for e in entries).most_common(3)
    stats["lines"] = {"longest": longest[1], "most_repeated": [{"line": l, "count": c} for l, c in repeated]}


# ---------------------------------------------------------------- output

def short(n):
    for div, suffix in ((1e6, "M"), (1e3, "k")):
        if n >= div:
            v = n / div
            return (("%.1f" % v).rstrip("0").rstrip(".") if v < 100 else "%d" % v) + suffix
    return str(n)


def fit(text, chars):
    return text if len(text) <= chars else text[:chars - 1] + "…"


def period(s):
    return "in %d" % s["year"] if s["year"] else "so far"


def text_report(s):
    a = s["archetype"]
    out = ["Your terminal %s: %s (%s)" % (period(s), a["name"], a["rule"]), "",
           "commands       %d (%d unique lines, %d pipeline stages)" % (s["commands"], s["unique_commands"], s["pipeline_stages"]),
           "top commands   " + ", ".join("%s %d" % (c["command"], c["count"]) for c in s["top_commands"]),
           "git            " + (", ".join("%s %d" % (g["subcommand"], g["count"]) for g in s["git_subcommands"]) or "none"),
           "typos          " + (", ".join("%s->%s %d" % (t["typed"], t["meant"], t["count"]) for t in s["typos"]) or "none"),
           "sudo           %d" % s["sudo"],
           "rm -rf         %d" % s["rm_rf"],
           "longest        %d chars" % s["longest_command_chars"]]
    if s["favourite_flag"]:
        out.append("favourite flag %s (%d)" % (s["favourite_flag"]["flag"], s["favourite_flag"]["count"]))
    if s["timestamps"]:
        out += ["after midnight %.0f%% (00:00-04:59)" % s["after_midnight_pct"],
                "busiest        %02d:00, %s" % (s["busiest_hour"], s["busiest_weekday"]),
                "span           %s to %s" % (s["first"], s["last"]),
                "hours          " + " ".join(str(h) for h in s["hours"])]
    if s["typos"] and any("heuristic" in t["why"] for t in s["typos"]):
        out.append("typo note      some typos are a guess: one edit away from a top-20 command")
    if "lines" in s:
        out.append("longest line   " + s["lines"]["longest"])
        for r in s["lines"]["most_repeated"]:
            out.append("repeated %-5d %s" % (r["count"], r["line"]))
    for n in s["notes"]:
        out.append("note           " + n)
    return "\n".join(out)


def markdown(s):
    a = s["archetype"]
    out = ["## My terminal %s: %s" % (period(s), a["name"]), "",
           "- %s commands, %s unique" % (short(s["commands"]), short(s["unique_commands"])),
           "- Top commands: " + ", ".join("`%s` (%d)" % (c["command"], c["count"]) for c in s["top_commands"][:5])]
    if s["git_subcommands"]:
        out.append("- Favourite git subcommand: `%s`" % s["git_subcommands"][0]["subcommand"])
    if s["typos"]:
        t = s["typos"][0]
        out.append("- Typo of the year: `%s` for `%s` (%d times)" % (t["typed"], t["meant"], t["count"]))
    out.append("- sudo %d times, `rm -rf` %d times" % (s["sudo"], s["rm_rf"]))
    if s["timestamps"]:
        out.append("- %.0f%% of commands after midnight, busiest on %s" % (s["after_midnight_pct"], s["busiest_weekday"]))
    out += ["", "_%s: %s._" % (a["name"], a["rule"])]
    return "\n".join(out)


THEMES = {
    "dark": {"bg": "#0d1117", "panel": "#161b22", "fg": "#e6edf3", "muted": "#8b949e", "accent": "#3fb950"},
    "light": {"bg": "#f6f8fa", "panel": "#e7ebef", "fg": "#1f2328", "muted": "#57606a", "accent": "#1a7f37"},
}
FONT = "'JetBrains Mono', Menlo, Consolas, monospace"
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def credit(svg, on=True):
    if not on:
        return svg
    return svg.replace("</svg>", '<text x="1160" y="44" font-size="16" fill="#6e7681" text-anchor="end">%s</text>\n</svg>' % CREDIT)


def svg_card(s, theme="dark"):
    """Names and counts only: never a command line."""
    t = THEMES[theme]
    a = s["archetype"]
    el = []

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    el.append('<rect width="1200" height="630" fill="%s"/>' % t["bg"])
    el.append('<rect x="0" y="0" width="12" height="630" fill="%s"/>' % t["accent"])
    text(60, 72, ("$ MY TERMINAL IN %d" % s["year"]) if s["year"] else "$ MY TERMINAL, WHOLE HISTORY", 24, t["accent"], "700")
    text(60, 146, fit(a["name"], 26), 64, t["fg"], "800")
    text(60, 190, fit(a["rule"], 72), 24, t["muted"])
    tiles = [(short(s["commands"]), "commands"), (short(s["unique_commands"]), "unique"),
             (short(s["sudo"]), "sudo"), (short(s["rm_rf"]), "rm -rf")]
    for i, (big, label) in enumerate(tiles):
        x = 60 + i * 275
        el.append('<rect x="%d" y="222" width="255" height="124" rx="14" fill="%s"/>' % (x, t["panel"]))
        text(x + 24, 292, big, 48, t["fg"], "800")
        text(x + 24, 328, label, 22, t["muted"])
    text(60, 398, "Top commands", 24, t["fg"], "700")
    top = s["top_commands"][:5]
    peak = top[0]["count"] if top else 1
    for i, c in enumerate(top):
        y = 418 + i * 34
        w = max(4, int(260 * c["count"] / peak))
        el.append('<rect x="60" y="%d" width="%d" height="22" rx="5" fill="%s"/>' % (y, w, t["accent"]))
        text(72 + w, y + 18, "%s %s" % (fit(c["command"], 16), short(c["count"])), 20, t["fg"])
    if s["timestamps"]:
        text(640, 398, "When I type", 24, t["fg"], "700")
        hp = max(s["hours"]) or 1
        for h, c in enumerate(s["hours"]):
            bh = max(2, int(110 * c / hp))
            el.append('<rect x="%d" y="%d" width="16" height="%d" rx="3" fill="%s"/>'
                      % (640 + h * 21, 540 - bh, bh, t["accent"] if c == hp else t["muted"]))
        for h in (0, 6, 12, 18):
            text(640 + h * 21, 566, "%02d" % h, 18, t["muted"])
    else:
        text(640, 398, "Favourite git moves", 24, t["fg"], "700")
        for i, g in enumerate(s["git_subcommands"][:4]):
            text(640, 440 + i * 34, "git %s  %s" % (fit(g["subcommand"], 18), short(g["count"])), 22, t["fg"])
        if not s["git_subcommands"]:
            text(640, 440, "no git in this history", 22, t["muted"])
        text(640, 580, "no timestamps, so no clock stats", 18, t["muted"])
    foot = []
    if s["typos"]:
        foot.append("typo of the year: %s (%d)" % (s["typos"][0]["typed"], s["typos"][0]["count"]))
    if s["favourite_flag"]:
        foot.append("favourite flag %s" % s["favourite_flag"]["flag"])
    foot.append("longest command %d chars" % s["longest_command_chars"])
    if s["timestamps"]:
        foot.append("%.0f%% after midnight" % s["after_midnight_pct"])
    text(60, 612, fit("  ·  ".join(foot), 95), 20, t["muted"])
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" '
            'font-family="%s">\n<title>%s</title>\n%s\n</svg>\n'
            % (escape(FONT, {'"': "&quot;"}), escape("My terminal %s: %s" % (period(s), a["name"])), "\n".join(el)))


# ---------------------------------------------------------------- main

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 report written, 1 read or write error, 2 no history or no commands")
    p.add_argument("--file", action="append", default=[])
    p.add_argument("--year", type=int)
    p.add_argument("--json", action="store_true")
    p.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--show-lines", action="store_true")
    args = p.parse_args(argv)

    files = [os.path.expanduser(f) for f in args.file] or default_files()
    if not files:
        print("No shell history found. Pass --file PATH (HISTFILE is usually not exported).", file=sys.stderr)
        return 2
    entries, sources = [], []
    for path in files:
        try:
            fmt, got = read_history(path)
        except OSError as e:
            print("could not read %s: %s" % (path, e), file=sys.stderr)
            return 1
        sources.append({"file": path, "format": fmt, "commands": len(got)})
        entries += got
    stats = compute(entries, args.year) if entries else None
    if not stats or not stats["commands"]:
        print("No commands in %s%s." % (", ".join(files), " for %d" % args.year if args.year else ""), file=sys.stderr)
        return 2
    if args.svg:
        try:
            with open(args.svg, "w", encoding="utf-8") as fh:
                fh.write(credit(svg_card(stats, args.theme), not args.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (args.svg, e), file=sys.stderr)
            return 1
    if args.show_lines and not args.md:
        show_lines(stats, entries if not stats["year"] else
                   [e for e in entries if e[0] is not None and dt.datetime.fromtimestamp(e[0], TZ).year == stats["year"]])
    if args.json:
        print(json.dumps(dict(stats, sources=sources), indent=2))
    elif args.md:
        print(markdown(stats))
    else:
        print("\n".join("read %s (%s, %d commands)" % (x["file"], x["format"], x["commands"]) for x in sources) + "\n")
        print(text_report(stats))
        if args.svg:
            print("\ncard written to " + args.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
