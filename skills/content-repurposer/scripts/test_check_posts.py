import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import check_posts as cp  # noqa: E402

BODY = " ".join(["word"] * 300)
PACK = """# Repurposed: why short videos cut cloud costs

## 🎬 Short clips (Shorts/Reels/TikTok)

### Clip 1
- **Timestamps:** 02:15–02:45
- **Caption:** We found 40% of our servers idle. #cloud

### Clip 2
- **Timestamps:** 05:10–05:40
- **Caption:** One dashboard.

### Clip 3
- **Timestamps:** 1:02:15–1:02:45
- **Caption:** Ship less, pay less.

## 🧵 X/Twitter thread

Hook post has no link; link goes last.

1/ We cut our cloud bill by 40% in a month. Here's how 🧵

2/ We tagged every resource by team.

3/ Three steps:
1. Tag
2. Measure
3. Cut

4/ We turned them off at night.

5/ We moved logs to cold storage.

6/ Full talk: https://youtube.com/watch?v=abc123

## 💼 LinkedIn post

We were burning money.

What's one bill you've never looked at?

#cloud #devops #finops

## 🖼️ Instagram carousel

""" + "".join("- Slide %d: point\n" % i for i in range(1, 9)) + """
**Caption:** Save this before your next bill.
The fix: tag everything.
#cloud #devops

## ✉️ Newsletter

**Subject lines:**
1. "We cut our cloud bill by 40%"
2. "Idle servers: what we cut"
3. "One dashboard, 40% savings"

**Preview text:** Three changes, one month, no new tools.

""" + BODY + """

## 📝 Blog/SEO article

### Why short clips win

Outline.

## 🗓️ 2-week schedule

Day 1: clip 1

## 💬 Quote graphics

1. "You can't cut what you can't see." Design note: dark background
2. "Idle servers are a tax on not looking."
3. "Tag first, optimise later."
4. "The cheapest server is the one you turn off."
5. "Every bill tells a story."

## 📌 Pinterest / Threads / Facebook

Short version.
"""


def run(text, name=None):
    return cp.analyse([(text, name)])


def kinds(r):
    return sorted(f["kind"] for f in r["findings"])


def thread(posts):
    return "## X thread\n\n" + "\n\n".join("%d/ %s" % (i, p) for i, p in enumerate(posts, 1))


SIX = ["Hook here.", "Two.", "Three.", "Four.", "Five.", "Link: https://example.com"]


class Parsing(unittest.TestCase):
    def test_clean_pack_has_no_findings(self):
        r = run(PACK)
        self.assertEqual(r["findings"], [])
        self.assertEqual(r["posts"], {"x": 6, "linkedin": 1, "clips": 3, "instagram": 1, "newsletter": 1, "quotes": 5})

    def test_meta_threads_blog_and_schedule_are_skipped_not_read_as_x(self):
        r = run(PACK)
        self.assertEqual(r["skipped"], ["📝 Blog/SEO article", "🗓️ 2-week schedule", "📌 Pinterest / Threads / Facebook"])
        self.assertEqual(cp.platform_of("Threads"), "skip")
        self.assertEqual(cp.platform_of("🧵 Thread"), "x")

    def test_file_name_gives_the_platform_when_there_is_no_heading(self):
        r = run("# How we cut costs\n\nWe were burning money. #a #b #c\n", "repurposed/talk/linkedin.md")
        self.assertEqual((r["posts"], r["findings"]), ({"linkedin": 1}, []))

    def test_skipped_file_name_hides_its_headings(self):
        self.assertEqual(run("# Post\n\n## Why short clips win\n\nText.\n", "blog.md")["error"], "no platform section found")

    def test_nothing_parseable_is_an_error(self):
        self.assertEqual(run("Just some notes.\n")["error"], "no platform section found")

    def test_unnumbered_thread_splits_on_paragraphs(self):
        r = run("## X thread\n\n" + "\n\n".join(SIX))
        self.assertEqual((r["posts"]["x"], r["findings"]), (6, []))


class Counting(unittest.TestCase):
    def test_x_counts_urls_as_23(self):
        self.assertEqual(cp.x_length("see https://example.com/a/very/long/path/that/goes/on"), 4 + 23)

    def test_x_counts_emoji_and_cjk_as_2(self):
        self.assertEqual(cp.x_length("a🧵"), 3)
        self.assertEqual(cp.x_length("👍🏽"), 2)        # skin tone is part of the emoji
        self.assertEqual(cp.x_length("👩‍💻"), 2)  # ZWJ sequence
        self.assertEqual(cp.x_length("日本"), 4)
        self.assertEqual(cp.x_length("café — “ok”"), 11)

    def test_hashtags_skip_numbers_and_url_fragments(self):
        text = "We're #1. See https://x.com/page#top and #cloud #dev_ops"
        self.assertEqual(cp.HASHTAG.findall(text), ["#cloud", "#dev_ops"])


