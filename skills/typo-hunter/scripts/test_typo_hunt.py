#!/usr/bin/env python3
"""Tests for typo_hunt.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/typo-hunter/scripts
Every sample is a small synthetic file written to a temp dir. The misspellings below are deliberate.
"""
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import typo_hunt as th  # noqa: E402

SCRIPT = os.path.join(HERE, "typo_hunt.py")


class TempDir(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def write(self, rel, text, mode="w"):
        full = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if mode == "wb":
            with open(full, "wb") as fh:
                fh.write(text)
        else:
            with open(full, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        return full

    def read(self, rel):
        with open(os.path.join(self.root, rel), "rb") as fh:
            return fh.read()

    def scan(self, *excludes):
        return th.hunt(self.root, excludes)

    def found(self, data=None):
        """(file, kind, found) for every occurrence."""
        data = data or self.scan()
        return sorted((f["file"], f["kind"], f["found"]) for f in data["_found"])

    def text(self, path):
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True,
                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))


class Dictionary(unittest.TestCase):
    def test_tsv_integrity(self):
        rows = []
        with open(th.DICT_FILE, encoding="utf-8") as fh:
            for row in fh:
                row = row.rstrip("\n")
                if row and not row.startswith("#"):
                    parts = row.split("\t")
                    self.assertEqual(len(parts), 2, row)
                    rows.append(parts)
        keys = [k for k, _ in rows]
        self.assertGreater(len(rows), 300)
        self.assertEqual(len(keys), len(set(keys)), "duplicate misspelling")
        fixes = {v for _, v in rows}
        for k, v in rows:
            self.assertTrue(k.isalpha() and k.islower(), k)
            self.assertTrue(v.replace(" ", "").isalpha() and v.islower(), v)
            self.assertNotEqual(k, v)
            self.assertGreaterEqual(len(k), 4, k)
            self.assertNotIn(k, fixes, "%s is also a correction" % k)

    def test_known_risky_words_are_absent(self):
        # valid words, variants, real API spellings or names of letters elsewhere
        for w in ("teh", "wether", "referer", "colour", "dependant", "cancelation", "writeable", "licence",
                  "creat", "succes", "summery", "therefor", "bellow"):
            self.assertNotIn(w, th.DICTIONARY, w)

    def test_lookup_and_plural(self):
        self.assertEqual(th.lookup("recieve"), "receive")
        self.assertEqual(th.lookup("Occured"), "occurred")
        self.assertEqual(th.lookup("recievers"), "receivers")
        self.assertIsNone(th.lookup("receive"))
        self.assertIsNone(th.lookup("recieve", allow={"recieve"}))

    def test_case_is_preserved(self):
        self.assertEqual(th.match_case("recieve", "receive"), "receive")
        self.assertEqual(th.match_case("Recieve", "receive"), "Receive")
        self.assertEqual(th.match_case("RECIEVE", "receive"), "RECEIVE")


class Splitting(unittest.TestCase):
    def ident(self, code):
        return [(w, tok, sugg) for _, w, _, tok, sugg in th.ident_hits(code, 0, len(code), set())]

    def test_camel_snake_and_constants(self):
        self.assertEqual(self.ident("recieveData()"), [("recieve", "recieveData", "receiveData")])
        self.assertEqual(self.ident("adress_line = 1"), [("adress", "adress_line", "address_line")])
        self.assertEqual(self.ident("RECIEVE_TIMEOUT"), [("RECIEVE", "RECIEVE_TIMEOUT", "RECEIVE_TIMEOUT")])
        self.assertEqual(self.ident("getHTTPAdress"), [("Adress", "getHTTPAdress", "getHTTPAddress")])
        self.assertEqual(self.ident("lenghtOf(widhtPx)"),
                         [("lenght", "lenghtOf", "lengthOf"), ("widht", "widhtPx", "widthPx")])

    def test_correct_names_are_clean(self):
        self.assertEqual(self.ident("receiveData(address_line, maxLength)"), [])

    def prose(self, text):
        return [w for _, w, _ in th.prose_hits(text, 0, len(text), set())]

    def test_prose_words(self):
        self.assertEqual(self.prose("We recieve it. Occured twice, OCCURED once."),
                         ["recieve", "Occured", "OCCURED"])

    def test_prose_skips_things_that_are_not_words(self):
        b64 = base64.b64encode(b"recieve adress occured seperator " * 2).decode()
        sha = hashlib.sha1(b"x").hexdigest()
        for text in ("see https://example.com/recieve/adress", "mail recieve@example.com",
                     "commit " + sha + "recieve", "blob " + b64, "call `recieve()` first",
                     "the recieveData helper", "the recieve_data helper", "open src/recieve.ts",
                     "Hello {recieve} and {{adress}} and %{occured}", "pass --recieve-all",
                     "then recieve(x) runs", "use obj.recieve here", "ping @recieve"):
            self.assertEqual(self.prose(text), [], text)


