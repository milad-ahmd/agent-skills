#!/usr/bin/env python3
"""Check a YouTube or Shorts script draft: real runtime, slow openings, long sentences, filler,
unverified claims and undisclosed sponsor reads.

    python3 check_script.py draft.md            # long-form
    python3 check_script.py short.md --short    # a Short: 45 seconds or less, hook in the first sentence
    cat draft.md | python3 check_script.py - --json
    python3 check_script.py draft.md --wpm 170  # a fast talker

It reads only what is spoken. In a two-column Markdown table it takes the first column (the
"Spoken" column) and skips the header row. In plain text it skips lines that are only a cue,
such as "[B-roll: city at night]" or "[0:00–0:30] HOOK", and removes inline [cues]. It counts
[VERIFY] tags before removing them.

Findings:
  slow-open          "hey guys", "welcome back", "don't forget to subscribe" and similar in the
                     first 30 seconds, before the video gives any value
  long-sentence      a spoken sentence over 25 words: hard to say in one breath, hard to follow by ear
  no-punctuation     sentences average over 60 words (a raw transcript), so long-sentence is skipped
  filler             a filler word ("basically", "literally", "kind of" ...) used 3 times or more and
                     4 or more times per 1,000 words
  unverified         [VERIFY] tags still in the script: check those claims before filming
  undisclosed-sponsor a code read out ("use code MAX") with no sponsor or paid-promotion disclosure anywhere
  too-long           (--short) estimated runtime over 45 seconds
  slow-hook          (--short) a first sentence over 12 words: the hook must land in the first second

Runtime is words / words-per-minute (default 190: the median pace of 10 real YouTube videos,
which ranged 157-228); real delivery varies, so the output gives the pace it used. Every threshold here is this script's heuristic, not a
YouTube rule. It cannot judge whether the hook is interesting, whether the facts are true, or
how the creator sounds: that is the agent's job.

Exit code: 0, or 2 if there is no spoken text to check. Python 3.9+, stdlib only.
"""
import argparse
import json
import re
import sys

DEFAULT_WPM = 190  # median of 10 real YouTube videos measured: 157-228 wpm, see references/sources.md
OPEN_WINDOW_SECONDS = 30
LONG_SENTENCE_WORDS = 25
FILLER_MIN_COUNT = 3
FILLER_PER_1000 = 4  # and at least this rate, so long scripts aren't flagged for normal speech
UNPUNCTUATED_WORDS = 60  # average sentence this long means the text has no punctuation (a raw transcript)
SHORT_MAX_SECONDS = 45
SHORT_HOOK_WORDS = 12

SLOW_OPENERS = [
    r"hey,? (guys|everyone|everybody|y'?all)", r"hi,? (guys|everyone|everybody)", r"what'?s up,? (guys|everyone)",
    r"welcome back", r"welcome to (my|the|our) channel", r"my name is", r"before we (start|begin|get started|dive in)",
    r"don'?t forget to (like|subscribe|hit)", r"(smash|hit) (that|the) (like|subscribe)", r"in today'?s video",
]
FILLERS = ["basically", "actually", "literally", "honestly", "really", "very", "just", "kind of", "sort of", "you know", "i mean"]
# a code read out to viewers ("use code MAX"), not a tutorial that explains what promo codes are
PROMO = re.compile(r"(?i:\b(use|with|enter|apply)( the)?( promo| discount| coupon)? code)\s+[A-Z0-9]{3,}\b")
DISCLOSURE = re.compile(r"\bsponsor(ed|ing|s)?\b|\bpaid (promotion|partnership)\b|#ad\b|\baffiliate\b|"
                        r"\bbrought to you by\b|\bin partnership with\b|\bpartnered with\b", re.I)
CUE = re.compile(r"\[[^\]]*\]")
VERIFY = re.compile(r"\[\s*verify[^\]]*\]", re.I)
WORD = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?")


def spoken_lines(text):
    """The spoken text, one entry per source line, cues and table markup removed."""
    lines = text.splitlines()
    table = sum(1 for l in lines if l.strip().startswith("|")) >= 2
    out, header_seen = [], False
    for raw in lines:
        s = raw.strip()
        if table:
            if not s.startswith("|"):
                continue
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(re.fullmatch(r":?-{3,}:?", c) for c in cells if c):
                continue  # the |---|---| separator
            if not header_seen:
                header_seen = True
                continue
            s = cells[0]
        elif s.startswith("#") or CUE.fullmatch(s) or re.fullmatch(r"\[[^\]]*\]\s*[A-Z][A-Z /&-]*", s):
            continue  # a heading, a cue-only line, or a "[0:00–0:30] HOOK" section marker
        s = " ".join(CUE.sub(" ", s).split()).strip('"“”').strip()
        if s:
            out.append(s)
    return out


def sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?…])\s+", text) if WORD.search(s)]


