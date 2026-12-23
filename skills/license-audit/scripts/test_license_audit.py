#!/usr/bin/env python3
"""Tests for license_audit.py (stdlib unittest, no network).

Run: python3 -m unittest discover -s skills/license-audit/scripts -p 'test_*.py'
Every fixture is synthetic and written to a temp dir: node_modules trees, lockfiles, a fake site-packages,
a fake Go module cache and Cargo registry (GOMODCACHE / CARGO_HOME point into the temp dir).
"""
import csv
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import license_audit as la  # noqa: E402

SCRIPT = os.path.join(HERE, "license_audit.py")

MIT_TEXT = """MIT License

Copyright (c) 2020 Jane Example

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
"""
APACHE_TEXT = """                                 Apache License
                           Version 2.0, January 2004
                        http://www.apache.org/licenses/
   TERMS AND CONDITIONS FOR USE, REPRODUCTION, AND DISTRIBUTION
"""
GPL3_TEXT = """                    GNU GENERAL PUBLIC LICENSE
                       Version 3, 29 June 2007
 Copyright (C) 2007 Free Software Foundation, Inc. <https://fsf.org/>
 Preamble
  The GNU General Public License is a free, copyleft license for software. Developers that use the
  GNU Affero General Public License ...
"""
GPL2_TEXT = """                    GNU GENERAL PUBLIC LICENSE
                       Version 2, June 1991
 Copyright (C) 1989, 1991 Free Software Foundation, Inc.
"""
LGPL3_TEXT = """                   GNU LESSER GENERAL PUBLIC LICENSE
                       Version 3, 29 June 2007
  This version of the GNU Lesser General Public License incorporates the terms and conditions of version 3
  of the GNU General Public License, supplemented by the additional permissions listed below.
"""
AGPL3_TEXT = """                    GNU AFFERO GENERAL PUBLIC LICENSE
                       Version 3, 19 November 2007
  The GNU Affero General Public License is a free, copyleft license. See also the GNU General Public License.
"""
BSD3_TEXT = """Copyright (c) 2019, Example Org
Redistribution and use in source and binary forms, with or without modification, are permitted provided
that the following conditions are met:
3. Neither the name of the copyright holder nor the names of its contributors may be used to endorse or
promote products derived from this software without specific prior written permission.
"""
BSD2_TEXT = """Copyright (c) 2019, Example Org
Redistribution and use in source and binary forms, with or without modification, are permitted provided
that the following conditions are met: retain the above copyright notice.
"""
ISC_TEXT = """ISC License
Copyright (c) 2018 Someone
Permission to use, copy, modify, and/or distribute this software for any purpose with or without fee is hereby
granted, provided that the above copyright notice and this permission notice appear in all copies.
"""
ZERO_BSD_TEXT = """Copyright (C) 2006 by Rob Landley
Permission to use, copy, modify, and/or distribute this software for any purpose with or without fee is hereby
granted.
"""
MPL2_TEXT = "Mozilla Public License Version 2.0\n==================================\n1. Definitions\n"
UNLICENSE_TEXT = "This is free and unencumbered software released into the public domain.\n"
CC0_TEXT = "Creative Commons Legal Code\n\nCC0 1.0 Universal\n\n    CREATIVE COMMONS CORPORATION IS NOT A LAW FIRM\n"


class Tmp(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self._td.name)
        self.proj = os.path.join(self.root, "app")
        os.makedirs(self.proj)
        self._env = {k: os.environ.get(k) for k in ("GOMODCACHE", "GOPATH", "CARGO_HOME")}
        os.environ["GOMODCACHE"] = os.path.join(self.root, "gomod")
        os.environ["CARGO_HOME"] = os.path.join(self.root, "cargo")

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self._td.cleanup()

    def write(self, rel, data, base=None):
        path = os.path.join(base or self.proj, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data) if isinstance(data, (dict, list)) else data)
        return path

    def pkg(self, rel, name, version="1.0.0", license="MIT", deps=None, **extra):
        pj = dict(name=name, version=version, **extra)
        if license is not None:
            pj["license"] = license
        if deps:
            pj["dependencies"] = {d: "*" for d in deps}
        self.write(os.path.join(rel, "package.json"), pj)

    def audit(self, **kw):
        return la.audit(self.proj, **kw)

    def run_cli(self, *args):
        r = subprocess.run([sys.executable, "-B", SCRIPT] + list(args), capture_output=True, text=True,
                           env=dict(os.environ))
        return r.returncode, r.stdout, r.stderr

    def find(self, data, name):
        return next(p for p in data["packages"] if p["name"] == name)