class Files(TempDir):
    def test_markdown(self):
        self.write("README.md", "---\ntitle: Adress book\n---\n# Docs\nWe recieve files.\n"
                   "```js\nconst x = seperator;\n```\n```text\nThis occured.\n```\n"
                   "See [the adress page](https://x.org/recieve) and `lenght`.\n"
                   "    indented recieve code\n")
        self.assertEqual(self.found(), [("README.md", "docs", "adress"), ("README.md", "docs", "occured"),
                                        ("README.md", "docs", "recieve")])

    def test_code_kinds(self):
        self.write("src/app.ts", 'export function recieveData() {\n'
                   '  // we recieve the adress here\n'
                   '  throw new Error("Could not retreive the file");\n}\n')
        self.assertEqual(self.found(), [("src/app.ts", "comment", "adress"), ("src/app.ts", "comment", "recieve"),
                                        ("src/app.ts", "identifier", "recieve"), ("src/app.ts", "ui", "retreive")])

    def test_jsx_text_is_ui(self):
        self.write("src/Page.tsx", "export const Page = () => (\n  <div>\n    <p>Please recieve the file</p>\n"
                   "    <span>\n      Your adress is shown here\n    </span>\n  </div>\n);\n")
        kinds = {(k, w) for _, k, w in self.found()}
        self.assertEqual(kinds, {("ui", "recieve"), ("ui", "adress")})

    def test_docstring_and_test_strings(self):
        self.write("pkg/mod.py", 'def f():\n    """Retreive the data."""\n    return 1\n')
        self.write("tests/test_mod.py", 'def test_x():\n    assert f(), "should recieve"\n')
        data = self.scan()
        kinds = {(f["file"], f["kind"], f["fixable"]) for f in data["_found"]}
        self.assertEqual(kinds, {("pkg/mod.py", "comment", False), ("tests/test_mod.py", "comment", False)})

    def test_i18n_values_keys_and_locales(self):
        self.write("locales/en.json", '{\n  "form.adress": "Your adress",\n  "Recieve file": "Recieve file"\n}\n')
        self.write("locales/fr.json", '{\n  "msg": "adresse existant"\n}\n')
        self.write("config/locales/devise.ia.yml", "ia:\n  title: adresses\n")
        self.write("i18n/de/common.json", '{"a": "recieve"}\n')
        self.write("i18n/en.yml", "en:\n  greeting: We recieve mail  # occured\n  form_adress: ok\n")
        data = self.scan()
        rows = sorted((f["file"], f["kind"], f["found"], f["fixable"]) for f in data["_found"])
        self.assertEqual(rows, [
            ("i18n/en.yml", "comment", "occured", True),
            ("i18n/en.yml", "identifier", "adress", False),
            ("i18n/en.yml", "ui", "recieve", True),
            ("locales/en.json", "identifier", "adress", False),
            ("locales/en.json", "ui", "Recieve", False),   # a key written as English text: not fixable
            ("locales/en.json", "ui", "Recieve", True),
            ("locales/en.json", "ui", "adress", True),
        ])
        key = [f for f in data["_found"] if f["kind"] == "identifier" and f["file"] == "locales/en.json"][0]
        self.assertEqual((key["identifier"], key["suggested"]), ("form.adress", "form.address"))

    def test_non_json_config_reads_comments_only(self):
        self.write("config.yml", "# we recieve this\nadress_field: seperator\n")
        self.write("package.json", '{"description": "recieve"}\n')
        self.assertEqual(self.found(), [("config.yml", "comment", "recieve")])

    def test_skips_vendored_generated_lock_minified_foreign_docs(self):
        self.write("node_modules/x/index.js", "// recieve\n")
        self.write("vendor/y.py", "# recieve\n")
        self.write("dist/app.js", "// recieve\n")
        self.write("app.min.js", "// recieve\n")
        self.write("gen.py", "# Code generated by tool. DO NOT EDIT.\n# recieve\n")
        self.write("big.js", ("var a=1;" * 80 + "\n") * 3 + "// recieve\n")
        self.write("README.de.md", "recieve\n")
        self.write("docs/fr/index.md", "recieve\n")
        self.write("ok.js", "// recieve\n")
        self.assertEqual(self.found(), [("ok.js", "comment", "recieve")])

    def test_allowlist(self):
        self.write(".typo-hunter-allow", "# words we keep\nrecieve  adress\n")
        self.write("a.py", "# recieve adress occured\nrecieve_x = 1\n")
        self.assertEqual(self.found(), [("a.py", "comment", "occured")])

    def test_exclude(self):
        self.write("legacy/a.md", "recieve\n")
        self.write("b.md", "recieve\n")
        self.assertEqual(self.found(self.scan("legacy/*")), [("b.md", "docs", "recieve")])


