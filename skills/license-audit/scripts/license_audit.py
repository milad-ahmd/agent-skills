#!/usr/bin/env python3
"""List the license of every installed dependency (direct and transitive) and flag the ones that conflict with
how the project ships. Stdlib only, offline, read-only. Not legal advice.

Usage: python3 license_audit.py [PATH] [--model saas|distributed|internal|library] [--prod-only]
                                [--json | --md | --csv] [--notice FILE] [--fail-on high|medium|low]
                                [--svg card.svg [--square] [--theme dark|light] [--no-credit]]
  PATH          project or monorepo folder (default: current directory); install roots are found below it
  --model       how the code reaches people; decides what is a problem. Default: inferred per project, printed
  --prod-only   leave dev-only dependencies out of everything
  --json/--md/--csv   output format (default: text report). --csv is an SBOM-style list, one row per package
  --notice FILE write a third-party NOTICE / attribution file for the production dependencies
  --fail-on     exit 1 when a finding is at or above this severity (default: never)
  --svg FILE    write a shareable 1200x630 card (--square: 1080x1080). Counts and license ids only

Sources, in order of trust per package:
  npm    node_modules/**/package.json `license` (SPDX expression), legacy `license` object and `licenses` array,
         `SEE LICENSE IN <file>`; without node_modules, package-lock.json v2/v3 `license` fields. pnpm-lock.yaml
         and yarn.lock give the dependency set only.
  Python .venv/venv site-packages *.dist-info/METADATA: License-Expression, License, License :: classifiers.
  Go     go.mod requires (direct vs // indirect), vendor/modules.txt; LICENSE text from vendor/ or the module
         cache ($GOMODCACHE, $GOPATH/pkg/mod). go.sum only when go.mod predates Go 1.17.
  Cargo  Cargo.lock; `license` from $CARGO_HOME/registry/src/*/<name>-<version>/Cargo.toml.
  Last resort for every ecosystem: LICENSE/COPYING file text, matched against built-in phrase fingerprints.

Exit codes: 0 done (findings or not) · 1 a finding at or above --fail-on · 2 bad path, nothing installed or
locked to read, or an output file could not be written.
"""
from __future__ import annotations

import argparse
import csv
import glob
import io
import json
import os
import re
import sys
from collections import Counter, defaultdict, deque
from email.parser import HeaderParser
from xml.sax.saxutils import escape

try:
    import tomllib
except ImportError:  # Python < 3.11: pyproject dependency groups are skipped, with a note
    tomllib = None

DISCLAIMER = ("Not legal advice. This is an automated reading of license metadata and license file text; "
              "metadata can be wrong or incomplete. Have a lawyer review anything that matters.")
CREDIT = "made with github.com/milad-ahmd/agent-skills"

CATS = ["permissive", "weak-copyleft", "strong-copyleft", "network-copyleft", "restricted", "unknown"]
RANK = {c: i for i, c in enumerate(CATS)}
CAT_LABEL = {"permissive": "permissive", "weak-copyleft": "weak copyleft", "strong-copyleft": "strong copyleft",
             "network-copyleft": "network copyleft", "restricted": "non-commercial / source-available / proprietary",
             "unknown": "unknown or missing"}
SEVS = ["high", "medium", "low", "info"]
MODELS = ("saas", "distributed", "internal", "library")

# ---------------------------------------------------------------- license ids
_IDS = {
    "permissive": "MIT MIT-0 MIT-CMU X11 Expat ISC 0BSD BSD-1-Clause BSD-2-Clause BSD-2-Clause-Patent BSD-3-Clause "
                  "BSD-3-Clause-Clear BSD-4-Clause BSD Apache-1.1 Apache-2.0 Zlib Unlicense CC0-1.0 BSL-1.0 PSF-2.0 "
                  "Python-2.0 Python-2.0.1 BlueOak-1.0.0 CC-BY-3.0 CC-BY-4.0 WTFPL Artistic-2.0 PostgreSQL NCSA "
                  "OpenSSL Unicode-DFS-2016 Unicode-3.0 HPND curl ZPL-2.1 AFL-2.1 AFL-3.0 W3C MS-PL UPL-1.0 "
                  "PublicDomain",
    "weak-copyleft": "LGPL LGPL-2.0 LGPL-2.1 LGPL-3.0 MPL-1.0 MPL-1.1 MPL-2.0 MPL-2.0-no-copyleft-exception EPL-1.0 "
                     "EPL-2.0 CDDL-1.0 CDDL-1.1 CPL-1.0 OFL-1.1 CC-BY-SA-3.0 CC-BY-SA-4.0 MS-RL",
    "strong-copyleft": "GPL GPL-1.0 GPL-2.0 GPL-3.0 EUPL-1.1 EUPL-1.2 CECILL-2.1",
    "network-copyleft": "AGPL AGPL-1.0 AGPL-3.0 SSPL-1.0 OSL-3.0",
    "restricted": "BUSL-1.1 Elastic-2.0 Commons-Clause PolyForm-Noncommercial-1.0.0 PolyForm-Small-Business-1.0.0 "
                  "PolyForm-Strict-1.0.0 CC-BY-ND-4.0 UNLICENSED",
}
IDS = {i.lower(): (i, c) for c, ids in _IDS.items() for i in ids.split()}

# Free-text spellings seen in real metadata -> SPDX id. Keys go through norm().
_ALIASES = {
    "MIT": "mit license|the mit license|mit/x11|mit x11|expat license|mit licence",
    "Apache-2.0": "apache 2|apache 2.0|apache2|apache-2|apache license 2.0|apache license version 2.0|"
                  "apache license, version 2.0|apache software license|apache software license 2.0|asl 2.0|"
                  "apache license|apache 2.0 license|apache-2.0 license|apache license v2|apache v2",
    "BSD": "bsd license|bsd-like|bsd style",
    "BSD-3-Clause": "new bsd|new bsd license|modified bsd|bsd 3-clause|3-clause bsd|bsd-3|bsd 3 clause|"
                    "3-clause bsd license|bsd 3-clause license|revised bsd",
    "BSD-2-Clause": "simplified bsd|freebsd|bsd 2-clause|2-clause bsd|bsd-2|bsd 2 clause|2-clause bsd license",
    "ISC": "isc license|iscl|isc license (iscl)",
    "GPL-2.0": "gplv2|gpl v2|gpl-2|gpl 2|gnu gpl v2|gpl version 2|gnu general public license v2",
    "GPL-2.0+": "gplv2+|gpl-2+|gpl v2+|gnu gpl v2+|gnu general public license v2 or later (gplv2+)",
    "GPL-3.0": "gplv3|gpl v3|gpl-3|gpl 3|gnu gpl v3|gpl version 3|gnu general public license v3|"
               "gnu general public license v3 (gplv3)",
    "GPL-3.0+": "gplv3+|gpl-3+|gpl v3+|gnu general public license v3 or later (gplv3+)",
    "GPL": "gnu gpl|gnu general public license|gnu general public license (gpl)",
    "LGPL-2.1": "lgplv2.1|lgpl v2.1|lgpl-2.1|lgpl 2.1|gnu lesser general public license v2 (lgplv2)",
    "LGPL-2.1+": "lgplv2+|lgpl-2.1+|gnu lesser general public license v2 or later (lgplv2+)",
    "LGPL-3.0": "lgplv3|lgpl v3|lgpl-3|lgpl 3|gnu lesser general public license v3 (lgplv3)",
    "LGPL-3.0+": "lgplv3+|gnu lesser general public license v3 or later (lgplv3+)",
    "LGPL": "gnu lgpl|gnu lesser general public license|gnu library or lesser general public license (lgpl)",
    "AGPL-3.0": "agplv3|agpl v3|agpl-3|agpl 3|gnu affero general public license v3|gnu agpl v3",
    "AGPL-3.0+": "agplv3+|gnu affero general public license v3 or later (agplv3+)",
    "MPL-2.0": "mpl 2.0|mpl-2|mpl2|mozilla public license 2.0|mozilla public license 2.0 (mpl 2.0)",
    "MPL-1.1": "mpl 1.1|mozilla public license 1.1 (mpl 1.1)",
    "EPL-2.0": "epl 2.0|eclipse public license 2.0|eclipse public license 2.0 (epl-2.0)",
    "EPL-1.0": "epl 1.0|eclipse public license 1.0|eclipse public license 1.0 (epl-1.0)",
    "PSF-2.0": "psf|psfl|python software foundation license|psf license|python software foundation",
    "Unlicense": "the unlicense|the unlicense (unlicense)|unlicense license",
    "CC0-1.0": "cc0|cc0 1.0|cc0 1.0 universal (cc0 1.0) public domain dedication",
    "PublicDomain": "public domain|public-domain",
    "BSL-1.0": "boost|boost software license|boost software license 1.0 (bsl-1.0)",
    "Zlib": "zlib license|zlib/libpng|zlib/libpng license",
    "BUSL-1.1": "business source license|business source license 1.1|bsl 1.1",
    "Elastic-2.0": "elastic license 2.0|elastic license|elv2",
    "SSPL-1.0": "server side public license|sspl",
    "Commons-Clause": "commons clause|commons-clause license",
    "WTFPL": "do what the f*ck you want to public license",
}
ALIASES = {}
for _sid, _names in _ALIASES.items():
    for _n in _names.split("|"):
        ALIASES[re.sub(r"[\s_]+", " ", _n.strip().lower())] = _sid

