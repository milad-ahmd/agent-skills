---
title: AI Agent Skills for YouTube and TikTok Creators
description: Free, open-source skills that turn Claude Code, Cursor, Codex or Cline into a content assistant for YouTube, TikTok and Instagram, with scripts that check runtime, hooks, platform limits and sponsor disclosure before you post.
date: 2026-12-08
---

An AI agent will happily write you a YouTube script. It will also tell you that a 2,500-word script runs 10 minutes, that your 9-word TikTok opener lands in 2 seconds, and that your caption fits, without counting any of it.

The [creator pack](https://github.com/milad-ahmd/agent-skills#-packs-install-by-who-you-are) is a set of free, MIT-licensed skills for Claude Code, Cursor, Codex and Cline that fix this. Each skill tells the agent how to do one creator job well, and most of them ship a small script that **measures the draft** before you film or post it. The agent writes, the script counts, the agent fixes what the script flags.

## Install

```bash
# Claude Code
/plugin install creator-pack --marketplace milad-ahmd/agent-skills

# Any agent that reads SKILL.md
curl -fsSL https://raw.githubusercontent.com/milad-ahmd/agent-skills/main/install.sh | bash -s -- --pack creator
```

Install the pack, not all 71 skills. Your agent sees every installed skill's description on each turn, and fewer skills means it picks the right one more often.

## The workflow, from idea to analytics

### 1. Script the video: youtube-script-writer

Ask: *"Write a 10-minute YouTube script about home espresso for beginners."*

You get a two-column script (what you say, what's on screen), a B-roll list and title and thumbnail pairings. Then the agent runs `check_script.py` on it. Here is its real output on the opening of a draft:

```text
Spoken words: 51 · estimated runtime 0:16 at 190 words per minute
- slow-open: "welcome back". Fix: cut it, or move it after the first payoff; open on the promise of the title
- long-sentence: "So the thing about espresso that nobody tells you when you buy your first machine is that the grinder matters more than " (30 words). Fix: split it; one idea per sentence
- undisclosed-sponsor: "Use code BREW". Fix: say it is sponsored ("This video is sponsored by ...") and tick YouTube's paid promotion box
```

The 190 words per minute isn't a guess. We measured 10 real YouTube videos: they ran 157 to 228 words per minute. The usual 150 figure overestimated every one of them by about 25%. If you talk slower or faster, pass `--wpm`.

### 2. Make it findable: youtube-seo-optimizer

Ask: *"Give me titles, a description with chapters and tags for this video."* Its `copy_limits.py` checks the title, description and tag lengths against YouTube's limits, and checks that chapters start at 0:00 and fit the video's length.

### 3. Cut it for short-form: tiktok-viral-creator and content-repurposer

Ask: *"Turn this into a 30-second TikTok"* or *"Repurpose this video into Shorts, Reels, a thread and a newsletter."*

`check_tiktok.py` checks each shot's lines fit its time, that the opener can be said in about 2 seconds, that on-screen text is readable in its shot, and the caption and hashtag count. `check_posts.py` checks the X thread, LinkedIn post, Instagram carousel and caption, clip captions and titles, and newsletter against their length, hashtag and count limits (Pinterest, Threads and Facebook aren't checked yet).

### 4. Plan the month: social-media-calendar

Ask: *"Plan my content calendar for January: 3 YouTube videos, 12 TikToks, Instagram 4 times a week."* You get a CSV for Notion, Sheets, Buffer or Later. `check_calendar.py` catches what breaks imports (bad dates, wrong column names, rows with the wrong number of cells), duplicate slots, empty captions, and weeks with more posts than you said you can make (`--capacity`).

### 5. Write the blog version: seo-blog-writer

`check_post.py` checks the heading order, meta title and description length, that FAQ schema parses and matches the FAQ on the page, and images without alt text.

### 6. See what worked: social-analytics-reporter

Export your YouTube Studio, TikTok or Instagram Insights CSV and ask: *"What worked last month?"* Its `summarize.py` computes the numbers from the file, so the report doesn't invent any.

## What the scripts can't do

They count. They can't tell whether your hook is interesting, whether a claim is true, or whether a video will do well. Every threshold that isn't a platform rule is labelled as a heuristic in each skill's `references/sources.md`, with where it came from. The skills tell the agent to mark claims it can't verify with `[VERIFY]`, and the script reminds you to check them before you film.

## Also in the pack

- **hook-generator**: scored hooks for videos, posts and emails
- **instagram-growth-manager**: bio and grid audits, Reels, carousels, captions
- **social-media-manager**: LinkedIn, X, Threads, Reddit, Pinterest and more
- **ai-slop-detector**: removes the "delve" and "not just X, it's Y" from captions and scripts

Everything is on [GitHub](https://github.com/milad-ahmd/agent-skills). It's free, and requests for new creator skills are welcome as [issues](https://github.com/milad-ahmd/agent-skills/issues/new).
