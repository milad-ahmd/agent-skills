#!/usr/bin/env python3
"""Tests for agent_wrapped.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/agent-wrapped/scripts -p 'test_*.py'
Every fixture is synthetic JSONL written to a temp dir, shaped like the Claude Code and Codex logs
described in references/sources.md. Local time is pinned to UTC so hour and year checks are stable.
"""
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout

os.environ["TZ"] = "UTC"
time.tzset()

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import agent_wrapped as aw  # noqa: E402

SECRETS = ("hunter2-prompt", "acme-secret-proj", "invoice_leak.py", "TOPSECRET-RESULT", "Clandestine title")


def ts(day, hm="10:00"):
    return "2026-%sT%s:00.000Z" % (day, hm)


class Claude:
    """Builds one Claude Code session file: user and assistant lines plus metadata noise."""

    def __init__(self, root, session="s1", project="-home-ada-proj", sub=False, cwd="/home/ada/proj"):
        d = os.path.join(root, "claude", project, *(["parent", "subagents"] if sub else []))
        os.makedirs(d, exist_ok=True)
        self.path = os.path.join(d, session + ".jsonl")
        self.session, self.cwd, self.n, self.lines = session, cwd, 0, []

    def add(self, obj):
        self.n += 1
        base = {"uuid": "%s-%d" % (self.session, self.n), "sessionId": self.session, "cwd": self.cwd,
                "isSidechain": False, "userType": "external"}
        base.update(obj)
        self.lines.append(json.dumps(base))
        return self

    def user(self, when, content, **extra):
        return self.add(dict({"type": "user", "timestamp": when, "message": {"role": "user", "content": content}}, **extra))

    def assistant(self, when, blocks=None, mid=None, model="claude-test-1", usage=None, **extra):
        msg = {"id": mid or "msg-%s-%d" % (self.session, self.n), "model": model, "role": "assistant",
               "content": blocks or [{"type": "text", "text": "ok"}],
               "usage": usage or {"input_tokens": 10, "cache_creation_input_tokens": 5,
                                  "cache_read_input_tokens": 100, "output_tokens": 20}}
        return self.add(dict({"type": "assistant", "timestamp": when, "message": msg}, **extra))

    def tool(self, when, name, inp=None, **kw):
        return self.assistant(when, [{"type": "tool_use", "id": "t", "name": name, "input": inp or {}}], **kw)

    def raw(self, text):
        self.lines.append(text)
        return self

    def write(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(self.lines) + "\n")
        return self.path


class Codex:
    def __init__(self, root, name="rollout-2026-03-01T10-00-00-abc.jsonl", parent=None, cwd="/home/ada/cx"):
        d = os.path.join(root, "codex", "2026", "03", "01")
        os.makedirs(d, exist_ok=True)
        self.path = os.path.join(d, name)
        meta = {"id": name, "cwd": cwd, "originator": "codex_cli_rs"}
        if parent:
            meta["parent_thread_id"] = parent
        self.lines = [self.line("2026-03-01T10:00:00.000Z", "session_meta", meta)]

    @staticmethod
    def line(when, kind, payload):
        return json.dumps({"timestamp": when, "type": kind, "payload": payload})

    def add(self, when, kind, payload):
        self.lines.append(self.line(when, kind, payload))
        return self

    def write(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(self.lines) + "\n")
        return self.path


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = aw.main(list(args))
        return code, out.getvalue(), err.getvalue()

    def stats(self, *args):
        code, out, err = self.run_main("--path", self.tmp, "--year", "2026", "--json", *args)
        self.assertEqual(code, 0, err)
        return json.loads(out)


