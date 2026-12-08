#!/usr/bin/env python3
"""Check a TikTok script draft: spoken runtime, the 2-second hook, words per shot, on-screen text,
slow openers, and the caption and hashtags of the post package.

    python3 check_tiktok.py draft.md
    python3 check_tiktok.py draft.md --seconds 30   # target length, if the script doesn't state one
    cat draft.md | python3 check_tiktok.py - --json
    python3 check_tiktok.py draft.md --wpm 180      # a fast talker

It reads the script format of SKILL.md: a Markdown table with Time, Visual / shot, On-screen text
and Voice / dialogue columns. It finds the columns by their header names; with no voice header it
takes the last column as spoken. Times such as "0–2s", "2-8s", "0:05-0:09" or "3s" give each shot
its duration; "last" or an empty cell gives none. Without a table it reads plain text as spoken,
skipping headings, cue-only lines and label lines such as "Caption:" or "Sound:". Inline [cues] and
(stage directions) are removed. The target length comes from "Length 15–45s" (the upper bound) or
"Length: 30s" in the script, or from --seconds. The caption is a line starting "Caption:";
hashtags are counted on the caption line and on a "Hashtags:" line.

Findings:
  slow-hook          the first spoken sentence takes more than 2.5 seconds to say at this pace
  slow-open          "hey guys", "welcome back", "follow for more" and similar in the first 10
                     seconds of speech
  shot-overrun       a shot's spoken words take longer to say than the shot's stated duration
  too-long           estimated runtime over the target length (stated in the script or --seconds)
  text-too-long      a shot's on-screen text has more words than a viewer can read in the shot,
                     at 3 words per second (heuristic)
  caption-too-long   (SKILL.md rule) a caption over 150 characters
  hashtag-count      (SKILL.md rule) fewer than 3 or more than 5 hashtags

Runtime is words / words-per-minute (default 190, the median pace measured on real YouTube videos); real delivery varies,
so the output gives the pace it used. The 2-second hook, the reading speed and the 10-second
opener window are this script's heuristics; the caption and hashtag numbers are this skill's own
rules, not TikTok limits. Cannot see: the video, the sound, the edit pace, whether the hook is
interesting, whether a trend is current or a claim is true. That is the agent's job.

Exit code: 0, or 2 if there is no spoken text to check. Python 3.9+, stdlib only.
"""
import argparse
import json
import re
import sys

DEFAULT_WPM = 190  # median measured on 10 real YouTube videos (157-228 wpm); see references/sources.md
HOOK_SECONDS = 2
HOOK_GRACE = 0.5  # flag past 2.5 s, so the skill's own 7-word example hook passes at 190 wpm
OPEN_WINDOW_SECONDS = 10
READ_WORDS_PER_SECOND = 3
CAPTION_MAX_CHARS = 150
HASHTAGS_MIN, HASHTAGS_MAX = 3, 5

SLOW_OPENERS = [
    r"hey,? (guys|everyone|everybody|y'?all)", r"hi,? (guys|everyone|everybody)", r"what'?s up,? (guys|everyone)",
    r"welcome back", r"welcome to (my|the|our) (channel|page|account)", r"my name is", r"so today",
    r"before we (start|begin|get started|dive in)", r"in (today'?s|this) video",
    r"don'?t forget to (like|follow|subscribe)", r"follow for more", r"make sure (to|you) follow",
]
CUE = re.compile(r"\[[^\]]*\]|\([^)]*\)")
WORD = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?")
LABEL = re.compile(r"^\W*(title|caption|captions|hashtags?|sound|loop|cover|length|format|pacing)\b\s*[:·–-]", re.I)
NUM = r"(\d+(?::\d{2})?(?:\.\d+)?)"
RANGE = re.compile(NUM + r"\s*s?\s*(?:[–—-]|to)\s*" + NUM + r"\s*s?\b", re.I)
SINGLE = re.compile(r"^\s*" + NUM + r"\s*s(?:ec(?:onds?)?)?\b", re.I)
TARGET = re.compile(r"\blength\b\W*(?:" + NUM + r"\s*s?\s*[–—-]\s*)?" + NUM + r"\s*s(?:ec(?:onds?)?)?\b", re.I)
CAPTION = re.compile(r"^\W*caption\W*:\s*(.*)$", re.I | re.M)
HASHTAG_LINE = re.compile(r"^\W*hashtags?\W*:\s*(.*)$", re.I | re.M)
HASHTAG = re.compile(r"(?<![\w#])#\w+")


