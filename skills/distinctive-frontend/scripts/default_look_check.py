#!/usr/bin/env python3
"""Flag the generic "AI default" look in frontend code, with file:line evidence and a fix hint. Stdlib only, read-only.

Usage: python3 default_look_check.py [path ...] [--direction SLUG] [--allow RULE ...] [--exclude GLOB ...]
                                     [--json] [--top N] [--fail-above N] [--baseline FILE]
                                     [--svg FILE] [--theme dark|light] [--no-credit]
  path          files or folders (default: .)
  --direction   the direction you committed to (see references/directions.md); fix hints name its fonts, accent
                and layout moves. One of: %(directions)s
  --allow       rule chosen on purpose, e.g. --allow default-font when Inter is the deliberate brand face
                (repeatable or comma-separated). Allowed rules are not reported or scored
  --exclude     glob matched against relative paths and file names (repeatable or comma-separated)
  --json        full result as JSON (save it, then pass it back with --baseline after the rework)
  --top         findings shown per rule in the text report (default 5; --json has all)
  --fail-above  exit 1 when the genericness score is above N (for CI)
  --baseline    an earlier --json output: prints before/after and puts both on the --svg card
  --svg FILE    write a 1200x630 card with the score and rule counts (counts only, no paths)

Reads .html .htm .vue .svelte .astro .jsx .tsx (markup, class/className strings, cn()/clsx()/cva() strings,
<style> blocks), .css .scss .less, and .js/.ts/.mjs/.cjs only for font sources (tailwind.config fontFamily,
next/font imports, @fontsource imports, Google Fonts URLs). Locale JSON (paths with locales/i18n/messages/lang/
translations) is read for stock copy only. Skips node_modules, build output, vendored and minified files,
tests and stories.

Rules (every "generic look" rule is a heuristic and an opinion, not a standard):
  default-font        only Inter, Roboto, Arial, Helvetica, Geist or the system stack is declared (monospace ignored)
  purple-gradient     a gradient whose stops all sit between blue and pink with an indigo, violet or purple stop
  glass-everywhere    backdrop blur on %(glass)d+ elements (full-screen overlays not counted)
  card-grid-reflex    a 3-column grid whose items are icon + heading + paragraph cards
  centred-hero        the first <h1> sits in a text-center block with two or more buttons
  emoji-icons         %(emoji)d+ emoji used as icons (an icon: "..." field or an element holding only emoji)
  rounded-everything  %(round_share)d%%+ of %(round_min)d+ rounded elements use a radius of 16px or more
  uniform-spacing     one padding/margin/gap value covers %(space_share)d%%+ of %(space_min)d+ uses (values under 8px ignored)
  stock-copy          template phrases: "unlock the power of", "seamless", "revolutionize", "elevate your", lorem ipsum...
  low-contrast        a text/background pair it can resolve (literals, :root vars, Tailwind v3 default palette)
                      below WCAG 2 AA: 4.5:1, or 3:1 for large text (24px+, or 18.66px+ bold)
  no-focus-style      outline removed on a focusable element with no replacement focus style

Genericness score 0-100, higher = more generic: sum over rules of points x min(1, hits / saturation), from SCORE.
Repo-level rules (default-font, glass, emoji, rounded, uniform) count one hit when they fire.

Exit codes: 0 ok · 1 score above --fail-above · 2 no UI files found (or a bad --baseline/--svg path)
"""
from __future__ import annotations

import argparse
import bisect
import colorsys
import fnmatch
import json
import os
import re
import sys
from collections import Counter
from xml.sax.saxutils import escape

SCHEMA = 1
# rule -> (points, hits for full points). Points sum to 100. Heuristic weights, tune with care.
SCORE = {
    "default-font": (14, 1), "purple-gradient": (12, 2), "card-grid-reflex": (12, 2), "centred-hero": (10, 1),
    "stock-copy": (10, 3), "glass-everywhere": (8, 1), "emoji-icons": (8, 1), "low-contrast": (8, 3),
    "no-focus-style": (8, 2), "rounded-everything": (5, 1), "uniform-spacing": (5, 1),
}
RULES = list(SCORE)
GLASS_MIN, EMOJI_MIN = 4, 3
ROUND_MIN, ROUND_SHARE = 8, 0.6
SPACE_MIN, SPACE_SHARE = 30, 0.45

MARKUP_EXTS = {".html", ".htm", ".vue", ".svelte", ".astro", ".jsx", ".tsx"}
CSS_EXTS = {".css", ".scss", ".less"}
JS_EXTS = {".js", ".mjs", ".cjs", ".ts"}
SKIP_DIRS = {".git", "node_modules", "bower_components", "dist", "build", "out", "vendor", "vendors", "third_party",
             ".next", ".nuxt", ".output", ".svelte-kit", ".astro", ".vercel", "coverage", "storybook-static",
             ".cache", ".turbo", "__pycache__", ".venv", "venv", "target", "public", "static", "__tests__",
             "__mocks__", "e2e", "cypress", "playwright"}
SKIP_FILE = re.compile(r"\.(min|test|spec|stories|story|d)\.\w+$|\.generated\.")
LOCALE_DIR = re.compile(r"(^|[/\\])(locales?|i18n|lang|langs|messages|translations)([/\\]|$)", re.I)
MAX_BYTES = 1_000_000
MAX_CSS_LINES = 4000   # bigger stylesheets are almost always generated themes or UI-kit copies

# --- directions: the hint vocabulary (full write-ups in references/directions.md) ----------------------
DIRECTIONS = {
    "editorial": dict(name="Editorial / print", display="Instrument Serif", body="Public Sans", accent="#b4371f",
                      layout="a lead story with a narrow sidebar, or a numbered list with hairline rules",
                      hero="a left-aligned headline on a 12-column grid with a deck paragraph and one text link",
                      radius="0 to 2px", surface="paper-white panels separated by 1px rules",
                      icons="small caps labels or numerals instead of icons"),
    "brutalist": dict(name="Brutalist / utilitarian", display="Archivo Black", body="Space Mono", accent="#ff4d00",
                      layout="a dense table or a stacked list with visible borders",
                      hero="a giant left-aligned headline, one hard-edged button, raw metadata beside it",
                      radius="0", surface="flat fills with 2px black borders and hard offset shadows",
                      icons="ASCII marks or bracketed labels like [01]"),
    "organic": dict(name="Soft / organic", display="Young Serif", body="Hanken Grotesk", accent="#2f6b4f",
                    layout="staggered blocks of different widths that overlap a soft shape",
                    hero="an off-centre headline beside a large photograph or illustration",
                    radius="large but uneven, set per component", surface="warm tinted fills, no blur",
                    icons="hand-drawn or line illustrations in the accent"),
    "terminal": dict(name="Retro terminal", display="VT323", body="IBM Plex Mono", accent="#33ff66",
                     layout="a command log or key/value rows aligned on a character grid",
                     hero="a prompt line with a blinking cursor and one command-style action",
                     radius="0", surface="flat dark panels with a 1px phosphor border",
                     icons="text glyphs such as > * and box-drawing characters"),
    "luxury": dict(name="Luxury / minimal", display="Cormorant Garamond", body="Manrope", accent="#8a6a3b",
                   layout="one item per screen with wide margins and a long scroll",
                   hero="a small headline set wide with letter-spacing and a single quiet link",
                   radius="0", surface="solid fills and thin keylines",
                   icons="no icons; let photography and type carry it"),
    "playful": dict(name="Playful / toy", display="Fredoka", body="Rubik", accent="#ff5a5f",
                    layout="a bento grid with tiles of different sizes and rotations",
                    hero="a headline that breaks the grid, a sticker-style badge and one chunky button",
                    radius="chunky 12-20px on buttons, sharp on images", surface="flat bright fills with thick outlines",
                    icons="custom chunky SVG icons with a thick stroke",
                    focus="#1f1a3d (ink: the accent is fill-only at 2.89:1)"),
    "swiss": dict(name="Swiss / grid", display="Schibsted Grotesk", body="Libre Franklin", accent="#e3001b",
                  layout="an asymmetric 12-column grid with flush-left text and a strong baseline",
                  hero="a flush-left headline spanning 8 columns, a caption column on the right",
                  radius="0", surface="white space and one block of accent colour",
                  icons="numbers and arrows set in the type, no pictograms"),
    "instrument": dict(name="Instrument panel", display="IBM Plex Sans", body="IBM Plex Mono", accent="#ffb000",
                       layout="dense tables, sparklines and a sidebar of filters",
                       hero="no hero: open straight on the data, with the key number top-left",
                       radius="2-4px", surface="layered neutral greys, no blur",
                       icons="a single line-icon set at 16px, used only where a label won't fit"),
}
NEUTRAL = dict(name="your direction", display="a display face with character", body="a readable text face",
               accent="one decisive accent", layout="a layout that follows the content (list, table, timeline, "
               "bento, or one item per row)", hero="a left-aligned or split hero with one primary action",
               radius="one small radius for controls and none on large panels", surface="solid surfaces",
               icons="one SVG icon set, or no icons", focus="a colour with 3:1 against its surroundings")