class Ranking(TempDir):
    def test_visibility_order_and_worst(self):
        self.write("a.py", "# occured\n# occured\n# occured\n")
        self.write("README.md", "We seperate it.\n")
        self.write("ui.js", 'alert("Please recieve it");\n')
        data = self.scan()
        self.assertEqual([g["word"] for g in data["typos"]], ["recieve", "seperate", "occured"])
        self.assertEqual(data["worst"], {"word": "occured", "fix": "occurred", "count": 3})
        self.assertEqual(data["total"], 5)
        self.assertEqual(data["by_kind"], {"ui": 1, "docs": 1, "identifier": 0, "comment": 3})

    def test_identifier_counts_once_with_refs(self):
        self.write("a.js", "function recieveData() {}\nrecieveData();\n")
        self.write("b.js", "import { recieveData } from './a';\nrecieveData();\n")
        data = self.scan()
        self.assertEqual(data["total"], 1)
        r = data["plan"]["renames"]
        self.assertEqual([(x["name"], x["suggested"], x["refs"], x["files"], x["external"]) for x in r],
                         [("recieveData", "receiveData", 4, 2, False)])

    def test_external_imports_are_listed_not_counted(self):
        self.write("a.tsx", 'import { ArrowHorizonal } from "icon-lib";\nimport {\n  lenghtOf,\n} from "util-lib";\n'
                   "const x = <ArrowHorizonal />;\n")
        self.write("b.py", "from requests_lib import recieve_all\nfrom .local import adress_of\n")
        data = self.scan()
        self.assertEqual(sorted(x["name"] for x in data["plan"]["external"]),
                         ["ArrowHorizonal", "lenghtOf", "recieve_all"])
        self.assertEqual([x["name"] for x in data["plan"]["renames"]], ["adress_of"])
        self.assertEqual(data["total"], 1)


class Fix(TempDir):
    def test_fix_touches_prose_only(self):
        md = "We recieve files.\r\nRecieve and RECIEVE.\r\n"
        py = '\ufeff# occured here\nrecieve_data = "Could not recieve"\n'
        js = '{\n  "form.adress": "Your adress"\n}'
        self.write("README.md", md)
        self.write("src/mod.py", py)
        self.write("locales/en.json", js)
        data = self.scan()
        res = th.apply_fixes(data["_base"], data["_found"])
        self.assertEqual(res, {"typos": 5, "files": 3, "skipped_files": []})
        self.assertEqual(self.read("README.md"), "We receive files.\r\nReceive and RECEIVE.\r\n".encode())
        self.assertEqual(self.read("src/mod.py"), '\ufeff# occurred here\nrecieve_data = "Could not recieve"\n'.encode())
        self.assertEqual(self.read("locales/en.json"), '{\n  "form.adress": "Your address"\n}'.encode())
        again = self.scan()
        self.assertEqual(th.apply_fixes(again["_base"], again["_found"])["typos"], 0)

    def test_fix_leaves_non_utf8_files_alone(self):
        raw = "# recieve caf\xe9\n".encode("latin-1")
        self.write("a.py", raw, mode="wb")
        data = self.scan()
        res = th.apply_fixes(data["_base"], data["_found"])
        self.assertEqual(res["skipped_files"], ["a.py"])
        self.assertEqual(self.read("a.py"), raw)

    def test_fix_skips_a_span_that_changed(self):
        self.write("a.md", "recieve\n")
        data = self.scan()
        self.write("a.md", "something else\n")
        self.assertEqual(th.apply_fixes(data["_base"], data["_found"])["typos"], 0)
        self.assertEqual(self.read("a.md"), b"something else\n")

    def test_cli_fix(self):
        self.write("a.md", "occured\n")
        self.write("b.js", "const adressLine = 1; // adress\n")
        r = self.cli(self.root, "--fix")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("fixed 2 typo(s) in 2 file(s)", r.stdout)
        self.assertEqual(self.read("b.js"), b"const adressLine = 1; // address\n")