# Python trove classifiers (the part after "License :: ").
CLASSIFIERS = {
    "OSI Approved :: MIT License": "MIT", "OSI Approved :: MIT No Attribution License (MIT-0)": "MIT-0",
    "OSI Approved :: Apache Software License": "Apache-2.0", "OSI Approved :: BSD License": "BSD",
    "OSI Approved :: ISC License (ISCL)": "ISC", "OSI Approved :: Python Software Foundation License": "PSF-2.0",
    "OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "OSI Approved :: Mozilla Public License 1.1 (MPL 1.1)": "MPL-1.1",
    "OSI Approved :: GNU Lesser General Public License v2 (LGPLv2)": "LGPL-2.0",
    "OSI Approved :: GNU Lesser General Public License v2 or later (LGPLv2+)": "LGPL-2.0+",
    "OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0",
    "OSI Approved :: GNU Lesser General Public License v3 or later (LGPLv3+)": "LGPL-3.0+",
    "OSI Approved :: GNU Library or Lesser General Public License (LGPL)": "LGPL",
    "OSI Approved :: GNU General Public License (GPL)": "GPL",
    "OSI Approved :: GNU General Public License v2 (GPLv2)": "GPL-2.0",
    "OSI Approved :: GNU General Public License v2 or later (GPLv2+)": "GPL-2.0+",
    "OSI Approved :: GNU General Public License v3 (GPLv3)": "GPL-3.0",
    "OSI Approved :: GNU General Public License v3 or later (GPLv3+)": "GPL-3.0+",
    "OSI Approved :: GNU Affero General Public License v3": "AGPL-3.0",
    "OSI Approved :: GNU Affero General Public License v3 or later (AGPLv3+)": "AGPL-3.0+",
    "OSI Approved :: Eclipse Public License 2.0 (EPL-2.0)": "EPL-2.0",
    "OSI Approved :: Boost Software License 1.0 (BSL-1.0)": "BSL-1.0",
    "OSI Approved :: zlib/libpng License": "Zlib", "OSI Approved :: The Unlicense (Unlicense)": "Unlicense",
    "OSI Approved :: European Union Public Licence 1.2 (EUPL 1.2)": "EUPL-1.2",
    "OSI Approved :: Artistic License": "Artistic-2.0", "OSI Approved :: Universal Permissive License (UPL)": "UPL-1.0",
    "CC0 1.0 Universal (CC0 1.0) Public Domain Dedication": "CC0-1.0", "Public Domain": "PublicDomain",
    "Other/Proprietary License": "UNLICENSED",
}

# SPDX exceptions that relax a copyleft license (runtime/linking exceptions): one category lighter.
RELAXING_EXCEPTIONS = {e.lower() for e in (
    "Classpath-exception-2.0 GCC-exception-2.0 GCC-exception-3.1 Linux-syscall-note Bison-exception-2.2 "
    "Autoconf-exception-2.0 Autoconf-exception-3.0 Libtool-exception Font-exception-2.0 LLVM-exception "
    "OpenJDK-assembly-exception-1.0 Universal-FOSS-exception-1.0 Swift-exception Qt-LGPL-exception-1.1 "
    "FLTK-exception WxWindows-exception-3.1 389-exception u-boot-exception-2.0").split()}


def norm(s):
    return re.sub(r"[\s_]+", " ", s.strip().lower())


def leaf(tok):
    """One license id or free-text name -> (display, category)."""
    t = tok.strip().strip("\"'")
    k = t.lower()
    base = re.sub(r"(-only|-or-later|\+)$", "", k)
    if base in IDS:
        return t, IDS[base][1]
    if k.startswith("cc-by-nc"):
        return t, "restricted"
    if norm(t) in ALIASES:
        sid = ALIASES[norm(t)]
        return sid, IDS[re.sub(r"\+$", "", sid).lower()][1]
    return t, "unknown"


def _tokens(s):
    s = re.sub(r"(?i)\s+or\s+(any\s+)?later(\s+version)?", "+", s)
    # operators only count between spaces or parentheses, so "GPL-2.0-or-later" stays one id
    parts = re.split(r"(?i)(\(|\)|(?<![^\s(])(?:AND|OR|WITH)(?![^\s)]))", s)
    return [p.strip() for p in parts if p and p.strip()]


def parse_expression(s):
    """SPDX expression -> (effective display, category). WITH binds tighter than AND, AND tighter than OR.
    OR keeps the most permissive choice (the licensee picks), AND the strictest (all apply)."""
    toks, pos = _tokens(s), [0]

    def peek():
        return toks[pos[0]].upper() if pos[0] < len(toks) else None

    def take():
        pos[0] += 1
        return toks[pos[0] - 1]

    def atom():
        if peek() == "(":
            take()
            v = or_()
            if peek() != ")":
                raise ValueError("unbalanced parentheses in %r" % s)
            take()
            return v
        if peek() in (None, ")", "AND", "OR", "WITH"):
            raise ValueError("license id expected in %r" % s)
        return leaf(take())

    def with_():
        v = atom()
        if peek() == "WITH":
            take()
            if peek() in (None, "(", ")", "AND", "OR", "WITH"):
                raise ValueError("exception id expected in %r" % s)
            exc = take()
            cat = v[1]
            if exc.lower() == "commons-clause":
                cat = "restricted"
            elif exc.lower() in RELAXING_EXCEPTIONS and cat in ("weak-copyleft", "strong-copyleft"):
                cat = CATS[RANK[cat] - 1]
            v = ("%s WITH %s" % (v[0], exc), cat)
        return v

    def and_():
        v = with_()
        while peek() == "AND":
            take()
            r = with_()
            v = ("%s AND %s" % (v[0], r[0]), max(v[1], r[1], key=RANK.get))
        return v

    def or_():
        v = and_()
        while peek() == "OR":
            take()
            r = and_()
            if RANK[r[1]] < RANK[v[1]]:
                v = r
        return v

    v = or_()
    if pos[0] != len(toks):
        raise ValueError("unexpected %r in %r" % (toks[pos[0]], s))
    return v


def classify(raw):
    """Declared license value -> (display, category), or None when it says nothing (empty, UNKNOWN)."""
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or s.upper() in ("UNKNOWN", "NOASSERTION", "NONE", "N/A", "OTHER", "LICENSE", "SEE LICENSE"):
        return None
    if s.upper() == "UNLICENSED":  # npm: "no rights granted" (proprietary). Not the Unlicense.
        return "UNLICENSED", "restricted"
    if norm(s) in ALIASES:
        return leaf(s)
    if "/" in s and not re.search(r"(?i)\b(AND|OR|WITH)\b", s):  # legacy "MIT/Apache-2.0"
        s = " OR ".join(p for p in s.split("/") if p.strip())
    try:
        return parse_expression(s)
    except ValueError:
        return s, "unknown"


# ---------------------------------------------------------------- text fingerprints
# (id, anchor phrase, phrases that must appear within 400 chars after it, phrases anywhere). Text is lowercased
# with punctuation collapsed to spaces. Earliest anchor wins (a MIT file with an appended GPL notice stays MIT);
# ties go to the first entry, so the more specific variant comes first.
FINGERPRINTS = [
    ("AGPL-3.0", "gnu affero general public license", ["version 3"], []),
    ("SSPL-1.0", "server side public license", [], []),
    ("LGPL-3.0", "gnu lesser general public license", ["version 3"], []),
    ("LGPL-2.1", "gnu lesser general public license", ["version 2 1"], []),
    ("LGPL-2.0", "gnu library general public license", [], []),
    ("GPL-3.0", "gnu general public license", ["version 3"], []),
    ("GPL-2.0", "gnu general public license", ["version 2"], []),
    ("MPL-2.0", "mozilla public license", ["2 0"], []),
    ("EPL-2.0", "eclipse public license", ["v 2 0"], []),
    ("Apache-2.0", "apache license", ["version 2 0"], []),
    ("BUSL-1.1", "business source license", [], []),
    ("Elastic-2.0", "elastic license 2 0", [], []),
    ("Commons-Clause", "commons clause", [], []),
    ("PolyForm-Noncommercial-1.0.0", "polyform noncommercial license", [], []),
    ("CC-BY-NC-4.0", "attribution noncommercial", [], ["creative commons"]),
    ("Unlicense", "this is free and unencumbered software released into the public domain", [], []),
    ("CC0-1.0", "cc0 1 0 universal", [], []),
    ("BSL-1.0", "boost software license", [], []),
    ("PSF-2.0", "python software foundation license", [], []),
    ("BSD-4-Clause", "redistribution and use in source and binary forms", [], ["all advertising materials"]),
    ("BSD-3-Clause", "redistribution and use in source and binary forms", [], ["endorse or promote"]),
    ("BSD-2-Clause", "redistribution and use in source and binary forms", [], []),
    ("MIT", "permission is hereby granted free of charge to any person obtaining a copy", [], []),
    ("ISC", "distribute this software for any purpose with or without fee is hereby granted", [],
     ["provided that the above copyright notice and this permission notice appear in all copies"]),
    ("0BSD", "distribute this software for any purpose with or without fee is hereby granted", [], []),
    ("Zlib", "altered source versions must be plainly marked", [], []),
    ("WTFPL", "do what the fuck you want to public license", [], []),
]