class Expressions(unittest.TestCase):
    def c(self, s):
        return la.classify(s)

    def test_simple_ids(self):
        self.assertEqual(self.c("MIT"), ("MIT", "permissive"))
        self.assertEqual(self.c("GPL-3.0-only")[1], "strong-copyleft")
        self.assertEqual(self.c("GPL-2.0-or-later"), ("GPL-2.0-or-later", "strong-copyleft"))
        self.assertEqual(self.c("GPL-2.0+")[1], "strong-copyleft")
        self.assertEqual(self.c("LGPL-2.1-only")[1], "weak-copyleft")
        self.assertEqual(self.c("MPL-2.0")[1], "weak-copyleft")
        self.assertEqual(self.c("AGPL-3.0-or-later")[1], "network-copyleft")
        self.assertEqual(self.c("SSPL-1.0")[1], "network-copyleft")
        self.assertEqual(self.c("mit")[1], "permissive")  # ids are case-insensitive

    def test_or_picks_most_permissive(self):
        self.assertEqual(self.c("GPL-3.0 OR MIT"), ("MIT", "permissive"))
        self.assertEqual(self.c("(AGPL-3.0-only OR LGPL-3.0-only)"), ("LGPL-3.0-only", "weak-copyleft"))
        self.assertEqual(self.c("MIT OR LicenseRef-Custom"), ("MIT", "permissive"))

    def test_and_takes_strictest(self):
        self.assertEqual(self.c("MIT AND GPL-2.0-only")[1], "strong-copyleft")
        self.assertEqual(self.c("Apache-2.0 AND LGPL-3.0-or-later AND MIT")[1], "weak-copyleft")
        self.assertEqual(self.c("MIT AND LicenseRef-Custom")[1], "unknown")

    def test_precedence_and_parentheses(self):
        # AND binds tighter than OR: MIT OR (GPL AND BSD) -> MIT
        self.assertEqual(self.c("MIT OR GPL-3.0 AND BSD-3-Clause"), ("MIT", "permissive"))
        self.assertEqual(self.c("(MIT OR GPL-3.0) AND AGPL-3.0")[1], "network-copyleft")
        self.assertEqual(self.c("MIT AND (GPL-3.0 OR BSD-3-Clause)"), ("MIT AND BSD-3-Clause", "permissive"))
        self.assertEqual(self.c("((MIT))"), ("MIT", "permissive"))

    def test_with_exceptions(self):
        self.assertEqual(self.c("GPL-2.0-only WITH Classpath-exception-2.0")[1], "weak-copyleft")
        self.assertEqual(self.c("Apache-2.0 WITH LLVM-exception")[1], "permissive")
        self.assertEqual(self.c("MIT WITH Commons-Clause")[1], "restricted")
        self.assertEqual(self.c("GPL-3.0 WITH Unknown-exception")[1], "strong-copyleft")
        # WITH binds tighter than OR
        self.assertEqual(self.c("GPL-2.0 WITH Classpath-exception-2.0 OR AGPL-3.0")[1], "weak-copyleft")

    def test_malformed_is_unknown_not_crash(self):
        self.assertEqual(self.c("(MIT OR")[1], "unknown")
        self.assertEqual(self.c("MIT OR")[1], "unknown")
        self.assertEqual(self.c("Copyright (c) 2020 Foo")[1], "unknown")

    def test_traps(self):
        self.assertEqual(self.c("UNLICENSED"), ("UNLICENSED", "restricted"))  # npm: proprietary
        self.assertEqual(self.c("Unlicense")[1], "permissive")
        self.assertEqual(self.c("BSL-1.0")[1], "permissive")  # Boost
        self.assertEqual(self.c("BUSL-1.1")[1], "restricted")  # Business Source
        self.assertEqual(self.c("Elastic-2.0")[1], "restricted")
        self.assertEqual(self.c("CC-BY-NC-SA-4.0")[1], "restricted")
        self.assertEqual(self.c("CC-BY-4.0")[1], "permissive")

    def test_free_text_aliases(self):
        for s in ("Apache 2", "Apache License 2.0", "Apache License, Version 2.0", "Apache Software License"):
            self.assertEqual(self.c(s), ("Apache-2.0", "permissive"), s)
        self.assertEqual(self.c("GPLv2 or later"), ("GPL-2.0+", "strong-copyleft"))
        self.assertEqual(self.c("new BSD")[1], "permissive")
        self.assertEqual(self.c("MIT/X11")[0], "MIT")
        self.assertEqual(self.c("MIT/Apache-2.0"), ("MIT", "permissive"))  # legacy Cargo slash

    def test_empty_placeholders(self):
        for s in (None, "", "UNKNOWN", "NOASSERTION", "  "):
            self.assertIsNone(self.c(s), s)