class Output(TempDir):
    def setUp(self):
        super().setUp()
        self.write("src/secret_project/app.js", "// recieve recieve\nconst adressLine = 1;\n")
        self.write("README.md", "It occured.\n")

    def test_json_shape(self):
        r = self.cli(self.root, "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads(r.stdout)
        for k in ("path", "git", "files_scanned", "total", "distinct", "verdict", "by_kind", "worst",
                  "count_rule", "plan", "typos"):
            self.assertIn(k, d)
        self.assertFalse(any(k.startswith("_") for k in d))
        self.assertEqual(d["total"], 4)
        g = d["typos"][0]
        for k in ("word", "fix", "count", "occurrences", "kinds", "fixable", "tier", "visibility", "locations",
                  "identifiers"):
            self.assertIn(k, g)
        loc = d["typos"][0]["locations"][0]
        self.assertEqual(set(loc) >= {"file", "line", "col", "kind", "found", "fix", "fixable", "context"}, True)
        self.assertEqual(set(d["plan"]), {"safe_fixes", "safe_fix_files", "manual_strings", "renames", "external"})

    def test_text_and_markdown(self):
        t = self.cli(self.root).stdout
        self.assertIn("TYPO HUNTER", t)
        self.assertIn("Worst: 'recieve' x2", t)
        self.assertIn("adressLine -> addressLine", t)
        m = self.cli(self.root, "--md").stdout
        self.assertIn("| # | Typo | Fix |", m)
        self.assertIn("## Fix plan", m)

    def test_svg_is_valid_and_private(self):
        card = os.path.join(self.root, "card.svg")
        r = self.cli(self.root, "--svg", card)
        self.assertEqual(r.returncode, 0, r.stderr)
        root = ET.parse(card).getroot()
        self.assertEqual((root.get("width"), root.get("height")), ("1200", "630"))
        body = self.text(card)
        self.assertIn("4 typos", body)
        self.assertIn("worst: 'recieve' \u00d72", body)
        self.assertIn("made with", body)
        for leak in ("secret_project", "app.js", "README", "adressLine", "const"):
            self.assertNotIn(leak, body)
        self.cli(self.root, "--svg", card, "--square", "--theme", "light", "--no-credit", "--show-paths")
        root = ET.parse(card).getroot()
        body = self.text(card)
        self.assertEqual(root.get("width"), "1080")
        self.assertNotIn("made with", body)
        self.assertIn("app.js", body)
        self.assertNotIn("secret_project", body)

    def test_clean_repo(self):
        clean = tempfile.mkdtemp()
        try:
            with open(os.path.join(clean, "a.md"), "w") as fh:
                fh.write("All words here are spelled right.\n")
            card = os.path.join(clean, "c.svg")
            r = self.cli(clean, "--svg", card)
            self.assertEqual(r.returncode, 0)
            self.assertIn("0 typos", r.stdout)
            ET.parse(card)
        finally:
            shutil.rmtree(clean)

    def test_exit_codes(self):
        self.assertEqual(self.cli(os.path.join(self.root, "nope")).returncode, 2)
        empty = tempfile.mkdtemp()
        try:
            self.assertEqual(self.cli(empty).returncode, 2)
        finally:
            shutil.rmtree(empty)
        self.assertEqual(self.cli(self.root, "--svg", os.path.join(self.root, "no", "dir", "c.svg")).returncode, 1)


@unittest.skipUnless(shutil.which("git"), "git not installed")
class Git(TempDir):
    def test_gitignore_is_respected(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.write(".gitignore", "ignored/\n")
        self.write("ignored/a.md", "recieve\n")
        self.write("kept.md", "recieve\n")
        data = self.scan()
        self.assertTrue(data["git"])
        self.assertEqual(self.found(data), [("kept.md", "docs", "recieve")])


if __name__ == "__main__":
    unittest.main()
