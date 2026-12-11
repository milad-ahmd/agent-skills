#!/usr/bin/env python3
"""Tests for roast_code.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/roast-my-code/scripts -p 'test_*.py'
Every sample is a small synthetic file written to a temp dir.
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import roast_code as rc  # noqa: E402

SCRIPT = os.path.join(HERE, "roast_code.py")


def py(src):
    funcs, smells, comments, strings, _ = rc.analyze_python(textwrap.dedent(src))
    return {f["name"]: f for f in funcs}, smells


def brace(src, ext):
    rep = rc.analyze_file("x." + ext, textwrap.dedent(src), rc.LANGS[ext])
    return {f["name"]: f for f in rep["functions"]}, rep


class PythonComplexity(unittest.TestCase):
    def test_straight_line_is_one(self):
        f, _ = py("def f(a):\n    x = a + 1\n    return x\n")
        self.assertEqual(f["f"]["complexity"], 1)
        self.assertEqual(f["f"]["returns"], 1)

    def test_if_elif_else_loops_except(self):
        f, _ = py("""
            def f(a, b):
                if a:            # +1
                    pass
                elif b:          # +1
                    pass
                else:
                    pass
                for i in a:      # +1
                    while b:     # +1
                        break
                try:
                    pass
                except ValueError:   # +1
                    pass
                except KeyError:     # +1
                    pass
            """)
        self.assertEqual(f["f"]["complexity"], 7)

    def test_boolean_operands_ternary_and_comprehensions(self):
        f, _ = py("""
            def f(a, b, c):
                ok = a and b or c             # +2
                y = 1 if a else 2             # +1
                return [x for x in a if x if b]   # for +1, two ifs +2
            """)
        self.assertEqual(f["f"]["complexity"], 7)

    def test_nested_def_is_its_own_function(self):
        f, _ = py("""
            def outer(a):
                def inner(b):
                    if b:
                        return 1
                    return 2
                return inner(a)
            """)
        self.assertEqual(f["outer"]["complexity"], 1)
        self.assertEqual(f["outer.inner"]["complexity"], 2)

    @unittest.skipUnless(sys.version_info >= (3, 10), "match needs 3.10")
    def test_match_cases_wildcard_free(self):
        f, _ = py("""
            def f(x):
                match x:
                    case 1:
                        pass
                    case 2:
                        pass
                    case _:
                        pass
            """)
        self.assertEqual(f["f"]["complexity"], 3)


class PythonShape(unittest.TestCase):
    def test_nesting_elif_does_not_deepen(self):
        f, _ = py("""
            def f(a):
                if a:
                    for x in a:
                        with open(x) as fh:
                            pass
                elif a:
                    pass
            """)
        self.assertEqual(f["f"]["nesting"], 3)

    def test_params_skip_self_and_count_star_args(self):
        f, _ = py("""
            class C:
                def m(self, a, b=1, *args, c, **kw):
                    pass
            """)
        self.assertEqual(f["C.m"]["params"], 5)

    def test_length_in_lines(self):
        f, _ = py("def f():\n" + "    x = 1\n" * 9)
        self.assertEqual(f["f"]["lines"], 10)


class BraceLanguages(unittest.TestCase):
    def test_js_function_and_arrow(self):
        f, rep = brace("""
            function add(a, b) {
              if (a > 0 && b > 0) {
                return a + b;
              }
              return 0;
            }
            const pick = (x) => {
              return x ? 1 : 2;
            };
            """, "js")
        self.assertEqual(f["add"]["complexity"], 3)
        self.assertEqual(f["add"]["params"], 2)
        self.assertEqual(f["add"]["returns"], 2)
        self.assertEqual(f["add"]["method"], "heuristic")
        self.assertIn("pick", f)
        self.assertEqual(f["pick"]["complexity"], 2)

    def test_java_method_with_brace_on_own_line(self):
        f, _ = brace("""
            public class Shop {
                public int total(int a, int b, int c)
                {
                    for (int i = 0; i < a; i++) {
                        while (b > 0) {
                            if (c == 1) { b--; }
                        }
                    }
                    switch (a) { case 1: return 1; case 2: return 2; }
                    return 0;
                }
            }
            """, "java")
        self.assertEqual(f["total"]["params"], 3)
        self.assertEqual(f["total"]["nesting"], 3)
        self.assertEqual(f["total"]["complexity"], 6)   # for, while, if, case, case
        self.assertNotIn("Shop", f)
        self.assertNotIn("for", f)

    def test_go_receiver_method(self):
        f, _ = brace("""
            package shop

            func (s *Store) Get(id int, name string) (int, error) {
            \tif err != nil || id < 0 {
            \t\treturn 0, err
            \t}
            \treturn id, nil
            }
            """, "go")
        self.assertEqual(f["Get"]["params"], 2)
        self.assertEqual(f["Get"]["complexity"], 3)
        self.assertEqual(f["Get"]["lines"], 6)

    def test_php_method_and_crimes(self):
        f, rep = brace("""
            <?php
            class Votes {
                public function tally($userId, $items = [], $strict = false): ?array
                {
                    $tmp = [];
                    foreach ($items as $k => $v) {
                        if ($strict && $v) { $tmp[] = $v; }
                    }
                    return $tmp;
                }
            }
            """, "php")
        self.assertEqual(f["tally"]["params"], 3)
        self.assertEqual(f["tally"]["nesting"], 2)
        self.assertEqual(f["tally"]["complexity"], 4)   # foreach, if, &&
        self.assertIn("meaningless name: tmp", [n["detail"] for n in rep["smells"]["naming"]])

    def test_csharp_constructor_and_empty_catch(self):
        f, rep = brace("""
            public class Repo : Base
            {
                public Repo(int a, string b) : base(a)
                {
                    try { Load(b); }
                    catch (Exception) { }
                }
            }
            """, "cs")
        self.assertEqual(f["Repo"]["params"], 2)
        self.assertEqual(f["Repo"]["complexity"], 2)
        self.assertEqual(len(rep["smells"]["swallowed"]), 1)

    def test_braces_in_params_and_return_types(self):
        f, _ = brace("""
            function Card({ title, body }: Props) {
              return title;
            }
            class A {
              run(opts = {}) {
                return 1;
              }
              async load(): Promise<{ ok: boolean }> {
                if (x) { return { ok: true }; }
                return { ok: false };
              }
            }
            """, "ts")
        self.assertEqual(f["Card"]["lines"], 3)
        self.assertEqual(f["run"]["lines"], 3)
        self.assertEqual(f["load"]["lines"], 4)
        self.assertEqual(len(f), 3)

    def test_go_pointer_return_and_interface_param(self):
        f, _ = brace("package s\n\nfunc New() *Store {\n\treturn nil\n}\n\nfunc Put(x interface{}) {\n}\n", "go")
        self.assertEqual(sorted(f), ["New", "Put"])

    def test_many_params_one_per_line(self):
        params = ",\n".join("  p%d: number" % i for i in range(12))
        f, _ = brace("function wide(\n%s\n) {\n  return 1;\n}\n" % params, "ts")
        self.assertEqual(f["wide"]["params"], 12)
        self.assertEqual(f["wide"]["line"], 1)

    def test_callbacks_are_not_named_functions(self):
        f, _ = brace("""
            describe("thing", () => {
              it("works", () => { expect(1).toBe(1); });
            });
            """, "ts")
        self.assertEqual(f, {})

    def test_unbalanced_braces_skip_functions(self):
        f, rep = brace("function a() {\n  if (x) {\n    return 1;\n}\n", "js")
        self.assertEqual(f, {})
        self.assertIn("braces do not balance", rep["note"])

    def test_strings_and_comments_hide_braces(self):
        f, _ = brace('function a() {\n  const s = "{{{";\n  // }\n  return s;\n}\n', "js")
        self.assertEqual(f["a"]["lines"], 5)


class Smells(unittest.TestCase):
    def test_magic_numbers_exclusions(self):
        _, s = py("""
            TIMEOUT = 86400
            def f(x, retries=7):
                y = x * 0 + 1 - 1 + 2 * 100
                wait(timeout=45)
                return x * 42
            """)
        self.assertEqual([m["detail"] for m in s["magic_numbers"]], ["42"])

    def test_magic_numbers_enum_skipped(self):
        _, s = py("class Color(Enum):\n    RED = 3\n    BLUE = 4\nprint_it(5 * 9)\n")
        self.assertEqual(sorted(m["detail"] for m in s["magic_numbers"]), ["5", "9"])

    def test_magic_numbers_brace_named_vs_bare(self):
        _, rep = brace("const LIMIT = 50;\nlet code = 204;\nif (n > 37) { go(n * 13); }\n", "js")
        self.assertEqual(sorted(m["detail"] for m in rep["smells"]["magic_numbers"]), ["13", "37"])

    def test_commented_out_code_python_both_ways(self):
        rep = rc.analyze_file("x.py", "# x = compute(1)\n# return total\nx = 1\n"
                              "# This explains why we retry twice.\n# ---- section ----\n# Note: slow\n"
                              "y = 2  # z = 3 explains the line\n", "python")
        cc = rep["smells"]["commented_code"]
        self.assertEqual(len(cc), 1)
        self.assertEqual(cc[0]["lines"], 2)

    def test_commented_out_code_js_both_ways(self):
        rep = rc.analyze_file("x.js", "// console.log(user);\n// if (a) {\nlet a = 1;\n"
                              "// We keep this simple on purpose.\n/** @param a the thing */\n", "js")
        cc = rep["smells"]["commented_code"]
        self.assertEqual([c["lines"] for c in cc], [2])

    def test_todos_only_in_comments(self):
        rep = rc.analyze_file("x.py", 'msg = "TODO list"\n# TODO: split this\n# FIXME later\n', "python")
        self.assertEqual(len(rep["smells"]["todos"]), 2)

    def test_naming_crimes_python_both_ways(self):
        _, s = py("""
            def f(items):
                for i in items:
                    pass
                total = [k for k in items]
                g = lambda q: q
                data2 = 1
                strName = "x"
                d = 3
                return total
            """)
        got = sorted(n["detail"] for n in s["naming"])
        self.assertEqual(got, ["Hungarian notation: strName", "meaningless name: data2", "single-letter name: d",
                               "single-letter name: g"])

    def test_naming_allcaps_local_is_a_crime(self):
        _, s = py("LIMIT = 3\ndef f():\n    COUNT = 0\n    return COUNT\n")
        self.assertEqual([n["detail"] for n in s["naming"]], ["ALLCAPS local that is not a constant: COUNT"])

    def test_naming_js_loop_index_fine(self):
        _, rep = brace("for (let i = 0; i < 3; i++) {}\nlet tmp = 1;\nconst q = 2;\nconst userName = 3;\n", "js")
        got = sorted(n["detail"] for n in rep["smells"]["naming"])
        self.assertEqual(got, ["meaningless name: tmp", "single-letter name: q"])

    def test_ts_any(self):
        _, rep = brace("let a: any = 1;\nconst b = c as any;\nconst m: Record<string, any> = {};\n"
                       "const company = 'any';\n", "ts")
        self.assertEqual(len(rep["smells"]["ts_any"]), 3)

    def test_debug_leftovers(self):
        _, rep = brace("console.log(x);\nconsole.error(y);\ndebugger;\n", "js")
        self.assertEqual(len(rep["smells"]["debug"]), 2)
        _, s = py("def f():\n    print('hi')\n    print('err', file=sys.stderr)\n")
        self.assertEqual(len(s["debug"]), 1)
        _, s = py("def f():\n    print('hi')\nif __name__ == '__main__':\n    f()\n")
        self.assertEqual(s["debug"], [])

    def test_swallowed_exceptions(self):
        _, s = py("""
            try:
                a()
            except:
                raise
            try:
                b()
            except Exception:
                pass
            try:
                c()
            except OSError:
                pass
            """)
        self.assertEqual(sorted(x["detail"] for x in s["swallowed"]), ["bare except", "catch-all that does nothing"])
        _, rep = brace("try { a(); } catch (e) { }\ntry { b(); } catch (e) { log(e); }\n", "js")
        self.assertEqual(len(rep["smells"]["swallowed"]), 1)

    def test_boolean_chains_and_nested_ternaries(self):
        _, s = py("ok = a and b and c or d and e\nfine = a and b\nv = 1 if a else (2 if b else 3)\n")
        self.assertEqual(len(s["boolean_chains"]), 1)
        self.assertEqual(len(s["nested_ternaries"]), 1)

    def test_duplicate_strings(self):
        rep = rc.analyze_file("x.py", "\n".join(['say("Not found!")'] * 4 + ['k["name"]'] * 6) + "\n", "python")
        self.assertEqual([d["times"] for d in rep["smells"]["dup_strings"]], [4])

    def test_god_file(self):
        rep = rc.analyze_file("x.py", "x_ = 1\n" * 1001, "python")
        self.assertTrue(rep["god_file"])


class Roast(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(textwrap.dedent(text))
        return path

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def big_func(self, name="zebraQuokkaHandler", branches=14):
        body = "".join("    if a == %d:\n        out = 'secret marker literal %d'\n" % (i + 3, i) for i in range(branches))
        return "def %s(a):\n    out = None\n%s    return out\n" % (name, body)

    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True, timeout=60)

    def test_hall_of_shame_picks_highest_composite(self):
        self.write("a.py", self.big_func() + "\ndef small(x):\n    return x\n")
        data = rc.roast(self.root)
        w = data["hall_of_shame"]
        self.assertEqual(w["name"], "zebraQuokkaHandler")
        self.assertEqual((w["file"], w["line"]), ("a.py", 1))
        self.assertEqual(w["shame"], round(sum(wt * w[k] for k, wt in rc.SHAME_WEIGHTS.items()), 2))

    def test_score_bounds(self):
        self.write("clean.py", "def f(value):\n    return value\n")
        self.assertEqual(rc.roast(self.root)["score"], 100)
        for i in range(3):
            self.write("bad%d.py" % i, "\n".join("# x = compute(%d)" % j for j in range(50)) + "\n" +
                       self.big_func("f%d" % i, 60) + "\n" * 1000)
        s = rc.roast(self.root)["score"]
        self.assertTrue(0 <= s < 60, s)

    def test_clean_small_repo_scores_85_plus(self):
        self.write("shop/cart.py", """
            TAX_RATE = 0.21


            def subtotal(items):
                return sum(item.price * item.quantity for item in items)


            def total(items, discount=0):
                if not items:
                    return 0
                net = subtotal(items) - discount
                return round(net * (1 + TAX_RATE), 2)
            """)
        self.write("web/format.ts", """
            export function formatPrice(amount: number, currency: string): string {
              if (amount < 0) {
                return "-" + formatPrice(-amount, currency);
              }
              return currency + amount.toFixed(2);
            }
            """)
        data = rc.roast(self.root)
        self.assertGreaterEqual(data["score"], 85)
        self.assertEqual(data["offenders"], [])

    def long_func(self, name, n):
        return "def %s(value):\n%s    return value\n" % (name, "    value += 1\n" * (n - 2))

    def test_one_652_line_function_costs_exactly_10(self):
        self.write("a.py", self.long_func("long_one", 652))
        data = rc.roast(self.root)
        self.assertEqual(data["penalties"]["huge_functions"], 10)
        self.assertEqual(data["penalties"]["big_functions"], 0)
        self.assertEqual([(o["name"], o["cost"]) for o in data["offenders"]], [("long_one", 10)])
        self.assertIn("offender -10", rc.report(data))

    def test_six_350_line_functions_cap_at_20(self):
        self.write("a.py", "\n".join(self.long_func("f%d" % i, 350) for i in range(6)))
        data = rc.roast(self.root)
        self.assertEqual(data["counts"]["big_functions"], 6)
        self.assertEqual(data["penalties"]["big_functions"], 20)
        self.assertEqual(data["penalties"]["huge_functions"], 0)

    def test_complexity_tier_and_one_tier_only(self):
        self.write("a.py", self.big_func(branches=26))     # complexity 27, 55 lines: not an offender
        self.assertEqual(rc.roast(self.root)["offenders"], [])
        self.write("a.py", self.big_func(branches=55) + "\n" + self.long_func("huge", 700))
        data = rc.roast(self.root)
        self.assertEqual(data["counts"]["big_functions"], 1)    # complexity 56
        self.assertEqual(data["counts"]["huge_functions"], 1)   # counted once, in the higher tier
        self.assertEqual(data["penalties"]["big_functions"] + data["penalties"]["huge_functions"], 15)

    def test_every_template_has_number_and_roasts_carry_real_numbers(self):
        for k, bank in rc.ROASTS.items():
            for t in bank:
                self.assertIn("{n}", t, k)
        self.write("a.py", self.big_func(branches=30))
        data = rc.roast(self.root)
        self.assertTrue(data["roasts"])
        for r in data["roasts"]:
            self.assertIn("{:,}".format(r["value"]), r["text"])
            self.assertIn("{:,}".format(r["value"]), r["card"])

    def test_function_filter(self):
        self.write("a.py", self.big_func() + "\ndef small(x):\n    return x\n")
        data = rc.roast(self.root, function="small")
        self.assertEqual([f["name"] for f in data["worst_functions"]], ["small"])
        self.assertEqual(self.cli(self.root, "--function", "nope").returncode, 2)

    def test_svg_privacy_and_parse(self):
        self.write("payments_core.py", self.big_func(branches=30))
        out = os.path.join(self.root, "card.svg")
        self.assertEqual(self.cli(self.root, "--svg", out).returncode, 0)
        svg = self.read(out)
        root = ET.fromstring(svg)
        self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
        for secret in ("zebraQuokkaHandler", "payments_core", "secret marker literal"):
            self.assertNotIn(secret, svg)
        self.assertIn("your worst function", svg)
        self.assertIn("agent-skills", svg)
        self.cli(self.root, "--svg", out, "--show-names", "--square", "--theme", "light", "--no-credit")
        svg = self.read(out)
        root = ET.fromstring(svg)
        self.assertEqual((root.get("width"), root.get("height")), ("1080", "1080"))
        self.assertIn("zebraQuokkaHandler", svg)
        self.assertNotIn("secret marker literal", svg)
        self.assertNotIn("agent-skills", svg)

    def test_cli_formats_and_exit_codes(self):
        self.write("a.py", self.big_func())
        r = self.cli(self.root)
        self.assertEqual(r.returncode, 0)
        self.assertIn("HALL OF SHAME", r.stdout)
        data = json.loads(self.cli(self.root, "--json").stdout)
        self.assertEqual(data["files"], 1)
        self.assertTrue(self.cli(self.root, "--md").stdout.startswith("# Roast my code:"))
        self.assertEqual(self.cli(os.path.join(self.root, "missing")).returncode, 2)
        empty = os.path.join(self.root, "empty")
        os.makedirs(empty)
        self.write("empty/notes.txt", "hello")
        self.assertEqual(self.cli(empty).returncode, 2)
        self.assertEqual(self.cli(self.root, "--svg", os.path.join(self.root, "no", "dir", "c.svg")).returncode, 1)

    def test_skips_vendor_and_unparseable_python(self):
        self.write("node_modules/lib/x.js", "function a() { return 1; }\n")
        self.write("broken.py", "def f(:\n")
        data = rc.roast(self.root)
        self.assertEqual(data["files"], 1)
        self.assertTrue(any("did not parse" in n for n in data["notes"]))


if __name__ == "__main__":
    unittest.main()