class Fingerprints(unittest.TestCase):
    def test_each_family(self):
        cases = [(MIT_TEXT, "MIT"), (APACHE_TEXT, "Apache-2.0"), (GPL3_TEXT, "GPL-3.0"), (GPL2_TEXT, "GPL-2.0"),
                 (LGPL3_TEXT, "LGPL-3.0"), (AGPL3_TEXT, "AGPL-3.0"), (BSD3_TEXT, "BSD-3-Clause"),
                 (BSD2_TEXT, "BSD-2-Clause"), (ISC_TEXT, "ISC"), (ZERO_BSD_TEXT, "0BSD"), (MPL2_TEXT, "MPL-2.0"),
                 (UNLICENSE_TEXT, "Unlicense"), (CC0_TEXT, "CC0-1.0")]
        for text, want in cases:
            self.assertEqual(la.fingerprint(text), want, want)

    def test_earliest_license_wins(self):
        # An MIT file with a bundled GPL notice appended stays MIT.
        self.assertEqual(la.fingerprint(MIT_TEXT + "\n\nBundled component:\n" + GPL3_TEXT), "MIT")

    def test_several_files_are_and(self):
        with tempfile.TemporaryDirectory() as d:
            for n, text in (("LICENSE", MIT_TEXT), ("gpl-3.0.txt", GPL3_TEXT), ("COPYING", GPL3_TEXT)):
                with open(os.path.join(d, n), "w") as fh:
                    fh.write(text)
            # gpl-3.0.txt does not match the license-file name pattern; COPYING does
            self.assertEqual(la.from_files(la.license_files(d)), ("GPL-3.0 AND MIT", "strong-copyleft"))

    def test_unrecognised(self):
        self.assertIsNone(la.fingerprint("All rights reserved. Do not copy."))
        self.assertIsNone(la.fingerprint(""))