HINTS = {
    "default-font": "Pick a real pairing: {display} for headings and {body} for text, with a type scale of 5-7 steps.",
    "purple-gradient": "Drop the gradient. Use a flat surface and {accent} as the one accent.",
    "glass-everywhere": "Keep blur for one floating layer at most. Use {surface}.",
    "card-grid-reflex": "Ask what the content is. Try {layout} instead of three equal cards.",
    "centred-hero": "Try {hero}. One primary action; the second becomes a text link.",
    "emoji-icons": "Replace emoji with {icons}.",
    "rounded-everything": "Use a radius rule, not one value everywhere: {radius}.",
    "uniform-spacing": "Use a spacing scale with contrast: tight inside components, generous between sections.",
    "stock-copy": "Rewrite with a concrete claim: what it does, for whom, with a number or an example.",
    "low-contrast": "Darken the text (or lighten the background) until it reaches {need}:1; keep the accent.",
    "no-focus-style": "Add a visible :focus-visible style (2px outline or ring in {focus}, with offset).",
}

# --- Tailwind v3 default palette (tailwindcss@3.4.17 lib/public/colors.js), shades 50..950 ---------------
TW_SHADES = ["50", "100", "200", "300", "400", "500", "600", "700", "800", "900", "950"]
TW_PALETTE = {
    "slate": "f8fafc f1f5f9 e2e8f0 cbd5e1 94a3b8 64748b 475569 334155 1e293b 0f172a 020617",
    "gray": "f9fafb f3f4f6 e5e7eb d1d5db 9ca3af 6b7280 4b5563 374151 1f2937 111827 030712",
    "zinc": "fafafa f4f4f5 e4e4e7 d4d4d8 a1a1aa 71717a 52525b 3f3f46 27272a 18181b 09090b",
    "neutral": "fafafa f5f5f5 e5e5e5 d4d4d4 a3a3a3 737373 525252 404040 262626 171717 0a0a0a",
    "stone": "fafaf9 f5f5f4 e7e5e4 d6d3d1 a8a29e 78716c 57534e 44403c 292524 1c1917 0c0a09",
    "red": "fef2f2 fee2e2 fecaca fca5a5 f87171 ef4444 dc2626 b91c1c 991b1b 7f1d1d 450a0a",
    "orange": "fff7ed ffedd5 fed7aa fdba74 fb923c f97316 ea580c c2410c 9a3412 7c2d12 431407",
    "amber": "fffbeb fef3c7 fde68a fcd34d fbbf24 f59e0b d97706 b45309 92400e 78350f 451a03",
    "yellow": "fefce8 fef9c3 fef08a fde047 facc15 eab308 ca8a04 a16207 854d0e 713f12 422006",
    "lime": "f7fee7 ecfccb d9f99d bef264 a3e635 84cc16 65a30d 4d7c0f 3f6212 365314 1a2e05",
    "green": "f0fdf4 dcfce7 bbf7d0 86efac 4ade80 22c55e 16a34a 15803d 166534 14532d 052e16",
    "emerald": "ecfdf5 d1fae5 a7f3d0 6ee7b7 34d399 10b981 059669 047857 065f46 064e3b 022c22",
    "teal": "f0fdfa ccfbf1 99f6e4 5eead4 2dd4bf 14b8a6 0d9488 0f766e 115e59 134e4a 042f2e",
    "cyan": "ecfeff cffafe a5f3fc 67e8f9 22d3ee 06b6d4 0891b2 0e7490 155e75 164e63 083344",
    "sky": "f0f9ff e0f2fe bae6fd 7dd3fc 38bdf8 0ea5e9 0284c7 0369a1 075985 0c4a6e 082f49",
    "blue": "eff6ff dbeafe bfdbfe 93c5fd 60a5fa 3b82f6 2563eb 1d4ed8 1e40af 1e3a8a 172554",
    "indigo": "eef2ff e0e7ff c7d2fe a5b4fc 818cf8 6366f1 4f46e5 4338ca 3730a3 312e81 1e1b4b",
    "violet": "f5f3ff ede9fe ddd6fe c4b5fd a78bfa 8b5cf6 7c3aed 6d28d9 5b21b6 4c1d95 2e1065",
    "purple": "faf5ff f3e8ff e9d5ff d8b4fe c084fc a855f7 9333ea 7e22ce 6b21a8 581c87 3b0764",
    "fuchsia": "fdf4ff fae8ff f5d0fe f0abfc e879f9 d946ef c026d3 a21caf 86198f 701a75 4a044e",
    "pink": "fdf2f8 fce7f3 fbcfe8 f9a8d4 f472b6 ec4899 db2777 be185d 9d174d 831843 500724",
    "rose": "fff1f2 ffe4e6 fecdd3 fda4af fb7185 f43f5e e11d48 be123c 9f1239 881337 4c0519",
}
TW_HEX = {"%s-%s" % (f, s): "#" + h for f, hs in TW_PALETTE.items() for s, h in zip(TW_SHADES, hs.split())}
TW_HEX.update({"white": "#ffffff", "black": "#000000"})
TW_PURPLEISH = {"indigo", "violet", "purple", "fuchsia"}
TW_COOL = TW_PURPLEISH | {"sky", "blue", "cyan", "pink", "rose"}
TW_RADIUS_PX = {"": 4, "none": 0, "sm": 2, "md": 6, "lg": 8, "xl": 12, "2xl": 16, "3xl": 24, "4xl": 32}
TW_TEXT_PX = {"xs": 12, "sm": 14, "base": 16, "lg": 18, "xl": 20, "2xl": 24, "3xl": 30, "4xl": 36, "5xl": 48,
              "6xl": 60, "7xl": 72, "8xl": 96, "9xl": 128}
