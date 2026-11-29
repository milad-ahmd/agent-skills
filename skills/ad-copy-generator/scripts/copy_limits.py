#!/usr/bin/env python3
"""Count characters in ad, app-store and YouTube copy against each platform's published limits.

Language models miscount characters. Save the draft as a text file with one [field] header per
section, run this, fix every OVER line, then deliver the copy with the counts it prints.

    [google-ads.headline]
    Payroll in 5 minutes
    Built for teams under 50
    [youtube.description]
    Everything after the header, blank lines included, is one description.

"line" fields (headlines, titles, paths): every non-empty line is one item, so list all variants.
"block" fields (descriptions, intro text): the whole section is one item.

Counting: text is NFC-normalised; Google Ads counts Chinese, Japanese and Korean (double-width)
characters as 2. Emoji get CHECK, not OK: no official page this was built from says how they count.
Cannot see: Apple App Store, Meta and TikTok limits (their official pages could not be verified, so
they are left out), whether the copy follows ad or store policy, and how the text looks once shown.
The last YouTube chapter's length is only checked with --duration.

Exit code: 1 if anything is over a hard limit or breaks a rule, else 0. Python 3.9+, stdlib only.
"""
import argparse
import json
import re
import sys
import unicodedata

GADS = "https://support.google.com/google-ads/answer/7684791"
PLAY = "https://support.google.com/googleplay/android-developer/answer/9859152"
YT = "https://support.google.com/youtube/answer/57407"
LI = "https://www.linkedin.com/help/lms/answer/a426534"

# field: (kind, hard maximum, recommended length or None, counts double-width as 2, source)
FIELDS = {
    "google-ads.headline": ("line", 30, None, True, GADS),
    "google-ads.description": ("line", 90, None, True, GADS),
    "google-ads.path": ("line", 15, None, True, GADS),
    "google-play.title": ("line", 30, None, False, PLAY),
    "google-play.short-description": ("line", 80, None, False, PLAY),
    "google-play.full-description": ("block", 4000, None, False, PLAY),
    "youtube.title": ("line", 100, None, False, YT),
    "youtube.description": ("block", 5000, None, False, YT),
    "linkedin.intro": ("block", 3000, 150, False, LI),
    "linkedin.headline": ("line", 200, 70, False, LI),
    "linkedin.description": ("line", 300, 100, False, LI),
}
GADS_COUNTS = {"google-ads.headline": (3, 15), "google-ads.description": (2, 4), "google-ads.path": (0, 2)}
LINKEDIN_MAX_EMOJI = 10
CHAPTER_MIN_SECONDS = 10
HEADER = re.compile(r"^\[([a-z0-9.-]+)\]\s*$")
STAMP = re.compile(r"^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})\b")


# Below U+10000, only these are emoji by default (Emoji_Presentation in Unicode 16 emoji-data.txt),
# so a star or arrow in ordinary copy is not flagged; VS16 marks the rest when they are drawn as emoji.
BMP_EMOJI = ((0x231A, 0x231B), (0x23E9, 0x23EC), (0x23F0, 0x23F0), (0x23F3, 0x23F3), (0x25FD, 0x25FE),
             (0x2614, 0x2615), (0x2648, 0x2653), (0x267F, 0x267F), (0x2693, 0x2693), (0x26A1, 0x26A1),
             (0x26AA, 0x26AB), (0x26BD, 0x26BE), (0x26C4, 0x26C5), (0x26CE, 0x26CE), (0x26D4, 0x26D4),
             (0x26EA, 0x26EA), (0x26F2, 0x26F3), (0x26F5, 0x26F5), (0x26FA, 0x26FA), (0x26FD, 0x26FD),
             (0x2705, 0x2705), (0x270A, 0x270B), (0x2728, 0x2728), (0x274C, 0x274C), (0x274E, 0x274E),
             (0x2753, 0x2755), (0x2757, 0x2757), (0x2795, 0x2797), (0x27B0, 0x27B0), (0x27BF, 0x27BF),
             (0x2B1B, 0x2B1C), (0x2B50, 0x2B50), (0x2B55, 0x2B55))


def is_emoji(ch):
    # shortcut: everything from U+1F000 counts, a few non-emoji tiles included; harmless for a CHECK note.
    # Not ZWJ: Indic scripts (Malayalam, Sinhala) use it inside ordinary words.
    o = ord(ch)
    return o >= 0x1F000 or ch == "\ufe0f" or any(a <= o <= b for a, b in BMP_EMOJI)


def emoji_count(text):
    # shortcut: counts base pictographs, so a ZWJ family counts as several; fine for a "max 10" warning.
    return sum(1 for ch in text if is_emoji(ch) and ch != "\ufe0f" and not 0x1F3FB <= ord(ch) <= 0x1F3FF)