def _flat(text):
    return " " + re.sub(r"[^a-z0-9]+", " ", text.lower()) + " "


def fingerprint(text):
    """License file text -> SPDX id or None."""
    t = _flat(text[:300000])
    best = None
    for order, (sid, anchor, near, anywhere) in enumerate(FINGERPRINTS):
        i = t.find(" " + anchor + " ")
        while i >= 0:
            window = t[i:i + len(anchor) + 400]
            if all(" %s " % n in window for n in near) and all(" %s " % a in t for a in anywhere):
                if best is None or (i, order) < best[:2]:
                    best = (i, order, sid)
                break
            i = t.find(" " + anchor + " ", i + 1)
    return best[2] if best else None


LICENSE_FILE_RX = re.compile(r"(?i)^(licen[cs]e|copying|unlicense)([-._].*)?$")


def license_files(d):
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return []
    return [os.path.join(d, n) for n in names if LICENSE_FILE_RX.match(n) and os.path.isfile(os.path.join(d, n))]


def read(path, limit=400000):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def from_files(paths):
    """Fingerprint each license file. Several different results are read as AND (a vendored component's
    license applies too); a real dual license should be declared in metadata, which is read first."""
    ids = []
    for p in paths:
        sid = fingerprint(read(p))
        if sid and sid not in ids:
            ids.append(sid)
    if not ids:
        return None
    return classify(" AND ".join(ids)) if len(ids) > 1 else leaf(ids[0])


def resolve_license(declared, files, extra_text=None, extra_source=None, readme_dir=None):
    """declared: [(raw, source)] in trust order. Returns (display, category, source, raw)."""
    for raw, src in declared:
        c = classify(raw)
        if c and c[1] != "unknown":
            return c[0], c[1], src, str(raw)
    if extra_text:
        sid = fingerprint(extra_text)
        if sid:
            return sid, leaf(sid)[1], extra_source, extra_text.strip().splitlines()[0][:80]
    c = from_files(files)
    if c:
        return c[0], c[1], "LICENSE text", ""
    if readme_dir and os.path.isdir(readme_dir):
        c = from_files([os.path.join(readme_dir, n) for n in sorted(os.listdir(readme_dir))
                        if re.match(r"(?i)^readme(\.\w+)?$", n)])
        if c:  # full license wording inside the README, e.g. a "## License" section with the MIT text
            return c[0], c[1], "README text", ""
    for raw, src in declared:  # declared but unrecognised beats nothing
        c = classify(raw)
        if c:
            return c[0], "unknown", src, str(raw)
    return "", "unknown", "none", ""


# ---------------------------------------------------------------- npm
def spec_name(spec):
    """'@scope/pkg@^1.0' -> '@scope/pkg'; 'pkg@npm:^1' -> 'pkg'."""
    i = spec.find("@", 1)
    return spec[:i] if i > 0 else spec


def npm_license(pj, d):
    lic = pj.get("license")
    if isinstance(lic, dict):
        lic = lic.get("type")
    declared = []
    if isinstance(lic, str) and lic.strip().upper().startswith("SEE LICENSE IN"):
        rest = lic.strip()[len("SEE LICENSE IN"):].strip()
        named = re.search(r"\(([^()]+)\)", rest)  # "SEE LICENSE IN FILE (CC-BY-4.0)"
        c = classify(named.group(1)) if named else None
        if c and c[1] != "unknown":
            return c[0], c[1], "package.json", lic
        c = from_files([os.path.join(d, rest.split()[0])] + license_files(d)) if rest else None
        if c:
            return c[0], c[1], "SEE LICENSE IN file (text)", lic
        return lic, "unknown", "package.json", lic
    if lic:
        declared.append((lic, "package.json"))
    legacy = pj.get("licenses")
    if not lic and isinstance(legacy, list) and legacy:
        types = [x.get("type") if isinstance(x, dict) else x for x in legacy]
        types = [str(t) for t in types if t]
        if types:  # the deprecated array listed alternatives, so it reads as OR
            declared.append((" OR ".join("(%s)" % t if " " in t else t for t in types), "package.json licenses[]"))
    return resolve_license(declared, license_files(d) if d else [], readme_dir=d)


def npm_record(pj, d, rel):
    lic, cat, src, raw = npm_license(pj, d)
    deps = set(pj.get("dependencies") or {}) | set(pj.get("optionalDependencies") or {})
    return dict(eco="npm", name=pj.get("name") or os.path.basename(d), version=str(pj.get("version") or ""),
                license=lic, category=cat, source=src, raw=raw, deps=deps, dir=d, lockdev=None, rel=rel)


def walk_node_modules(nm, root, out, seen):
    try:
        entries = sorted(os.listdir(nm))
    except OSError:
        return
    for e in entries:
        p = os.path.join(nm, e)
        if e == ".pnpm":  # pnpm store: .pnpm/<name>@<ver>/node_modules/<name> is the real package
            for s in sorted(os.listdir(p)) if os.path.isdir(p) else []:
                walk_node_modules(os.path.join(p, s, "node_modules"), root, out, seen)
        elif e.startswith("."):
            continue
        elif e.startswith("@") and os.path.isdir(p) and not os.path.islink(p):
            for s in sorted(os.listdir(p)):
                visit_package(os.path.join(p, s), root, out, seen)
        else:
            visit_package(p, root, out, seen)


def visit_package(p, root, out, seen):
    # Symlinks are workspace packages (your own code) or pnpm links to a package walked elsewhere.
    if os.path.islink(p) or not os.path.isfile(os.path.join(p, "package.json")):
        return
    real = os.path.realpath(p)
    if real in seen:
        return
    seen.add(real)
    pj = read_json(os.path.join(p, "package.json"))
    if pj.get("name") and not pj.get("private"):
        out.append(npm_record(pj, p, os.path.relpath(p, root)))
    walk_node_modules(os.path.join(p, "node_modules"), root, out, seen)


def lock_package_lock(text):
    d = json.loads(text)
    pk = d.get("packages")
    if not isinstance(pk, dict):
        return None
    out = []
    for key, e in pk.items():
        if "node_modules/" not in key or not isinstance(e, dict) or e.get("link") or not e.get("version"):
            continue
        name = e.get("name") or key.rsplit("node_modules/", 1)[1]
        lic = e.get("license")
        lic = lic.get("type") if isinstance(lic, dict) else lic
        c = classify(lic) if lic else None
        deps = set(e.get("dependencies") or {}) | set(e.get("optionalDependencies") or {})
        out.append(dict(eco="npm", name=name, version=e["version"], license=c[0] if c else "",
                        category=c[1] if c else "unknown",
                        source="package-lock.json" if c and c[1] != "unknown" else "not installed",
                        raw=str(lic or ""), deps=deps, dir=None, lockdev=bool(e.get("dev")), rel=key))
    return out


def lock_pnpm(text):
    """pnpm-lock.yaml v6-v9: package keys and their dependencies (snapshots: in v9, packages: before)."""
    out, cur, in_deps, section = {}, None, False, None
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line.startswith(" "):
            section = line.rstrip(":").strip()
            cur = None
            continue
        if section not in ("packages", "snapshots"):
            continue
        m = re.match(r"^  (\S.*?):\s*(\{\})?\s*$", line)  # "  key:" or "  key: {}" (no dependencies)
        if m:
            key = m.group(1).strip("'\"").lstrip("/").split("(")[0]
            name = spec_name(key)
            ver = key[len(name) + 1:] if name != key else ""
            cur = out.setdefault((name, ver), set())
            in_deps = False
            continue
        if cur is None:
            continue
        m = re.match(r"^    (\w+):", line)
        if m:
            in_deps = m.group(1) in ("dependencies", "optionalDependencies")
            continue
        m = re.match(r"^      ['\"]?([^'\":]+(?:@[^'\":]*)?)['\"]?:", line)
        if in_deps and m:
            cur.add(m.group(1))
    return [dict(eco="npm", name=n, version=v.split("_")[0], license="", category="unknown",
                 source="not installed", raw="", deps=deps, dir=None, lockdev=None, rel="pnpm-lock.yaml")
            for (n, v), deps in out.items()]


