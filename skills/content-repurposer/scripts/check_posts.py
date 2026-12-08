#!/usr/bin/env python3
"""Check a content-repurposer pack against each platform's limits and this skill's own rules.

    python3 check_posts.py pack.md                       # everything inline, one heading per platform
    python3 check_posts.py repurposed/my-talk/*.md       # one file per platform
    cat pack.md | python3 check_posts.py - --json

It finds each platform by its Markdown heading ("## X/Twitter thread", "## LinkedIn post",
"## Instagram carousel", "## Short clips", "## Newsletter", "## Quote graphics"), or by the file
name (x-thread.md, linkedin.md ...; then the whole file is that platform). Platform headings sit at
one level, the level where most headings name one; a shallower heading (the title) or a blog,
schedule, Pinterest, Threads or Facebook heading at that level ends the section, and deeper
headings ("### Clip 1", "### Caption") stay inside it. Inside a section:
  X thread        a post starts at a line like "1/", "2/10", "**3.**" or "Tweet 4:", or after "---".
                  With no numbers, each paragraph is a post (heuristic: a long post split by a
                  blank line looks like two short ones)
  clips           a clip starts at a "Clip 2" line or heading, or after "---"; it reads the
                  "Timestamps:" (mm:ss or h:mm:ss), "Title:" and "Caption:" labels
  carousel        counts "Slide N" lines; reads the "Caption:" label
  newsletter      reads "Subject:" (or a list under "Subject lines:") and "Preview text:"; every
                  other line is the body
  quotes          each list item or "> " line is a quote; text in quotation marks wins
"Caption:" runs to the next bulleted or bold label or heading; other labels end at a blank line.
Every list item under "Subject lines:" is a subject, colon or not.

Findings (every one has kind, platform, post, value, limit, fix; post is 1-based):
  too-long        characters over the platform limit: X post 280, LinkedIn post 3,000, Instagram
                  or clip caption 2,200, clip title 100 (YouTube Shorts; only when a Title: label
                  exists), newsletter subject 50 and preview text 90 (heuristics)
  word-count      a quote over 20 words, or a newsletter body outside 200 to 400 words (heuristic
                  around this skill's "about 300 words")
  hashtags        LinkedIn not exactly 3; Instagram caption over 5 (instagram-growth-manager's 3-5)
  count           thread not 6 to 10 posts, carousel not 8 to 10 slides, not 3 subject lines,
                  not 5 quotes, not 3 to 5 clips
  link-in-hook    a link in the first post of the thread
  no-link-last    no link (URL or a [link] placeholder) in the last post of the thread
  bad-timestamp   a clip whose end time is not after its start time

Counting: text is NFC-normalised, Markdown bold, italics, list markers and labels are removed.
X is counted the way X's open-source twitter-text library does (unverified against an official
X page): a URL is 23, characters outside Latin and general punctuation are 2, an emoji (with its
skin tone and ZWJ parts) is 2. Other platforms count code points; emoji may count differently.
Cannot see: Pinterest, Threads, Facebook, the blog article and the schedule (not checked, listed
as skipped), whether a post is good, native or true to the source, image or video specs, and
truncation ("see more") points. X 280, the 2,200 caption and the hashtag caps are unverified;
see references/sources.md.

Exit code: 0, or 2 if no platform section was found. Python 3.9+, stdlib only.
"""
import argparse
import json
import os
import re
import sys
import unicodedata

X_MAX = 280
X_URL = 23
LINKEDIN_MAX = 3000
CAPTION_MAX = 2200
SHORTS_TITLE_MAX = 100
SUBJECT_MAX = 50
PREVIEW_MAX = 90
QUOTE_MAX_WORDS = 20
BODY_WORDS = (200, 400)
LINKEDIN_HASHTAGS = 3
INSTAGRAM_MAX_HASHTAGS = 5
COUNTS = {"x": ("posts", 6, 10), "instagram": ("slides", 8, 10), "newsletter": ("subject lines", 3, 3),
          "quotes": ("quotes", 5, 5), "clips": ("clips", 3, 5)}

HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
SEPARATOR = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
LABEL = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)?[*_]*([A-Za-z][A-Za-z /×()-]{0,30}?)\s*\d*\s*[*_]*\s*:\s*[*_]*\s*(.*)$")
X_ITEM = re.compile(r"^\s*(?:#+\s*)?[*_]*(?:(?:tweet|post)\s*)?\d+\s*(?:/\s*\d*|[.):])[*_]*\s*", re.I)
# a thread splits only on the marker style of its first post, so a "1." list inside "3/" stays in it
X_STYLES = [re.compile(r"^\s*(?:#+\s*)?[*_]*(?:tweet|post)\s*\d+", re.I),
            re.compile(r"^\s*(?:#+\s*)?[*_]*\d+\s*/"), X_ITEM]
FIELDISH = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+|[*_]{2}|#)")
CLIP_ITEM = re.compile(r"^\s*(?:#+\s*)?(?:[-*+]\s+)?[*_]*clip\s*\d+", re.I)
SLIDE = re.compile(r"^\s*(?:#+\s*)?(?:[-*+]\s+|\d+[.)]\s+)?[*_]*slide\s*\d+", re.I)
LINK = re.compile(r"https?://\S+|\bwww\.\S+|[\[<{]\s*(?:link|url)[^\]>}]*[\]>}]", re.I)
HASHTAG = re.compile(r"(?<![\w#/&])#(?=\w*[^\W\d_])\w+")
STAMP = re.compile(r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\s*[-–—]+\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})")
WORD = re.compile(r"[\w’']+")
QUOTED = re.compile(r"[\"“]([^\"”]+)[\"”]")

# twitter-text v3: code points in these ranges weigh 1, everything else 2.
X_LIGHT = ((0, 4351), (8192, 8205), (8208, 8223), (8242, 8247))
# Below U+10000, only these are emoji by default (Emoji_Presentation in Unicode 16 emoji-data.txt).
BMP_EMOJI = ((0x231A, 0x231B), (0x23E9, 0x23EC), (0x23F0, 0x23F0), (0x23F3, 0x23F3), (0x25FD, 0x25FE),
             (0x2614, 0x2615), (0x2648, 0x2653), (0x267F, 0x267F), (0x2693, 0x2693), (0x26A1, 0x26A1),
             (0x26AA, 0x26AB), (0x26BD, 0x26BE), (0x26C4, 0x26C5), (0x26CE, 0x26CE), (0x26D4, 0x26D4),
             (0x26EA, 0x26EA), (0x26F2, 0x26F3), (0x26F5, 0x26F5), (0x26FA, 0x26FA), (0x26FD, 0x26FD),
             (0x2705, 0x2705), (0x270A, 0x270B), (0x2728, 0x2728), (0x274C, 0x274C), (0x274E, 0x274E),
             (0x2753, 0x2755), (0x2757, 0x2757), (0x2795, 0x2797), (0x27B0, 0x27B0), (0x27BF, 0x27BF),
             (0x2B1B, 0x2B1C), (0x2B50, 0x2B50), (0x2B55, 0x2B55))
ZWJ, VS16 = "‍", "️"


def is_emoji(ch):
    # shortcut: everything from U+1F000 counts, a few non-emoji tiles included; a flag (two regional
    # indicators) or a VS16 emoji inside a ZWJ sequence counts 2-3 too many on X. Upgrade if it matters.
    o = ord(ch)
    return o >= 0x1F000 or any(a <= o <= b for a, b in BMP_EMOJI)


def x_length(text):
    """Weighted length as X counts it: URL 23, emoji sequence 2, non-Latin 2."""
    text = unicodedata.normalize("NFC", text)
    n = X_URL * len(LINK.findall(text))
    text = LINK.sub("", text)
    joined = False
    for i, ch in enumerate(text):
        if ch == VS16 or 0x1F3FB <= ord(ch) <= 0x1F3FF:
            continue  # part of the emoji before it
        if ch == ZWJ and i and is_emoji(text[i - 1]):
            joined = True
            continue
        if joined and is_emoji(ch):
            joined = False
            continue  # the next part of a ZWJ sequence: the sequence already counted 2
        joined = False
        o = ord(ch)
        n += 1 if not is_emoji(ch) and any(a <= o <= b for a, b in X_LIGHT) else 2
    return n