def count(text, double_width):
    text = unicodedata.normalize("NFC", text)
    if not double_width:
        return len(text)
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def parse(text):
    """Return ({field: [items]}, [errors]). Repeated headers add more items to the same field."""
    fields, errors, current, block, seen = {}, [], None, [], False

    def close():
        if current and FIELDS[current][0] == "block":
            body = "\n".join(block).strip("\n")
            if body.strip():
                fields.setdefault(current, []).append(body)

    for n, raw in enumerate(text.splitlines(), 1):
        m = HEADER.match(raw)
        if m:
            close()
            block, seen = [], True
            current = m.group(1) if m.group(1) in FIELDS else None
            if not current:
                errors.append("line %d: unknown field [%s]; run --list for the valid ones" % (n, m.group(1)))
            continue
        if current is None:  # before any header, or under an unknown one (already reported)
            if raw.strip() and not seen:
                errors.append("line %d: text before the first [field] header" % n)
                seen = True
            continue
        if FIELDS[current][0] == "line":
            if raw.strip():
                fields.setdefault(current, []).append(raw.strip())
        else:
            block.append(raw)
    close()
    return fields, errors


def seconds(stamp):
    h, m, s = stamp.groups()
    return int(h or 0) * 3600 + int(m) * 60 + int(s)


def chapter_problems(description, duration=None):
    """YouTube chapter rules: start at 0:00, at least 3, ascending, each at least 10 seconds."""
    stamps = [seconds(m) for m in (STAMP.match(line) for line in description.splitlines()) if m]
    if not stamps:
        return []
    out = []
    if stamps[0] != 0:
        out.append("chapters: the first timestamp must be 0:00")
    if len(stamps) < 3:
        out.append("chapters: need at least 3 timestamps, found %d" % len(stamps))
    ends = stamps[1:] + ([duration] if duration is not None else [])
    for start, end in zip(stamps, ends):
        if end <= start:
            out.append("chapters: timestamps must go up (%s then %s)" % (clock(start), clock(end)))
        elif end - start < CHAPTER_MIN_SECONDS:
            out.append("chapters: the one at %s is %ds; the minimum is %ds" % (clock(start), end - start, CHAPTER_MIN_SECONDS))
    return out


def clock(sec):
    return "%d:%02d" % divmod(sec, 60) if sec < 3600 else "%d:%02d:%02d" % (sec // 3600, sec % 3600 // 60, sec % 60)


def check(text, duration=None):
    fields, errors = parse(text)
    items = []
    for name, values in fields.items():
        kind, hard, rec, dw, _ = FIELDS[name]
        for value in values:
            n = count(value, dw)
            status = "OVER" if n > hard else "LONG" if rec and n > rec else "OK"
            notes = []
            if status == "LONG":
                notes.append("over the %d recommended, may be cut off" % rec)
            if any(is_emoji(ch) for ch in value):
                notes.append("has emoji: the platform may count them differently")
                if status == "OK":
                    status = "CHECK"
            if name == "linkedin.intro" and emoji_count(value) > LINKEDIN_MAX_EMOJI:
                notes.append("more than %d emoji" % LINKEDIN_MAX_EMOJI)
                status = "OVER"
            items.append({"field": name, "text": value, "count": n, "limit": hard, "status": status, "notes": notes})
        if name in GADS_COUNTS:
            lo, hi = GADS_COUNTS[name]
            if not lo <= len(values) <= hi:
                errors.append("%s: %d given; a responsive search ad takes %d to %d" % (name, len(values), lo, hi))
        if name == "youtube.description":
            for value in values:
                errors.extend(chapter_problems(value, duration))
    return {"items": items, "errors": errors, "ok": not errors and all(i["status"] != "OVER" for i in items)}


def render(result):
    lines = []
    for i in result["items"]:
        first = i["text"].splitlines()[0]
        shown = first if len(first) <= 60 and "\n" not in i["text"] else first[:57] + "..."
        lines.append("%-5s %4d/%-4d %-30s %s" % (i["status"], i["count"], i["limit"], i["field"], shown))
        lines.extend("      - " + note for note in i["notes"])
    lines.extend("ERROR " + e for e in result["errors"])
    over = sum(1 for i in result["items"] if i["status"] == "OVER")
    lines.append("%d item(s), %d over a limit, %d rule error(s)" % (len(result["items"]), over, len(result["errors"])))
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog=__doc__.split("\n\n", 1)[1],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("file", nargs="?", help="copy file with [field] headers; - or nothing reads stdin")
    p.add_argument("--duration", help="video length (m:ss or h:mm:ss) to check the last chapter")
    p.add_argument("--json", action="store_true", help="print JSON")
    p.add_argument("--list", action="store_true", help="list the fields, their limits and sources")
    a = p.parse_args(argv)
    if a.list:
        for name, (kind, hard, rec, dw, src) in FIELDS.items():
            extra = (", %d recommended" % rec if rec else "") + (", CJK counts 2" if dw else "")
            print("[%s] %s, max %d%s  %s" % (name, kind, hard, extra, src))
        return 0
    duration = None
    if a.duration:
        m = STAMP.match(a.duration)
        if not m:
            p.error("--duration must look like 12:34 or 1:02:03")
        duration = seconds(m)
    if a.file and a.file != "-":
        with open(a.file, encoding="utf-8") as f:
            text = f.read()
    else:
        text = sys.stdin.read()
    result = check(text, duration)
    print(json.dumps(result, ensure_ascii=False, indent=2) if a.json else render(result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