def lock_yarn(text):
    """yarn.lock v1 and berry: entry headers, version, dependencies block."""
    out, names, cur, in_deps = [], [], None, False
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        if not line[0].isspace() and line.rstrip().endswith(":"):
            names = [spec_name(s.strip().strip('"')) for s in line.rstrip()[:-1].split(",")]
            if names[0] == "__metadata" or names[0].endswith("@workspace"):
                names, cur = [], None
                continue
            cur = dict(eco="npm", name=names[0], version="", license="", category="unknown",
                       source="not installed", raw="", deps=set(), dir=None, lockdev=None, rel="yarn.lock")
            out.append(cur)
            in_deps = False
            continue
        if cur is None:
            continue
        m = re.match(r'^  version:?\s+"?([^"\s]+)"?', line)
        if m:
            cur["version"] = m.group(1)
            continue
        if re.match(r"^  \S", line):
            in_deps = line.strip().rstrip(":") in ("dependencies", "optionalDependencies")
            continue
        m = re.match(r'^    "?(@?[^"\s:@]+(?:/[^"\s:@]+)?)"?:?\s', line)
        if in_deps and m:
            cur["deps"].add(m.group(1))
    if any(r["name"].endswith(("@workspace", "@virtual")) for r in out):
        out = [r for r in out if not r["name"].endswith(("@workspace", "@virtual"))]
    return out


def workspace_dirs(d, pj):
    ws = pj.get("workspaces")
    pats = ws.get("packages", []) if isinstance(ws, dict) else ws if isinstance(ws, list) else []
    pw = read(os.path.join(d, "pnpm-workspace.yaml"))
    pats = list(pats) + re.findall(r"(?m)^\s*-\s*['\"]?([^'\"\n#]+?)['\"]?\s*$", pw)
    out = []
    for pat in pats:
        if pat.startswith("!"):
            continue
        out += [p for p in glob.glob(os.path.join(d, pat)) if os.path.isfile(os.path.join(p, "package.json"))]
    return sorted(set(out))


def npm_project(d, root, notes):
    pj = read_json(os.path.join(d, "package.json"))
    prod = set(pj.get("dependencies") or {}) | set(pj.get("optionalDependencies") or {})
    dev = set(pj.get("devDependencies") or {})
    own = {pj.get("name")}
    for w in workspace_dirs(d, pj):
        wpj = read_json(os.path.join(w, "package.json"))
        own.add(wpj.get("name"))
        prod |= set(wpj.get("dependencies") or {}) | set(wpj.get("optionalDependencies") or {})
        dev |= set(wpj.get("devDependencies") or {})
    prod -= own
    dev -= own | prod
    nm = os.path.join(d, "node_modules")
    lock = os.path.join(d, "package-lock.json")
    rel = os.path.relpath(d, root)
    recs = None
    if os.path.isdir(nm):
        recs = []
        walk_node_modules(nm, d, recs, set())
        lk = read_json(lock).get("packages") if os.path.isfile(lock) else None
        if isinstance(lk, dict) and not os.path.isdir(os.path.join(nm, ".pnpm")):
            for r in recs:
                e = lk.get(r["rel"])
                r["lockdev"] = bool(e.get("dev")) if isinstance(e, dict) else None
        how = "node_modules"
    else:
        for fname, fn in (("package-lock.json", lock_package_lock), ("npm-shrinkwrap.json", lock_package_lock),
                          ("pnpm-lock.yaml", lock_pnpm), ("yarn.lock", lock_yarn)):
            p = os.path.join(d, fname)
            if os.path.isfile(p):
                try:
                    recs = fn(read(p, 50_000_000))
                except ValueError:
                    recs = None
                if recs is None:
                    notes.append("%s: %s could not be parsed (lockfile v1 or corrupt)" % (rel, fname))
                    continue
                how = fname + " (not installed)"
                break
    if recs is None:
        return None
    recs = [r for r in recs if r["name"] not in own]
    return dict(eco="npm", dir=d, rel=rel, how=how, prod=prod, dev=dev, records=recs, manifest=pj)