RESPONSIVE = {"sm", "md", "lg", "xl", "2xl"}
BP_ORDER = ["", "sm", "md", "lg", "xl", "2xl"]

DEFAULT_FONTS = {"inter", "inter var", "inter variable", "inter tight", "roboto", "arial", "helvetica",
                 "helvetica neue", "system-ui", "-apple-system", "blinkmacsystemfont", "segoe ui", "ui-sans-serif",
                 "sans-serif", "geist", "geist sans", "system-ui stack"}
GENERIC_SKIP = {"inherit", "initial", "unset", "revert", "emoji", "apple color emoji", "segoe ui emoji",
                "segoe ui symbol", "noto color emoji", "android emoji"}
MONO_RX = re.compile(r"mono|code|courier|consolas|menlo|monaco", re.I)
NAMED = {"white": "#ffffff", "black": "#000000", "red": "#ff0000", "gray": "#808080", "grey": "#808080",
         "silver": "#c0c0c0", "lightgray": "#d3d3d3", "lightgrey": "#d3d3d3", "darkgray": "#a9a9a9",
         "darkgrey": "#a9a9a9", "whitesmoke": "#f5f5f5", "gainsboro": "#dcdcdc", "dimgray": "#696969",
         "navy": "#000080", "purple": "#800080", "blue": "#0000ff", "green": "#008000", "orange": "#ffa500",
         "yellow": "#ffff00", "pink": "#ffc0cb", "teal": "#008080"}
COLOUR_RX = re.compile(r"#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![\w-])|\b(?:rgba?|hsla?)\([^()]*\)"
                       r"|(?<![\w$@-])(?:" + "|".join(sorted(NAMED, key=len, reverse=True)) + r")(?![\w-])", re.I)
# Pictographs (U+1F300-1FAFF) and the older symbols that default to emoji presentation (or carry VS16).
# Text-style dingbats such as four-pointed and black stars, chess pieces, card suits and flags are typography, not icons.
EMOJI = ("(?:[\U0001F300-\U0001FAFF]|[\u2614\u2615\u2648-\u2653\u267F\u2693\u26A1\u26AA\u26AB\u26BD\u26BE\u26C4\u26C5\u26CE\u26D4\u26EA\u26F2\u26F3\u26F5\u26FA\u26FD\u2705\u270A\u270B\u2728\u274C\u274E\u2753-\u2755\u2757\u2795-\u2797\u27B0\u27BF\u2B50]|[\u2600-\u27BF]\ufe0f)\ufe0f?")
EMOJI_RX = re.compile(EMOJI)
ICON_RX = re.compile(r"<svg\b|<[A-Z]\w*Icon\b|<i\b|\{\s*[\w.]*\.icon\b|<\w+\.icon\b|<Icon\b|\bicon:|"
                     r"<[A-Z]\w+\s+(?:[^<>]*\s)?className=[\"'{][^\"'}]*\b(?:size|h|w)-\d|" + EMOJI)
EMOJI_ICON_RX = re.compile(r"\b(?:icon|emoji)\s*[:=]\s*[\"'`{]\s*(%s){1,2}\s*[\"'`}]" % EMOJI
                           + r"|>\s*(?:\{\s*)?(?:[\"'`]\s*)?((?:%s){1,2})\s*(?:[\"'`]\s*)?(?:\}\s*)?</" % EMOJI)
# (optional groups each own their whitespace: nested \s*\{?\s* backtracks badly over blanked comments)
STOCK = [(re.compile(rx, re.I), label) for rx, label in [
    (r"\bunlock(?:s|ing)? (?:the )?(?:full |true )?(?:power|potential) of\b", "unlock the power of"),
    (r"\bseamless(?:ly)?\b", "seamless"), (r"\brevolutioni[sz](?:e|es|ed|ing)\b", "revolutionize"),
    (r"\belevate your\b", "elevate your"), (r"\bsupercharg(?:e|es|ed|ing)\b", "supercharge"),
    (r"\blorem ipsum\b|\bdolor sit amet\b", "lorem ipsum"), (r"\bharness the power\b", "harness the power"),
    (r"\bgame[- ]chang(?:er|ing)\b", "game-changer"), (r"\bcutting[- ]edge\b", "cutting-edge"),
    (r"\bto the next level\b", "to the next level"), (r"\bin today'?s fast[- ]paced\b", "in today's fast-paced"),
    (r"\b(?:transform|streamline|empower) your\b", "transform/streamline/empower your"),
    (r"\bunleash (?:the|your)\b", "unleash"),
]]
CLASS_ATTR = re.compile(r"(?<![\w-])(:class|v-bind:class|class|className|tw)\s*=\s*"
                        r"(?:\"([^\"]*)\"|'([^']*)'|\{\s*(?:\"([^\"]*)\"|'([^']*)'|`([^`]*)`)\s*\})")
CLASS_CALL = re.compile(r"\b(?:cn|clsx|classnames|classNames|twMerge|twJoin|cva|tv|cx)\s*\(")
STR_RX = re.compile(r"\"([^\"\n]*)\"|'([^'\n]*)'|`([^`]*)`")
FOCUSABLE = {"a", "button", "input", "select", "textarea", "summary", "link", "nuxtlink", "routerlink",
             "router-link", "navlink", "input", "textarea"}
OUTLINE_OFF = {"outline-none", "outline-0", "outline-hidden"}  # outline-hidden is Tailwind v4's outline-none
CTA_TAGS = {"a", "link", "nuxtlink", "routerlink", "router-link", "navlink"}


# --- helpers -------------------------------------------------------------------------------------------------
class Lines:
    def __init__(self, text):
        self.starts = [0] + [m.end() for m in re.finditer(r"\n", text)]

    def line(self, offset):
        return bisect.bisect_right(self.starts, offset)


def blank(s):
    return re.sub(r"[^\n]", " ", s)


def parse_colour(raw):
    """'#777', 'rgb(0 0 0 / 50%)', 'hsl(220 90% 56%)', 'white' -> (r, g, b, a) with r/g/b 0-255, else None."""
    s = raw.strip().lower()
    s = NAMED.get(s, s)
    try:
        if s.startswith("#"):
            h = s[1:]
            if len(h) in (3, 4):
                h = "".join(c * 2 for c in h)
            if len(h) not in (6, 8) or not re.fullmatch(r"[0-9a-f]+", h):
                return None
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(h[6:8], 16) / 255 if len(h) == 8 else 1.0)
        m = re.fullmatch(r"(rgba?|hsla?)\((.*)\)", s)
        if not m or "var(" in s or "calc(" in s:
            return None
        parts = [p for p in re.split(r"[\s,/]+", m.group(2).strip()) if p]
        if len(parts) not in (3, 4):
            return None

        def num(tok, scale):
            return float(tok[:-1]) * scale / 100 if tok.endswith("%") else float(tok)
        a = num(parts[3], 1.0) if len(parts) == 4 else 1.0
        if m.group(1).startswith("rgb"):
            r, g, b = (max(0.0, min(255.0, num(p, 255.0))) for p in parts[:3])
        else:
            r, g, b = (c * 255 for c in colorsys.hls_to_rgb((float(parts[0].replace("deg", "")) % 360) / 360,
                                                             num(parts[2], 1.0), num(parts[1], 1.0)))
        return (round(r), round(g), round(b), max(0.0, min(1.0, a)))
    except ValueError:
        return None


