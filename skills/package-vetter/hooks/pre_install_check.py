#!/usr/bin/env python3
"""package-vetter PreToolUse hook for Claude Code (matcher "Bash"). Stdlib only.

Reads {"tool_name": "Bash", "tool_input": {"command": ...}} on stdin. When the command installs or adds named
packages (npm i/install/add, pnpm add, yarn add, bun add, pip/pip3 install, python -m pip install,
uv pip install, uv add, poetry add), it vets them with ../scripts/vet.py:
  every package OK      -> prints nothing (Claude Code's normal permission flow applies; never auto-approves)
  any REVIEW or BLOCK   -> prints {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                           "permissionDecision": "ask", "permissionDecisionReason": "<summary>"}}
Network down or registry errors: only the typosquat check counts, and the reason says so. It never denies, and on
bad input or an internal error it prints nothing and writes a warning to stderr. Always exits 0.
Requirements files (-r), editable installs, paths, URLs and git specs are skipped; versions are ignored
(the latest version is vetted). It must stay next to ../scripts/vet.py and ../data/: point settings at this file.
"""
import json
import os
import re
import shlex
import sys

# cheap prefilter so ordinary Bash calls never load vet.py or the package list
PREFILTER = re.compile(r"\b(npm|pnpm|yarn|bun|pip3?|uv|poetry)\b")
MAX_PACKAGES = 5  # worst case 2 requests x 4 s each per npm package, inside the 60 s hook timeout
HOOK_TIMEOUT = 4.0

NPM_TOOLS = {"npm": {"i", "install", "add", "in", "isntall"}, "pnpm": {"add"}, "yarn": {"add"},
             "bun": {"add", "a", "i", "install"}}
NPM_VALUE_FLAGS = {"--prefix", "--registry", "--tag", "--cache", "--userconfig", "--omit", "--include",
                   "--filter", "-F", "-C", "--dir", "--cwd", "--save-prefix"}
PIP_VALUE_FLAGS = {"-r", "--requirement", "-c", "--constraint", "-e", "--editable", "-i", "--index-url",
                   "--extra-index-url", "--index", "--default-index", "-t", "--target", "--prefix", "--root",
                   "-f", "--find-links", "--platform", "--python-version", "--implementation", "--abi", "--src",
                   "--upgrade-strategy", "--progress-bar", "--cache-dir", "--log", "--config-settings",
                   "--report", "-p", "--python", "--group", "--optional", "--extra", "--package", "--tag",
                   "--branch", "--rev", "--script", "-G", "-E", "--extras", "--source", "--directory",
                   "--project", "--marker", "--constraints", "--overrides", "--with", "--trusted-host"}
WRAPPERS = {"sudo", "env", "command", "time", "nohup", "exec"}
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", "|&"}


REDIRECT = re.compile(r"^(?:\d*[<>]+&?|&>>?|>&|<&)$")


def segments(command):
    """Simple commands, split on ; && || | & and newlines, with redirects (2>&1, > out.txt) removed."""
    for line in command.splitlines():
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = "#"
        try:
            tokens = list(lex)
        except ValueError:  # unbalanced quotes: skip the line rather than guess
            continue
        seg, skip_next = [], False
        for tok in tokens:
            if skip_next:
                skip_next = False
            elif REDIRECT.match(tok):
                if seg and seg[-1].isdigit():
                    seg.pop()  # the fd in 2>&1
                skip_next = True
            elif tok in SEPARATORS:
                if seg:
                    yield seg
                seg = []
            else:
                seg.append(tok)
        if seg:
            yield seg


def npm_name(spec):
    if spec.startswith((".", "/", "~", "file:", "link:", "workspace:", "git+", "git:", "git@", "http:", "https:",
                        "github:")) or \
            spec.endswith((".tgz", ".tar.gz")) or ("/" in spec and not spec.startswith("@")):
        return None
    if "@npm:" in spec:  # alias@npm:real@1
        spec = spec.split("@npm:", 1)[1]
    at = spec.find("@", 1)
    return spec[:at] if at > 0 else spec