class Npm(Tmp):
    def test_node_modules_scope_paths_and_legacy_fields(self):
        self.pkg("", "app", license="MIT", deps=["express"], private=True,
                 devDependencies={"jest": "*"})
        self.pkg("node_modules/express", "express", deps=["body"])
        self.pkg("node_modules/body", "body", license=None, licenses=[{"type": "MIT"}, {"type": "GPL-2.0"}])
        self.pkg("node_modules/jest", "jest", license={"type": "GPL-3.0"}, deps=["@s/helper"])
        self.pkg("node_modules/@s/helper", "@s/helper", license="AGPL-3.0")
        self.pkg("node_modules/express/node_modules/nested", "nested", version="2.0.0", license="ISC")
        d = self.audit(model="distributed")
        body = self.find(d, "body")
        self.assertEqual((body["license"], body["category"], body["source"]),
                         ("MIT", "permissive", "package.json licenses[]"))
        self.assertEqual(body["scope"], "prod")
        self.assertEqual(body["path"], ["express", "body"])
        self.assertEqual(self.find(d, "jest")["category"], "strong-copyleft")  # legacy {type} object
        helper = self.find(d, "@s/helper")
        self.assertEqual((helper["scope"], helper["path"]), ("dev", ["jest", "@s/helper"]))
        self.assertEqual(self.find(d, "nested")["version"], "2.0.0")
        self.assertNotIn("app", [p["name"] for p in d["packages"]])
        # dev-only copyleft is downgraded
        sev = {f["package"]: f["severity"] for f in d["findings"]}
        self.assertEqual(sev["@s/helper"], "low")
        self.assertEqual(sev["jest"], "low")

    def test_license_file_fallback_and_see_license_in(self):
        self.pkg("", "app", deps=["a", "b", "c", "d"], private=True)
        self.pkg("node_modules/a", "a", license=None)
        self.write("node_modules/a/LICENSE", BSD3_TEXT)
        self.pkg("node_modules/b", "b", license="SEE LICENSE IN TERMS.txt")
        self.write("node_modules/b/TERMS.txt", APACHE_TEXT)
        self.pkg("node_modules/c", "c", license="SEE LICENSE IN DATA-LICENSE (CC-BY-4.0)")
        self.pkg("node_modules/d", "d", license=None)
        self.write("node_modules/d/Readme.md", "# d\n\n## License\n\n" + MIT_TEXT)
        d = self.audit(model="saas")
        a, b, c, dd = (self.find(d, n) for n in "abcd")
        self.assertEqual((a["license"], a["source"]), ("BSD-3-Clause", "LICENSE text"))
        self.assertEqual((b["license"], b["source"]), ("Apache-2.0", "SEE LICENSE IN file (text)"))
        self.assertEqual(c["license"], "CC-BY-4.0")
        self.assertEqual((dd["license"], dd["source"]), ("MIT", "README text"))
        self.assertGreaterEqual(d["counts"]["from_license_text"], 3)

    def test_unlicensed_and_symlinked_workspace_skipped(self):
        self.pkg("", "app", deps=["closed", "mine"], private=True)
        self.pkg("node_modules/closed", "closed", license="UNLICENSED")
        self.pkg("packages/mine", "mine")
        os.symlink(os.path.join(self.proj, "packages", "mine"), os.path.join(self.proj, "node_modules", "mine"))
        d = self.audit(model="saas")
        self.assertNotIn("mine", [p["name"] for p in d["packages"]])
        f = next(f for f in d["findings"] if f["package"] == "closed")
        self.assertEqual((f["category"], f["severity"]), ("restricted", "high"))
        self.assertIn("no rights granted", f["why"])

    def test_pnpm_store_layout(self):
        self.pkg("", "app", deps=["x"], private=True)
        store = "node_modules/.pnpm/x@1.0.0/node_modules/x"
        self.pkg(store, "x", license="MPL-2.0")
        os.makedirs(os.path.join(self.proj, "node_modules"), exist_ok=True)
        os.symlink(os.path.join(self.proj, store), os.path.join(self.proj, "node_modules", "x"))
        d = self.audit(model="distributed")
        self.assertEqual([p["name"] for p in d["packages"]], ["x"])
        self.assertEqual(self.find(d, "x")["category"], "weak-copyleft")

    def test_package_lock_only_dev_flags(self):
        self.pkg("", "app", deps=["a"], private=True, devDependencies={"t": "*"})
        self.write("package-lock.json", {"lockfileVersion": 3, "packages": {
            "": {"name": "app"},
            "node_modules/a": {"version": "1.0.0", "license": "GPL-3.0", "dependencies": {"b": "*"}},
            "node_modules/b": {"version": "2.0.0", "license": "MIT"},
            "node_modules/t": {"version": "3.0.0", "license": "AGPL-3.0", "dev": True},
            "node_modules/w": {"version": "0.0.1", "license": "SEE LICENSE IN LICENSE"},
            "packages/ws": {"version": "1.0.0", "link": True}}})
        d = self.audit(model="distributed")
        self.assertEqual(self.find(d, "a")["scope"], "prod")
        self.assertEqual(self.find(d, "t")["scope"], "dev")
        self.assertEqual(self.find(d, "b")["path"], ["a", "b"])
        self.assertEqual(self.find(d, "w")["source"], "not installed")
        kinds = [f["kind"] for f in d["findings"]]
        self.assertIn("not-installed", kinds)
        self.assertEqual(d["projects"][0]["read_from"], "package-lock.json (not installed)")

    def test_yarn_lock_dependency_set(self):
        self.pkg("", "app", deps=["a"], private=True, devDependencies={"d": "*"})
        self.write("yarn.lock", '# yarn lockfile v1\n\n"a@^1.0.0":\n  version "1.2.0"\n  dependencies:\n'
                                '    b "^2"\n\nb@^2:\n  version "2.0.1"\n\nd@^1:\n  version "1.0.0"\n')
        d = self.audit(model="saas")
        self.assertEqual(self.find(d, "b")["scope"], "prod")
        self.assertEqual(self.find(d, "b")["path"], ["a", "b"])
        self.assertEqual(self.find(d, "d")["scope"], "dev")

    def test_pnpm_lock_dependency_set(self):
        self.pkg("", "app", deps=["a"], private=True, devDependencies={"d": "*"})
        self.write("pnpm-lock.yaml", "lockfileVersion: '9.0'\n\nimporters:\n  .:\n    dependencies:\n      a:\n"
                                     "        specifier: ^1\n        version: 1.0.0\n\npackages:\n  a@1.0.0:\n"
                                     "    resolution: {integrity: x}\n\nsnapshots:\n  a@1.0.0:\n    dependencies:\n"
                                     "      '@s/b': 2.0.0\n  '@s/b@2.0.0': {}\n  d@1.0.0: {}\n")
        d = self.audit(model="saas")
        self.assertEqual(self.find(d, "@s/b")["path"], ["a", "@s/b"])
        self.assertEqual(self.find(d, "d")["scope"], "dev")


