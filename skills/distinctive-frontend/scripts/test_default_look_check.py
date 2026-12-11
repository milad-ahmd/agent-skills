#!/usr/bin/env python3
"""Tests for default_look_check.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/distinctive-frontend/scripts -p 'test_*.py'
Every test writes a small synthetic project into a temp dir.
"""
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import default_look_check as dl  # noqa: E402

TEMP = []


def tearDownModule():
    for d in TEMP:
        shutil.rmtree(d, ignore_errors=True)


def project(files):
    d = tempfile.mkdtemp(prefix="default-look-")
    TEMP.append(d)
    for rel, text in files.items():
        p = os.path.join(d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(text)
    return d


def scan(files, **kw):
    return dl.scan_paths([project(files)], **kw)


def rules(files, **kw):
    return [f["rule"] for f in scan(files, **kw).findings]


def cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = dl.main(list(args))
    return code, out.getvalue(), err.getvalue()


# A font pairing so tests of other rules are not polluted by default-font
FONTS = {"src/fonts.css": ":root { --font-display: 'Fraunces', serif; --font-body: 'Public Sans', sans-serif; }\n"}

GENERIC_PAGE = """export default function Home() {
  return (
    <main>
      <section className="text-center py-24 bg-gradient-to-r from-indigo-500 to-pink-500">
        <h1 className="text-5xl font-bold">Unlock the power of your data</h1>
        <p className="mt-4">A seamless way to supercharge your team.</p>
        <div className="flex gap-4 justify-center">
          <button className="rounded-2xl px-6 py-3">Get started</button>
          <button className="rounded-2xl px-6 py-3">Learn more</button>
        </div>
      </section>
      <section className="grid grid-cols-1 md:grid-cols-3 gap-6">
        {FEATURES.map((f) => (
          <div key={f.title} className="rounded-2xl p-6 backdrop-blur-md bg-white/10">
            <span className="text-3xl">{f.icon}</span>
            <h3 className="font-semibold">{f.title}</h3>
            <p className="text-sm">{f.body}</p>
          </div>
        ))}
      </section>
    </main>
  );
}
const FEATURES = [
  { icon: "🚀", title: "Fast", body: "Lorem ipsum dolor sit amet." },
  { icon: "🔒", title: "Secure", body: "Elevate your workflow." },
  { icon: "⚡", title: "Simple", body: "Revolutionize the way you work." },
];
"""


class Contrast(unittest.TestCase):
    def test_known_pairs(self):
        c = lambda a, b: dl.contrast_ratio(dl.parse_colour(a), dl.parse_colour(b))  # noqa: E731
        self.assertAlmostEqual(c("#777", "#fff"), 4.48, places=2)
        self.assertAlmostEqual(c("#000", "#fff"), 21.0, places=2)
        self.assertAlmostEqual(c("#fff", "#fff"), 1.0, places=5)
        self.assertAlmostEqual(c("#767676", "#ffffff"), 4.54, places=2)

    def test_luminance_threshold_and_symmetry(self):
        self.assertAlmostEqual(dl.rel_luminance((255, 255, 255)), 1.0)
        self.assertAlmostEqual(dl.rel_luminance((10, 10, 10)), 10 / 255 / 12.92, places=6)  # below 0.04045
        a, b = dl.parse_colour("#336699"), dl.parse_colour("#eeeeee")
        self.assertAlmostEqual(dl.contrast_ratio(a, b), dl.contrast_ratio(b, a))

    def test_parse_colour_forms(self):
        self.assertEqual(dl.parse_colour("white")[:3], (255, 255, 255))
        self.assertEqual(dl.parse_colour("rgb(0 0 0 / 50%)")[3], 0.5)
        self.assertEqual(dl.parse_colour("hsl(0 0% 100%)")[:3], (255, 255, 255))
        self.assertIsNone(dl.parse_colour("var(--x)"))


class Parsing(unittest.TestCase):
    def test_split_token_variants(self):
        self.assertEqual(dl.split_token("md:hover:text-gray-500"), (["md", "hover"], "text-gray-500"))
        self.assertEqual(dl.split_token("bg-[url(a:b)]"), ([], "bg-[url(a:b)]"))

    def test_class_strings_jsx_template_and_cn(self):
        src = ('<div className="p-4 text-center" />\n<a className={`px-2 ${x}`} />\n'
               '<b className={cn("rounded-2xl p-2", ok && "text-left")} />\n<i :class="{ \'flex gap-2\': a }" />')
        got = [c for _, c, _ in dl.Scan().class_strings(src)]
        self.assertIn("p-4 text-center", got)
        self.assertTrue(any(c.startswith("px-2") for c in got))
        self.assertIn("rounded-2xl p-2", got)
        self.assertIn("text-left", got)
        self.assertIn("flex gap-2", got)

    def test_tag_before(self):
        src = '<button type="button" className="outline-none">'
        self.assertEqual(dl.Scan.tag_before(src, src.index("className")), "button")

    def test_css_nested_and_comments(self):
        s = scan(dict(FONTS, **{"a.scss": "/* .x { outline: none } */\n.card {\n  .t { color: #aaa; background: #fff; }\n}\n"}))
        self.assertEqual([f["rule"] for f in s.findings], ["low-contrast"])
        self.assertEqual(s.findings[0]["line"], 3)


class Rules(unittest.TestCase):
    def test_generic_page_hits_many_rules(self):
        got = set(rules({"app/page.tsx": GENERIC_PAGE}))
        for r in ("default-font", "purple-gradient", "card-grid-reflex", "centred-hero", "stock-copy", "emoji-icons"):
            self.assertIn(r, got)

    def test_default_font_both_sides(self):
        self.assertIn("default-font", rules({"a.css": "body { font-family: Inter, sans-serif; }"}))
        self.assertIn("default-font", rules({"a.css": "body { color: #111; }"}))
        self.assertNotIn("default-font", rules({"a.css": "body { font-family: 'Fraunces', serif; }"}))
        nf = 'import { Inter, Fraunces } from "next/font/google";\nexport default function L() { return <html/>; }'
        self.assertNotIn("default-font", rules({"app/layout.tsx": nf}))
        self.assertIn("default-font", rules({"app/layout.tsx": nf.replace(", Fraunces", "")}))

    def test_default_font_tailwind_config_and_mono_ignored(self):
        cfg = "module.exports = { theme: { extend: { fontFamily: { sans: ['Roboto'], mono: ['JetBrains Mono'] } } } }"
        self.assertIn("default-font", rules({"tailwind.config.js": cfg, "a.css": "p{margin:0}"}))
        cfg2 = cfg.replace("'Roboto'", "'Space Grotesk'")
        self.assertNotIn("default-font", rules({"tailwind.config.js": cfg2, "a.css": "p{margin:0}"}))

    def test_allow_skips_rule_and_score(self):
        s = scan({"a.css": "body { font-family: Inter; }"}, allow={"default-font"})
        self.assertEqual(s.findings, [])
        self.assertEqual(s.score(), 0)

    def test_purple_gradient_both_sides(self):
        self.assertIn("purple-gradient", rules(dict(FONTS, **{"a.css": ".h { background: linear-gradient(90deg, #6366f1, #ec4899); }"})))
        self.assertNotIn("purple-gradient", rules(dict(FONTS, **{"a.css": ".h { background: linear-gradient(#f97316, #facc15); }"})))
        tw = '<div className="bg-gradient-to-r from-purple-600 to-blue-500" />'
        self.assertIn("purple-gradient", rules(dict(FONTS, **{"a.tsx": tw})))
        self.assertNotIn("purple-gradient", rules(dict(FONTS, **{"a.tsx": tw.replace("purple", "amber").replace("blue", "red")})))

    def test_glass_threshold_and_overlay(self):
        el = '<div className="backdrop-blur-md p-2" />\n'
        self.assertIn("glass-everywhere", rules(dict(FONTS, **{"a.tsx": el * 4})))
        self.assertNotIn("glass-everywhere", rules(dict(FONTS, **{"a.tsx": el * 3})))
        overlay = '<div className="fixed inset-0 backdrop-blur-sm" />\n'
        self.assertNotIn("glass-everywhere", rules(dict(FONTS, **{"a.tsx": el * 3 + overlay * 3})))

    def test_card_grid_both_sides(self):
        self.assertIn("card-grid-reflex", rules(dict(FONTS, **{"a.tsx": GENERIC_PAGE})))
        # four columns at the widest breakpoint is not the 3-up reflex
        self.assertNotIn("card-grid-reflex", rules(dict(FONTS, **{"a.tsx": GENERIC_PAGE.replace(
            "md:grid-cols-3", "md:grid-cols-3 xl:grid-cols-4")})))
        # cards over fetched data (no literal array in the file) are content, not the reflex
        self.assertNotIn("card-grid-reflex", rules(dict(FONTS, **{"a.tsx": GENERIC_PAGE.replace(
            "FEATURES.map", "items.map")})))
        # photo cards
        self.assertNotIn("card-grid-reflex", rules(dict(FONTS, **{"a.tsx": GENERIC_PAGE.replace(
            '<span className="text-3xl">', '<img src={f.src} alt="" /><span className="text-3xl">')})))

    def test_centred_hero_both_sides(self):
        self.assertIn("centred-hero", rules(dict(FONTS, **{"a.tsx": GENERIC_PAGE})))
        self.assertNotIn("centred-hero", rules(dict(FONTS, **{"a.tsx": GENERIC_PAGE.replace(
            "text-center py-24", "text-center lg:text-left py-24")})))
        one_button = GENERIC_PAGE.replace('<button className="rounded-2xl px-6 py-3">Learn more</button>', "")
        self.assertNotIn("centred-hero", rules(dict(FONTS, **{"a.tsx": one_button})))

    def test_emoji_icons_threshold_and_content_glyphs(self):
        self.assertIn("emoji-icons", rules(dict(FONTS, **{"a.tsx": GENERIC_PAGE})))
        two = GENERIC_PAGE.replace('icon: "⚡"', 'icon: "bolt"')
        self.assertNotIn("emoji-icons", rules(dict(FONTS, **{"a.tsx": two})))
        stars = "<span>✦</span>\n<span>★</span>\n<span>♛</span>\n"
        self.assertNotIn("emoji-icons", rules(dict(FONTS, **{"a.tsx": stars})))

    def test_rounded_everything_both_sides(self):
        big = '<div className="rounded-3xl p-2" />\n' * 8
        self.assertIn("rounded-everything", rules(dict(FONTS, **{"a.tsx": big})))
        mixed = '<div className="rounded-3xl" />\n' * 4 + '<div className="rounded-md" />\n' * 4
        self.assertNotIn("rounded-everything", rules(dict(FONTS, **{"a.tsx": mixed})))
        pills = '<div className="rounded-full" />\n' * 10
        self.assertNotIn("rounded-everything", rules(dict(FONTS, **{"a.tsx": pills})))

    def test_uniform_spacing_both_sides(self):
        same = '<div className="p-4 gap-4" />\n' * 16
        self.assertIn("uniform-spacing", rules(dict(FONTS, **{"a.tsx": same})))
        varied = "".join('<div className="p-%d gap-%d mt-%d" />\n' % (a, b, c)
                         for a, b, c in [(2, 4, 8), (3, 6, 12), (4, 8, 16), (5, 10, 20), (6, 12, 24)] * 3)
        self.assertNotIn("uniform-spacing", rules(dict(FONTS, **{"a.tsx": varied})))

    def test_stock_copy_both_sides_and_not_in_code(self):
        self.assertIn("stock-copy", rules(dict(FONTS, **{"a.vue": "<template><p>Seamless sync for teams</p></template>"})))
        self.assertNotIn("stock-copy", rules(dict(FONTS, **{"a.vue": "<template><p>Syncs 40k rows in 2s</p></template>"})))
        code = 'import { seamless } from "x";\n// lorem ipsum\nconst seamlessMode = 1;\n<div className="seamless-bg" />\n'
        self.assertNotIn("stock-copy", rules(dict(FONTS, **{"a.tsx": code})))

    def test_stock_copy_in_locale_json(self):
        self.assertIn("stock-copy", rules(dict(FONTS, **{"messages/en.json": '{"hero": "Elevate your hiring"}'})))
        self.assertNotIn("stock-copy", rules(dict(FONTS, **{"data/en.json": '{"hero": "Elevate your hiring"}'})))

    def test_low_contrast_tailwind_both_sides(self):
        s = scan(dict(FONTS, **{"a.tsx": '<p className="text-gray-400 bg-white">x</p>'}))
        self.assertEqual([f["rule"] for f in s.findings], ["low-contrast"])
        self.assertIn("2.54", s.findings[0]["evidence"])
        self.assertNotIn("low-contrast", rules(dict(FONTS, **{"a.tsx": '<p className="text-gray-700 bg-white">x</p>'})))
        # dark: and hover: variants are other states, not this pair
        self.assertNotIn("low-contrast", rules(dict(FONTS, **{"a.tsx": '<p className="text-gray-900 bg-white dark:text-gray-400">x</p>'})))

    def test_low_contrast_large_text_and_css_vars(self):
        large = '<h2 className="text-3xl text-gray-500 bg-white">x</h2>'  # 4.83:1, passes 3:1 for large text
        self.assertNotIn("low-contrast", rules(dict(FONTS, **{"a.tsx": large})))
        css = ":root { --muted: #999; --paper: #fff; }\n.note { color: var(--muted); background: var(--paper); }\n"
        self.assertIn("low-contrast", rules(dict(FONTS, **{"a.css": css})))
        self.assertNotIn("low-contrast", rules(dict(FONTS, **{"a.css": ".dark .note { color: #999; background: #fff; }"})))

    def test_no_focus_style_tailwind_both_sides(self):
        self.assertIn("no-focus-style", rules(dict(FONTS, **{"a.tsx": '<button className="px-2 outline-none">x</button>'})))
        ok = '<button className="px-2 focus:outline-none focus-visible:ring-2">x</button>'
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.tsx": ok})))
        wrapped = '<div className="focus-within:border-blue-600">\n<input className="outline-none" />\n</div>'
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.tsx": wrapped})))
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.tsx": '<div className="outline-none">x</div>'})))

    def test_no_focus_style_sees_template_branches_and_constants(self):
        tpl = '<input className={`border outline-none ${err ? "border-red-600" : "focus:border-sky-700"}`} />'
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.tsx": tpl})))
        const = '<div className={cx(FIELD_BOX, className)}>\n<input className="flex-1 outline-none" />\n</div>'
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.tsx": const})))

    def test_no_focus_style_as_child_wrapper(self):
        child = ('<DropdownMenuItem asChild>\n<a\nhref="/x"\nclassName="px-2 outline-none hover:bg-gray-100">x</a>\n'
                 '</DropdownMenuItem>\n')
        local = 'import { DropdownMenuItem } from "@/components/ui/dropdown-menu";\n' + child
        raw = 'import { DropdownMenuItem } from "@radix-ui/react-dropdown-menu";\n' + child
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.tsx": local})))
        self.assertIn("no-focus-style", rules(dict(FONTS, **{"a.tsx": raw})))
        self.assertIn("no-focus-style", rules(dict(FONTS, **{"a.tsx": '<input className="outline-hidden" />'})))
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.css": "article, aside { outline: none; }"})))

    def test_html_and_svelte_inputs(self):
        html = ('<html><head><style>.cta:focus { outline: none; }</style>\n'
                '<link href="https://fonts.googleapis.com/css2?family=Roboto&display=swap" rel="stylesheet"></head>\n'
                '<body><p class="text-gray-400 bg-white">Revolutionize your inbox</p></body></html>')
        got = set(rules({"index.html": html}))
        self.assertTrue({"no-focus-style", "default-font", "low-contrast", "stock-copy"} <= got, got)
        svelte = ('<script>let items = [];</script>\n<h1 class="text-5xl text-center">Hi</h1>\n<button class="a">One</button>\n'
                  '<button class="b">Two</button>\n<div class="backdrop-blur" />\n' * 1)
        self.assertIn("centred-hero", rules(dict(FONTS, **{"a.svelte": svelte})))
        self.assertNotIn("default-font", rules({"index.html": html.replace("Roboto", "Fraunces")}))

    def test_small_h1_in_header_row_is_not_a_hero(self):
        page = ('<div className="flex justify-between"><button>Back</button>\n<h1 className="text-xl">Verify</h1>\n'
                '<button>Language</button></div>\n<p className="text-center">Code sent</p>\n<button>Resend</button>\n')
        self.assertNotIn("centred-hero", rules(dict(FONTS, **{"a.tsx": page})))

    def test_centred_404_is_not_a_hero(self):
        self.assertNotIn("centred-hero", rules(dict(FONTS, **{"pages/NotFound.tsx": GENERIC_PAGE})))

    def test_motion_h1_counts_as_hero(self):
        page = GENERIC_PAGE.replace("<h1 ", "<motion.h1 ").replace("</h1>", "</motion.h1>")
        self.assertIn("centred-hero", rules(dict(FONTS, **{"a.tsx": page})))

    def test_playful_focus_hint_avoids_low_contrast_accent(self):
        s = scan(dict(FONTS, **{"a.tsx": '<button className="outline-none">x</button>'}), direction="playful")
        self.assertIn("#1f1a3d", s.findings[0]["fix"])
        self.assertNotIn("#ff5a5f", s.findings[0]["fix"])

    def test_no_focus_style_css_both_sides(self):
        self.assertIn("no-focus-style", rules(dict(FONTS, **{"a.css": "button:focus { outline: none; }"})))
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.css": "button:focus { outline: none; box-shadow: 0 0 0 2px #b4371f; }"})))
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.css": "button:focus:not(:focus-visible) { outline: none; }"})))
        glob = "* { outline: none; }\n"
        self.assertIn("no-focus-style", rules(dict(FONTS, **{"a.css": glob})))
        self.assertNotIn("no-focus-style", rules(dict(FONTS, **{"a.css": glob + ":focus-visible { outline: 2px solid #000; }"})))

    def test_direction_changes_hint(self):
        s = scan({"a.css": "body { font-family: Inter; }"}, direction="editorial")
        self.assertIn("Instrument Serif", s.findings[0]["fix"])
        self.assertIn("display face", scan({"a.css": "body { font-family: Inter; }"}).findings[0]["fix"])


class ScoreAndFiles(unittest.TestCase):
    def test_score_dict_and_bounds(self):
        self.assertEqual(sum(p for p, _ in dl.SCORE.values()), 100)
        self.assertEqual(dl.score_of({r: 0 for r in dl.RULES}), 0)
        self.assertEqual(dl.score_of({r: 99 for r in dl.RULES}), 100)
        s = scan({"app/page.tsx": GENERIC_PAGE})
        self.assertTrue(0 < s.score() <= 100)
        self.assertGreater(s.score(), scan(dict(FONTS, **{"a.tsx": "<p>Ships 40 orders a day</p>"})).score())

    def test_no_regex_blowup_on_blank_runs(self):
        import time
        src = "<template>\n" + ("<!--" + " " * 4000 + "-->\n<b> x </b>\n") * 40 + "</template>"
        start = time.time()
        scan(dict(FONTS, **{"a.vue": src}))
        self.assertLess(time.time() - start, 2.0)

    def test_skips_node_modules_tests_and_generated_css(self):
        d = {"node_modules/x/a.css": "*{outline:none}", "src/a.test.tsx": GENERIC_PAGE,
             "src/theme.css": "/*! kit v1 */\n.a{color:#aaa;background:#fff}", "src/ok.css": "p{font-family:Fraunces}"}
        s = scan(d)
        self.assertEqual(s.findings, [])
        self.assertEqual(s.skipped, ["src/theme.css"])

    def test_directions_doc_matches_slugs(self):
        with open(os.path.join(HERE, "..", "references", "directions.md"), encoding="utf-8") as fh:
            doc = fh.read()
        heads = re.findall(r"^## \d+\. .*?`([a-z-]+)`", doc, re.M)
        self.assertEqual(sorted(heads), sorted(dl.DIRECTIONS))
        for slug, d in dl.DIRECTIONS.items():
            section = doc.split("`%s`" % slug, 1)[1].split("\n## ", 1)[0]
            self.assertIn(d["display"], section, slug)
            self.assertIn(d["body"], section, slug)
            self.assertIn(d["accent"], section.lower(), slug)


class CLI(unittest.TestCase):
    def test_exit_codes(self):
        self.assertEqual(cli(project({"README.md": "# hi"}))[0], 2)
        self.assertEqual(cli("/no/such/path/xyz")[0], 2)
        d = project({"app/page.tsx": GENERIC_PAGE})
        self.assertEqual(cli(d)[0], 0)
        self.assertEqual(cli(d, "--fail-above", "10")[0], 1)
        self.assertEqual(cli(d, "--fail-above", "100")[0], 0)

    def test_bad_allow_rule_errors(self):
        with self.assertRaises(SystemExit):
            cli(project(FONTS), "--allow", "nope")

    def test_json_and_text(self):
        d = project({"app/page.tsx": GENERIC_PAGE})
        code, out, _ = cli(d, "--json")
        res = json.loads(out)
        self.assertEqual(res["schema"], 1)
        self.assertTrue(all({"rule", "file", "line", "evidence", "fix"} <= set(f) for f in res["findings"]))
        self.assertEqual(res["findings"][0]["file"], "app/page.tsx")
        code, out, _ = cli(d, "--direction", "brutalist")
        self.assertIn("Genericness score", out)
        self.assertIn("app/page.tsx:", out)

    def test_svg_card_and_baseline(self):
        d = project({"app/page.tsx": GENERIC_PAGE})
        base = os.path.join(project({}), "before.json")
        with open(base, "w") as fh:
            fh.write(cli(d, "--json")[1])
        with open(os.path.join(d, "app/page.tsx"), "w") as fh:
            fh.write(GENERIC_PAGE.replace("from-indigo-500 to-pink-500", ""))
        card = os.path.join(d, "card.svg")
        code, out, _ = cli(d, "--baseline", base, "--svg", card, "--theme", "light")
        self.assertEqual(code, 0)
        self.assertIn("was", out)
        root = ET.parse(card).getroot()
        self.assertEqual(root.get("width"), "1200")
        texts = " ".join(t.text or "" for t in root.iter("{http://www.w3.org/2000/svg}text"))
        self.assertIn("→", texts)
        self.assertNotIn("page.tsx", texts)  # counts only, no paths
        self.assertIn("agent-skills", texts)
        cli(d, "--svg", card, "--no-credit")
        with open(card) as fh:
            self.assertNotIn("agent-skills", fh.read())

    def test_bad_baseline(self):
        d = project({"app/page.tsx": GENERIC_PAGE})
        bad = os.path.join(d, "x.json")
        with open(bad, "w") as fh:
            fh.write("{}")
        self.assertEqual(cli(d, "--baseline", bad)[0], 2)


if __name__ == "__main__":
    unittest.main()
