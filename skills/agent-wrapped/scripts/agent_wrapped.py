#!/usr/bin/env python3
"""Your year with AI coding agents, from local Claude Code and Codex session logs: a "wrapped" summary,
a shareable SVG card and a short markdown recap. Stdlib only, read-only, never touches the network.

Usage: python3 agent_wrapped.py [--path DIR ...] [--year YYYY | --since DATE --until DATE]
                                [--json] [--md] [--svg card.svg] [--theme dark|light] [--no-credit]
                                [--show-projects]
  --path DIR       log folders to read, searched recursively for *.jsonl (default: ~/.claude/projects
                   and ~/.codex/sessions, or $CLAUDE_CONFIG_DIR/projects and $CODEX_HOME/sessions).
                   Each file is read as Claude Code or Codex by its first line.
  --year YYYY      the year to wrap, in this machine's local time (default: this year)
  --since/--until  a date range instead (YYYY-MM-DD, both inclusive)
  --json           all stats as JSON on stdout
  --md             a short markdown recap on stdout, for a README or a post
  --svg FILE       write a 1200x630 card (dark by default, --theme light)
  --no-credit      leave the "made with agent-skills" line off the card
  --show-projects  include project folder names (basename only) in every output (off by default)
  --include-automated  also count sessions nobody typed into (scheduled tasks, loops) in sessions,
                   hours, longest session and archetype, without the human-span cap (off by default)

Prompt text is read only to count the fixed phrases in PHRASES; it is never printed or stored. No output
contains prompt text, file paths, tool input or output, or session titles. Skill and slash command names
appear in the text and JSON output only; the card and --md show their count.

Exit codes: 0 report written
            1 an output file could not be written
            2 no log folders, or no sessions (or only automated ones) in that period
"""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import json
import os
import re
import sys
from collections import Counter, defaultdict
from xml.sax.saxutils import escape

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
NIGHT = set(range(22, 24)) | set(range(0, 5))   # 22:00-04:59 local
IDLE = dt.timedelta(minutes=30)                  # a gap longer than this is a break, not work
PHRASES = ["fix it", "still broken", "doesn't work", "why", "no", "wtf", "undo", "revert", "try again",
           "continue", "go on", "yes", "please", "thanks", "thank you", "perfect", "lgtm", "ship it"]
PHRASE_RE = {p: re.compile(r"(?<![\w'])" + re.escape(p).replace(r"\ ", r"\s+") + r"(?![\w'])", re.I) for p in PHRASES}
FRUSTRATED = ("fix it", "still broken", "doesn't work", "wtf", "try again")
POLITE = ("please", "thanks", "thank you")
# Claude Code writes this into the tool result when the user declines a tool call (observed, not documented).
REJECT = "doesn't want to proceed with this tool use"
INTERRUPT = "[Request interrupted by user"
REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
COMMAND = re.compile(r"<command-name>/?([^<\s]+)</command-name>")
CODEX_TYPES = {"session_meta", "response_item", "event_msg", "turn_context", "compacted", "world_state"}


# ---------------------------------------------------------------- reading logs

def when(ts):
    """ISO 8601 timestamp (usually UTC with Z) to an aware datetime in local time, or None."""
    if not isinstance(ts, str):
        return None
    try:
        return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()  # py3.9 rejects "Z"
    except ValueError:
        return None