class Merge(Tmp):
    def test_same_package_in_two_projects_keeps_worst(self):
        # saas server and a distributed app both ship gpl@1.0.0; a lockfile-only copy must not hide them
        self.write("server/package.json", {"name": "s", "private": True, "dependencies": {"express": "*", "gpl": "*"}})
        self.pkg("server/node_modules/gpl", "gpl", license="GPL-3.0-only")
        self.write("desk/package.json", {"name": "d", "private": True, "dependencies": {"electron": "*", "gpl": "*"}})
        self.pkg("desk/node_modules/gpl", "gpl", license="GPL-3.0-only")
        self.write("aaa/package.json", {"name": "a", "private": True, "dependencies": {"gpl": "*"}})
        self.write("aaa/package-lock.json", {"lockfileVersion": 3, "packages": {
            "node_modules/gpl": {"version": "1.0.0"}}})
        d = self.audit()
        f = [f for f in d["findings"] if f["package"] == "gpl"]
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0]["severity"], f[0]["model"], f[0]["project"]), ("high", "distributed", "desk"))
        self.assertEqual(self.find(d, "gpl")["source"], "package.json")

    def test_next_app_asks_about_bundle(self):
        self.write("package.json", {"name": "w", "private": True, "dependencies": {"next": "*", "react": "*"}})
        self.write("package-lock.json", {"lockfileVersion": 3, "packages": {}})
        p = self.audit()["projects"][0]
        self.assertEqual(p["model"], "saas")
        self.assertIn("browser bundle", p["model_reason"])


class Python(Tmp):
    def dist(self, name, version, headers, files=None, venv=".venv"):
        base = os.path.join(venv, "lib", "python3.12", "site-packages", "%s-%s.dist-info" % (name, version))
        meta = "Metadata-Version: 2.4\nName: %s\nVersion: %s\n%s\n\nLong description\n" % (name, version, headers)
        self.write(os.path.join(base, "METADATA"), meta)
        for rel, text in (files or {}).items():
            self.write(os.path.join(base, rel), text)

    def setUp(self):
        super().setUp()
        self.write(".venv/pyvenv.cfg", "home = /usr/bin\n")

    def test_metadata_sources_in_order(self):
        self.write("requirements.txt", "alpha>=1\nbeta\ngamma\ndelta\neps\n")
        self.write("requirements-dev.txt", "devtool\n")
        self.dist("alpha", "1.0", "License-Expression: MIT OR GPL-3.0\nLicense: GPL\n"
                                  "Requires-Dist: zeta\nRequires-Dist: opt ; extra == 'fast'")
        self.dist("beta", "1.0", "License: Apache 2\nClassifier: License :: OSI Approved :: MIT License")
        self.dist("gamma", "1.0", "License: UNKNOWN\nClassifier: License :: OSI Approved :: "
                                  "GNU Lesser General Public License v3 (LGPLv3)")
        self.dist("delta", "1.0", "License: Copyright (c) 2020 Example\n        All rights reserved.\n        "
                                  "Redistribution and use in source and binary forms, with or without modification\n"
                                  "        Neither the name of the org may be used to endorse or promote products")
        self.dist("eps", "1.0", "License-File: LICENSE", {"licenses/LICENSE": GPL2_TEXT})
        self.dist("zeta", "1.0", "License-Expression: BSD-3-Clause")
        self.dist("opt", "1.0", "License-Expression: AGPL-3.0-only")
        self.dist("devtool", "1.0", "License-Expression: GPL-3.0-only")
        d = self.audit(model="distributed")
        row = lambda n: self.find(d, n)  # noqa: E731
        self.assertEqual((row("alpha")["license"], row("alpha")["source"]), ("MIT", "METADATA License-Expression"))
        self.assertEqual((row("beta")["license"], row("beta")["source"]), ("Apache-2.0", "METADATA License"))
        self.assertEqual((row("gamma")["category"], row("gamma")["source"]), ("weak-copyleft", "METADATA classifier"))
        self.assertEqual((row("delta")["license"], row("delta")["source"]), ("BSD-3-Clause", "METADATA License text"))
        self.assertEqual((row("eps")["license"], row("eps")["source"]), ("GPL-2.0", "LICENSE text"))
        self.assertEqual((row("zeta")["scope"], row("zeta")["path"]), ("prod", ["alpha", "zeta"]))
        self.assertEqual(row("opt")["scope"], "dev")  # only pulled in through an extra
        self.assertEqual(row("devtool")["scope"], "dev")

    def test_editable_and_own_project_skipped(self):
        self.write("pyproject.toml", '[project]\nname = "My_App"\ndependencies = ["dep"]\n')
        self.dist("my-app", "0.1", "License-Expression: MIT")
        self.dist("dep", "1.0", "License-Expression: MIT")
        self.dist("other", "1.0", "License-Expression: MIT", {"direct_url.json": '{"dir_info": {"editable": true}}'})
        names = [p["name"] for p in self.audit(model="saas")["packages"]]
        self.assertEqual(names, ["dep"])

    @unittest.skipIf(la.tomllib is None, "needs tomllib")
    def test_pyproject_groups(self):
        self.write("pyproject.toml", '[project]\nname = "x"\ndependencies = ["a"]\n'
                                     '[project.optional-dependencies]\ntest = ["b"]\n'
                                     '[dependency-groups]\nlint = ["c"]\n')
        for n in "abc":
            self.dist(n, "1.0", "License-Expression: MIT")
        d = self.audit(model="saas")
        self.assertEqual([self.find(d, n)["scope"] for n in "abc"], ["prod", "dev", "dev"])