def seconds_of(t):
    if ":" in t:
        m, s = t.split(":")
        return int(m) * 60 + float(s)
    return float(t)


def duration(cell):
    """A shot's duration in seconds from "0–2s", "0:05-0:09" or "3s"; None if it has none."""
    m = RANGE.search(cell)
    if m:
        return seconds_of(m.group(2)) - seconds_of(m.group(1))
    m = SINGLE.match(cell)
    return float(m.group(1)) if m else None


def clean(s):
    return " ".join(CUE.sub(" ", s).split()).strip('"“”').strip()


def find_col(header, pattern):
    for i, h in enumerate(header):
        if re.search(pattern, h, re.I):
            return i
    return None


def parse(text):
    """Shots as dicts: time (raw cell), seconds (duration or None), spoken, onscreen."""
    lines = text.splitlines()
    table = sum(1 for l in lines if l.strip().startswith("|")) >= 2
    shots, header = [], None
    for raw in lines:
        s = raw.strip()
        if table:
            if not s.startswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
                continue  # the |---|---| separator
            if header is None:
                header = cells
                voice = find_col(header, r"voice|dialog|spoken|\bvo\b|audio|narrat")
                voice = len(header) - 1 if voice is None else voice
                screen = find_col(header, r"on-?\s?screen|text overlay|^text")
                time = find_col(header, r"time")
                continue
            cell = lambda i: cells[i] if i is not None and i < len(cells) else ""  # noqa: E731
            shots.append({"time": cell(time), "seconds": duration(cell(time)),
                          "spoken": clean(cell(voice)), "onscreen": clean(cell(screen))})
        elif s.startswith("#") or LABEL.match(s) or re.fullmatch(r"(\[[^\]]*\]|\([^)]*\))\s*", s):
            continue  # a heading, a "Caption:"/"Sound:" label line, or a cue-only line
        elif clean(s):
            shots.append({"time": "", "seconds": None, "spoken": clean(s), "onscreen": ""})
    return shots


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?…])\s+", text) if WORD.search(s)]