def pip_name(spec):
    if "://" in spec or spec.startswith((".", "/", "~", "@")) or spec.endswith((".whl", ".tar.gz", ".zip")):
        return None
    m = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", spec)
    return m.group(0) if m else None


def packages_from_command(command):
    """[(eco, name)] for every explicit package an install command would add, in order, without duplicates."""
    found = []
    for seg in segments(command):
        while seg and (seg[0] in WRAPPERS or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", seg[0]) or
                       (seg[0].startswith("-") and len(seg) > 1)):
            seg = seg[1:]  # VAR=1, sudo, env and their flags
        if not seg:
            continue
        tool = os.path.basename(seg[0])
        rest = seg[1:]
        if re.match(r"^python[0-9.]*$", tool) and rest[:2] == ["-m", "pip"]:
            tool, rest = "pip", rest[2:]
        if tool == "uv" and rest[:1] == ["pip"]:
            tool, rest = "pip", rest[1:]
        if tool in NPM_TOOLS:
            eco, subs, values, parse = "npm", NPM_TOOLS[tool], NPM_VALUE_FLAGS | (
                {"-w", "--workspace"} if tool == "npm" else set()), npm_name
        elif tool in ("pip", "pip3") or re.match(r"^pip3\.\d+$", tool):
            eco, subs, values, parse = "pypi", {"install"}, PIP_VALUE_FLAGS, pip_name
        elif tool in ("uv", "poetry"):
            eco, subs, values, parse = "pypi", {"add"}, PIP_VALUE_FLAGS, pip_name
        else:
            continue
        # first non-flag word is the subcommand (shortcut: global flags that take a value are not skipped)
        i = 0
        while i < len(rest) and rest[i].startswith("-"):
            i += 1
        if i >= len(rest) or rest[i] not in subs:
            continue
        args, skip = rest[i + 1:], False
        for tok in args:
            if skip:
                skip = False
                continue
            if tok.startswith("-"):
                skip = tok in values  # "--flag=value" carries its own value
                continue
            name = parse(tok)
            if name and (eco, name) not in found:
                found.append((eco, name))
    return found


def load_vet():
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(os.path.dirname(here), "scripts"))
    import vet
    return vet


def reason_text(results, skipped):
    parts = []
    for r in results:
        if r["verdict"] == "OK":
            continue
        why = "; ".join("%s: %s" % (s["id"], s["message"]) for s in r["signals"] if s["severity"] in ("medium", "high"))
        parts.append("%s:%s %s (%s)" % (r["ecosystem"], r["name"], r["verdict"], why))
    text = "package-vetter: " + " | ".join(parts)
    if any(not r["checked"] for r in results):
        text += " | Registry unreachable for some packages: typosquat check only."
    if skipped:
        text += " | %d more package(s) not vetted." % skipped
    return text + " Approve only if you meant this exact package."


def run_hook(stdin, stdout, stderr, vet_all=None):
    try:
        raw = stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict) or data.get("tool_name") != "Bash":
            return 0
        command = (data.get("tool_input") or {}).get("command")
        if not isinstance(command, str) or not PREFILTER.search(command):
            return 0
        pkgs = packages_from_command(command)
        if not pkgs:
            return 0
        vet = load_vet()
        pkgs = [p for p in pkgs if vet.valid_name(*p)]
        if not pkgs:
            return 0
        results = (vet_all or vet.vet_all)(pkgs[:MAX_PACKAGES], timeout=HOOK_TIMEOUT)
        if all(r["verdict"] == "OK" for r in results):
            if any(not r["checked"] for r in results):
                stderr.write("package-vetter: registry unreachable, typosquat check only: nothing found\n")
            return 0
        stdout.write(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "ask",
            "permissionDecisionReason": reason_text(results, max(0, len(pkgs) - MAX_PACKAGES))}}) + "\n")
    except Exception as exc:  # never break the agent because of the vetter itself
        stderr.write("package-vetter: internal error, command allowed: %s: %s\n" % (type(exc).__name__, exc))
    return 0


if __name__ == "__main__":
    sys.exit(run_hook(sys.stdin, sys.stdout, sys.stderr))