class GoCargo(Tmp):
    def test_go_module_cache_and_vendor(self):
        self.write("go.mod", "module example.com/app\n\ngo 1.22\n\nrequire (\n\tgithub.com/Foo/Bar v1.2.0\n"
                             "\tgithub.com/x/y v0.1.0 // indirect\n\texample.com/local v0.0.0\n"
                             "\tgithub.com/gone/away v1.0.0\n)\n\nrequire github.com/v/vend v2.0.0\n\n"
                             "replace example.com/local => ../local\n")
        self.write("github.com/!foo/!bar@v1.2.0/LICENSE", GPL3_TEXT, base=os.environ["GOMODCACHE"])
        self.write("github.com/x/y@v0.1.0/LICENSE.md", MIT_TEXT, base=os.environ["GOMODCACHE"])
        self.write("vendor/github.com/v/vend/COPYING", APACHE_TEXT)
        d = self.audit(model="distributed")
        names = {p["name"]: p for p in d["packages"]}
        self.assertNotIn("example.com/local", names)
        self.assertEqual(names["github.com/Foo/Bar"]["license"], "GPL-3.0")
        self.assertEqual(names["github.com/Foo/Bar"]["source"], "LICENSE text (module cache)")
        self.assertEqual(names["github.com/x/y"]["path"], ["(indirect)", "github.com/x/y"])
        self.assertEqual(names["github.com/v/vend"]["source"], "LICENSE text (vendor)")
        self.assertEqual(names["github.com/gone/away"]["source"], "not installed")
        self.assertTrue(any("go mod download" in n for n in d["notes"]))
        self.assertEqual(d["findings"][0]["package"], "github.com/Foo/Bar")
        self.assertEqual(d["findings"][0]["severity"], "high")

    def test_cargo_registry(self):
        self.write("Cargo.toml", '[package]\nname = "app"\n\n[dependencies]\nserde = "1"\n\n'
                                 '[dev-dependencies]\ncriterion = "0.5"\n')
        self.write("Cargo.lock", '[[package]]\nname = "app"\nversion = "0.1.0"\ndependencies = [\n "serde",\n'
                                 ' "criterion",\n]\n\n[[package]]\nname = "serde"\nversion = "1.0.0"\n'
                                 'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
                                 'dependencies = [\n "inner 0.2.0",\n]\n\n[[package]]\nname = "inner"\n'
                                 'version = "0.2.0"\nsource = "registry+x"\n\n[[package]]\nname = "criterion"\n'
                                 'version = "0.5.0"\nsource = "registry+x"\n')
        reg = os.path.join(os.environ["CARGO_HOME"], "registry", "src", "index.crates.io-0000")
        self.write("serde-1.0.0/Cargo.toml", '[package]\nname = "serde"\nlicense = "MIT OR Apache-2.0"\n', base=reg)
        self.write("inner-0.2.0/Cargo.toml", '[package]\nname = "inner"\nlicense-file = "LICENSE.txt"\n', base=reg)
        self.write("inner-0.2.0/LICENSE.txt", LGPL3_TEXT, base=reg)
        self.write("criterion-0.5.0/Cargo.toml", '[package]\nlicense = "Apache-2.0/MIT"\n', base=reg)
        d = self.audit(model="distributed")
        self.assertNotIn("app", [p["name"] for p in d["packages"]])
        self.assertEqual(self.find(d, "serde")["license"], "MIT")
        inner = self.find(d, "inner")
        self.assertEqual((inner["license"], inner["scope"], inner["path"]), ("LGPL-3.0", "prod", ["serde", "inner"]))
        self.assertEqual(self.find(d, "criterion")["scope"], "dev")