# ---------------------------------------------------------------- Python
def norm_py(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def req_name(line):
    m = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", line)
    return norm_py(m.group(1)) if m else None


def py_license(msg, d):
    declared = [(msg.get("License-Expression"), "METADATA License-Expression")]
    lic = (msg.get("License") or "").strip()
    long_text = None
    if lic and ("\n" in lic or len(lic) > 80):
        long_text = lic
    elif lic:
        declared.append((lic, "METADATA License"))
    cls = [c.split("::", 1)[1].strip() for c in msg.get_all("Classifier") or [] if c.startswith("License ::")]
    ids = [CLASSIFIERS[c] for c in cls if c in CLASSIFIERS]
    if ids:
        declared.append((" AND ".join(dict.fromkeys(ids)), "METADATA classifier"))  # strictest when unsure
    files = []
    for f in msg.get_all("License-File") or []:
        for base in (os.path.join(d, "licenses"), d):
            if os.path.isfile(os.path.join(base, f)):
                files.append(os.path.join(base, f))
                break
    files += [p for p in license_files(d) + license_files(os.path.join(d, "licenses")) if p not in files]
    # Classifiers outrank long License text only after it fails to fingerprint, so try text before them.
    first = declared[:1] + ([x for x in declared[1:] if x[1] == "METADATA License"])
    r = resolve_license(first, [], long_text, "METADATA License text")
    if r[1] != "unknown":
        return r
    return resolve_license(declared, files)


def py_directs(d):
    prod, dev, own, notes = set(), set(), set(), []
    for p in sorted(glob.glob(os.path.join(d, "requirements*.txt")) + glob.glob(os.path.join(d, "requirements", "*.txt"))):
        target = dev if re.search(r"(?i)dev|test|lint|doc", os.path.basename(p)) else prod
        for line in read(p).splitlines():
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith("-"):
                n = req_name(line)
                if n:
                    target.add(n)
    pp = os.path.join(d, "pyproject.toml")
    if os.path.isfile(pp):
        if tomllib is None:
            notes.append("Python < 3.11: pyproject.toml dependencies not read, every installed package counts as prod")
        else:
            try:
                data = tomllib.loads(read(pp))
            except ValueError:
                data = {}
            proj = data.get("project") or {}
            poetry = (data.get("tool") or {}).get("poetry") or {}
            for n in (proj.get("name"), poetry.get("name")):
                if n:
                    own.add(norm_py(n))
            prod |= {req_name(x) for x in proj.get("dependencies") or [] if req_name(x)}
            for group, items in (proj.get("optional-dependencies") or {}).items():
                target = dev if re.search(r"(?i)dev|test|lint|doc|typ", group) else prod
                target |= {req_name(x) for x in items if isinstance(x, str) and req_name(x)}
            for items in (data.get("dependency-groups") or {}).values():
                dev |= {req_name(x) for x in items if isinstance(x, str) and req_name(x)}
            prod |= {norm_py(k) for k in poetry.get("dependencies") or {} if k.lower() != "python"}
            dev |= {norm_py(k) for k in poetry.get("dev-dependencies") or {}}
            for g in (poetry.get("group") or {}).values():
                dev |= {norm_py(k) for k in (g or {}).get("dependencies") or {}}
    return prod, dev - prod, own, notes


def site_packages(venv):
    return sorted(glob.glob(os.path.join(venv, "lib", "python*", "site-packages")) +
                  glob.glob(os.path.join(venv, "Lib", "site-packages")))


def py_project(d, venv, root, notes):
    recs = []
    parser = HeaderParser()
    for sp in site_packages(venv):
        for e in sorted(os.listdir(sp)):
            dd = os.path.join(sp, e)
            meta = os.path.join(dd, "METADATA") if e.endswith(".dist-info") else \
                os.path.join(dd, "PKG-INFO") if e.endswith(".egg-info") else None
            if not meta or not os.path.isfile(meta):
                continue
            msg = parser.parsestr(read(meta, 2_000_000))
            du = read_json(os.path.join(dd, "direct_url.json"))
            if (du.get("dir_info") or {}).get("editable"):
                continue  # an editable install is the project itself
            lic, cat, src, raw = py_license(msg, dd)
            deps = set()
            for rq in msg.get_all("Requires-Dist") or []:
                if ";" in rq and "extra" in rq.split(";", 1)[1]:
                    continue  # optional extra, not installed by default
                n = req_name(rq)
                if n:
                    deps.add(n)
            recs.append(dict(eco="pypi", name=norm_py(msg.get("Name") or e.split("-")[0]),
                             version=msg.get("Version") or "", license=lic, category=cat, source=src, raw=raw,
                             deps=deps, dir=dd, lockdev=None, rel=os.path.relpath(dd, root)))
    prod, dev, own, n = py_directs(d)
    notes += ["%s: %s" % (os.path.relpath(d, root), x) for x in n]
    recs = [r for r in recs if r["name"] not in own]
    return dict(eco="pypi", dir=d, rel=os.path.relpath(d, root), how="site-packages (%s)" % os.path.basename(venv),
                prod=prod, dev=dev, records=recs, manifest={})


# ---------------------------------------------------------------- Go
def go_escape(path):
    return re.sub(r"[A-Z]", lambda m: "!" + m.group(0).lower(), path)


def go_modcache():
    if os.environ.get("GOMODCACHE"):
        return os.environ["GOMODCACHE"]
    gp = os.environ.get("GOPATH") or os.path.join(os.path.expanduser("~"), "go")
    return os.path.join(gp.split(os.pathsep)[0], "pkg", "mod")


def go_project(d, root, notes):
    text = read(os.path.join(d, "go.mod"))
    mods, local = {}, set()
    for m in re.finditer(r"(?m)^\s*replace\s+(\S+)(?:\s+\S+)?\s+=>\s+(\.{1,2}/\S*|/\S*)", text):
        local.add(m.group(1))
    for m in re.finditer(r"(?ms)^\s*replace\s*\((.*?)^\s*\)", text):
        for r in re.finditer(r"(?m)^\s*(\S+)(?:\s+\S+)?\s+=>\s+(\.{1,2}/\S*|/\S*)", m.group(1)):
            local.add(r.group(1))
    body = "\n".join(re.findall(r"(?ms)^\s*require\s*\((.*?)^\s*\)", text)) + "\n" + \
        "\n".join(re.findall(r"(?m)^\s*require\s+([^(\n].*)$", text))
    for line in body.splitlines():
        m = re.match(r"^\s*(\S+)\s+(v\S+)(.*)$", line)
        if m:
            mods[m.group(1)] = (m.group(2), "// indirect" in m.group(3))
    vendor = os.path.join(d, "vendor", "modules.txt")
    gov = re.search(r"(?m)^go\s+1\.(\d+)", text)
    if os.path.isfile(vendor):
        for m in re.finditer(r"(?m)^# (\S+) (v\S+)", read(vendor)):
            mods.setdefault(m.group(1), (m.group(2), True))
    elif gov and int(gov.group(1)) < 17:
        # shortcut: pre-1.17 go.mod omits indirect deps; take the last go.sum version per module, `go list -m all` is exact
        for m in re.finditer(r"(?m)^(\S+) (v[^/\s]+) h1:", read(os.path.join(d, "go.sum"))):
            mods.setdefault(m.group(1), (m.group(2), True))
    cache = go_modcache()
    recs, missing = [], 0
    for mod, (ver, indirect) in sorted(mods.items()):
        if mod in local:
            continue
        vdir = os.path.join(d, "vendor", mod)
        cdir = os.path.join(cache, go_escape(mod) + "@" + go_escape(ver))
        src_dir = vdir if os.path.isdir(vdir) else cdir if os.path.isdir(cdir) else None
        c = from_files(license_files(src_dir)) if src_dir else None
        if src_dir is None:
            missing += 1
        recs.append(dict(eco="go", name=mod, version=ver, license=c[0] if c else "",
                         category=c[1] if c else "unknown",
                         source=("LICENSE text (vendor)" if src_dir == vdir else "LICENSE text (module cache)")
                         if c else "not installed" if src_dir is None else "none",
                         raw="", deps=set(), dir=src_dir, lockdev=None, rel="go.mod", indirect=indirect))
    if missing:
        notes.append("%s: %d Go module(s) not in vendor/ or the module cache; run `go mod download` and rerun"
                     % (os.path.relpath(d, root), missing))
    if not recs:
        return None
    direct = {m for m, (_, ind) in mods.items() if not ind}
    return dict(eco="go", dir=d, rel=os.path.relpath(d, root), how="go.mod", prod=direct, dev=set(),
                records=recs, manifest={}, flat=True)


# ---------------------------------------------------------------- Cargo
def cargo_sections(text):
    """Cargo.toml -> (prod names, dev names). [dependencies], [dev-dependencies], [build-dependencies],
    target-specific tables and [dependencies.foo] tables."""
    prod, dev, cur = set(), set(), None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^\[(.+)\]$", s)
        if m:
            h = m.group(1).strip()
            cur = None
            mm = re.match(r"^(?:target\.[^\]]+?\.)?(dependencies|dev-dependencies|build-dependencies)(?:\.(.+))?$", h)
            if mm:
                target = prod if mm.group(1) == "dependencies" else dev
                if mm.group(2):
                    target.add(mm.group(2).strip('"'))
                else:
                    cur = target
            continue
        m = re.match(r"^([A-Za-z0-9_-]+)\s*=", s)
        if cur is not None and m:
            pkg = re.search(r"package\s*=\s*\"([^\"]+)\"", s)
            cur.add(pkg.group(1) if pkg else m.group(1))
    return prod, dev - prod


def cargo_home():
    return os.environ.get("CARGO_HOME") or os.path.join(os.path.expanduser("~"), ".cargo")


def cargo_project(d, root, notes):
    lock = read(os.path.join(d, "Cargo.lock"), 50_000_000)
    pkgs = []
    for block in lock.split("[[package]]")[1:]:
        g = lambda k: (re.search(r'(?m)^%s\s*=\s*"([^"]*)"' % k, block) or [None, None])[1]  # noqa: E731
        dm = re.search(r"(?ms)^dependencies\s*=\s*\[(.*?)\]", block)
        deps = {x.split()[0] for x in re.findall(r'"([^"]+)"', dm.group(1))} if dm else set()
        pkgs.append((g("name"), g("version"), g("source"), deps))
    prod, dev = set(), set()
    for sub, dirs, files in os.walk(d):  # workspace members' Cargo.toml decide prod vs dev
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
        if "Cargo.toml" not in files:
            continue
        p, dv = cargo_sections(read(os.path.join(sub, "Cargo.toml")))
        prod |= p
        dev |= dv
    srcs = glob.glob(os.path.join(cargo_home(), "registry", "src", "*"))
    recs, own = [], {n for n, _, s, _ in pkgs if not s}
    for name, ver, source, deps in pkgs:
        if not name or not source:
            continue
        pdir = next((os.path.join(s, "%s-%s" % (name, ver)) for s in srcs
                     if os.path.isdir(os.path.join(s, "%s-%s" % (name, ver)))), None)
        declared, files = [], []
        if pdir:
            ct = read(os.path.join(pdir, "Cargo.toml"))
            m = re.search(r'(?m)^license\s*=\s*"([^"]+)"', ct)
            if m:
                declared.append((m.group(1), "Cargo.toml"))
            lf = re.search(r'(?m)^license-file\s*=\s*"([^"]+)"', ct)
            files = ([os.path.join(pdir, lf.group(1))] if lf else []) + license_files(pdir)
            lic, cat, src, raw = resolve_license(declared, files, readme_dir=pdir)
        else:
            lic, cat, src, raw = "", "unknown", "not installed", ""
        recs.append(dict(eco="cargo", name=name, version=ver or "", license=lic, category=cat, source=src, raw=raw,
                         deps=deps, dir=pdir, lockdev=None, rel="Cargo.lock"))
    if any(r["source"] == "not installed" for r in recs):
        notes.append("%s: some crates are not in %s/registry/src; run `cargo fetch` and rerun"
                     % (os.path.relpath(d, root), "$CARGO_HOME"))
    return dict(eco="cargo", dir=d, rel=os.path.relpath(d, root), how="Cargo.lock", prod=prod - own,
                dev=dev - own - prod, records=recs, manifest={})


# ---------------------------------------------------------------- discovery
SKIP_DIRS = {"node_modules", ".git", "vendor", "dist", "build", "target", ".next", ".nuxt", "__pycache__", ".tox",
             ".cache", "coverage", ".venv", "venv", ".idea", ".vscode", "site-packages", ".turbo", ".expo"}


def is_venv(p):
    return os.path.isfile(os.path.join(p, "pyvenv.cfg"))


def discover(root, notes, max_depth=5):
    projects = []
    npm_roots = []
    for d, dirs, files in os.walk(root):
        depth = os.path.relpath(d, root).count(os.sep) + (0 if d == root else 1)
        venvs = [os.path.join(d, x) for x in dirs if is_venv(os.path.join(d, x))]
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")
                         and not is_venv(os.path.join(d, x))) if depth < max_depth else []
        rel = os.path.relpath(d, root)
        if "package.json" in files:
            installed = os.path.isdir(os.path.join(d, "node_modules")) or any(
                f in files for f in ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock"))
            if installed:
                p = npm_project(d, root, notes)
                if p:
                    projects.append(p)
                    npm_roots.append(d)
            elif not any(d.startswith(r + os.sep) for r in npm_roots):
                notes.append("%s: package.json without node_modules or a lockfile; install, then rerun" % rel)
        for v in venvs:
            projects.append(py_project(d, v, root, notes))
        if not venvs and ("pyproject.toml" in files or any(f.startswith("requirements") and f.endswith(".txt")
                                                             for f in files)):
            notes.append("%s: Python manifest but no virtualenv next to it; create one and install, then rerun" % rel)
        if "go.mod" in files:
            p = go_project(d, root, notes)
            if p:
                projects.append(p)
        if "Cargo.lock" in files:
            projects.append(cargo_project(d, root, notes))
    return projects


# ---------------------------------------------------------------- graph, scope, paths
def closure(starts, edges):
    seen, q = set(), deque(starts)
    while q:
        n = q.popleft()
        if n not in seen:
            seen.add(n)
            q.extend(edges.get(n, ()))
    return seen


def chain(target, starts, edges):
    """Shortest direct dependency -> ... -> target path over the name graph."""
    prev, q = {s: None for s in sorted(starts)}, deque(sorted(starts))
    while q:
        n = q.popleft()
        if n == target:
            path = [n]
            while prev[path[-1]] is not None:
                path.append(prev[path[-1]])
            return path[::-1]
        for m in sorted(edges.get(n, ())):
            if m not in prev:
                prev[m] = n
                q.append(m)
    return []


def scope_project(p):
    # shortcut: the graph is by package name, so two versions of one name share edges; fine for scope and paths
    edges = defaultdict(set)
    for r in p["records"]:
        edges[r["name"]] |= r["deps"]
    names = {r["name"] for r in p["records"]}
    known = (p["prod"] | p["dev"]) & names
    prod_names = closure(p["prod"] & names, edges) if known else names
    for r in p["records"]:
        if p.get("flat"):
            r["scope"] = "prod"
            r["path"] = [r["name"]] if not r.get("indirect") else ["(indirect)", r["name"]]
            continue
        if r["lockdev"] is not None:
            r["scope"] = "dev" if r["lockdev"] else "prod"
        else:
            r["scope"] = "prod" if r["name"] in prod_names else "dev"
        r["path"] = chain(r["name"], p["prod"] & names, edges) or chain(r["name"], p["dev"] & names, edges)


# ---------------------------------------------------------------- model and own license
SIGNALS = {
    "distributed": ["electron", "react-native", "expo", "@tauri-apps/api", "@capacitor/core", "cordova",
                    "nw", "pyinstaller", "py2app", "briefcase", "fyne.io/fyne/v2", "github.com/wailsapp/wails/v2"],
    "saas": ["express", "fastify", "koa", "@nestjs/core", "next", "nuxt", "@remix-run/node", "hono", "@hapi/hapi",
             "django", "flask", "fastapi", "starlette", "aiohttp", "tornado", "github.com/gin-gonic/gin",
             "github.com/labstack/echo/v4", "github.com/gofiber/fiber/v2", "github.com/go-chi/chi/v5",
             "github.com/gorilla/mux", "actix-web", "axum", "rocket", "warp"],
    "browser": ["react", "vue", "svelte", "@angular/core", "vite", "solid-js", "preact"],
}


def infer_model(p):
    names = p["prod"] | p["dev"]
    for kind, label in (("distributed", "desktop/mobile app framework"), ("saas", "server framework")):
        hit = sorted(set(SIGNALS[kind]) & names)
        if hit:
            bundle = sorted(set(SIGNALS["browser"]) & names) if kind == "saas" else []
            return kind, "%s (%s)%s" % (label, ", ".join(hit[:3]), "; also ships a browser bundle (%s): "
                                        "confirm" % ", ".join(bundle[:2]) if bundle else "")
    if set(SIGNALS["browser"]) & names:
        return "distributed", "browser frontend: the bundle is shipped to every visitor"
    pj = p.get("manifest") or {}
    if pj and not pj.get("private") and (pj.get("main") or pj.get("exports") or pj.get("module")):
        return "library", "published npm package (main/exports, not private)"
    if p["eco"] == "pypi" and os.path.isfile(os.path.join(p["dir"], "pyproject.toml")) and \
            "[build-system]" in read(os.path.join(p["dir"], "pyproject.toml")):
        return "library", "pyproject.toml with [build-system] and no server framework"
    if p["eco"] == "cargo" and os.path.isfile(os.path.join(p["dir"], "src", "lib.rs")) and \
            not os.path.isfile(os.path.join(p["dir"], "src", "main.rs")):
        return "library", "crate with src/lib.rs only"
    if p["eco"] in ("go", "cargo"):
        return "distributed", "compiled binary, no server framework found"
    return "distributed", "no signal found; assumed distributed (the strictest common case)"


def own_license(root):
    pj = read_json(os.path.join(root, "package.json"))
    if pj.get("license"):
        lic = pj["license"].get("type") if isinstance(pj["license"], dict) else pj["license"]
        c = classify(lic)
        if c:
            return dict(license=c[0], category=c[1], source="package.json")
    pp = read(os.path.join(root, "pyproject.toml"))
    m = re.search(r'(?m)^license\s*=\s*(?:"([^"]+)"|\{\s*text\s*=\s*"([^"]+)")', pp)
    ct = read(os.path.join(root, "Cargo.toml"))
    m2 = re.search(r'(?m)^license\s*=\s*"([^"]+)"', ct)
    for mm, src in ((m, "pyproject.toml"), (m2, "Cargo.toml")):
        if mm:
            c = classify(mm.group(1) or mm.group(2))
            if c:
                return dict(license=c[0], category=c[1], source=src)
    c = from_files(license_files(root))
    if c:
        return dict(license=c[0], category=c[1], source="LICENSE text")
    return dict(license="none", category="restricted", source="no license declared (all rights reserved)")


# ---------------------------------------------------------------- severity
SEV = {  # model -> category -> severity for a production dependency; None = no finding
    "saas": {"weak-copyleft": "info", "strong-copyleft": "low", "network-copyleft": "high",
             "restricted": "high", "unknown": "medium"},
    "distributed": {"weak-copyleft": "low", "strong-copyleft": "high", "network-copyleft": "high",
                    "restricted": "high", "unknown": "medium"},
    "library": {"weak-copyleft": "low", "strong-copyleft": "high", "network-copyleft": "high",
                "restricted": "high", "unknown": "medium"},
    "internal": {"weak-copyleft": "info", "strong-copyleft": "info", "network-copyleft": "low",
                 "restricted": "medium", "unknown": "low"},
}
WHY = {
    ("saas", "network-copyleft"): "AGPL/SSPL obligations are triggered by letting users interact with the "
                                  "software over a network, not only by distributing it.",
    ("saas", "strong-copyleft"): "GPL obligations attach to distribution. A server you only run is usually not "
                                 "distribution, but shipping this code (on-prem, desktop, a browser bundle) is.",
    ("saas", "weak-copyleft"): "file- or library-level copyleft; usually fine server-side.",
    ("distributed", "strong-copyleft"): "Distributing a binary or bundle that includes GPL code requires offering "
                                        "the whole combined work's source under the GPL.",
    ("distributed", "network-copyleft"): "AGPL includes everything GPL requires on distribution, plus the network "
                                         "clause.",
    ("distributed", "weak-copyleft"): "Weak copyleft: keep the library replaceable and publish changes to its "
                                      "own files.",
    ("library", "strong-copyleft"): "Code that depends on GPL code is generally treated as one combined work, so "
                                    "users of your library inherit the GPL terms whatever your own license says.",
    ("library", "network-copyleft"): "Users of your library inherit AGPL terms, including the network clause.",
    ("library", "weak-copyleft"): "Weak copyleft: downstream users must keep it replaceable.",
    ("internal", "network-copyleft"): "Internal users count as users of an AGPL network service; offering them "
                                      "the source is usually harmless, but check before it faces customers.",
}
ACTION = {
    "network-copyleft": "Replace it, isolate it as a separate unmodified service, or get a commercial license.",
    "strong-copyleft": "Replace it, keep it out of what you ship, or accept GPL terms for the combined work.",
    "weak-copyleft": "Keep it unmodified and dynamically linked (separate file); publish changes to its files.",
    "restricted": "Read its terms: non-commercial, source-available and proprietary licenses limit commercial use "
                  "or offering it as a service. Get a commercial license or replace it.",
    "unknown": "Open the package's LICENSE file or repository and record the license by hand.",
}


def severity(model, r):
    cat = r["category"]
    if cat == "permissive":
        return None
    sev = SEV[model][cat]
    if model == "distributed" and cat == "weak-copyleft" and "LGPL" in r["license"].upper():
        sev = "medium"
    if r["scope"] == "dev":
        sev = "medium" if cat == "restricted" and sev == "high" else \
            {"high": "low", "medium": "low", "low": "info", "info": "info"}[sev]
    return sev


def why_text(model, r):
    base = WHY.get((model, r["category"]), "")
    if r["category"] == "weak-copyleft" and "LGPL" in r["license"].upper() and model in ("distributed", "library"):
        base = ("LGPL: dynamic linking is fine if users can swap the library; static linking or bundling (a "
                "single binary, a minified JS bundle) needs relinkable object files or source.")
    if r["category"] == "restricted":
        base = "UNLICENSED means no rights granted (fine only if it is your own private package)." \
            if r["license"] == "UNLICENSED" else "Non-commercial or source-available terms, not open source."
    if r["category"] == "unknown":
        base = "No license could be read: legally that means all rights reserved until proven otherwise." \
            if not r["license"] else "Declared as %r, which is not a recognised license id." % r["license"]
    if r["scope"] == "dev":
        base += " Dev-only (not shipped), so downgraded."
    return base.strip()


# ---------------------------------------------------------------- audit
def audit(root, model=None, prod_only=False):
    notes = []
    projects = discover(root, notes)
    for p in projects:
        scope_project(p)
        p["model"], p["model_reason"] = (model, "--model") if model else infer_model(p)
    own = own_license(root)
    rows, findings = {}, []
    not_installed = Counter()

    def weight(row):  # one row per name@version: installed, then prod, then the worst severity wins
        sev = severity(row["model"], row) if row["source"] != "not installed" else None
        return (row["source"] != "not installed", row["scope"] == "prod", 4 - SEVS.index(sev) if sev else 0)

    for p in projects:
        for r in p["records"]:
            if prod_only and r["scope"] == "dev":
                continue
            key = (r["eco"], r["name"], r["version"])
            row = dict(r, project=p["rel"], model=p["model"])
            if key not in rows or weight(row) > weight(rows[key]):
                rows[key] = row
    for row in rows.values():
        if row["source"] == "not installed":
            not_installed[row["project"]] += 1
            continue
        sev = severity(row["model"], row)
        if sev is None:
            continue
        findings.append(dict(severity=sev, kind="license", ecosystem=row["eco"], package=row["name"],
                             version=row["version"], license=row["license"] or "(none)", category=row["category"],
                             scope=row["scope"], project=row["project"], model=row["model"], path=row["path"],
                             why=why_text(row["model"], row), action=ACTION[row["category"]]))
    for proj, n in sorted(not_installed.items()):
        findings.append(dict(severity="medium", kind="not-installed", ecosystem="", package="(%d packages)" % n,
                             version="", license="", category="unknown", scope="", project=proj, model="",
                             path=[], why="Listed in a lockfile or go.mod but not installed, so no license text "
                                          "or metadata could be read.",
                             action="Install (npm ci / go mod download / cargo fetch) and rerun."))
    # The project's own license against what it depends on.
    strong = sorted({r["name"] for r in rows.values() if r["scope"] == "prod" and
                     r["category"] in ("strong-copyleft", "network-copyleft")})
    models = {p["model"] for p in projects}
    if strong and own["category"] in ("permissive", "weak-copyleft") and models & {"library", "distributed"}:
        sev = "high" if "library" in models else "medium"
        findings.append(dict(severity=sev, kind="own-license", ecosystem="", package=", ".join(strong[:8]),
                             version="", license=own["license"], category="strong-copyleft", scope="prod",
                             project=".", model="/".join(sorted(models)), path=[],
                             why="The project is licensed %s but ships with copyleft dependencies; whoever "
                                 "redistributes it must follow the copyleft terms, which a %s label does not "
                                 "tell them." % (own["license"], own["license"]),
                             action="Replace those dependencies, or relicense / document the combined terms."))
    if own["license"].upper().startswith("GPL-2.0") and "+" not in own["license"] and "later" not in own["license"]:
        apache = sorted({r["name"] for r in rows.values() if r["scope"] == "prod" and "Apache-2.0" in r["license"]
                         and r["category"] == "permissive" and " OR " not in r["raw"].upper()})
        if apache and models & {"library", "distributed"}:
            findings.append(dict(severity="medium", kind="own-license", ecosystem="", package=", ".join(apache[:8]),
                                 version="", license=own["license"], category="permissive", scope="prod",
                                 project=".", model="/".join(sorted(models)), path=[],
                                 why="The FSF lists Apache-2.0 as incompatible with GPLv2-only (compatible with "
                                     "GPLv3).", action="Move to GPL-2.0-or-later / GPL-3.0, or replace them."))
    findings.sort(key=lambda f: (SEVS.index(f["severity"]), -RANK[f["category"]],
                                 f["scope"] != "prod", f["package"]))
    pkgs = sorted(rows.values(), key=lambda r: (r["eco"], r["name"], r["version"]))
    cats = Counter(r["category"] for r in pkgs)
    return dict(
        root=os.path.basename(os.path.abspath(root)) or root, own_license=own,
        projects=[dict(path=p["rel"], ecosystem=p["eco"], read_from=p["how"], model=p["model"],
                       model_reason=p["model_reason"], packages=len(p["records"])) for p in projects],
        counts=dict(total=len(pkgs), prod=sum(r["scope"] == "prod" for r in pkgs),
                    dev=sum(r["scope"] == "dev" for r in pkgs), categories={c: cats.get(c, 0) for c in CATS},
                    copyleft=sum(cats.get(c, 0) for c in ("weak-copyleft", "strong-copyleft", "network-copyleft")),
                    severities={s: sum(f["severity"] == s for f in findings) for s in SEVS},
                    from_license_text=sum("text" in r["source"] for r in pkgs),
                    ecosystems=dict(Counter(r["eco"] for r in pkgs))),
        licenses=dict(Counter(r["license"] or "(none)" for r in pkgs).most_common()),
        findings=findings,
        packages=[dict(ecosystem=r["eco"], name=r["name"], version=r["version"], license=r["license"],
                       category=r["category"], source=r["source"], scope=r["scope"], project=r["project"],
                       path=r["path"], _dir=r["dir"]) for r in pkgs],
        notes=notes, disclaimer=DISCLAIMER)


# ---------------------------------------------------------------- output
def path_str(f):
    return " > ".join(f["path"]) if f["path"] else ""


def report(data):
    c = data["counts"]
    out = ["License audit: %s   (not legal advice)" % data["root"],
           "Own license: %s (%s)" % (data["own_license"]["license"], data["own_license"]["source"])]
    for p in data["projects"]:
        out.append("Project %s [%s, %s]: %d packages, model %s (%s)" % (
            p["path"], p["ecosystem"], p["read_from"], p["packages"], p["model"], p["model_reason"]))
    cat = c["categories"]
    out += ["", "%d dependencies (%d prod, %d dev) · %d copyleft · %d unknown" % (
        c["total"], c["prod"], c["dev"], c["copyleft"], cat["unknown"]),
        "By category: " + " · ".join("%s %d" % (CAT_LABEL[k], v) for k, v in cat.items() if v),
        "Read from license file text (fingerprint): %d" % c["from_license_text"],
        "Top licenses: " + ", ".join("%s %d" % kv for kv in list(data["licenses"].items())[:8]), ""]
    if not data["findings"]:
        out.append("No findings: every dependency is permissive for this model.")
    else:
        out.append("Findings (worst first):")
    for f in data["findings"]:
        head = "%-6s %s" % (f["severity"].upper(), f["package"])
        if f["ecosystem"]:
            head = "%-6s %s:%s@%s  %s  [%s, %s, %s]" % (f["severity"].upper(), f["ecosystem"], f["package"],
                                                        f["version"], f["license"], CAT_LABEL[f["category"]],
                                                        f["scope"], f["project"])
        elif f["kind"] == "own-license":
            head = "%-6s own license %s vs %s" % (f["severity"].upper(), f["license"], f["package"])
        else:
            head += "  [%s] in %s" % (f["kind"], f["project"])
        out.append(head)
        if path_str(f):
            out.append("       pulled in by: " + path_str(f))
        out.append("       why: " + f["why"])
        out.append("       do:  " + f["action"])
    for n in data["notes"]:
        out.append("Note: " + n)
    out += ["", data["disclaimer"]]
    return "\n".join(out) + "\n"


def md_cell(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def markdown(data):
    c = data["counts"]
    out = ["## License audit: %s" % data["root"], "",
           "**%d dependencies** (%d prod, %d dev) · %d copyleft · %d unknown · own license **%s**" % (
               c["total"], c["prod"], c["dev"], c["copyleft"], c["categories"]["unknown"],
               data["own_license"]["license"]), "",
           "| Severity | Package | License | Category | Scope | Pulled in by | Why |", "|---|---|---|---|---|---|---|"]
    for f in data["findings"]:
        name = "%s@%s" % (f["package"], f["version"]) if f["version"] else f["package"]
        out.append("| %s |" % " | ".join(md_cell(x) for x in (
            f["severity"], name, f["license"], CAT_LABEL[f["category"]], f["scope"], path_str(f), f["why"])))
    if not data["findings"]:
        out.append("| - | none | | | | | |")
    out += [""] + ["> " + n for n in data["notes"]] + ["", "_%s_" % data["disclaimer"], ""]
    return "\n".join(out)


def csv_text(data):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["ecosystem", "name", "version", "license", "category", "source", "scope", "project", "path"])
    for p in data["packages"]:
        w.writerow([p["ecosystem"], p["name"], p["version"], p["license"], p["category"], p["source"], p["scope"],
                    p["project"], " > ".join(p["path"])])
    return buf.getvalue()


COPYRIGHT_RX = re.compile(r"(?im)^\s*(?:copyright\s*(?:\(c\)|©|\d{4})|\(c\)\s*\d{4}|©\s*\d{4})[^\n]{0,200}")


def notice_text(data):
    """Attribution file for production dependencies: grouped by license, copyright lines, upstream NOTICE files
    (Apache-2.0 section 4d asks for them), and each license's text once."""
    prod = [p for p in data["packages"] if p["scope"] == "prod"]
    groups = defaultdict(list)
    for p in prod:
        groups[p["license"] or "Unknown"].append(p)
    out = ["# Third-party notices", "",
           "This product includes the third-party software listed below. Generated by license-audit from installed "
           "package metadata; review it before you ship it. %s" % DISCLAIMER, ""]
    texts = {}
    for lic in sorted(groups, key=lambda k: (-len(groups[k]), k)):
        out += ["## %s (%d)" % (lic, len(groups[lic])), ""]
        for p in groups[lic]:
            out.append("### %s %s" % (p["name"], p["version"]))
            files = license_files(p["_dir"]) + license_files(os.path.join(p["_dir"], "licenses")) if p["_dir"] else []
            body = "\n".join(read(f) for f in files)
            rights = list(dict.fromkeys(m.group(0).strip() for m in COPYRIGHT_RX.finditer(body)))[:3]
            out += [x for x in rights] or ["(no copyright line found in its license file)"]
            if files and lic not in texts:
                texts[lic] = read(files[0]).strip()
            nf = [os.path.join(p["_dir"], n) for n in sorted(os.listdir(p["_dir"]))
                  if re.match(r"(?i)^notice(\.txt|\.md)?$", n)] if p["_dir"] and os.path.isdir(p["_dir"]) else []
            for n in nf:
                out += ["", "```text", read(n, 20000).strip(), "```"]
            out.append("")
    if texts:
        out += ["## License texts", ""]
        for lic in sorted(texts):
            out += ["### %s" % lic, "", "```text", texts[lic], "```", ""]
    return "\n".join(out)


THEMES = {"dark": dict(bg="#111318", panel="#1c1f27", fg="#f4f4f5", muted="#a1a1aa", ok="#3ddc97", bad="#ff5a36",
                       warn="#f5b301"),
          "light": dict(bg="#ffffff", panel="#f4f4f5", fg="#18181b", muted="#52525b", ok="#0f9d63", bad="#e0401f",
                        warn="#b7791f")}
CAT_COLOR = {"permissive": "ok", "weak-copyleft": "warn", "strong-copyleft": "bad", "network-copyleft": "bad",
             "restricted": "bad", "unknown": "muted"}


def svg_card(data, theme="dark", square=False, credit=True):
    """Counts and license ids only: never package paths or the project name."""
    t = THEMES[theme]
    W, H = (1080, 1080) if square else (1200, 630)
    c = data["counts"]
    high = c["severities"]["high"]
    col = t["bad"] if high else t["ok"]
    el = ['<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"]),
          '<rect x="0" y="0" width="12" height="%d" fill="%s"/>' % (H, col)]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(str(body))))

    text(60, 72, "LICENSE AUDIT", 24, col, "700")
    text(60, 175 if not square else 210, "%d deps" % c["total"], 104 if not square else 130, t["fg"], "800")
    line = "%d copyleft · %d unknown" % (c["copyleft"], c["categories"]["unknown"])
    text(60, 228 if not square else 275, line, 34, col, "700")
    models = sorted({p["model"] for p in data["projects"]})
    verdict = ("%d high-risk finding%s for %s" % (high, "" if high == 1 else "s", "/".join(models))) if high \
        else "No high-risk findings for %s" % "/".join(models)
    text(60, 268 if not square else 320, verdict[:72], 22, t["muted"])
    y, h = (300, 46) if not square else (370, 70)
    rows = [(k, v) for k, v in c["categories"].items() if v]
    biggest = max([v for _, v in rows] or [1])
    for k, v in rows:
        el.append('<rect x="60" y="%d" width="%d" height="%d" rx="8" fill="%s"/>' % (y, W - 120, h - 8, t["panel"]))
        el.append('<rect x="380" y="%d" width="%d" height="%d" rx="6" fill="%s"/>' % (
            y + 10, max(int((W - 560) * v / biggest), 6), h - 28, t[CAT_COLOR[k]]))
        text(84, y + h // 2 + 2, CAT_LABEL[k].split(" /")[0], 21, t["fg"], "600")
        text(W - 84, y + h // 2 + 2, v, 21, t["fg"], "700", "end")
        y += h
    top = ", ".join("%s %d" % kv for kv in list(data["licenses"].items())[:4])
    text(60, H - 56, "Top: " + top[:80], 20, t["fg"], "700")
    text(60, H - 22, "%d prod · %d dev · not legal advice" % (c["prod"], c["dev"]), 18, t["muted"])
    if credit:
        text(W - 40, 44, CREDIT, 16, t["muted"], anchor="end")
    title = "License audit: %d deps, %s" % (c["total"], line)
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="Inter, \'Helvetica Neue\', Arial, sans-serif">\n<title>%s</title>\n%s\n</svg>\n'
            % (W, H, W, H, escape(title), "\n".join(el)))


def public(data):
    d = dict(data)
    d["packages"] = [{k: v for k, v in p.items() if not k.startswith("_")} for p in data["packages"]]
    return d


def write(path, text):
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return True
    except OSError as e:
        print("license_audit: could not write %s: %s" % (path, e), file=sys.stderr)
        return False


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 done, 1 a finding at or above --fail-on, 2 bad path, "
                                       "nothing to read, or an output file could not be written. " + DISCLAIMER)
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--model", choices=MODELS, help="saas, distributed, internal or library (default: inferred)")
    p.add_argument("--prod-only", action="store_true", help="leave dev-only dependencies out")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    fmt.add_argument("--csv", action="store_true")
    p.add_argument("--notice", metavar="FILE", help="write a NOTICE / attribution file for prod dependencies")
    p.add_argument("--fail-on", choices=["high", "medium", "low"], help="exit 1 on a finding at or above this")
    p.add_argument("--svg", metavar="FILE")
    p.add_argument("--square", action="store_true", help="1080x1080 card instead of 1200x630")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the credit line off the card")
    a = p.parse_args(argv)
    if not os.path.isdir(a.path):
        print("license_audit: not a directory: %s" % a.path, file=sys.stderr)
        return 2
    data = audit(os.path.abspath(a.path), a.model, a.prod_only)
    if not data["projects"]:
        print("license_audit: nothing installed or locked under %s (looked for node_modules or an npm/pnpm/yarn "
              "lockfile, a virtualenv with site-packages, go.mod, Cargo.lock)" % a.path, file=sys.stderr)
        for n in data["notes"]:
            print("Note: " + n, file=sys.stderr)
        return 2
    if a.notice and not write(a.notice, notice_text(data)):
        return 2
    if a.svg and not write(a.svg, svg_card(data, a.theme, a.square, not a.no_credit)):
        return 2
    if a.json:
        print(json.dumps(public(data), indent=2))
    elif a.md:
        sys.stdout.write(markdown(data))
    elif a.csv:
        sys.stdout.write(csv_text(data))
    else:
        sys.stdout.write(report(data))
        for f, what in ((a.notice, "notice"), (a.svg, "card")):
            if f:
                print("%s written to %s" % (what, f))
    if a.fail_on:
        limit = SEVS.index(a.fail_on)
        if any(SEVS.index(f["severity"]) <= limit for f in data["findings"]):
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