class Findings(unittest.TestCase):
    def test_x_post_over_280(self):
        posts = list(SIX)
        posts[2] = "a" * 285
        f = [f for f in run(thread(posts))["findings"] if f["kind"] == "too-long"]
        self.assertEqual([(x["platform"], x["post"], x["value"], x["limit"]) for x in f], [("x", 3, 288, 280)])

    def test_hidden_long_post_is_not_split_by_its_inner_list(self):
        posts = list(SIX)
        posts[1] = "Steps:\n1. " + "a" * 150 + "\n2. " + "b" * 150
        r = run(thread(posts))
        self.assertEqual([(f["kind"], f["post"]) for f in r["findings"]], [("too-long", 2)])

    def test_thread_link_rules_and_count(self):
        r = run(thread(["Read https://example.com", "Two.", "Three."]))
        self.assertEqual(kinds(r), ["count", "link-in-hook", "no-link-last"])
        self.assertEqual([(f["value"], f["limit"]) for f in r["findings"] if f["kind"] == "count"], [(3, "6-10")])

    def test_link_placeholder_counts_as_a_link(self):
        posts = SIX[:5] + ["Watch it: [link to the video]"]
        self.assertEqual(run(thread(posts))["findings"], [])

    def test_linkedin_too_long_and_hashtags(self):
        r = run("## LinkedIn post\n\n" + "x" * 3001 + "\n#one\n")
        self.assertEqual([(f["kind"], f["value"], f["limit"]) for f in r["findings"]],
                         [("too-long", 3006, 3000), ("hashtags", 1, 3)])

    def test_instagram_caption_hashtags_and_slides(self):
        text = "## Instagram carousel\n\n- Slide 1: hook\n\nCaption: " + "y" * 2200 + "\nThe fix: tag it.\n" + \
               " ".join("#t%s" % c for c in "abcdef") + "\n"
        r = run(text)
        self.assertEqual(kinds(r), ["count", "hashtags", "too-long"])

    def test_clip_title_caption_and_timestamps(self):
        text = "## Short clips\n\n### Clip 1\nTimestamps: 05:10–04:50\nTitle: " + "t" * 101 + \
               "\nCaption: ok\n"
        r = run(text)
        self.assertEqual(sorted((f["kind"], f["value"]) for f in r["findings"]),
                         [("bad-timestamp", "05:10–04:50"), ("count", 1), ("too-long", 101)])

    def test_newsletter_subjects_preview_and_body(self):
        text = "## Newsletter\n\nSubject: " + "s" * 51 + "\nPreview text: " + "p" * 91 + "\n\nShort body.\n"
        r = run(text)
        self.assertEqual(sorted((f["kind"], f["value"], f["limit"]) for f in r["findings"]),
                         [("count", 1, "3"), ("too-long", 51, 50), ("too-long", 91, 90), ("word-count", 2, "200-400")])

    def test_quote_over_20_words(self):
        text = "## Quote graphics\n\n" + "".join('- "%s"\n' % q for q in ["one two"] * 4 + [" ".join(["w"] * 21)])
        r = run(text)
        self.assertEqual([(f["kind"], f["post"], f["value"]) for f in r["findings"]], [("word-count", 5, 21)])

    def test_every_finding_has_the_same_keys(self):
        r = run(thread(["Read https://example.com", "b" * 300]) + "\n\n## LinkedIn\n\nhi\n\n## Newsletter\n\nSubject: s\n")
        self.assertTrue(r["findings"])
        for f in r["findings"]:
            self.assertEqual(set(f), {"kind", "platform", "post", "value", "limit", "fix"})


class Cli(unittest.TestCase):
    def run_cli(self, text, *args):
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write(text)
        out, err = io.StringIO(), io.StringIO()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = cp.main([f.name, *args])
        finally:
            os.unlink(f.name)
        return code, out.getvalue(), err.getvalue()

    def test_text_output_exits_0_with_findings(self):
        code, out, _ = self.run_cli(thread(["Read https://example.com"] + SIX[1:]))
        self.assertEqual(code, 0)
        self.assertIn("Checked: x 6", out)
        self.assertIn("- link-in-hook: x #1: https://example.com (limit no link)", out)

    def test_json_output(self):
        code, out, _ = self.run_cli(PACK, "--json")
        r = json.loads(out)
        self.assertEqual((code, r["findings"], r["posts"]["x"]), (0, [], 6))

    def test_stdin(self):
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(thread(SIX))), redirect_stdout(out):
            code = cp.main(["-"])
        self.assertEqual((code, out.getvalue().splitlines()[-1]), (0, "No findings."))

    def test_nothing_parseable_exits_2(self):
        code, _, err = self.run_cli("Just notes.\n")
        self.assertEqual(code, 2)
        self.assertIn("no platform section", err)


if __name__ == "__main__":
    unittest.main()