def length(text):
    return len(unicodedata.normalize("NFC", text))


def platform_of(title):
    """A platform name, "skip" for a section this script does not check, or None."""
    t = title.lower()
    for name, pat in (("skip", r"\bblog|\barticle|\bseo\b|schedul|pinterest|\bthreads\b|facebook"),
                      ("x", r"\bx\b|twitter|\btweets?\b|\bthread\b"), ("linkedin", r"linkedin"),
                      ("clips", r"\bclips?\b|\bshorts?\b|\breels?\b|tiktok"),
                      ("instagram", r"instagram|\bcarousels?\b"), ("newsletter", r"newsletter|\be-?mail\b"),
                      ("quotes", r"\bquotes?\b")):
        if re.search(pat, t):
            return name
    return None


def clean(line):
    """A line as it would be posted: no list marker, bold, italics or blockquote mark."""
    line = re.sub(r"^\s*>\s?", "", line)
    line = LIST.sub("", line)
    return re.sub(r"(\*\*|__|(?<!\w)[*_]|[*_](?!\w))", "", line).strip()


def parse(text, default=None):
    """Return ({platform: [section lines]}, [skipped headings]).

    default (from the file name) covers the whole file. Otherwise platform headings sit at one
    level (the level where most headings name a platform): a heading there opens a section, a
    shallower one (the title) closes it, a deeper one ("### Clip 1", "### Caption") stays inside.
    """
    lines = text.splitlines()
    heads = [(len(m.group(1)), m.group(2).strip()) for m in map(HEADING.match, lines) if m]
    if default:
        return ({default: [lines]} if default != "skip" else {}), []
    levels = [lv for lv, t in heads if platform_of(t)]
    if not levels:
        return {}, [t for _, t in heads]
    top = max(sorted(set(levels)), key=levels.count)
    sections, skipped, cur = [], [], {"platform": None, "lines": []}
    for line in lines:
        m = HEADING.match(line)
        if m and len(m.group(1)) <= top:
            found = platform_of(m.group(2)) if len(m.group(1)) == top else None
            cur = {"platform": found if found != "skip" else None, "lines": []}
            sections.append(cur)
            if found in (None, "skip") and len(m.group(1)) == top:
                skipped.append(m.group(2).strip())
            continue
        cur["lines"].append(line)
    out = {}
    for s in sections:
        if s["platform"] and any(l.strip() for l in s["lines"]):
            out.setdefault(s["platform"], []).append(s["lines"])
    return out, skipped


def split(lines, start):
    """Cut lines into items at lines matching start (kept) or at --- separators (dropped)."""
    items, cur = [], []
    for line in lines:
        if SEPARATOR.match(line) or start.match(line):
            if any(l.strip() for l in cur):
                items.append(cur)
            cur = [] if SEPARATOR.match(line) else [line]
        else:
            cur.append(line)
    if any(l.strip() for l in cur):
        items.append(cur)
    return items


def label_of(line):
    h = HEADING.match(line)
    m = LABEL.match(h.group(2) + ":" if h else line)
    if not m:
        return None, None
    name = m.group(1).lower()
    for key in ("subject", "preview", "caption", "title", "timestamp"):
        if name.startswith(key):
            return key, m.group(2)
    return "other", m.group(2)


def fields(lines):
    """Return ({label: [values]}, body lines) for the labels this script reads."""
    got, body, field, joined = {}, [], None, []

    def close():
        if field and joined:
            if field == "subject":
                got.setdefault(field, []).extend(joined)
            else:
                sep = "\n" if field == "caption" else " "
                got.setdefault(field, []).append(sep.join(joined).strip())

    for line in lines:
        key, value = label_of(line)
        if field == "subject" and LIST.match(line) and key != "preview":
            key = None  # "2. Cloud costs: what we cut" is a subject, not a label
        if key == "other" and not FIELDISH.match(line):
            key = None  # "The fix: tag everything" inside a caption is text
        if key and key != "other":
            close()
            field, joined = key, [clean(value).strip("\"“”")] if value.strip() else []
            continue
        if field and (key == "other" or HEADING.match(line) or (field != "caption" and not line.strip() and joined)):
            close()
            field, joined = None, []
        if field:
            joined.append(clean(line).strip("\"“”") if field == "subject" else clean(line))
            if field == "subject" and not joined[-1]:
                joined.pop()
        elif not HEADING.match(line):
            body.append(line)
    close()
    return got, body