class Models(Tmp):
    def setUp(self):
        super().setUp()
        self.pkg("", "app", deps=["agpl", "gpl", "lgpl", "mystery"], private=True)
        self.pkg("node_modules/agpl", "agpl", license="AGPL-3.0-only")
        self.pkg("node_modules/gpl", "gpl", license="GPL-3.0-only")
        self.pkg("node_modules/lgpl", "lgpl", license="LGPL-2.1-only")
        self.pkg("node_modules/mystery", "mystery", license=None)

    def sev(self, model):
        return {f["package"]: f["severity"] for f in self.audit(model=model)["findings"] if f["kind"] == "license"}

    def test_matrix(self):
        self.assertEqual(self.sev("saas"), {"agpl": "high", "gpl": "low", "lgpl": "info", "mystery": "medium"})
        self.assertEqual(self.sev("distributed"), {"agpl": "high", "gpl": "high", "lgpl": "medium",
                                                   "mystery": "medium"})
        self.assertEqual(self.sev("internal"), {"agpl": "low", "gpl": "info", "lgpl": "info", "mystery": "low"})
        self.assertEqual(self.sev("library")["gpl"], "high")

    def test_lgpl_static_linking_note_and_ranking(self):
        d = self.audit(model="distributed")
        lg = next(f for f in d["findings"] if f["package"] == "lgpl")
        self.assertIn("static linking", lg["why"])
        self.assertEqual([f["severity"] for f in d["findings"]],
                         sorted([f["severity"] for f in d["findings"]], key=la.SEVS.index))
        self.assertEqual(d["findings"][0]["package"], "agpl")  # network outranks strong at equal severity

    def test_inference(self):
        self.write("package.json", {"name": "app", "private": True, "dependencies": {"express": "*", "gpl": "*"}})
        self.assertEqual(self.audit()["projects"][0]["model"], "saas")
        self.write("package.json", {"name": "app", "private": True, "dependencies": {"electron": "*"}})
        self.assertEqual(self.audit()["projects"][0]["model"], "distributed")
        self.write("package.json", {"name": "lib", "main": "index.js", "dependencies": {"gpl": "*"}})
        p = self.audit()["projects"][0]
        self.assertEqual(p["model"], "library")
        self.assertIn("published", p["model_reason"])

    def test_own_license_conflict(self):
        self.write("LICENSE", MIT_TEXT)
        self.write("package.json", {"name": "lib", "license": "MIT", "main": "i.js", "dependencies": {"gpl": "*"}})
        d = self.audit()
        own = [f for f in d["findings"] if f["kind"] == "own-license"]
        self.assertEqual(len(own), 1)
        self.assertEqual((own[0]["severity"], own[0]["package"]), ("high", "gpl"))
        self.assertEqual(d["own_license"]["license"], "MIT")

    def test_gpl2_only_vs_apache(self):
        self.write("package.json", {"name": "a", "license": "GPL-2.0-only", "private": True,
                                    "dependencies": {"ap": "*"}})
        self.pkg("node_modules/ap", "ap", license="Apache-2.0")
        own = [f for f in self.audit(model="distributed")["findings"] if f["kind"] == "own-license"]
        self.assertTrue(any("Apache-2.0" in f["why"] for f in own))

    def test_prod_only(self):
        self.write("package.json", {"name": "app", "private": True, "dependencies": {"lgpl": "*"},
                                    "devDependencies": {"gpl": "*"}})
        d = self.audit(model="saas", prod_only=True)
        self.assertNotIn("gpl", [p["name"] for p in d["packages"]])