class TestClaude(Base):
    def test_basic_counts(self):
        c = Claude(self.tmp)
        c.user(ts("03-02"), "add a login page").tool(ts("03-02", "10:01"), "Bash").tool(ts("03-02", "10:02"), "Read")
        c.user(ts("03-02", "10:05"), [{"type": "text", "text": "now tests please"}]).tool(ts("03-02", "10:06"), "Bash")
        c.add({"type": "ai-title", "aiTitle": "x"}).add({"type": "last-prompt", "lastPrompt": "x"})
        c.write()
        s = self.stats()
        self.assertEqual((s["sessions"], s["prompts"], s["tool_calls"]), (1, 2, 3))
        self.assertEqual(s["tools"][0], {"tool": "Bash", "calls": 2, "pct": 66.7})
        self.assertEqual(s["models"], [{"model": "claude-test-1", "messages": 3}])
        self.assertEqual(s["agents"], {"claude": 1})
        self.assertEqual(s["hours"], 0.1)  # 6 active minutes

    def test_split_message_usage_counted_once(self):
        c = Claude(self.tmp)
        c.user(ts("03-02"), "go")
        for block in ("thinking", "text", "tool_use"):
            c.assistant(ts("03-02", "10:01"), [{"type": block, "name": "Edit"}], mid="same-id")
        c.write()
        s = self.stats()
        self.assertEqual(s["tokens"], {"in": 115, "cached": 100, "out": 20})
        self.assertEqual(s["models"][0]["messages"], 1)
        self.assertEqual(s["tool_calls"], 1)

    def test_resumed_session_duplicate_uuids_counted_once(self):
        a = Claude(self.tmp, "s1")
        a.user(ts("03-02"), "first prompt").write()
        b = Claude(self.tmp, "s2")
        b.lines = list(a.lines)  # a resumed session starts with a copy of the old lines
        b.user(ts("03-03"), "second prompt").write()
        s = self.stats()
        self.assertEqual(s["prompts"], 2)
        self.assertEqual(s["sessions"], 2)

    def test_sidechains_and_subagents_not_prompts_or_sessions(self):
        Claude(self.tmp).user(ts("03-02"), "real prompt").write()
        sub = Claude(self.tmp, "agent-1", sub=True)
        sub.user(ts("03-02", "10:01"), "agent briefing").tool(ts("03-02", "10:02"), "Grep").write()
        side = Claude(self.tmp, "s3")
        side.user(ts("03-02", "11:00"), "sidechain prompt", isSidechain=True).write()
        s = self.stats()
        self.assertEqual((s["prompts"], s["sessions"]), (1, 1))
        self.assertEqual(s["tools"][0]["tool"], "Grep")  # agent work still counts as tool calls

    def test_injected_text_is_not_a_prompt(self):
        c = Claude(self.tmp)
        c.user(ts("03-02"), "<scheduled-task>run nightly</scheduled-task>")
        c.user(ts("03-02"), "<task-notification>done</task-notification>")
        c.user(ts("03-02"), "Caveat: generated", isMeta=True)
        c.user(ts("03-02"), "summary of earlier", isCompactSummary=True)
        c.user(ts("03-02"), [{"type": "tool_result", "tool_use_id": "t", "content": "output"}])
        c.user(ts("03-02"), [{"type": "text", "text": "<system-reminder>please continue</system-reminder>\nwhy"}])
        c.write()
        s = self.stats()
        self.assertEqual(s["prompts"], 1)
        self.assertEqual([p["phrase"] for p in s["phrases"]], ["why"])  # reminder text stripped

    def test_slash_commands_and_skills(self):
        c = Claude(self.tmp)
        c.user(ts("03-02"), "<command-message>review</command-message>\n<command-name>/review</command-name>")
        c.tool(ts("03-02", "10:01"), "Skill", {"skill": "dev-wrapped"})
        c.tool(ts("03-02", "10:02"), "mcp__acme__search")
        c.write()
        s = self.stats()
        self.assertEqual(s["commands"], [{"command": "review", "uses": 1}])
        self.assertEqual(s["skills"], [{"skill": "dev-wrapped", "calls": 1}])
        self.assertEqual((s["prompts"], s["slash_commands"], s["active_days"]), (0, 1, 1))
        self.assertIn("MCP", [t["tool"] for t in s["tools"]])
        self.assertNotIn("acme", json.dumps(s))

    def test_interruptions_and_rejections(self):
        c = Claude(self.tmp)
        c.user(ts("03-02"), "do it")
        c.user(ts("03-02"), [{"type": "text", "text": "[Request interrupted by user]"}])
        c.user(ts("03-02"), [{"type": "text", "text": "[Request interrupted by user for tool use]"}])
        c.user(ts("03-02"), [{"type": "tool_result", "is_error": True, "content":
                              "The user doesn't want to proceed with this tool use. The tool use was rejected."}])
        c.write()
        s = self.stats()
        self.assertEqual((s["interruptions"], s["rejections"], s["prompts"]), (2, 1, 1))

    def test_malformed_lines_skipped(self):
        c = Claude(self.tmp)
        c.raw("{not json").raw("").raw("[1, 2]").raw('"just a string"')
        c.add({"type": "user", "timestamp": "yesterday", "message": {"content": "bad time"}})
        c.add({"type": "user", "timestamp": ts("03-02"), "message": "not a dict"})
        c.add({"type": "assistant", "timestamp": ts("03-02"), "message": {"content": [1, None, {"type": "tool_use"}]}})
        c.user(ts("03-02"), "good prompt")
        c.write()
        s = self.stats()
        self.assertEqual(s["prompts"], 1)
        self.assertEqual(s["tool_calls"], 0)