def rel_luminance(c):
    """WCAG 2.2 relative luminance (sRGB, 0.04045 threshold) of an (r, g, b[, a]) colour with 0-255 channels."""
    def ch(x):
        x = x / 255
        return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4
    return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2])


def contrast_ratio(fg, bg):
    """(L1 + 0.05) / (L2 + 0.05). A translucent foreground is blended over the background first."""
    a = fg[3] if len(fg) > 3 else 1.0
    if a < 1:
        fg = tuple(fg[i] * a + bg[i] * (1 - a) for i in range(3))
    hi, lo = sorted((rel_luminance(fg), rel_luminance(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def hue(c):
    h, l, s = colorsys.rgb_to_hls(c[0] / 255, c[1] / 255, c[2] / 255)
    return None if s < 0.3 or l < 0.12 or l > 0.92 else h * 360


def purple_blue(hues):
    """All gradient stops between blue and pink (195-345 deg) with at least one indigo/violet/purple stop."""
    hs = [h for h in hues if h is not None]
    return len(hs) >= 2 and all(195 <= h <= 345 for h in hs) and any(235 <= h <= 300 for h in hs) \
        and max(hs) - min(hs) >= 20


def to_px(tok):
    m = re.fullmatch(r"(-?\d*\.?\d+)(px|rem)?", tok.strip().lower())
    if not m:
        return None
    n = float(m.group(1))
    return n * 16 if m.group(2) == "rem" else (n if m.group(2) or n == 0 else None)


def split_token(tok):
    """'md:hover:text-gray-500' -> (['md', 'hover'], 'text-gray-500'). Brackets may hold colons."""
    parts, depth, cur = [], 0, ""
    for ch in tok:
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
        if ch == ":" and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return parts, cur.lstrip("!")


# --- the scan -------------------------------------------------------------------------------------------
class Scan:
    def __init__(self, direction=None, allow=()):
        self.d = DIRECTIONS.get(direction, NEUTRAL)
        self.direction = direction
        self.allow = set(allow)
        self.findings = []
        self.files = Counter()
        self.families = {}           # family name (lowercase) -> first loc
        self.font_sources = 0
        self.first_style_loc = None
        self.first_file = None
        self.offsets = {}
        self.skipped = []
        self.vars = {}
        self.css_pairs = []          # (fg raw, bg raw, large, loc)
        self.focus_visible_rule = False
        self.global_outline_none = []
        self.glass = []
        self.emoji = []
        self.radii = []              # (big, loc)
        self.spacing = Counter()
        self.spacing_first = {}

    def add(self, rule, path, line, evidence, **fmt):
        if rule in self.allow:
            return
        fill = dict(self.d, **fmt)
        fill.setdefault("focus", self.d.get("focus", self.d["accent"]))
        self.findings.append({"rule": rule, "file": path, "line": line, "evidence": evidence,
                              "fix": HINTS[rule].format(**fill)})

    def family(self, name, loc):
        n = name.strip().strip("\"'").strip().lower().replace("_", " ")
        if not n or n.startswith(("var(", "$", "@", "theme(")) or n in GENERIC_SKIP:
            return
        if n in ("-apple-system", "blinkmacsystemfont", "segoe ui", "system-ui", "ui-sans-serif"):
            n = "system-ui stack"
        self.families.setdefault(n, loc)

    # -- CSS ----------------------------------------------------------------------------------------------
    def css(self, text, path, base=0, lines=None):
        lines = lines or Lines(text)
        text = re.sub(r"/\*.*?\*/", lambda m: blank(m.group(0)), text, flags=re.S)
        if path.endswith((".scss", ".less")):
            text = re.sub(r"(?m)(^|[^:])//[^\n]*", lambda m: m.group(1) + blank(m.group(0)[len(m.group(1)):]), text)
        stack, decls, start = [], [[]], 0
        for i, ch in enumerate(text):
            if ch == "{":
                stack.append(re.sub(r"\s+", " ", text[start:i]).strip())
                decls.append([])
                start = i + 1
            elif ch in ";}":
                chunk = text[start:i]
                if ":" in chunk and not chunk.strip().startswith("@"):
                    prop, _, value = chunk.partition(":")
                    off = start + len(chunk) - len(chunk.lstrip())
                    decls[-1].append((prop.strip().lower(), value.strip(), lines.line(base + off)))
                start = i + 1
                if ch == "}" and stack:
                    self.rule(stack, decls.pop(), path)
                    stack.pop()
        if decls and decls[0]:
            self.rule(["(inline)"], decls[0], path)

    def rule(self, chain, decls, path):
        sel = " ".join(chain).lower()
        dark = re.search(r"\.dark\b|\[data-theme=.?dark|prefers-color-scheme:\s*dark|\.theme-dark", sel)
        props = {}
        for prop, value, line in decls:
            props.setdefault(prop, (value, line))
            loc = (path, line)
            if self.first_style_loc is None:
                self.first_style_loc = loc
            v = re.sub(r"!\s*important", "", value).strip()
            if prop.startswith("--") and not dark:
                self.vars.setdefault(prop, v)
                if re.search(r"font(?!-?(size|weight|feature))", prop) and re.search(r"[a-z]", v, re.I) \
                        and not COLOUR_RX.search(v) and to_px(v.split()[0] if v.split() else "") is None:
                    self.family(v.split(",")[0], loc)
            elif prop == "font-family" and "@font-face" not in sel:
                self.family(v.split(",")[0], loc)
            elif prop == "font-family":
                self.family(v.split(",")[0], loc)    # a self-hosted face is a real choice
            elif prop == "font":
                m = re.search(r"\d(?:px|rem|em|pt|%)(?:\s*/\s*\S+)?\s+(.+)$", v)
                if m:
                    self.family(m.group(1).split(",")[0], loc)
            if re.search(r"(linear|radial|conic)-gradient\(", v):
                hues = [hue(c) for c in (parse_colour(x.group(0)) for x in COLOUR_RX.finditer(v)) if c]
                if purple_blue(hues):
                    self.add("purple-gradient", path, line, "%s: %s" % (prop, v[:90]))
            if prop == "backdrop-filter" and "blur(" in v and not re.search(r"overlay|backdrop|modal|dialog", sel):
                self.glass.append(loc)
            if prop in ("border-radius",) and "var(" not in v and "%" not in v:
                px = to_px(v.split()[0]) if v.split() else None
                if px is not None and px < 999:
                    self.radii.append((px >= 16, loc))
            if re.fullmatch(r"(padding|margin|gap|row-gap|column-gap)(-(top|right|bottom|left|block|inline))?", prop):
                for tok in v.split():
                    px = to_px(tok)
                    if px is not None and abs(px) >= 8:
                        self.space(abs(px), loc)
        if dark:
            return
        if ":focus-visible" in sel and "not(:focus-visible)" not in sel:
            self.focus_visible_rule = True
        outline = props.get("outline") or props.get("outline-style")
        if outline and re.fullmatch(r"(none|0(px)?)( none)?", re.sub(r"!\s*important", "", outline[0]).strip()):
            replaced = any(re.sub(r"!\s*important", "", props[p][0]).strip() not in ("none", "0")
                           for p in ("box-shadow", "border", "border-color", "border-bottom", "background",
                                     "background-color", "text-decoration", "outline-color") if p in props)
            if "not(:focus-visible)" in sel or replaced or re.search(r"tabindex=.?-1", sel):
                pass
            elif ":focus" in sel:
                self.add("no-focus-style", path, outline[1], "%s { outline: none } with no replacement" % chain[-1][:60])
            elif re.search(r"(^|[\s,>])(\*|a|button|input|select|textarea|\[tabindex)(?![\w-])", chain[-1].lower()):
                self.global_outline_none.append((path, outline[1], chain[-1][:60]))
        if "color" in props and ("background-color" in props or "background" in props) \
                and not re.search(r"disabled|::selection|::placeholder|:hover|:active", sel):
            bg = props.get("background-color") or props.get("background")
            if "gradient" not in bg[0] and "url(" not in bg[0]:
                size = to_px(props.get("font-size", ("",))[0].split()[0] if props.get("font-size", ("",))[0] else "")
                bold = re.match(r"(bold|[7-9]00)", props.get("font-weight", ("",))[0])
                large = size is not None and (size >= 24 or (bold and size >= 18.66))
                self.css_pairs.append((props["color"][0], bg[0], large, (path, props["color"][1])))

    def space(self, px, loc):
        key = "%gpx" % px
        self.spacing[key] += 1
        self.spacing_first.setdefault(key, loc)

    # -- markup ------------------------------------------------------------------------------------------
    def class_strings(self, text):
        """Yield (offset, class string, tag or None)."""
        for m in CLASS_ATTR.finditer(text):
            val = next(g for g in m.groups()[1:] if g is not None)
            tag = self.tag_before(text, m.start())
            if m.group(1) in (":class", "v-bind:class"):
                for s in STR_RX.finditer(val):
                    yield m.start(), next(g for g in s.groups() if g is not None), tag
            else:
                yield m.start(), interpolated(val), tag
        for m in CLASS_CALL.finditer(text):
            depth, i = 0, m.end() - 1
            end = min(len(text), i + 3000)
            j = i
            while j < end:
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            tag = self.tag_before(text, m.start())
            for s in STR_RX.finditer(text, i, j):
                val = next(g for g in s.groups() if g is not None)
                if re.search(r"[a-z]-|^(flex|grid|block|hidden|relative|absolute)\b", val):
                    yield s.start(), interpolated(val), tag

    @staticmethod
    def tag_before(text, pos):
        seg = text[max(0, pos - 400):pos]
        i = seg.rfind("<")
        if i < 0 or ">" in seg[i:].replace("=>", ""):
            return None
        m = re.match(r"<([A-Za-z][\w.:-]*)", seg[i:])
        return m.group(1).lower() if m else None

    def markup(self, text, path, ext):
        lines = Lines(text)
        for m in re.finditer(r"(<style[^>]*>)(.*?)</style>", text, re.S | re.I):
            if "lang=\"stylus\"" not in m.group(1):
                self.css(m.group(2), path + (".scss" if "scss" in m.group(1) else ""), m.start(2), lines)
        tw = []
        for off, cls, tag in self.class_strings(text):
            toks = [split_token(t) for t in cls.split()]
            line = lines.line(off)
            self.offsets.setdefault((path, line), off)
            tw.append((line, toks, tag, self.tailwind(toks, tag, path, line)))
        for line, toks, tag, unstyled_focus in tw:
            # an ancestor with focus-within: styles still shows focus, so look a few lines up; a class built from
            # a constant (cn(FIELD_BOX, ...)) may hold one too, so stay quiet when the scan cannot see it
            above = text[lines.starts[max(0, line - 16)]:lines.starts[line - 1]]
            if unstyled_focus and not FOCUS_WITHIN_RX.search(above) and not styled_by_wrapper(text, lines, line):
                self.add("no-focus-style", path, line, "<%s> outline-none without a focus style" % (tag or "element"))
        self.fonts_in_code(text, path, lines)
        self.copy(text, path, lines, ext)
        self.layout(text, path, lines, tw)

    def tailwind(self, toks, tag, path, line):
        loc = (path, line)
        bases = {b for v, b in toks if all(x in RESPONSIVE for x in v)}
        allb = {b for _, b in toks}
        # gradients
        stops = {}
        for v, b in toks:
            m = re.fullmatch(r"(from|via|to)-([a-z]+)-(\d{2,3})(/\S+)?", b)
            if m and not v:
                stops[m.group(1) + m.group(2)] = m.group(2)
        fams = set(stops.values())
        if len(fams) >= 2 and fams <= TW_COOL and fams & TW_PURPLEISH and \
                any(k.startswith("from") for k in stops) and any(k.startswith("to") for k in stops):
            self.add("purple-gradient", path, line, " ".join(sorted(b for v, b in toks if re.match(r"(from|via|to)-", b))))
        for v, b in toks:
            m = re.fullmatch(r"font-\[['\"]?([A-Za-z][\w ,'\"-]*?)['\"]?(?:,.*)?\]", b)
            if m:
                self.family(m.group(1), loc)
            elif b in ("font-serif",) and not v:
                self.family("serif", loc)
        # glass
        if any(re.fullmatch(r"backdrop-blur(-(?!none)\w+)?", b) for b in allb) and \
                not ({"fixed", "inset-0"} <= allb):
            self.glass.append(loc)
        # radius
        for v, b in toks:
            if v and not all(x in RESPONSIVE for x in v):
                continue
            m = re.fullmatch(r"rounded(?:-[trblse]{1,2})?(?:-(none|sm|md|lg|xl|2xl|3xl|4xl|full|\[[^\]]+\]))?", b)
            if m and m.group(1) != "full":
                size = m.group(1) or ""
                px = TW_RADIUS_PX.get(size) if not size.startswith("[") else to_px(size[1:-1])
                if px is not None:
                    self.radii.append((px >= 16, loc))
                break
        # spacing
        for v, b in toks:
            m = re.fullmatch(r"-?(?:p[xytrblse]?|m[xytrblse]?|gap(?:-[xy])?|space-[xy])-(\d+(?:\.5)?)", b)
            if m and not v and float(m.group(1)) * 4 >= 8:
                self.space(float(m.group(1)) * 4, loc)
        # contrast
        fg = bg = None
        for v, b in toks:
            if v and not all(x in RESPONSIVE for x in v):
                continue
            m = re.fullmatch(r"(text|bg)-(?:\[(#[0-9a-fA-F]{3,8})\]|([a-z]+-\d{2,3}|white|black))(?:/(\d+))?", b)
            if m:
                hexv = m.group(2) or TW_HEX.get(m.group(3))
                c = parse_colour(hexv) if hexv else None
                if c and m.group(4):
                    c = c[:3] + (int(m.group(4)) / 100,)
                if c and m.group(1) == "text" and fg is None:
                    fg = (c, b)
                elif c and m.group(1) == "bg" and bg is None:
                    bg = (c, b)
        if fg and bg and bg[0][3] >= 1 and not any(re.fullmatch(r"opacity-\d+", b) and b != "opacity-100"
                                                   for b in bases):
            size = max([TW_TEXT_PX.get(b[5:], 0) for b in bases if b.startswith("text-")] or [0])
            bold = bases & {"font-bold", "font-extrabold", "font-black"}  # WCAG says bold; semibold (600) is not
            large = size >= 24 or (bold and size >= 20)
            need = 3.0 if large else 4.5
            r = contrast_ratio(fg[0], bg[0])
            if r < need:
                self.add("low-contrast", path, line, "%s on %s = %.2f:1 (needs %.1f)" % (fg[1], bg[1], r, need),
                         need=need)
        # focus
        if any(b in OUTLINE_OFF and set(v) <= {"focus", "focus-visible"} for v, b in toks):
            replaced = any((set(v) & {"focus", "focus-visible", "focus-within", "group-focus", "peer-focus",
                                      "group-focus-visible", "peer-focus-visible"} or
                            any("highlighted" in x or "state=" in x or "aria-selected" in x for x in v))
                           and b not in OUTLINE_OFF for v, b in toks) or \
                any("focus" in b for v, b in toks if b not in OUTLINE_OFF)
            focusable = tag in FOCUSABLE or (tag and tag.endswith(("button", "input", "link", "select", "textarea",
                                                                   "trigger"))) or \
                any("focus" in x for v, b in toks for x in v)
            return bool(not replaced and focusable)
        return False

    def fonts_in_code(self, text, path, lines):
        for m in re.finditer(r"import\s*\{([^}]*)\}\s*from\s*['\"]next/font/google['\"]", text):
            for name in m.group(1).split(","):
                name = name.split(" as ")[0].strip()
                if name:
                    self.family(name, (path, lines.line(m.start())))
                    self.font_sources += 1
        for m in re.finditer(r"from\s*['\"]next/font/local['\"]|['\"]geist/font", text):
            label = "local font" if "local" in m.group(0) else "geist"
            self.family(label, (path, lines.line(m.start())))
        for m in re.finditer(r"@fontsource(?:-variable)?/([\w-]+)", text):
            self.family(m.group(1).replace("-", " "), (path, lines.line(m.start())))
        for m in re.finditer(r"fonts\.googleapis\.com/css2?\?([^\"')\s>]+)", text):
            for fam in re.findall(r"family=([^&:]+)", m.group(1)):
                self.family(fam.replace("+", " "), (path, lines.line(m.start())))
        for m in re.finditer(r"fontFamily\s*:\s*\{", text):
            depth, j = 1, m.end()
            while j < len(text) and depth:
                depth += {"{": 1, "}": -1}.get(text[j], 0)
                j += 1
            for k in re.finditer(r"[\w'\"-]+\s*:\s*\[\s*(?:\.\.\.)?\s*['\"]([^'\"]+)['\"]", text[m.end():j]):
                self.family(k.group(1), (path, lines.line(m.end() + k.start())))

    def copy(self, text, path, lines, ext):
        masked = re.sub(r"<!--.*?-->|/\*.*?\*/", lambda m: blank(m.group(0)), text, flags=re.S)
        masked = re.sub(r"(?m)^\s*(import\b|export\s+\*|//).*$|console\.\w+\([^\n]*", lambda m: blank(m.group(0)), masked)
        masked = CLASS_ATTR.sub(lambda m: blank(m.group(0)), masked)
        seen = set()
        for rx, label in STOCK:
            for m in rx.finditer(masked):
                if (label, lines.line(m.start())) in seen:
                    continue
                seen.add((label, lines.line(m.start())))
                self.add("stock-copy", path, lines.line(m.start()), "\"%s\"" % masked[m.start():m.end() + 30]
                         .split("\n")[0].strip()[:60], phrase=label)
        if ext == ".json":
            return
        for m in EMOJI_ICON_RX.finditer(masked):
            self.emoji.append((path, lines.line(m.start()), m.group(0).strip()[:40]))

    def layout(self, text, path, lines, tw):
        nlines = text.count("\n") + 1
        by_line = {}
        for line, toks, tag, _ in tw:
            by_line.setdefault(line, []).append((toks, tag))
        src = text.split("\n")
        # card-grid-reflex
        for line, toks, tag, _ in tw:
            cols = {}
            for v, b in toks:
                m = re.fullmatch(r"grid-cols-(\d+)", b)
                if m and all(x in RESPONSIVE for x in v):
                    cols[max([BP_ORDER.index(x) for x in v] or [0])] = int(m.group(1))
            if not cols or cols[max(cols)] != 3:
                continue
            window = element_body(text, self.offsets[(path, line)])
            heading = re.search(r"<h[2-4]\b|<CardTitle\b", window)
            para = re.search(r"<p\b|CardDescription|text-(muted|gray|slate|zinc|neutral)-|text-sm", window)
            icon = ICON_RX.search(window)
            # feature cards lead with the icon; entity cards (title first, menu icons later) are not the reflex
            if icon and heading and icon.start() > heading.start():
                icon = None
            loop = re.search(r"\.map\(|v-for|\{#each|\*ngFor", window)
            # the cards themselves repeat: a loop before the first heading, or three literal headings
            repeat = (loop and heading and loop.start() < heading.start()) or \
                len(re.findall(r"<h[2-4]\b|<CardTitle\b", window)) >= 3
            # photo cards and cards over fetched data are content, not the reflex: the items must be static
            name = loop and loop_source(window, loop)
            static = not loop or (name and re.search(r"\b%s\s*(?::[^=\n]*=|=|:)\s*\[" % re.escape(name), text))
            if heading and para and icon and repeat and static and not re.search(r"<(img|Image|picture)\b", window):
                self.add("card-grid-reflex", path, line, "3-up grid of icon + heading + text cards")
        # centred-hero: the first <h1> in the file, when it is hero-sized, centred by itself or an ancestor just
        # above, and followed by two or more buttons
        m = re.search(r"<(?:motion\.)?h1\b", text)
        # a centred 404, error or sign-in screen is a convention, not a hero reflex
        if m and not re.search(r"not-?found|404|500|error|login|sign-?(in|up)|register|otp|verify|auth",
                               os.path.basename(path), re.I):
            h1 = lines.line(m.start())
            own = [b for toks, _ in by_line.get(h1, []) + by_line.get(h1 + 1, []) for v, b in toks]
            big = any(re.fullmatch(r"text-([3-9]xl|\[clamp.*)", b) or re.search(r"hero|display", b) for b in own)
            above = [(v, b) for ln in range(max(1, h1 - 8), h1 + 2) for toks, _ in by_line.get(ln, []) for v, b in toks]
            after = [(toks, tag) for ln in range(h1, min(nlines, h1 + 30) + 1) for toks, tag in by_line.get(ln, [])]
            left = any(re.fullmatch(r"text-(left|start)", b) for toks, _ in after for v, b in toks) or \
                any(re.fullmatch(r"text-(left|start)", b) for v, b in above)
            ctas = len(re.findall(r"<(?:button|Button)\b", "\n".join(src[h1 - 1:h1 + 30])))
            ctas += sum(1 for toks, tag in after if tag in CTA_TAGS and
                        any(re.match(r"(btn|rounded|px-\d|inline-flex)", b) for v, b in toks))
            if big and ([], "text-center") in above and not left and ctas >= 2:
                self.add("centred-hero", path, h1, "centred <h1> block with %d buttons" % ctas)

    # -- finish --------------------------------------------------------------------------------------------
    def resolve(self, raw, depth=0):
        raw = raw.strip()
        m = re.fullmatch(r"var\(\s*(--[\w-]+)\s*(?:,\s*(.+))?\)", raw)
        if m and depth < 5:
            v = self.vars.get(m.group(1), m.group(2) or "")
            return self.resolve(v, depth + 1) if v else None
        if re.fullmatch(r"-?\d*\.?\d+(deg)?\s+\d*\.?\d+%\s+\d*\.?\d+%", raw):
            raw = "hsl(%s)" % raw
        return parse_colour(raw) if COLOUR_RX.fullmatch(raw) else None

    def finish(self, root_hint):
        for fg_raw, bg_raw, large, (path, line) in self.css_pairs:
            fg, bg = self.resolve(fg_raw), self.resolve(bg_raw)
            if fg and bg and bg[3] >= 1:
                need = 3.0 if large else 4.5
                r = contrast_ratio(fg, bg)
                if r < need:
                    self.add("low-contrast", path, line, "color %s on %s = %.2f:1 (needs %.1f)"
                             % (fg_raw[:30], bg_raw[:30], r, need), need=need)
        if not self.focus_visible_rule:
            for path, line, sel in self.global_outline_none:
                self.add("no-focus-style", path, line, "%s { outline: none } and no :focus-visible rule" % sel)
        named = {f for f in self.families if not MONO_RX.search(f) and f not in ("monospace",)}
        if not named - DEFAULT_FONTS:
            if named:
                first = min(named, key=lambda f: self.families[f])
                path, line = self.families[first]
                ev = "only default families: " + ", ".join(sorted(named))
            else:
                path, line = self.first_style_loc or (root_hint, 1)
                ev = "no font family declared: the browser or Tailwind default sans stack"
            self.add("default-font", path, line, ev)
        if len(self.glass) >= GLASS_MIN:
            path, line = self.glass[0]
            self.add("glass-everywhere", path, line, "backdrop blur on %d elements" % len(self.glass))
        if len(self.emoji) >= EMOJI_MIN:
            path, line, ev = self.emoji[0]
            self.add("emoji-icons", path, line, "%d emoji used as icons, e.g. %s" % (len(self.emoji), ev))
        big = [loc for b, loc in self.radii if b]
        if len(self.radii) >= ROUND_MIN and len(big) / len(self.radii) >= ROUND_SHARE:
            self.add("rounded-everything", big[0][0], big[0][1], "%d of %d rounded elements use 16px+"
                     % (len(big), len(self.radii)))
        total = sum(self.spacing.values())
        if total >= SPACE_MIN:
            val, n = self.spacing.most_common(1)[0]
            if n / total >= SPACE_SHARE:
                path, line = self.spacing_first[val]
                self.add("uniform-spacing", path, line, "%s is %d of %d spacing values (%.0f%%)"
                         % (val, n, total, 100 * n / total))
        self.findings.sort(key=lambda f: (RULES.index(f["rule"]), f["file"], f["line"]))

    def counts(self):
        c = Counter(f["rule"] for f in self.findings)
        return {r: c.get(r, 0) for r in RULES if r not in self.allow}

    def score(self):
        return score_of(self.counts())


def score_of(counts):
    return round(sum(SCORE[r][0] * min(1.0, n / SCORE[r][1]) for r, n in counts.items() if r in SCORE))


FOCUS_WITHIN_RX = re.compile(r"focus-within|focus-ring|has-\[:focus|\b(?:cn|cx|clsx|twMerge|classNames)\([^()]*"
                             r"\b[A-Z][A-Z0-9_]{3,}\b")


def interpolated(val):
    """Class strings inside ${...} still count (`${err ? 'border-red-500' : 'focus:border-sky-600'}`)."""
    return re.sub(r"\$\{|[}'\"?]|(?<=\s):(?=\s)", " ", val)


def styled_by_wrapper(text, lines, line):
    """True when an `asChild` wrapper just above comes from a local component, which usually merges its own
    focus styles onto the child (a raw @radix-ui primitive adds none)."""
    above = text[lines.starts[max(0, line - 7)]:lines.starts[line - 1]]
    i = above.rfind("<")
    if i >= 0 and ">" not in above[i:].replace("=>", ""):
        above = above[:i]  # drop the child's own opening tag when its attributes span lines
    m = re.search(r"<([A-Z][\w.]*)[^<>]*\basChild\b[^<>]*>\s*$", above)
    if not m:
        return False
    imp = re.search(r"import\s*\{[^}]*\b%s\b[^}]*\}\s*from\s*['\"]([^'\"]+)" % re.escape(m.group(1).split(".")[0]), text)
    return not (imp and imp.group(1).startswith("@radix-ui/"))


def loop_source(window, loop):
    """The array a .map() / v-for / #each iterates over, e.g. FEATURES in FEATURES.map(...)."""
    seg = window[max(0, loop.start() - 60):loop.end() + 80]
    m = re.search(r"([\w$]+)\s*\.map\(", seg) or re.search(r"\b(?:in|of)\s+([\w$]+)", seg) or \
        re.search(r"#each\s+([\w$]+)", seg)
    return m.group(1) if m else None


def element_body(text, off):
    """The markup of the element whose opening tag holds the class string at offset `off`."""
    i = text.rfind("<", 0, off + 1)
    m = re.match(r"<([A-Za-z][\w.-]*)", text[i:]) if i >= 0 and off - i < 400 else None
    if not m:
        return text[off:off + 1500]
    name, depth = re.escape(m.group(1)), 0
    for t in re.finditer(r"<(/?)%s\b(?:[^<>]|=>)*?(/?)>" % name, text[i:i + 12000]):
        if t.group(2):
            continue
        depth += -1 if t.group(1) else 1
        if depth == 0:
            return text[i:i + t.end()]
    return text[i:i + 3000]


# --- files ----------------------------------------------------------------------------------------------
def walk(paths, excludes=()):
    for top in paths:
        if os.path.isfile(top):
            yield top, os.path.basename(top), True
            continue
        for root, dirs, files in os.walk(top):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            for f in sorted(files):
                p = os.path.join(root, f)
                rel = os.path.relpath(p, top)
                if any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(f, g) for g in excludes):
                    continue
                yield p, rel, False


def scan_paths(paths, direction=None, allow=(), excludes=()):
    s = Scan(direction, allow)
    for p, rel, explicit in walk(paths, excludes):
        ext = os.path.splitext(p)[1].lower()
        name = os.path.basename(p)
        if SKIP_FILE.search(name) or ext not in MARKUP_EXTS | CSS_EXTS | JS_EXTS | {".json"}:
            continue
        if ext == ".json" and not LOCALE_DIR.search(rel):
            continue
        try:
            if os.path.getsize(p) > MAX_BYTES:
                continue
            with open(p, encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        minified = text.count("\n") and len(text) / (text.count("\n") + 1) > 300
        bundle = ext in CSS_EXTS and (text.lstrip().startswith("/*!") or text.count("\n") > MAX_CSS_LINES)
        if minified or (bundle and not explicit):
            s.skipped.append(rel.replace(os.sep, "/"))
            continue  # minified, a licensed bundle or a generated theme (name the file to scan it anyway)
        rel = rel.replace(os.sep, "/")
        s.first_file = s.first_file or rel
        if ext in CSS_EXTS:
            s.files["style"] += 1
            s.css(text, rel)
        elif ext in MARKUP_EXTS:
            s.files["markup"] += 1
            s.markup(text, rel, ext)
        elif ext == ".json":
            s.copy(text, rel, Lines(text), ext)
        else:
            s.fonts_in_code(text, rel, Lines(text))
    if s.files["style"] + s.files["markup"]:
        s.finish(s.first_file)
    return s


# --- output ---------------------------------------------------------------------------------------------
def result(s):
    return {"schema": SCHEMA, "score": s.score(), "direction": s.direction, "allowed": sorted(s.allow),
            "files": dict(s.files), "skipped": s.skipped, "counts": s.counts(), "findings": s.findings}


def text_report(res, top=5, before=None):
    out = ["Genericness score: %d/100 (higher = more template-like; heuristic)" % res["score"]]
    if before:
        out[0] += "  was %d (%+d)" % (before["score"], res["score"] - before["score"])
    out.append("%d markup and %d style files · direction: %s" % (res["files"].get("markup", 0),
               res["files"].get("style", 0), res["direction"] or "none chosen (--direction)"))
    if res.get("skipped"):
        out.append("skipped %d minified or generated stylesheet(s), e.g. %s (name a file to scan it)"
                   % (len(res["skipped"]), res["skipped"][0]))
    for rule in RULES:
        fs = [f for f in res["findings"] if f["rule"] == rule]
        was = (before or {}).get("counts", {}).get(rule)
        if not fs and not was:
            continue
        out.append("\n%s  %d%s" % (rule, len(fs), "  (was %d)" % was if was is not None and before else ""))
        for f in fs[:top]:
            out.append("  %s:%d  %s" % (f["file"], f["line"], f["evidence"]))
        if len(fs) > top:
            out.append("  ... %d more (--json for all)" % (len(fs) - top))
        if fs:
            out.append("  fix: " + fs[0]["fix"])
    if not res["findings"]:
        out.append("\nNo default-look signals found. Still look at the page: the checker cannot see it.")
    return "\n".join(out)


THEMES = {
    "dark": {"bg": "#111318", "panel": "#1c1f27", "fg": "#f4f4f5", "muted": "#a1a1aa", "accent": "#ff7a45"},
    "light": {"bg": "#faf7f2", "panel": "#efe9df", "fg": "#18181b", "muted": "#52525b", "accent": "#c2410c"},
}
FONT = "'Helvetica Neue', Arial, sans-serif"
CREDIT = "made with github.com/milad-ahmd/agent-skills"


def svg_card(res, before=None, theme="dark", credit=True):
    t = THEMES[theme]
    el = ['<rect width="1200" height="630" fill="%s"/>' % t["bg"],
          '<rect x="0" y="0" width="12" height="630" fill="%s"/>' % t["accent"]]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(str(body))))
    text(60, 72, "DEFAULT-LOOK CHECK", 24, t["accent"], "700")
    if before:
        text(60, 190, "%d → %d" % (before["score"], res["score"]), 96, t["fg"], "800")
    else:
        text(60, 190, "%d/100" % res["score"], 96, t["fg"], "800")
    text(60, 232, "genericness score (lower is more distinctive, heuristic)", 22, t["muted"])
    rows = [r for r in RULES if res["counts"].get(r) or (before or {}).get("counts", {}).get(r)]
    peak = max([res["counts"].get(r, 0) for r in rows] + [(before or {}).get("counts", {}).get(r, 0) for r in rows]
               + [1])
    for i, r in enumerate(rows[:8]):
        y = 290 + i * 38
        text(60, y + 20, r, 22, t["fg"])
        if before:
            b = before["counts"].get(r, 0)
            el.append('<rect x="330" y="%d" width="%d" height="12" rx="3" fill="%s"/>'
                      % (y + 2, max(4, int(560 * b / peak)), t["muted"]))
        n = res["counts"].get(r, 0)
        el.append('<rect x="330" y="%d" width="%d" height="12" rx="3" fill="%s"/>'
                  % (y + 16, max(4, int(560 * n / peak)) if n else 4, t["accent"]))
        text(910, y + 26, ("%d → %d" % (before["counts"].get(r, 0), n)) if before else n, 22, t["fg"], "700")
    if not rows:
        text(60, 320, "no default-look signals found", 28, t["fg"], "700")
    foot = "direction: %s" % (DIRECTIONS[res["direction"]]["name"] if res["direction"] in DIRECTIONS else "not set")
    if before:
        foot += "   grey = before, accent = after"
    text(60, 606, foot, 20, t["muted"])
    if credit:
        text(1160, 44, CREDIT, 16, "#71717a", anchor="end")
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="630" viewBox="0 0 1200 630" '
            'font-family="%s">\n<title>%s</title>\n%s\n</svg>\n'
            % (escape(FONT, {'"': "&quot;"}), escape("Default-look check: %d/100" % res["score"]), "\n".join(el)))