def jsonl(path):
    """Yield dicts from a JSONL file; blank, broken and non-object lines are skipped."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, dict):
                yield o


def log_files(paths, since):
    """All *.jsonl under the paths, skipping files last written before the period starts."""
    out = []
    for root in paths:
        root = os.path.expanduser(root)
        if os.path.isfile(root):
            out.append(root)
            continue
        for cur, dirs, files in os.walk(root):
            dirs.sort()
            out += [os.path.join(cur, f) for f in sorted(files) if f.endswith(".jsonl")]
    cutoff = dt.datetime.combine(since, dt.time()).timestamp()
    return [f for f in out if os.path.getmtime(f) >= cutoff]


def is_codex(path):
    for o in jsonl(path):
        return "payload" in o or o.get("type") in CODEX_TYPES or ("instructions" in o and "id" in o)
    return False


class Acc:
    """Everything counted across all files. Prompt text is never stored, only phrase hits."""

    def __init__(self, since, until):
        self.since, self.until = since, until
        self.activity = defaultdict(list)     # (agent, session) -> [datetime], main thread only
        self.human = defaultdict(list)        # session -> datetimes of typed prompts and slash commands
        self.prompts = 0
        self.prompt_sessions = Counter()
        self.scheduled = defaultdict(set)     # session -> datetimes of scheduled-task triggers (not a person)
        self.phrases = Counter()
        self.frustrated = self.polite = 0
        self.tools, self.skills, self.commands, self.models = Counter(), Counter(), Counter(), Counter()
        self.tokens = Counter()
        self.interruptions = self.rejections = 0
        self.projects = {}                    # session -> first cwd seen (agents cd around later)
        self.seen_lines, self.seen_msgs = set(), set()

    def inside(self, t):
        return t is not None and self.since <= t.date() <= self.until

    def prompt(self, key, t, text):
        text = REMINDER.sub("", text).strip()
        if not text:
            return
        self.prompts += 1
        self.prompt_sessions[key] += 1
        self.human[key].append(t)
        hits = {p for p, rx in PHRASE_RE.items() if rx.search(text)}
        self.phrases.update(hits)
        self.frustrated += bool(hits & set(FRUSTRATED))
        self.polite += bool(hits & set(POLITE))

    def tool(self, name):
        if not isinstance(name, str) or not name:
            return
        self.tools["MCP" if name.startswith("mcp__") else name] += 1  # MCP server names can name clients


def read_claude(path, acc):
    """Claude Code: one JSON object per line; user and assistant lines carry the conversation."""
    sub = "subagents" in path.split(os.sep)
    stem = os.path.splitext(os.path.basename(path))[0]
    for o in jsonl(path):
        kind = o.get("type")
        if kind not in ("user", "assistant"):
            continue  # titles, last-prompt, api-request and other metadata are never read
        uid = o.get("uuid")
        if uid:
            if uid in acc.seen_lines:  # resumed sessions copy earlier lines into the new file
                continue
            acc.seen_lines.add(uid)
        t = when(o.get("timestamp"))
        if not acc.inside(t):
            continue
        side = sub or bool(o.get("isSidechain"))
        key = ("claude", o.get("sessionId") or stem)
        msg = o.get("message") if isinstance(o.get("message"), dict) else {}
        content = msg.get("content")
        blocks = [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []
        if not side:
            acc.activity[key].append(t)
            if isinstance(o.get("cwd"), str) and o["cwd"]:
                acc.projects.setdefault(key, o["cwd"])
        if kind == "assistant":
            mid = msg.get("id") or uid
            if mid not in acc.seen_msgs:  # one message is split over several lines, each with the same usage
                acc.seen_msgs.add(mid)
                model = msg.get("model")
                if isinstance(model, str) and model and not model.startswith("<"):
                    acc.models[model] += 1
                u = msg.get("usage") if isinstance(msg.get("usage"), dict) else {}
                num = lambda k: u.get(k) if isinstance(u.get(k), int) else 0  # noqa: E731
                acc.tokens["in"] += num("input_tokens") + num("cache_creation_input_tokens") + num("cache_read_input_tokens")
                acc.tokens["cached"] += num("cache_read_input_tokens")
                acc.tokens["out"] += num("output_tokens")
            for b in blocks:
                if b.get("type") == "tool_use":
                    acc.tool(b.get("name"))
                    skill = (b.get("input") or {}).get("skill") if b.get("name") == "Skill" else None
                    if isinstance(skill, str) and skill:
                        acc.skills[skill] += 1
            continue
        if side or o.get("isMeta") or o.get("isCompactSummary"):
            continue
        results = [b for b in blocks if b.get("type") == "tool_result"]
        for b in results:
            if REJECT in json.dumps(b.get("content"), ensure_ascii=False):
                acc.rejections += 1
        if isinstance(content, str):
            text = content
        else:
            text = "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text" and isinstance(b.get("text"), str))
        text = REMINDER.sub("", text).strip()  # reminders get prepended to real prompts
        if text.startswith(INTERRUPT):
            acc.interruptions += 1
            continue
        if text.startswith("<"):
            m = COMMAND.search(text)
            if m:  # a typed slash command: a human action, but not a prompt
                acc.commands[m.group(1)] += 1
                acc.human[key].append(t)
            elif text.startswith("<scheduled-task"):
                acc.scheduled[key].add(t)
            continue  # task notifications, scheduled tasks, reminders, local command output
        acc.prompt(key, t, text)


def read_codex(path, acc):
    """Codex CLI rollout files: {"timestamp", "type", "payload"} per line. Older files put the items
    directly on each line after a header {"id", "timestamp", "instructions"}; both are read."""
    key, side, last_usage, file_t = ("codex", path), False, None, None
    for o in jsonl(path):
        p = o.get("payload") if isinstance(o.get("payload"), dict) else None
        kind = o.get("type")
        if p is None and "payload" not in o:  # legacy layout: the item is the line itself
            if "instructions" in o and "id" in o:
                file_t = when(o.get("timestamp"))
                key = ("codex", o.get("id") or path)
                continue
            p, kind = o, "response_item"
        p = p or {}
        t = when(o.get("timestamp")) or file_t
        if kind == "session_meta" and key[1] == path:  # before the date check: it marks the whole file
            key = ("codex", p.get("id") or p.get("session_id") or path)  # later session_meta lines are copies
            side = bool(p.get("parent_thread_id"))  # observed with source "subagent"
            if not side and isinstance(p.get("cwd"), str) and p["cwd"]:
                acc.projects.setdefault(key, p["cwd"])
        if not acc.inside(t):
            continue
        if not side:
            acc.activity[key].append(t)
        ptype = p.get("type")
        if kind == "turn_context" and isinstance(p.get("model"), str) and p["model"]:
            acc.models[p["model"]] += 1
        elif kind == "event_msg" and ptype == "user_message" and not side:
            if isinstance(p.get("message"), str):
                acc.prompt(key, t, p["message"])
        elif kind == "event_msg" and ptype == "token_count":
            usage = (p.get("info") or {}).get("total_token_usage")
            if isinstance(usage, dict):
                last_usage = usage  # cumulative per session: keep the last, never sum
        elif kind == "event_msg" and ptype == "turn_aborted":
            acc.interruptions += 1
        elif kind == "response_item" and ptype in ("function_call", "custom_tool_call", "local_shell_call"):
            acc.tool(p.get("name") or "shell")
        elif kind == "response_item" and ptype == "message" and p.get("role") == "user" and "payload" not in o and not side:
            text = "\n".join(c.get("text", "") for c in p.get("content") or [] if isinstance(c, dict)
                             and isinstance(c.get("text"), str))
            if text.strip() and not text.lstrip().startswith("<"):  # legacy: skip injected context blocks
                acc.prompt(key, t, text)
    if last_usage:
        num = lambda k: last_usage.get(k) if isinstance(last_usage.get(k), int) else 0  # noqa: E731
        acc.tokens["in"] += num("input_tokens")  # Codex input_tokens already include the cached part
        acc.tokens["cached"] += num("cached_input_tokens")
        acc.tokens["out"] += num("output_tokens")


# ---------------------------------------------------------------- stats

def active_minutes(times):
    """Minutes between consecutive events, leaving out gaps longer than IDLE (heuristic)."""
    times = sorted(times)
    total = sum((b - a for a, b in zip(times, times[1:]) if b - a <= IDLE), dt.timedelta())
    return int(total.total_seconds() // 60)


def longest_streak(days):
    best, start, run_start, prev = 0, None, None, None
    for d in sorted(days):
        run_start = d if prev is None or (d - prev).days != 1 else run_start
        prev = d
        length = (d - run_start).days + 1
        if length > best:
            best, start = length, run_start
    end = start + dt.timedelta(days=best - 1) if start else None
    return best, start, end


def pct(part, whole):
    return round(100.0 * part / whole, 1) if whole else 0.0


def human_span(times, human, scheduled=()):
    """Activity that follows a human action: from each typed prompt or command, the agent work after it
    until the first gap over IDLE or the next scheduled-task trigger. Work before the first prompt, and
    loops kept alive by scheduled tasks, are left out (heuristic)."""
    times, keep = sorted(times), set()
    for h in sorted(human):
        keep.add(h)
        prev = h
        for t in times[bisect.bisect_right(times, h):]:
            if t - prev > IDLE or t in scheduled:
                break
            keep.add(t)
            prev = t
    return sorted(keep)


def compute(acc, label, show_projects=False, include_automated=False):
    hours, weekdays, months = [0] * 24, [0] * 7, [0] * 12
    human = [t for ts in acc.human.values() for t in ts]
    if include_automated:
        kept = dict(acc.activity)
    else:  # sessions nobody typed into (scheduled tasks, loops) are not a person's time
        kept = {k: human_span(ts, acc.human[k], acc.scheduled.get(k, ())) for k, ts in acc.activity.items() if acc.human.get(k)}
    automated = sum(1 for k in acc.activity if not acc.human.get(k))
    for t in human:
        hours[t.hour] += 1
        weekdays[t.weekday()] += 1
        months[t.month - 1] += 1
    n = len(human)
    days = {t.date() for t in human}
    streak, s_start, s_end = longest_streak(days)
    every = [t for ts in kept.values() for t in ts]
    longest = None
    for key, ts in kept.items():
        mins = active_minutes(ts)
        if longest is None or mins > longest["minutes"]:
            longest = {"minutes": mins, "date": min(ts).date().isoformat(), "agent": key[0],
                       "days": len({t.date() for t in ts}),  # resumed sessions can span weeks
                       "prompts": acc.prompt_sessions[key]}
    busy_month = max(range(12), key=lambda i: (months[i], -i))
    busy_day = max(range(7), key=lambda i: (weekdays[i], -i))
    busy_hour = max(range(24), key=lambda i: (hours[i], -i))
    sessions = len(kept)
    tool_total = sum(acc.tools.values())
    names = {os.path.basename(c.rstrip("/\\")) or c for k, c in acc.projects.items() if k in kept}
    s = {
        "period": label,
        "sessions": sessions,
        "agents": dict(Counter(k[0] for k in kept)),
        "automated_sessions": 0 if include_automated else automated,
        "active_days": len(days),
        "longest_streak": {"days": streak, "start": s_start.isoformat() if s_start else None,
                           "end": s_end.isoformat() if s_end else None},
        # Union of all sessions, so two sessions running side by side are not counted twice.
        "hours": round(active_minutes(every) / 60.0, 1),
        "longest_session": longest,
        "prompts": acc.prompts,
        "prompts_per_session": round(acc.prompts / sessions, 1) if sessions else 0.0,
        "slash_commands": sum(acc.commands.values()),
        "skill_calls": sum(acc.skills.values()),
        "busiest_month": {"month": MONTHS[busy_month], "prompts": months[busy_month]},
        "busiest_weekday": {"day": DAYS[busy_day], "prompts": weekdays[busy_day]},
        "busiest_hour": {"hour": busy_hour, "prompts": hours[busy_hour]},
        "months": months, "weekdays": weekdays, "hour_chart": hours,
        "night_owl_pct": pct(sum(hours[h] for h in NIGHT), n),
        "weekend_pct": pct(weekdays[5] + weekdays[6], n),
        "tool_calls": tool_total,
        "tools": [{"tool": k, "calls": v, "pct": pct(v, tool_total)} for k, v in acc.tools.most_common(10)],
        "skills": [{"skill": k, "calls": v} for k, v in acc.skills.most_common(5)],
        "commands": [{"command": k, "uses": v} for k, v in acc.commands.most_common(5)],
        "models": [{"model": k, "messages": v} for k, v in acc.models.most_common(5)],
        "tokens": {"in": acc.tokens["in"], "cached": acc.tokens["cached"], "out": acc.tokens["out"]},
        "interruptions": acc.interruptions, "rejections": acc.rejections,
        "phrases": [{"phrase": p, "prompts": c} for p, c in sorted(acc.phrases.items(), key=lambda kv: (-kv[1], PHRASES.index(kv[0])))],
        "frustrated_pct": pct(acc.frustrated, acc.prompts),
        "polite_pct": pct(acc.polite, acc.prompts),
        "projects": len(names),
    }
    if show_projects:
        s["project_names"] = sorted(names)
    s["archetype"] = archetype(s)
    return s


def archetype(s):
    """First matching rule wins; the rule text is shown next to the title."""
    p, sessions = s["prompts"], s["sessions"]
    if sessions < 5:
        return {"name": "The First Contact", "rule": "fewer than 5 sessions, just getting started"}
    stops = s["interruptions"] + s["rejections"]
    avg = s["hours"] * 60 / sessions
    rules = [
        (s["night_owl_pct"] >= 30, "The Night Owl", "%.0f%% of prompts between 22:00 and 05:00" % s["night_owl_pct"]),
        (p and stops >= 0.10 * p, "The Micromanager", "stopped the agent %d times, once every %.0f prompts" % (stops, p / max(stops, 1))),
        (p and s["tool_calls"] >= 25 * p, "The Delegator", "%.0f tool calls per prompt: whole tasks handed over" % (s["tool_calls"] / max(p, 1))),
        (sessions >= 20 and avg <= 10, "The Speedrunner", "%.0f active minutes per session on average" % avg),
        (s["frustrated_pct"] >= 15, "The Bug Hunter", "%.0f%% of prompts say \"fix it\", \"still broken\" or worse" % s["frustrated_pct"]),
        (s["polite_pct"] >= 15, "The Polite One", "please or thanks in %.0f%% of prompts" % s["polite_pct"]),
        (s["weekend_pct"] >= 35, "The Weekend Warrior", "%.0f%% of prompts on Saturday or Sunday" % s["weekend_pct"]),
        (s["longest_streak"]["days"] >= 14, "The Streak Machine", "%d days in a row with a prompt" % s["longest_streak"]["days"]),
    ]
    for hit, name, rule in rules:
        if hit:
            return {"name": name, "rule": rule}
    return {"name": "The Pair Programmer", "rule": "no single habit dominated: steady all year"}


# ---------------------------------------------------------------- output

def short(n):
    for div, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "k")):
        if n >= div:
            v = n / div
            return (("%.1f" % v).rstrip("0").rstrip(".") if v < 100 else "%d" % v) + suffix
    return str(int(n)) if float(n).is_integer() else str(n)


def fit(text, chars):
    return text if len(text) <= chars else text[:chars - 1] + "…"


def agents_line(s):
    names = {"claude": "Claude Code", "codex": "Codex"}
    return ", ".join("%s %d" % (names.get(k, k), v) for k, v in sorted(s["agents"].items()))


def automated_note(s):
    n = s["automated_sessions"]
    return " (+%s automated session%s: tools and tokens only)" % ("{:,}".format(n), "" if n == 1 else "s") if n else ""


def text_report(s):
    a, ls, tok = s["archetype"], s["longest_session"], s["tokens"]
    lines = ["Your %s with AI agents: %s (%s)" % (s["period"], a["name"], a["rule"]), "",
             "sessions       %d (%s)%s" % (s["sessions"], agents_line(s), automated_note(s)),
             "hours          %.1f (idle gaps over 30 min left out)" % s["hours"],
             "prompts        %d typed, %.1f per session, %d slash commands" % (s["prompts"], s["prompts_per_session"], s["slash_commands"]),
             "active days    %d" % s["active_days"],
             "longest streak %d days (%s to %s)" % (s["longest_streak"]["days"], s["longest_streak"]["start"], s["longest_streak"]["end"]),
             "longest session %d min over %d day(s) from %s, %d prompts" % (ls["minutes"], ls["days"], ls["date"], ls["prompts"]),
             "busiest        %s, %s, %02d:00" % (s["busiest_month"]["month"], s["busiest_weekday"]["day"], s["busiest_hour"]["hour"]),
             "night owl %.0f%%  weekends %.0f%%" % (s["night_owl_pct"], s["weekend_pct"]),
             "tools          %d calls: " % s["tool_calls"] + ", ".join("%s %d" % (t["tool"], t["calls"]) for t in s["tools"][:6]),
             "skills         " + (", ".join("%s (%d)" % (k["skill"], k["calls"]) for k in s["skills"]) or "none"),
             "commands       " + (", ".join("/%s (%d)" % (c["command"], c["uses"]) for c in s["commands"]) or "none"),
             "models         " + ", ".join("%s (%d)" % (m["model"], m["messages"]) for m in s["models"]),
             "tokens         %s in (%s cached), %s out" % (short(tok["in"]), short(tok["cached"]), short(tok["out"])),
             "stopped agent  %d interruptions, %d rejected tool calls" % (s["interruptions"], s["rejections"]),
             "phrases        " + (", ".join('"%s" %d' % (p["phrase"], p["prompts"]) for p in s["phrases"][:8]) or "none"),
             "projects       %d" % s["projects"] + (": " + ", ".join(s["project_names"]) if s.get("project_names") else ""),
             "weekdays       " + "  ".join("%s %d" % (d, c) for d, c in zip(DAYS, s["weekdays"])),
             "hour chart     " + " ".join(str(h) for h in s["hour_chart"])]
    return "\n".join(lines)


def markdown(s):
    a, tok = s["archetype"], s["tokens"]
    out = ["## My %s with AI agents: %s" % (s["period"], a["name"]), "",
           "- %d sessions (%s), about %s hours, %d prompts" % (s["sessions"], agents_line(s), short(s["hours"]), s["prompts"]),
           ] + (["- " + automated_note(s).strip(" ()")] if s["automated_sessions"] else []) + [
           "- %d active days, longest streak %d days, longest session %d minutes over %d day(s)" % (
               s["active_days"], s["longest_streak"]["days"], s["longest_session"]["minutes"], s["longest_session"]["days"]),
           "- Busiest month: %s. %.0f%% of prompts on weekends, %.0f%% between 22:00 and 05:00" % (
               s["busiest_month"]["month"], s["weekend_pct"], s["night_owl_pct"])]
    if s["tools"]:
        out.append("- Top tools: " + ", ".join("%s (%.0f%%)" % (t["tool"], t["pct"]) for t in s["tools"][:3]))
    if s["models"]:
        out.append("- Models: " + ", ".join(m["model"] for m in s["models"][:3]))
    if tok["out"]:
        out.append("- %s tokens in, %s out" % (short(tok["in"]), short(tok["out"])))
    if s["skill_calls"] or s["slash_commands"]:
        out.append("- %d skill calls, %d slash commands" % (s["skill_calls"], s["slash_commands"]))
    if s["phrases"]:
        out.append("- Most typed: " + ", ".join('"%s" (%d)' % (p["phrase"], p["prompts"]) for p in s["phrases"][:3]))
    if s["interruptions"] or s["rejections"]:
        out.append("- Stopped the agent %d times, rejected %d tool calls" % (s["interruptions"], s["rejections"]))
    out.append("- %d projects" % s["projects"] + (": " + ", ".join(s["project_names"]) if s.get("project_names") else ""))
    out += ["", "_%s: %s._" % (a["name"], a["rule"])]
    return "\n".join(out)


THEMES = {
    "dark": {"bg": "#111318", "panel": "#1c1f27", "fg": "#f4f4f5", "muted": "#a1a1aa", "accent": "#a78bfa"},
    "light": {"bg": "#faf7f2", "panel": "#efe9df", "fg": "#18181b", "muted": "#52525b", "accent": "#6d28d9"},
}
FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def credit(svg, on=True):
    """Sign the card in its free top-right corner so a shared card links back; --no-credit turns it off."""
    if not on:
        return svg
    return svg.replace("</svg>", '<text x="1160" y="44" font-size="16" fill="#71717a" text-anchor="end">%s</text>\n</svg>' % CREDIT)


def svg_card(s, theme="dark"):
    t = THEMES[theme]
    a = s["archetype"]
    el = []

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    el.append('<rect width="1200" height="630" fill="%s"/>' % t["bg"])
    el.append('<rect x="0" y="0" width="12" height="630" fill="%s"/>' % t["accent"])
    text(60, 72, fit("MY %s WITH AI AGENTS" % s["period"].upper(), 50), 24, t["accent"], "700")
    text(60, 148, fit(a["name"], 28), 68, t["fg"], "800")
    text(60, 192, fit(a["rule"], 80), 24, t["muted"])
    tiles = [(short(s["sessions"]), "sessions"), (short(round(s["hours"])) if s["hours"] >= 10 else str(s["hours"]), "hours"),
             (short(s["prompts"]), "prompts"), (str(s["longest_streak"]["days"]), "day streak")]
    for i, (big, label) in enumerate(tiles):
        x = 60 + i * 275
        el.append('<rect x="%d" y="225" width="255" height="130" rx="14" fill="%s"/>' % (x, t["panel"]))
        text(x + 24, 298, big, 48 if len(big) <= 7 else 36, t["fg"], "800")
        text(x + 24, 334, label, 22, t["muted"])
    text(60, 410, "Top tools", 24, t["fg"], "700")
    for i, tool in enumerate(s["tools"][:3]):
        y = 440 + i * 46
        w = max(4, int(300 * tool["pct"] / 100.0))
        el.append('<rect x="60" y="%d" width="%d" height="26" rx="6" fill="%s"/>' % (y, w, t["accent"]))
        text(72 + w, y + 21, fit("%s %.0f%%" % (tool["tool"], tool["pct"]), 22), 22, t["fg"])
    if not s["tools"]:
        text(60, 460, "no tool calls logged", 22, t["muted"])
    text(640, 410, "When I prompt", 24, t["fg"], "700")
    peak = max(s["hour_chart"]) or 1
    for h, c in enumerate(s["hour_chart"]):
        bh = max(2, int(110 * c / peak))
        el.append('<rect x="%d" y="%d" width="16" height="%d" rx="3" fill="%s"/>'
                  % (640 + h * 21, 552 - bh, bh, t["accent"] if c == peak else t["muted"]))
    for h in (0, 6, 12, 18):
        text(640 + h * 21, 580, "%02d" % h, 18, t["muted"])
    foot = ["busiest month %s" % s["busiest_month"]["month"]]
    if s["tokens"]["out"]:
        foot.append("%s tokens out" % short(s["tokens"]["out"]))
    if s["models"]:
        foot.append("top model %s" % s["models"][0]["model"])
    if s["phrases"]:
        foot.append('said "%s" %d times' % (s["phrases"][0]["phrase"], s["phrases"][0]["prompts"]))
    foot.append("%d projects" % s["projects"])
    if s["automated_sessions"]:
        foot.append("+%s automated sessions" % short(s["automated_sessions"]))
    text(60, 612, fit("  ·  ".join(foot), 95), 20, t["muted"])
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" '
            'font-family="%s">\n<title>%s</title>\n%s\n</svg>\n'
            % (escape(FONT, {'"': "&quot;"}), escape("My %s with AI agents: %s" % (s["period"], a["name"])), "\n".join(el)))


# ---------------------------------------------------------------- main

def default_paths():
    claude = os.path.join(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude", "projects")
    codex = os.path.join(os.environ.get("CODEX_HOME") or "~/.codex", "sessions")
    return [claude, codex]


def day(text):
    return dt.date.fromisoformat(text)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 report written, 1 write error, 2 no logs or no sessions found")
    p.add_argument("--path", nargs="+", action="extend")
    p.add_argument("--year", type=int, default=dt.date.today().year)
    p.add_argument("--since", type=day)
    p.add_argument("--until", type=day)
    p.add_argument("--json", action="store_true")
    p.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--show-projects", action="store_true")
    p.add_argument("--include-automated", action="store_true",
                   help="count sessions with no typed prompt in sessions, hours and charts, uncapped")
    args = p.parse_args(argv)

    if args.since or args.until:
        since, until = args.since or dt.date(1970, 1, 1), args.until or dt.date.today()
        label = "%s to %s" % (args.since.isoformat() if args.since else "start", until.isoformat())
    else:
        since, until, label = dt.date(args.year, 1, 1), dt.date(args.year, 12, 31), str(args.year)
    paths = [x for x in (args.path or default_paths()) if os.path.exists(os.path.expanduser(x))]
    if not paths:
        print("No agent logs found in: " + ", ".join(args.path or default_paths()), file=sys.stderr)
        return 2
    acc = Acc(since, until)
    for f in log_files(paths, since):
        try:
            (read_codex if is_codex(f) else read_claude)(f, acc)
        except OSError as e:
            print("skipped %s: %s" % (f, e), file=sys.stderr)
    if not acc.activity:
        print("No agent sessions in %s under: %s" % (label, ", ".join(paths)), file=sys.stderr)
        return 2
    if not acc.human and not args.include_automated:
        print("Only automated sessions in %s (no typed prompts); rerun with --include-automated" % label, file=sys.stderr)
        return 2
    stats = compute(acc, label, args.show_projects, args.include_automated)
    if args.svg:
        try:
            with open(args.svg, "w", encoding="utf-8") as fh:
                fh.write(credit(svg_card(stats, args.theme), not args.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (args.svg, e), file=sys.stderr)
            return 1
    if args.json:
        print(json.dumps(stats, indent=2))
    elif args.md:
        print(markdown(stats))
    else:
        print(text_report(stats))
        if args.svg:
            print("\ncard written to " + args.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