class TestCodex(Base):
    def test_rollout_format(self):
        cx = Codex(self.tmp)
        cx.add("2026-03-01T10:00:01.000Z", "turn_context", {"model": "gpt-test", "cwd": "/home/ada/cx"})
        cx.add("2026-03-01T10:00:02.000Z", "response_item", {"type": "message", "role": "user",
                                                             "content": [{"type": "input_text", "text": "<environment_context>"}]})
        cx.add("2026-03-01T10:00:02.000Z", "event_msg", {"type": "user_message", "message": "fix it please"})
        cx.add("2026-03-01T10:00:03.000Z", "response_item", {"type": "function_call", "name": "exec", "arguments": "{}"})
        cx.add("2026-03-01T10:00:04.000Z", "response_item", {"type": "custom_tool_call", "name": "apply_patch", "input": ""})
        cx.add("2026-03-01T10:00:05.000Z", "event_msg", {"type": "token_count", "info": None})
        for i, n in enumerate((100, 300)):
            cx.add("2026-03-01T10:01:0%d.000Z" % i, "event_msg", {"type": "token_count", "info": {"total_token_usage": {
                "input_tokens": n, "cached_input_tokens": n // 2, "output_tokens": n // 10}}})
        cx.add("2026-03-01T10:02:00.000Z", "event_msg", {"type": "turn_aborted", "reason": "interrupted"})
        cx.add("2026-03-01T10:03:00.000Z", "mystery_future_type", {"x": 1})
        cx.write()
        s = self.stats()
        self.assertEqual((s["sessions"], s["prompts"], s["tool_calls"], s["interruptions"]), (1, 1, 2, 1))
        self.assertEqual(s["agents"], {"codex": 1})
        self.assertEqual(s["models"], [{"model": "gpt-test", "messages": 1}])
        self.assertEqual(s["tokens"], {"in": 300, "cached": 150, "out": 30})  # last cumulative total only
        self.assertEqual({p["phrase"] for p in s["phrases"]}, {"fix it", "please"})

    def test_forked_thread_is_not_a_session(self):
        Codex(self.tmp).add("2026-03-01T10:00:02.000Z", "event_msg", {"type": "user_message", "message": "hi"}).write()
        Codex(self.tmp, "rollout-child.jsonl", parent="abc").add(
            "2026-03-01T10:00:03.000Z", "event_msg", {"type": "user_message", "message": "child"}).write()
        s = self.stats()
        self.assertEqual((s["sessions"], s["prompts"]), (1, 1))

    def test_fork_marked_even_when_period_starts_mid_session(self):
        Codex(self.tmp, "rollout-child.jsonl", parent="abc").add(
            "2026-03-05T10:00:03.000Z", "event_msg", {"type": "user_message", "message": "child"}).write()
        code, _, _ = self.run_main("--path", self.tmp, "--since", "2026-03-02", "--until", "2026-03-31")
        self.assertEqual(code, 2)  # only side work in range: no session

    def test_legacy_format_and_mixed_paths(self):
        d = os.path.join(self.tmp, "codex-old")
        os.makedirs(d)
        with open(os.path.join(d, "rollout-old.jsonl"), "w") as fh:
            fh.write(json.dumps({"id": "old-1", "timestamp": "2026-02-01T09:00:00.000Z", "instructions": None}) + "\n")
            fh.write(json.dumps({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<user_instructions>x"}]}) + "\n")
            fh.write(json.dumps({"type": "message", "role": "user", "content": [{"type": "input_text", "text": "thanks"}]}) + "\n")
            fh.write(json.dumps({"type": "function_call", "name": "shell", "arguments": "{}"}) + "\n")
        Claude(self.tmp).user(ts("03-02"), "hello").write()
        code, out, err = self.run_main("--path", d, "--path", os.path.join(self.tmp, "claude"), "--json")
        self.assertEqual(code, 0, err)
        s = json.loads(out)  # --path given twice keeps both folders
        self.assertEqual(s["agents"], {"claude": 1, "codex": 1})
        self.assertEqual(s["prompts"], 2)
        self.assertEqual(s["tools"], [{"tool": "shell", "calls": 1, "pct": 100.0}])


class TestAutomated(Base):
    def test_scheduled_trigger_ends_a_human_turn(self):
        c = Claude(self.tmp, "mixed")
        c.user(ts("04-01", "09:00"), "go").tool(ts("04-01", "09:10"), "Bash")
        c.user(ts("04-01", "09:20"), "<scheduled-task>poll</scheduled-task>").tool(ts("04-01", "09:30"), "Bash")
        c.write()
        s = self.stats("--since", "2026-04-01", "--until", "2026-04-01")
        self.assertEqual(s["longest_session"]["minutes"], 10)  # the scheduled poll's work is not human time

    def setUp(self):
        super().setUp()
        h = Claude(self.tmp, "human")
        h.user(ts("03-02", "09:00"), "x").tool(ts("03-02", "08:00"), "Bash")  # agent work before the first prompt
        h.tool(ts("03-02", "09:20"), "Bash").user(ts("03-02", "09:40"), "y")
        h.tool(ts("03-02", "10:00"), "Bash").tool(ts("03-02", "10:20"), "Bash")  # trailing work, counted
        h.tool(ts("03-02", "11:00"), "Bash").tool(ts("03-02", "11:10"), "Bash")  # after a 40 min gap, cut
        h.write()
        loop = Claude(self.tmp, "loop")
        loop.user(ts("03-03", "00:00"), "<scheduled-task>nightly</scheduled-task>")
        for i in range(10):
            loop.tool(ts("03-03", "%02d:00" % i), "Read").tool(ts("03-03", "%02d:25" % i), "Read").tool(ts("03-03", "%02d:50" % i), "Read")
        loop.write()

    def test_automated_sessions_split_out(self):
        s = self.stats()
        self.assertEqual((s["sessions"], s["automated_sessions"], s["agents"]), (1, 1, {"claude": 1}))
        self.assertEqual(s["longest_session"]["minutes"], 80)  # 09:00 to 10:20
        self.assertEqual(s["longest_session"]["days"], 1)
        self.assertEqual(s["hours"], round(80 / 60, 1))
        self.assertEqual(s["tool_calls"], 36)  # the loop's tools and tokens still count
        self.assertGreater(s["tokens"]["out"], 0)
        code, out, _ = self.run_main("--path", self.tmp, "--year", "2026", "--md")
        self.assertIn("+1 automated session", out)

    def test_include_automated_restores_uncapped(self):
        s = self.stats("--include-automated")
        self.assertEqual((s["sessions"], s["automated_sessions"]), (2, 0))
        self.assertEqual(s["longest_session"]["minutes"], 9 * 60 + 50)
        self.assertGreater(s["hours"], 10)

    def test_only_automated_exits_2_unless_flag(self):
        os.remove(os.path.join(self.tmp, "claude", "-home-ada-proj", "human.jsonl"))
        code, _, err = self.run_main("--path", self.tmp, "--year", "2026")
        self.assertEqual(code, 2)
        self.assertIn("--include-automated", err)
        self.assertEqual(self.stats("--include-automated")["sessions"], 1)


class TestStats(Base):
    def test_year_and_range_filters(self):
        c = Claude(self.tmp)
        c.user("2025-12-31T23:59:00.000Z", "old").user(ts("01-01", "00:01"), "new").user(ts("06-01"), "mid")
        c.write()
        self.assertEqual(self.stats()["prompts"], 2)
        self.assertEqual(self.stats("--since", "2026-05-01", "--until", "2026-06-30")["prompts"], 1)
        code, out, _ = self.run_main("--path", self.tmp, "--year", "2025", "--json")
        self.assertEqual((code, json.loads(out)["prompts"]), (0, 1))
        self.assertIn("to 2026-06-30", self.stats("--since", "2026-05-01", "--until", "2026-06-30")["period"])

    def test_hours_cut_idle_gaps_and_parallel_sessions(self):
        a = Claude(self.tmp, "a")
        a.user(ts("03-02", "10:00"), "x").user(ts("03-02", "10:20"), "x").user(ts("03-02", "12:00"), "x")
        a.write()
        b = Claude(self.tmp, "b")
        b.user(ts("03-02", "10:05"), "x").user(ts("03-02", "10:15"), "x").write()
        s = self.stats()
        self.assertEqual(s["hours"], round(20 / 60, 1))  # 10:00-10:20 once, the 100 min gap left out
        self.assertEqual(s["longest_session"]["minutes"], 20)
        self.assertEqual(s["longest_session"]["prompts"], 3)

    def test_active_minutes_and_streak_edges(self):
        import datetime as dt
        d = dt.date
        self.assertEqual(aw.active_minutes([]), 0)
        t0 = dt.datetime(2026, 1, 1, 10, 0)
        self.assertEqual(aw.active_minutes([t0, t0 + dt.timedelta(minutes=30), t0 + dt.timedelta(minutes=61)]), 30)
        self.assertEqual(aw.longest_streak([]), (0, None, None))
        self.assertEqual(aw.longest_streak([d(2026, 2, 28), d(2026, 3, 1), d(2026, 3, 2)])[0], 3)

    def test_phrases_whole_words_case_insensitive(self):
        c = Claude(self.tmp)
        for text in ("No.", "I know nothing", "FIX   IT now", "fixit", "Thanks!", "thank you", "why?", "nowhere",
                     "it doesn't work", "please... no"):
            c.user(ts("03-02"), text)
        c.write()
        got = {p["phrase"]: p["prompts"] for p in self.stats()["phrases"]}
        self.assertEqual(got, {"no": 2, "fix it": 1, "thanks": 1, "thank you": 1, "why": 1,
                               "doesn't work": 1, "please": 1})

    def test_busiest_and_night_owl(self):
        c = Claude(self.tmp)
        c.user(ts("05-02", "23:30"), "x").user(ts("05-02", "23:40"), "x")  # Saturday night
        c.user(ts("07-06", "09:00"), "x")  # Monday
        c.write()
        s = self.stats()
        self.assertEqual(s["busiest_month"], {"month": "May", "prompts": 2})
        self.assertEqual(s["busiest_weekday"], {"day": "Sat", "prompts": 2})
        self.assertEqual(s["busiest_hour"], {"hour": 23, "prompts": 2})
        self.assertEqual((s["night_owl_pct"], s["weekend_pct"]), (66.7, 66.7))

    def test_projects_first_cwd_hidden_by_default(self):
        c = Claude(self.tmp, cwd="/home/ada/acme-secret-proj")
        c.user(ts("03-02"), "x").add({"type": "user", "timestamp": ts("03-02"), "cwd": "/tmp/elsewhere",
                                      "message": {"content": "y"}}).write()
        Codex(self.tmp, cwd="/home/ada/other").add("2026-03-01T10:00:02.000Z", "event_msg",
                                                    {"type": "user_message", "message": "z"}).write()
        s = self.stats()
        self.assertEqual(s["projects"], 2)
        self.assertNotIn("acme-secret-proj", json.dumps(s))
        self.assertEqual(self.stats("--show-projects")["project_names"], ["acme-secret-proj", "other"])


def fake(**over):
    s = {"sessions": 50, "prompts": 100, "hours": 50.0, "night_owl_pct": 5.0, "weekend_pct": 10.0,
         "interruptions": 1, "rejections": 1, "tool_calls": 500, "frustrated_pct": 1.0, "polite_pct": 1.0,
         "longest_streak": {"days": 3}}
    s.update(over)
    return s


class TestArchetype(unittest.TestCase):
    def name(self, **over):
        return aw.archetype(fake(**over))["name"]

    def test_rules(self):
        self.assertEqual(self.name(sessions=3), "The First Contact")
        self.assertEqual(self.name(night_owl_pct=40.0, interruptions=50), "The Night Owl")
        self.assertEqual(self.name(interruptions=8, rejections=4), "The Micromanager")
        self.assertEqual(self.name(tool_calls=3000), "The Delegator")
        self.assertEqual(self.name(hours=5.0), "The Speedrunner")
        self.assertEqual(self.name(frustrated_pct=20.0), "The Bug Hunter")
        self.assertEqual(self.name(polite_pct=30.0), "The Polite One")
        self.assertEqual(self.name(weekend_pct=40.0), "The Weekend Warrior")
        self.assertEqual(self.name(longest_streak={"days": 20}), "The Streak Machine")
        self.assertEqual(self.name(), "The Pair Programmer")
        self.assertEqual(self.name(prompts=0, tool_calls=0), "The Pair Programmer")

    def test_rule_text_explains_choice(self):
        self.assertIn("42%", aw.archetype(fake(night_owl_pct=42.0))["rule"])
        self.assertIn("stopped the agent 12 times", aw.archetype(fake(interruptions=8, rejections=4))["rule"])


class TestOutputs(Base):
    def make(self):
        c = Claude(self.tmp, cwd="/home/ada/acme-secret-proj")
        c.user(ts("08-01", "23:10"), "hunter2-prompt: fix it in invoice_leak.py please")
        c.tool(ts("08-01", "23:11"), "Edit", {"file_path": "/home/ada/acme-secret-proj/invoice_leak.py"})
        c.user(ts("08-01", "23:12"), [{"type": "tool_result", "content": "TOPSECRET-RESULT"}])
        c.add({"type": "custom-title", "customTitle": "Clandestine title"})
        c.add({"type": "ai-title", "aiTitle": "Clandestine title"})
        c.write()

    def card(self, *args):
        path = os.path.join(self.tmp, "card.svg")
        code, _, err = self.run_main("--path", self.tmp, "--year", "2026", "--svg", path, *args)
        self.assertEqual(code, 0, err)
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def test_svg_well_formed_private_and_credit(self):
        self.make()
        for theme in ("dark", "light"):
            svg = self.card("--theme", theme)
            root = ET.fromstring(svg)
            self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
            for secret in SECRETS:
                self.assertNotIn(secret, svg)
        self.assertIn("#faf7f2", svg)
        self.assertIn("Edit", svg)
        self.assertIn("milad-ahmd/agent-skills", svg)
        self.assertNotIn("milad-ahmd/agent-skills", self.card("--no-credit"))

    def test_markdown_text_and_json_private_by_default(self):
        self.make()
        for flag in ("--md", "--json", None):
            code, out, _ = self.run_main(*[a for a in ("--path", self.tmp, "--year", "2026", flag) if a])
            self.assertEqual(code, 0)
            for secret in SECRETS:
                self.assertNotIn(secret, out)
        code, out, _ = self.run_main("--path", self.tmp, "--year", "2026", "--md")
        self.assertIn("## My 2026 with AI agents", out)
        code, out, _ = self.run_main("--path", self.tmp, "--year", "2026", "--md", "--show-projects")
        self.assertIn("acme-secret-proj", out)

    def test_exit_codes(self):
        self.assertEqual(self.run_main("--path", os.path.join(self.tmp, "missing"))[0], 2)
        self.assertEqual(self.run_main("--path", self.tmp)[0], 2)  # exists but empty
        Claude(self.tmp).user("2024-05-01T10:00:00.000Z", "old").write()
        code, _, err = self.run_main("--path", self.tmp, "--year", "2026")
        self.assertEqual(code, 2)
        self.assertIn("No agent sessions", err)
        Claude(self.tmp, "s2").user(ts("03-02"), "x").write()
        bad = os.path.join(self.tmp, "no-such-dir", "card.svg")
        self.assertEqual(self.run_main("--path", self.tmp, "--year", "2026", "--svg", bad)[0], 1)

    def test_text_report(self):
        self.make()
        Claude(self.tmp, "s2").tool(ts("08-02"), "Skill", {"skill": "tdd-loop"}).write()
        code, out, _ = self.run_main("--path", self.tmp, "--year", "2026")
        self.assertEqual(code, 0)
        self.assertIn("sessions       1 (Claude Code 1) (+1 automated session: tools and tokens only)", out)
        self.assertIn("tdd-loop (1)", out)  # skill names stay in local text output
        self.assertIn('"fix it" 1', out)

    def test_files_older_than_period_skipped(self):
        path = Claude(self.tmp).user(ts("03-02"), "x").write()
        old = time.mktime((2025, 6, 1, 0, 0, 0, 0, 0, -1))
        os.utime(path, (old, old))  # last written before 2026, so it cannot hold 2026 lines
        self.assertEqual(aw.log_files([self.tmp], __import__("datetime").date(2026, 1, 1)), [])
        self.assertEqual(len(aw.log_files([self.tmp], __import__("datetime").date(2025, 1, 1))), 1)

    def test_never_imports_network_modules(self):
        with open(os.path.join(HERE, "agent_wrapped.py"), encoding="utf-8") as fh:
            src = fh.read()
        imports = re.findall(r"^\s*(?:import|from)\s+([\w.]+)", src, re.M)
        for mod in imports:
            self.assertNotIn(mod.split(".")[0], {"urllib", "socket", "http", "requests", "ssl", "subprocess"})


if __name__ == "__main__":
    unittest.main()