def main(argv=None):
    doc = __doc__ % {"directions": ", ".join(DIRECTIONS), "glass": GLASS_MIN, "emoji": EMOJI_MIN,
                     "round_share": ROUND_SHARE * 100, "round_min": ROUND_MIN, "space_share": SPACE_SHARE * 100,
                     "space_min": SPACE_MIN}
    p = argparse.ArgumentParser(description=doc.split("\n\n")[0], epilog=doc.split("\n\n", 1)[1],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("paths", nargs="*", default=["."])
    p.add_argument("--direction", choices=sorted(DIRECTIONS))
    p.add_argument("--allow", action="append", default=[])
    p.add_argument("--exclude", action="append", default=[])
    p.add_argument("--json", action="store_true")
    p.add_argument("--top", type=int, default=5)
    p.add_argument("--fail-above", type=int)
    p.add_argument("--baseline")
    p.add_argument("--svg")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true")
    a = p.parse_args(argv)
    allow = {x.strip() for v in a.allow for x in v.split(",") if x.strip()}
    bad = allow - set(RULES)
    if bad:
        p.error("unknown rule for --allow: %s (rules: %s)" % (", ".join(sorted(bad)), ", ".join(RULES)))
    excludes = [x.strip() for v in a.exclude for x in v.split(",") if x.strip()]
    missing = [x for x in a.paths if not os.path.exists(x)]
    if missing:
        print("not found: " + ", ".join(missing), file=sys.stderr)
        return 2
    s = scan_paths(a.paths, a.direction, allow, excludes)
    if not s.files["style"] + s.files["markup"]:
        print("no UI files found (.html .vue .svelte .astro .jsx .tsx .css .scss .less)", file=sys.stderr)
        return 2
    res = result(s)
    before = None
    if a.baseline:
        try:
            with open(a.baseline, encoding="utf-8") as fh:
                before = json.load(fh)
            before["counts"], before["score"]
        except (OSError, ValueError, KeyError, TypeError) as e:
            print("could not read baseline %s: %s" % (a.baseline, e), file=sys.stderr)
            return 2
    print(json.dumps(res, indent=2) if a.json else text_report(res, a.top, before))
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(res, before, a.theme, not a.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 2
        print("card written to " + a.svg, file=sys.stderr)
    return 1 if a.fail_above is not None and res["score"] > a.fail_above else 0


if __name__ == "__main__":
    sys.exit(main())