def finding(kind, platform, post, value, limit, fix):
    return {"kind": kind, "platform": platform, "post": post, "value": value, "limit": limit, "fix": fix}


def count_rule(platform, n, out):
    what, lo, hi = COUNTS[platform]
    if not lo <= n <= hi:
        limit = str(lo) if lo == hi else "%d-%d" % (lo, hi)
        out.append(finding("count", platform, None, n, limit, "write %s %s" % (limit, what)))


def check_x(sections, out):
    lines = [l for s in sections for l in s]
    first = next((i for i, l in enumerate(lines) if X_ITEM.match(l)), None)
    if first is None:
        posts = split([l if l.strip() else "---" for l in lines], X_ITEM)  # heuristic: paragraphs
    else:
        style = next(r for r in X_STYLES if r.match(lines[first]))
        posts = split(lines[first:], style)  # an intro line before the first post is not a post
    texts = []
    for p in posts:
        p = [re.sub(r"^\s*[*_]*(?:tweet|post)\s*\d+\s*[.):][*_]*\s*", "", l, flags=re.I) for l in p
             if not HEADING.match(l)]
        texts.append("\n".join(clean(l) for l in p).strip())
    texts = [t for t in texts if t]
    for i, t in enumerate(texts, 1):
        n = x_length(t)
        if n > X_MAX:
            out.append(finding("too-long", "x", i, n, X_MAX, "cut %d characters or split the post" % (n - X_MAX)))
    if texts:
        if LINK.search(texts[0]):
            out.append(finding("link-in-hook", "x", 1, LINK.search(texts[0]).group(0), "no link",
                               "move the link to the last post; links in the hook cut its reach"))
        if not LINK.search(texts[-1]):
            out.append(finding("no-link-last", "x", len(texts), 0, "1 link",
                               "end the thread with the link to the original"))
    count_rule("x", len(texts), out)
    return len(texts)


def check_linkedin(sections, out):
    for i, s in enumerate(sections, 1):
        text = "\n".join(clean(l) for l in s if not HEADING.match(l)).strip()
        n = length(text)
        if n > LINKEDIN_MAX:
            out.append(finding("too-long", "linkedin", i, n, LINKEDIN_MAX, "cut %d characters" % (n - LINKEDIN_MAX)))
        tags = len(HASHTAG.findall(text))
        if tags != LINKEDIN_HASHTAGS:
            out.append(finding("hashtags", "linkedin", i, tags, LINKEDIN_HASHTAGS, "use exactly 3 relevant hashtags"))
    return len(sections)


def check_caption(platform, post, caption, out):
    n = length(caption)
    if n > CAPTION_MAX:
        out.append(finding("too-long", platform, post, n, CAPTION_MAX, "cut %d characters from the caption" % (n - CAPTION_MAX)))


def check_instagram(sections, out):
    lines = [l for s in sections for l in s]
    slides = sum(1 for l in lines if SLIDE.match(l))
    got, _ = fields(lines)
    for caption in got.get("caption", []):
        check_caption("instagram", 1, caption, out)
        tags = len(HASHTAG.findall(caption))
        if tags > INSTAGRAM_MAX_HASHTAGS:
            out.append(finding("hashtags", "instagram", 1, tags, INSTAGRAM_MAX_HASHTAGS,
                               "keep 3-5 relevant hashtags; put keywords in the caption instead"))
    count_rule("instagram", slides, out)
    return 1