def analyse(text, wpm=DEFAULT_WPM, short=False):
    verify = len(VERIFY.findall(text))
    spoken = " ".join(spoken_lines(text))
    words = WORD.findall(spoken)
    n = len(words)
    seconds = round(n / wpm * 60) if n else 0
    findings = []
    if not n:
        return {"words": 0, "seconds": 0, "wpm": wpm, "findings": [], "error": "no spoken text found"}

    window = " ".join(words[: int(wpm * OPEN_WINDOW_SECONDS / 60)]).lower()
    # match on words only, so punctuation between "hey" and "guys" doesn't hide it
    window_plain = re.sub(r"[^a-z0-9' ]", " ", window)
    for pat in SLOW_OPENERS:
        m = re.search(r"\b" + pat.replace(",?", "") + r"\b", window_plain)
        if m:
            findings.append({"kind": "slow-open", "text": m.group(0),
                             "fix": "cut it, or move it after the first payoff; open on the promise of the title"})

    sents = sentences(spoken)
    unpunctuated = n / max(len(sents), 1) > UNPUNCTUATED_WORDS
    for s in ([] if unpunctuated else sents):
        c = len(WORD.findall(s))
        if c > LONG_SENTENCE_WORDS:
            findings.append({"kind": "long-sentence", "words": c, "text": s[:120],
                             "fix": "split it; one idea per sentence"})

    lower = " " + re.sub(r"[^a-z0-9' ]", " ", spoken.lower()) + " "
    counts = {f: len(re.findall(r"(?<= )" + re.escape(f) + r"(?= )", lower)) for f in FILLERS}
    used = {f: c for f, c in counts.items() if c >= FILLER_MIN_COUNT and c * 1000 / n >= FILLER_PER_1000}
    if used:
        findings.append({"kind": "filler", "counts": used, "fix": "cut most of them; they add time and no meaning"})

    if verify:
        findings.append({"kind": "unverified", "count": verify, "fix": "check each [VERIFY] claim before filming"})

    if PROMO.search(spoken) and not DISCLOSURE.search(text):
        findings.append({"kind": "undisclosed-sponsor", "text": PROMO.search(spoken).group(0),
                         "fix": "say it is sponsored (\"This video is sponsored by ...\") and tick YouTube's paid promotion box"})

    if unpunctuated:
        findings.append({"kind": "no-punctuation", "fix": "add sentence punctuation (raw transcript?); the long-sentence check was skipped"})

    if short:
        if seconds > SHORT_MAX_SECONDS:
            findings.append({"kind": "too-long", "seconds": seconds, "limit": SHORT_MAX_SECONDS,
                             "fix": "cut to one idea; about %d words at this pace" % (SHORT_MAX_SECONDS * wpm // 60)})
        first = len(WORD.findall(sents[0])) if sents else 0
        if first > SHORT_HOOK_WORDS:
            findings.append({"kind": "slow-hook", "words": first, "text": sents[0][:120],
                             "fix": "make the first sentence %d words or fewer" % SHORT_HOOK_WORDS})

    return {"words": n, "seconds": seconds, "wpm": wpm, "sentences": len(sents), "findings": findings}


def fmt_time(s):
    return "%d:%02d" % divmod(s, 60)


def render(r, short):
    out = ["Spoken words: %d · estimated runtime %s at %d words per minute%s" % (
        r["words"], fmt_time(r["seconds"]), r["wpm"], " (Short)" if short else "")]
    if not r["findings"]:
        out.append("No findings.")
    for f in r["findings"]:
        detail = {k: v for k, v in f.items() if k not in ("kind", "fix")}
        if "counts" in detail:
            detail = ", ".join("%s ×%d" % kv for kv in detail["counts"].items())
        elif "text" in detail:
            extra = " (%d words)" % detail["words"] if "words" in detail else ""
            detail = '"%s"%s' % (detail["text"], extra)
        else:
            detail = ", ".join("%s %s" % (k, v) for k, v in detail.items())
        out.append("- %s: %s. Fix: %s" % (f["kind"], detail, f["fix"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check a YouTube or Shorts script draft.")
    ap.add_argument("path", nargs="?", default="-", help="script file, or - for stdin")
    ap.add_argument("--short", action="store_true", help="check as a Short (45 s or less)")
    ap.add_argument("--wpm", type=int, default=DEFAULT_WPM, help="speaking pace, words per minute (default 190)")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    a = ap.parse_args(argv)
    if a.wpm <= 0:
        ap.error("--wpm must be positive")
    text = sys.stdin.read() if a.path == "-" else open(a.path, encoding="utf-8").read()
    r = analyse(text, a.wpm, a.short)
    if r.get("error"):
        print("check_script: " + r["error"], file=sys.stderr)
        return 2
    print(json.dumps(r, indent=2, ensure_ascii=False) if a.json else render(r, a.short))
    return 0


if __name__ == "__main__":
    sys.exit(main())