def analyse(text, wpm=DEFAULT_WPM, target=None):
    shots = parse(text)
    spoken = " ".join(s["spoken"] for s in shots if s["spoken"])
    words = WORD.findall(spoken)
    n = len(words)
    if not n:
        return {"words": 0, "seconds": 0, "wpm": wpm, "findings": [], "error": "no spoken text found"}
    seconds = round(n / wpm * 60)
    wps = wpm / 60
    if target is None:
        m = TARGET.search(text)
        target = round(seconds_of(m.group(2))) if m else None
    findings = []

    hook = sentences(next(s["spoken"] for s in shots if WORD.search(s["spoken"])))[0]
    hook_words = len(WORD.findall(hook))
    if hook_words > (HOOK_SECONDS + HOOK_GRACE) * wps:
        findings.append({"kind": "slow-hook", "words": hook_words, "text": hook[:120],
                         "fix": "cut the first sentence to %d words or fewer so it lands in %d seconds"
                                % (int((HOOK_SECONDS + HOOK_GRACE) * wps), HOOK_SECONDS)})

    # match on words only, so punctuation between "hey" and "guys" doesn't hide it
    window = re.sub(r"[^a-z0-9' ]", " ", " ".join(words[: int(wps * OPEN_WINDOW_SECONDS)]).lower())
    for pat in SLOW_OPENERS:
        m = re.search(r"\b" + pat.replace(",?", "") + r"\b", window)
        if m:
            findings.append({"kind": "slow-open", "text": m.group(0),
                             "fix": "cut it; open on the hook, viewers swipe in the first seconds"})

    for s in shots:
        if not s["seconds"]:
            continue
        said = len(WORD.findall(s["spoken"]))
        if said > s["seconds"] * wps:
            findings.append({"kind": "shot-overrun", "time": s["time"], "words": said,
                             "needs": round(said / wps, 1), "has": s["seconds"],
                             "fix": "cut to %d words or lengthen the shot" % int(s["seconds"] * wps)})
        shown = len(WORD.findall(s["onscreen"]))
        if shown > s["seconds"] * READ_WORDS_PER_SECOND:
            findings.append({"kind": "text-too-long", "time": s["time"], "words": shown, "text": s["onscreen"][:120],
                             "fix": "cut to %d words or fewer (heuristic: %d words per second)"
                                    % (int(s["seconds"] * READ_WORDS_PER_SECOND), READ_WORDS_PER_SECOND)})

    if target and seconds > target:
        findings.append({"kind": "too-long", "seconds": seconds, "target": target,
                         "fix": "cut to about %d spoken words at this pace" % (target * wpm // 60)})

    cap = CAPTION.search(text)
    if cap and len(cap.group(1).strip()) > CAPTION_MAX_CHARS:
        findings.append({"kind": "caption-too-long", "chars": len(cap.group(1).strip()), "limit": CAPTION_MAX_CHARS,
                         "fix": "shorten it; keep the keyword and the question (SKILL.md rule)"})
    tag_lines = [m.group(1) for m in (cap, HASHTAG_LINE.search(text)) if m]
    if tag_lines:
        tags = sorted(set(t.lower() for line in tag_lines for t in HASHTAG.findall(line)))
        if not HASHTAGS_MIN <= len(tags) <= HASHTAGS_MAX:
            findings.append({"kind": "hashtag-count", "count": len(tags), "range": "%d-%d" % (HASHTAGS_MIN, HASHTAGS_MAX),
                             "fix": "use 3-5: niche + topic + broad, no #fyp spam (SKILL.md rule)"})

    return {"words": n, "seconds": seconds, "wpm": wpm, "target_seconds": target,
            "shots": len(shots), "findings": findings}


def render(r):
    target = " · target %ds" % r["target_seconds"] if r.get("target_seconds") else ""
    out = ["Spoken words: %d · estimated runtime %ds at %d words per minute%s" % (
        r["words"], r["seconds"], r["wpm"], target)]
    if not r["findings"]:
        out.append("No findings.")
    for f in r["findings"]:
        detail = {k: v for k, v in f.items() if k not in ("kind", "fix")}
        where = "shot %s: " % detail.pop("time") if "time" in detail else ""
        if "text" in detail:
            extra = " (%d words)" % detail["words"] if "words" in detail else ""
            detail = '"%s"%s' % (detail["text"], extra)
        else:
            detail = ", ".join("%s %s" % (k, v) for k, v in detail.items())
        out.append("- %s: %s%s. Fix: %s" % (f["kind"], where, detail, f["fix"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check a TikTok script draft.")
    ap.add_argument("path", nargs="?", default="-", help="script file, or - for stdin")
    ap.add_argument("--wpm", type=int, default=DEFAULT_WPM, help="speaking pace, words per minute (default 190)")
    ap.add_argument("--seconds", type=int, help="target length in seconds (overrides the script's stated length)")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    a = ap.parse_args(argv)
    if a.wpm <= 0:
        ap.error("--wpm must be positive")
    if a.seconds is not None and a.seconds <= 0:
        ap.error("--seconds must be positive")
    text = sys.stdin.read() if a.path == "-" else open(a.path, encoding="utf-8").read()
    r = analyse(text, a.wpm, a.seconds)
    if r.get("error"):
        print("check_tiktok: " + r["error"], file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, ensure_ascii=False) if a.json else render(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