class Outputs(Tmp):
    def setUp(self):
        super().setUp()
        self.pkg("", "app", deps=["a", "b", "c"], private=True)
        self.pkg("node_modules/a", "a", license="AGPL-3.0-only")
        self.write("node_modules/a/LICENSE", "Copyright (c) 2021 A Authors\n" + AGPL3_TEXT)
        self.pkg("node_modules/b", "b", license="Apache-2.0")
        self.write("node_modules/b/LICENSE", APACHE_TEXT)
        self.write("node_modules/b/NOTICE", "B product\nCopyright 2022 The B Foundation\n")
        self.pkg("node_modules/c", "c", license="MIT")
        self.write("node_modules/c/LICENSE", MIT_TEXT)

    def test_json_shape(self):
        rc, out, _ = self.run_cli(self.proj, "--json", "--model", "saas")
        self.assertEqual(rc, 0)
        d = json.loads(out)
        for k in ("own_license", "projects", "counts", "licenses", "findings", "packages", "notes", "disclaimer"):
            self.assertIn(k, d)
        self.assertEqual(d["counts"]["total"], 3)
        self.assertEqual(set(d["packages"][0]), {"ecosystem", "name", "version", "license", "category", "source",
                                                 "scope", "project", "path"})
        self.assertIn("Not legal advice", d["disclaimer"])

    def test_csv_shape(self):
        rc, out, _ = self.run_cli(self.proj, "--csv")
        rows = list(csv.DictReader(io.StringIO(out)))
        self.assertEqual(len(rows), 3)
        self.assertEqual(list(rows[0]), ["ecosystem", "name", "version", "license", "category", "source", "scope",
                                         "project", "path"])
        self.assertEqual({r["name"]: r["scope"] for r in rows}, {"a": "prod", "b": "prod", "c": "prod"})

    def test_text_and_md(self):
        rc, out, _ = self.run_cli(self.proj, "--model", "saas")
        self.assertIn("HIGH   npm:a@1.0.0", out)
        self.assertIn("Not legal advice", out)
        rc, out, _ = self.run_cli(self.proj, "--md", "--model", "saas")
        self.assertIn("| high | a@1.0.0 | AGPL-3.0-only |", out)

    def test_notice(self):
        path = os.path.join(self.root, "NOTICE.md")
        rc, out, _ = self.run_cli(self.proj, "--notice", path)
        self.assertEqual(rc, 0)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("### b 1.0.0", text)
        self.assertIn("Copyright 2022 The B Foundation", text)  # upstream NOTICE file
        self.assertIn("Copyright (c) 2021 A Authors", text)
        self.assertIn("Copyright (c) 2020 Jane Example", text)
        self.assertIn("## License texts", text)
        self.assertIn("Permission is hereby granted", text)

    def test_svg_valid_both_sizes(self):
        for extra, size in (([], ("1200", "630")), (["--square", "--theme", "light", "--no-credit"],
                                                     ("1080", "1080"))):
            path = os.path.join(self.root, "card.svg")
            rc, _, _ = self.run_cli(self.proj, "--svg", path, "--model", "saas", *extra)
            self.assertEqual(rc, 0)
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            root = ET.fromstring(text)
            self.assertEqual((root.get("width"), root.get("height")), size)
            self.assertIn("3 deps", text)
            self.assertIn("1 copyleft · 0 unknown", text)
            self.assertNotIn(self.proj, text)
            self.assertEqual("agent-skills" in text, not extra)

    def test_fail_on_exit_codes(self):
        self.assertEqual(self.run_cli(self.proj, "--model", "saas", "--fail-on", "high")[0], 1)
        self.assertEqual(self.run_cli(self.proj, "--model", "internal", "--fail-on", "high")[0], 0)
        self.assertEqual(self.run_cli(self.proj, "--model", "internal", "--fail-on", "low")[0], 1)
        self.assertEqual(self.run_cli(self.proj, "--model", "saas")[0], 0)

    def test_bad_inputs(self):
        self.assertEqual(self.run_cli(os.path.join(self.root, "nope"))[0], 2)
        empty = os.path.join(self.root, "empty")
        os.makedirs(empty)
        rc, _, err = self.run_cli(empty)
        self.assertEqual(rc, 2)
        self.assertIn("nothing installed", err)
        self.assertEqual(self.run_cli(self.proj, "--svg", os.path.join(self.root, "no", "dir", "c.svg"))[0], 2)


if __name__ == "__main__":
    unittest.main()