def check_clips(sections, out):
    clips = [c for s in sections for c in split(s, CLIP_ITEM)]
    clips = [c for c in clips if any(l.strip() and not HEADING.match(l) for l in c)]
    for i, c in enumerate(clips, 1):
        got, _ = fields(c)
        for title in got.get("title", []):
            n = length(title)
            if n > SHORTS_TITLE_MAX:
                out.append(finding("too-long", "clips", i, n, SHORTS_TITLE_MAX, "cut the title to 100 characters"))
        for caption in got.get("caption", []):
            check_caption("clips", i, caption, out)
        m = STAMP.search(" ".join(got.get("timestamp", [])) or "\n".join(c))
        if m:
            g = [int(x or 0) for x in m.groups()]
            a, b = g[0] * 3600 + g[1] * 60 + g[2], g[3] * 3600 + g[4] * 60 + g[5]
            if b <= a:
                out.append(finding("bad-timestamp", "clips", i, m.group(0), "end after start",
                                   "check the source timestamps"))
    count_rule("clips", len(clips), out)
    return len(clips)


def check_newsletter(sections, out):
    got, body = fields([l for s in sections for l in s])
    subjects = [s for s in got.get("subject", []) if s]
    for i, s in enumerate(subjects, 1):
        n = length(s)
        if n > SUBJECT_MAX:
            out.append(finding("too-long", "newsletter", i, n, SUBJECT_MAX, "shorten the subject line; it gets cut off on phones"))
    for p in got.get("preview", [])[:1]:
        n = length(p)
        if n > PREVIEW_MAX:
            out.append(finding("too-long", "newsletter", 1, n, PREVIEW_MAX, "shorten the preview text"))
    words = len(WORD.findall(" ".join(clean(l) for l in body)))
    lo, hi = BODY_WORDS
    if not lo <= words <= hi:
        out.append(finding("word-count", "newsletter", 1, words, "%d-%d" % BODY_WORDS, "aim for about 300 words"))
    count_rule("newsletter", len(subjects), out)
    return 1


def check_quotes(sections, out):
    quotes = []
    for line in (l for s in sections for l in s):
        if not (LIST.match(line) or line.lstrip().startswith(">")):
            continue
        m = QUOTED.search(line)
        if not m and label_of(line)[0]:
            continue  # a "Design note:" line
        quotes.append(m.group(1) if m else clean(line))
    for i, q in enumerate(quotes, 1):
        n = len(WORD.findall(q))
        if n > QUOTE_MAX_WORDS:
            out.append(finding("word-count", "quotes", i, n, QUOTE_MAX_WORDS, "cut the quote to 20 words or fewer"))
    count_rule("quotes", len(quotes), out)
    return len(quotes)


CHECKS = {"x": check_x, "linkedin": check_linkedin, "clips": check_clips, "instagram": check_instagram,
          "newsletter": check_newsletter, "quotes": check_quotes}


def analyse(docs):
    """docs: [(text, file name or None)]."""
    found, skipped = {}, []
    for text, name in docs:
        default = platform_of(re.sub(r"[-_.]", " ", os.path.splitext(os.path.basename(name))[0])) if name else None
        sections, skip = parse(text, default)
        skipped += skip
        for k, v in sections.items():
            found.setdefault(k, []).extend(v)
    if not found:
        return {"posts": {}, "skipped": skipped, "findings": [], "error": "no platform section found"}
    findings, posts = [], {}
    for platform in CHECKS:
        if platform in found:
            posts[platform] = CHECKS[platform](found[platform], findings)
    return {"posts": posts, "skipped": skipped, "findings": findings}


def render(r):
    out = ["Checked: " + ", ".join("%s %d" % kv for kv in r["posts"].items())]
    if r["skipped"]:
        out.append("Not checked: " + "; ".join(r["skipped"]))
    if not r["findings"]:
        out.append("No findings.")
    for f in r["findings"]:
        where = f["platform"] + ("" if f["post"] is None else " #%d" % f["post"])
        out.append("- %s: %s: %s (limit %s). Fix: %s" % (f["kind"], where, f["value"], f["limit"], f["fix"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check a content-repurposer pack against platform limits.")
    ap.add_argument("paths", nargs="*", default=["-"], help="pack file(s), or - for stdin")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    a = ap.parse_args(argv)
    docs = []
    for p in a.paths:
        if p == "-":
            docs.append((sys.stdin.read(), None))
        else:
            with open(p, encoding="utf-8") as f:
                docs.append((f.read(), p))
    r = analyse(docs)
    if r.get("error"):
        print("check_posts: " + r["error"], file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, ensure_ascii=False) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
