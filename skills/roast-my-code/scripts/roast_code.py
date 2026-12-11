#!/usr/bin/env python3
"""Roast a file, folder or function with real code metrics, then name the worst function (the Hall of Shame).
Stdlib only, offline, read-only: it reads source files and never runs, imports or changes them.

Usage: python3 roast_code.py [PATH] [--function NAME] [--exclude GLOB ...] [--top 10]
                             [--json | --md] [--svg card.svg [--square] [--theme dark|light] [--no-credit] [--show-names]]
  PATH            file or directory (default: current directory)
  --function NAME roast only functions with this name (`name` or `Class.name`)
  --exclude GLOB  skip paths or names matching GLOB (repeatable), e.g. 'src/generated/*'
  --top N         worst functions listed in the text and markdown report (default 10)
  --json / --md   machine-readable JSON, or a markdown report, on stdout
  --svg FILE      also write a shareable 1200x630 card (--square: 1080x1080). The card shows numbers only;
                  function and file names appear only with --show-names. Code text never appears on it.
  --no-credit     leave the "made with agent-skills" line off the card

Per function: length in lines, cyclomatic complexity, max nesting depth, parameter count, return count.
  Python is parsed with `ast` and counted exactly by the rule in COMPLEXITY_RULE. JS/TS, Java, C#, Go, PHP, Kotlin
  and Swift use a brace-and-keyword counter; Ruby a def/end counter. Those are labelled heuristic in the output.
Per file: length, longest line, magic numbers, commented-out code, TODO/FIXME/HACK/XXX, naming crimes, long boolean
  chains, nested ternaries, god file (over GOD_FILE_LINES lines), `any` in TypeScript, swallowed exceptions,
  debug leftovers, string literals repeated 4+ times. Every threshold is a heuristic (references/sources.md).
Score: 100 minus capped penalties from SCORE_RULES, normalised per function share or per 1000 code lines,
  plus a fixed cost per huge function: 10 each over 600 lines or complexity 100 (max 30), 5 each over 300
  lines or complexity 50 (max 20). A function counts in one tier only.
Hall of Shame: the function with the highest SHAME_WEIGHTS composite.

Exit codes: 0 roasted · 1 the SVG could not be written · 2 path missing, no source files, or --function not found
"""
from __future__ import annotations

import argparse
import ast
import bisect
import fnmatch
import io
import json
import os
import re
import sys
import tokenize
from collections import Counter
from xml.sax.saxutils import escape

LANGS = {"py": "python", "js": "js", "jsx": "js", "mjs": "js", "cjs": "js", "ts": "ts", "tsx": "ts",
         "java": "java", "cs": "csharp", "go": "go", "php": "php", "rb": "ruby", "kt": "kotlin", "kts": "kotlin",
         "swift": "swift"}
SKIP_DIRS = {"node_modules", "vendor", "third_party", "third-party", "dist", "build", "target", "out", "coverage",
             "venv", "env", "__pycache__", "bower_components", "Pods", "site-packages", "migrations", "bin", "obj",
             "fixtures", "__fixtures__", "testdata", "__snapshots__", "generated", "__generated__"}
GENERATED = ["*.min.js", "*.min.mjs", "*.d.ts", "*_pb2.py", "*_pb2_grpc.py", "*.pb.go", "*.generated.*",
             "*.g.cs", "*.Designer.cs", "*_generated.go"]
MAX_BYTES = 1000000

# Thresholds: all heuristics, see references/sources.md. McCabe's 10 is the one with a published origin.
LIMITS = {"complexity": 10, "lines": 50, "nesting": 4, "params": 5}
GOD_FILE_LINES = 1000
BOOL_CHAIN = 4          # boolean operators in one condition (5+ conditions)
DUP_STRING_TIMES = 4
DUP_STRING_MIN = 4      # characters; shorter literals ("id", "a") are not counted
LONG_LINE = 160
ALLOWED_NUMBERS = {"0", "1", "2", "100", "0.0", "1.0"}   # -1 is unary minus on 1, so it is allowed too

COMPLEXITY_RULE = ("1 + one per if/elif, conditional expression, for, while, except clause, comprehension `for` "
                   "and `if`, non-wildcard match case, and one per extra operand of and/or. Nested def/class "
                   "bodies are their own functions and not counted; lambdas count toward their enclosing function.")
SHAME_WEIGHTS = {"complexity": 2.0, "lines": 0.25, "nesting": 4.0, "params": 1.5, "returns": 0.5}
# key: (what is measured, rate unit, points per unit, cap)
SCORE_RULES = {
    # offenders: a fixed cost per huge function, so the worst ones pull the score; each counts in one tier only
    "huge_functions": ("functions over 600 lines or complexity over 100", "offender", (600, 100), 30, 10),
    "big_functions": ("functions over 300 lines or complexity over 50 (not huge)", "offender", (300, 50), 20, 5),
    "complex_functions": ("functions with complexity > %d" % LIMITS["complexity"], "pct", 1.0, 30),
    "long_functions": ("functions over %d lines" % LIMITS["lines"], "pct", 0.5, 15),
    "deep_functions": ("functions nested deeper than %d" % LIMITS["nesting"], "pct", 0.5, 10),
    "wide_functions": ("functions with more than %d parameters" % LIMITS["params"], "pct", 0.3, 5),
    "god_files": ("files over %d lines" % GOD_FILE_LINES, "pct_files", 1.0, 8),
    "magic_numbers": ("magic numbers", "kloc", 0.15, 8),
    "commented_code": ("commented-out code lines", "kloc", 0.5, 6),
    "todos": ("TODO/FIXME/HACK/XXX", "kloc", 0.5, 4),
    "naming": ("naming crimes", "kloc", 0.3, 8),
    "boolean_chains": ("long boolean chains", "kloc", 2.0, 4),
    "nested_ternaries": ("nested ternaries", "kloc", 2.0, 4),
    "swallowed": ("swallowed exceptions", "kloc", 2.0, 6),
    "debug": ("debug leftovers", "kloc", 0.5, 5),
    "ts_any": ("`any` in TypeScript", "kloc", 0.5, 5),
    "dup_strings": ("string literals repeated %d+ times" % DUP_STRING_TIMES, "kloc", 0.5, 4),
}
SMELLS = ["magic_numbers", "commented_code", "todos", "naming", "boolean_chains", "nested_ternaries",
          "swallowed", "debug", "ts_any", "dup_strings"]
VERDICTS = [(90, "Clean enough to frame. The roast had to work hard."),
            (75, "Solid code with a few skeletons in the closet."),
            (55, "It works. Nobody is sure why, and nobody wants to touch it."),
            (35, "Held together by if-statements and good intentions."),
            (0, "This code has been through things.")]
# Roast templates, keyed by metric: {n} is the real number, {what} the function ("your worst function" on cards).
ROASTS = {
    "lines": ["{What} is {n} lines long. That is not a function, it is a short story with a return statement.",
              "{What} runs {n} lines. Scrolling through it counts as cardio.",
              "{n} lines in one function. Somewhere in there, three smaller functions are asking to leave."],
    "complexity": ["{What} has a cyclomatic complexity of {n}. McCabe suggested 10; this one treated 10 as a warm-up.",
                   "Complexity {n}: {n} independent paths through {what}, and a test for each would be a novel.",
                   "{What} scores {n} on cyclomatic complexity. The control-flow graph looks like a subway map."],
    "nesting": ["{n} levels of nesting in {what}. The innermost line has never seen daylight.",
                "Nesting depth {n}. The indentation in {what} needs its own zip code."],
    "params": ["One function takes {n} parameters. That is not a signature, it is a form to fill in.",
               "{n} parameters in one call. Somebody has to remember the order, every time."],
    "magic_numbers": ["{n} magic numbers without a name. Each one is a riddle for the next reader.",
                      "{n} unexplained numbers sit in the code. A named constant costs one line."],
    "commented_code": ["{n} lines of commented-out code, kept just in case. Git already remembers them.",
                       "{n} lines of code live in comments, neither running nor deleted."],
    "todos": ["{n} TODOs. The roadmap lives in the comments now.",
              "{n} TODO, FIXME or HACK notes. Future you has a long day ahead."],
    "naming": ["{n} naming crimes. A good name is the cheapest documentation there is.",
               "{n} names that say nothing. The reader has to run the code in their head to find out."],
    "boolean_chains": ["{n} conditions chain 5 or more boolean checks. That is a truth table hiding in an if.",
                       "{n} boolean chains of 5+ checks. Give the condition a name and it reads itself."],
    "nested_ternaries": ["{n} nested ternaries. Readable to the compiler, at least.",
                         "{n} ternaries inside ternaries. An if-statement would like a word."],
    "swallowed": ["{n} catch-alls swallow errors whole. Bugs go in, silence comes out.",
                  "{n} exceptions are caught and ignored. The bug reports will be very quiet."],
    "debug": ["{n} debug prints left behind. The debugging session ended; the logging did not.",
              "{n} print or console.log leftovers. The console has seen things."],
    "ts_any": ["`any` appears {n} times. Here TypeScript is JavaScript wearing a tie.",
               "{n} uses of `any`. The type checker has been asked to look away {n} times."],
    "dup_strings": ["{n} string literals are pasted 4+ times each. A constant would say it once.",
                    "{n} strings repeat 4 or more times. One typo away from a bug that hides well."],
    "god_files": ["{n} files over 1,000 lines. Opening one counts as a commitment.",
                  "{n} god files over 1,000 lines. Each one is a whole module that forgot to split."],
    "longest_line": ["The longest line is {n} characters. It needs its own horizontal scroll bar.",
                     "One line runs {n} characters. Word wrap gave up."],
}
# metric -> threshold where a roast line becomes worth saying; badness = value / threshold
ROAST_AT = {"lines": LIMITS["lines"], "complexity": LIMITS["complexity"], "nesting": LIMITS["nesting"],
            "params": LIMITS["params"], "magic_numbers": 10, "commented_code": 5, "todos": 5, "naming": 5,
            "boolean_chains": 1, "nested_ternaries": 1, "swallowed": 1, "debug": 3, "ts_any": 3,
            "dup_strings": 3, "god_files": 1, "longest_line": LONG_LINE}

BAD_NAMES = {"data", "tmp", "temp", "foo", "bar", "baz", "stuff", "thing", "things", "obj", "val"}
BAD_NUMBERED = re.compile(r"^(data|tmp|temp|foo|bar|baz|stuff|thing|obj|val|res|result|item|var|x|str)\d+$")
HUNGARIAN = re.compile(r"^(?:(?:str|int|lng|dbl|flt|bln|bool|arr|lst|obj|sz)[A-Z]\w*|m_[a-zA-Z]\w*)$")
ALLCAPS = re.compile(r"^[A-Z][A-Z0-9_]+$")
TODO_RX = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b")
TEST_RX = re.compile(r"(^|/)(tests?|__tests__|specs?)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$"
                     r"|(Test|Tests|Spec)\.(java|kt|cs|swift)$")   # tests compare against literal expectations


def name_crime(name):
    if BAD_NUMBERED.match(name) or name in BAD_NAMES:
        return "meaningless name"
    if HUNGARIAN.match(name):
        return "Hungarian notation"
    return None


# ---------------------------------------------------------------- Python (exact, via ast)
class PyFunc:
    def __init__(self, node):
        self.cc, self.depth, self.returns = 1, 0, 0
        self.visit(node, 0)

    def visit(self, node, depth):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            d = depth
            if isinstance(child, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try)
                          + tuple(getattr(ast, n) for n in ("TryStar", "Match") if hasattr(ast, n))):
                is_elif = isinstance(child, ast.If) and isinstance(node, ast.If) and node.orelse == [child]
                d = depth if is_elif else depth + 1
                self.depth = max(self.depth, d)
            if isinstance(child, (ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler)):
                self.cc += 1
            elif isinstance(child, ast.BoolOp):
                self.cc += len(child.values) - 1
            elif isinstance(child, ast.comprehension):
                self.cc += 1 + len(child.ifs)
            elif hasattr(ast, "match_case") and isinstance(child, ast.match_case):
                p = child.pattern
                wildcard = isinstance(p, ast.MatchAs) and p.pattern is None and child.guard is None
                self.cc += 0 if wildcard else 1
            elif isinstance(child, ast.Return):
                self.returns += 1
            self.visit(child, d)


def py_params(fn, in_class):
    a = fn.args
    names = [x.arg for x in getattr(a, "posonlyargs", []) + a.args + a.kwonlyargs]
    names += [x.arg for x in (a.vararg, a.kwarg) if x]
    if in_class and names and names[0] in ("self", "cls"):
        names = names[1:]
    return len(names)


def bool_ops(node):
    return len(node.values) - 1 + sum(bool_ops(v) for v in node.values if isinstance(v, ast.BoolOp))


def analyze_python(text):
    tree = ast.parse(text)
    funcs, smells = [], {k: [] for k in SMELLS}
    parents = {}
    for p in ast.walk(tree):
        for c in ast.iter_child_nodes(p):
            parents[c] = p

    def walk_defs(body, prefix, in_class):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                m = PyFunc(node)
                funcs.append({"name": prefix + node.name, "line": node.lineno,
                              "lines": node.end_lineno - node.lineno + 1, "complexity": m.cc, "nesting": m.depth,
                              "params": py_params(node, in_class), "returns": m.returns, "method": "ast"})
                walk_defs(node.body, prefix + node.name + ".", False)
            elif isinstance(node, ast.ClassDef):
                walk_defs(node.body, prefix + node.name + ".", True)
            elif isinstance(node, ast.stmt) or isinstance(node, ast.ExceptHandler):
                walk_defs(list(ast.iter_child_nodes(node)), prefix, in_class)   # defs inside if/try/with
    walk_defs(tree.body, "", False)

    named = set()        # numbers that are given a name: ALLCAPS assignments and Enum bodies
    loop_names = set()   # Name nodes that are loop or comprehension targets
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if all(isinstance(t, ast.Name) and ALLCAPS.match(t.id) for t in targets):
                named.update(id(n) for n in ast.walk(node))
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.keyword)) and node.value is not None:
            v = node.value.operand if isinstance(node.value, ast.UnaryOp) else node.value
            named.add(id(v))   # `timeout = 30` and f(retries=3) give the number a name
        if isinstance(node, ast.arguments):
            named.update(id(d.operand if isinstance(d, ast.UnaryOp) else d)
                         for d in node.defaults + [k for k in node.kw_defaults if k])
        if isinstance(node, ast.ClassDef) and any(
                re.search(r"(Enum|Flag)$", getattr(b, "id", getattr(b, "attr", ""))) for b in node.bases):
            named.update(id(n) for n in ast.walk(node))
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            loop_names.update(id(n) for n in ast.walk(node.target))
    main_guard = re.search(r"^if __name__ == ['\"]__main__['\"]", text, re.M) is not None
    seen_names = set()

    def in_function(node):
        p = parents.get(node)
        while p is not None:
            if isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                return True
            p = parents.get(p)
        return False

    def crime(name, line, why):
        if (name, why) not in seen_names:
            seen_names.add((name, why))
            smells["naming"].append({"line": line, "detail": "%s: %s" % (why, name)})

    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and type(node.value) in (int, float) and id(node) not in named:
            if repr(node.value) not in ALLOWED_NUMBERS:
                smells["magic_numbers"].append({"line": node.lineno, "detail": repr(node.value)})
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            if len(node.id) == 1 and node.id != "_" and id(node) not in loop_names:
                crime(node.id, node.lineno, "single-letter name")
            elif ALLCAPS.match(node.id) and in_function(node):
                crime(node.id, node.lineno, "ALLCAPS local that is not a constant")
            elif name_crime(node.id):
                crime(node.id, node.lineno, name_crime(node.id))
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and ALLCAPS.match(node.target.id):
            crime(node.target.id, node.lineno, "ALLCAPS name that changes")
        elif isinstance(node, ast.arg) and not isinstance(parents.get(parents.get(node)), ast.Lambda):
            if len(node.arg) == 1 and node.arg != "_":
                crime(node.arg, node.lineno, "single-letter parameter")
            elif name_crime(node.arg):
                crime(node.arg, node.lineno, name_crime(node.arg))
        elif isinstance(node, ast.BoolOp) and not isinstance(parents.get(node), ast.BoolOp):
            if bool_ops(node) >= BOOL_CHAIN:
                smells["boolean_chains"].append({"line": node.lineno, "detail": "%d operators" % bool_ops(node)})
        elif isinstance(node, ast.IfExp) and not isinstance(parents.get(node), ast.IfExp):
            if any(isinstance(n, ast.IfExp) for n in ast.walk(node) if n is not node):
                smells["nested_ternaries"].append({"line": node.lineno, "detail": "conditional expression"})
        elif isinstance(node, ast.ExceptHandler):
            catch_all = node.type is None or getattr(node.type, "id", "") in ("Exception", "BaseException")
            empty = all(isinstance(s, (ast.Pass, ast.Continue)) or
                        (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)) for s in node.body)
            if node.type is None:
                smells["swallowed"].append({"line": node.lineno, "detail": "bare except"})
            elif catch_all and empty:
                smells["swallowed"].append({"line": node.lineno, "detail": "catch-all that does nothing"})
        elif isinstance(node, ast.Call):
            f = node.func
            fname = f.id if isinstance(f, ast.Name) else (f.attr if isinstance(f, ast.Attribute) else "")
            if fname == "breakpoint" or (fname == "set_trace" and getattr(f.value, "id", "") in ("pdb", "ipdb")):
                smells["debug"].append({"line": node.lineno, "detail": fname + "()"})
            elif fname == "print" and isinstance(f, ast.Name) and not main_guard \
                    and not any(k.arg == "file" for k in node.keywords):
                smells["debug"].append({"line": node.lineno, "detail": "print()"})

    comments, strings, code_lines = [], [], set()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            inline = bool(tok.line[:tok.start[1]].strip())   # a comment after code explains it; not dead code
            comments.append((tok.start[0], tok.string[1:].strip(), inline))
        elif tok.type == tokenize.STRING:
            code_lines.update(range(tok.start[0], tok.end[0] + 1))
            try:
                v = ast.literal_eval(tok.string)
            except (ValueError, SyntaxError):
                continue
            if isinstance(v, str):
                strings.append((tok.start[0], v))
        elif tok.type not in (tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER):
            code_lines.add(tok.start[0])
    return funcs, smells, comments, strings, len(code_lines)


def py_comment_is_code(c):
    if not c or c.startswith(("!", "type:", "noqa", "pragma", "-*-", "shortcut:")) or "://" in c:
        return False
    src = c + ("\n    pass" if c.endswith(":") else "")
    try:
        mod = ast.parse(src)
    except (SyntaxError, ValueError):
        return False
    if not mod.body:
        return False
    s = mod.body[0]
    if isinstance(s, ast.Expr):
        # "---- section ----" is unary minus, "js / ts" a division, "Python (ast)" a call: prose, not code
        return isinstance(s.value, (ast.Await, ast.Yield)) or (
            isinstance(s.value, ast.Call) and re.search(r"[\w\]]\(", c) is not None)
    if isinstance(s, ast.AnnAssign) and s.value is None:
        return False   # "Note: something" parses as an annotation
    return True


# ---------------------------------------------------------------- other languages (heuristic)
STYLE = {"python": "hash", "ruby": "hash", "php": "both"}
COMMENT_RX = {"slash": r"/\*[\s\S]*?\*/|//[^\n]*", "hash": r"#[^\n]*", "both": r"/\*[\s\S]*?\*/|//[^\n]*|#(?!\[)[^\n]*"}
STRING_RX = r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\''
BACKTICK = {"js", "ts", "go"}
CONTROL = set("if else for foreach while do switch try catch finally when guard select using lock unsafe fixed "
              "synchronized checked unchecked case default elseif defer repeat".split())
KEYWORDS = CONTROL | set("return new function fun func def throw delete typeof sizeof await yield super this in of "
                         "not and or is as await import export".split())
TYPE_RX = re.compile(r"^(?:[\w@]+\s+)*?(class|interface|struct|enum|record|object|trait|impl|namespace|module|"
                     r"extension|protocol|package|companion)\b")
ATTR_RX = re.compile(r"^(?:\s*(?:@[\w.]+(?:\([^()]*\))?|#?\[[^\]]*\]))+\s*")
ARROW_RX = re.compile(r"^(?:[\w$]+\s+)*([A-Za-z_$][\w$]*)\s*(?::\s*[^=]+?)?\s*=\s*(?:async\s+)?"
                      r"(?P<fn>function\b\s*\*?\s*[\w$]*\s*)?\(")
GO_RX = re.compile(r"^func\s*(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*\(")
GENERIC_RX = re.compile(r"^(?:[\w$<>\[\],.?*&:\\]+\s+)*?(?:function\s+|fun\s+|func\s+)?&?(?:<[^()]*>\s*)?"
                        r"([A-Za-z_$][\w$]*)\s*(?:<[^()]*>)?\s*\(")
DEBUG_RX = {"js": r"\bconsole\.(?:log|debug|trace|dir)\s*\(|\bdebugger\b", "ts": None,
            "java": r"\bSystem\.(?:out|err)\.print(?:ln|f)?\s*\(|\.printStackTrace\s*\(\s*\)",
            "csharp": r"\bConsole\.Write(?:Line)?\s*\(|\bDebug\.Write(?:Line)?\s*\(",
            "go": r"\bfmt\.Print(?:ln|f)?\s*\(", "php": r"\b(?:var_dump|print_r|dd|dump)\s*\(",
            "ruby": r"^\s*(?:puts|pp?)\b|\bbinding\.pry\b|\bbyebug\b",
            "kotlin": r"\bprintln\s*\(", "swift": r"\b(?:print|debugPrint|dump)\s*\("}
DEBUG_RX["ts"] = DEBUG_RX["js"]
ENTRYPOINT_RX = {"java": r"\bstatic\s+void\s+main\s*\(", "csharp": r"\bstatic\s+(?:async\s+)?[\w<>]+\s+Main\s*\(",
                 "go": r"^package\s+main\b", "kotlin": r"\bfun\s+main\s*\("}
SWALLOW_RX = r"\bcatch\s*(?:\([^)]*\))?\s*\{\s*\}|\bif\s+err\s*!=\s*nil\s*\{\s*\}|\brescue\s+nil\b"
DECL_RX = re.compile(r"\b(?:const|let|var|val|auto)\s+\$?([A-Za-z_]\w*)|\$([A-Za-z_]\w*)\s*=(?![=>])|"
                     r"\b(?:int|long|short|double|float|decimal|bool|boolean|char|string|String|object|Object)"
                     r"\s+([A-Za-z_]\w*)\s*[=;]|(?<![\w.])([A-Za-z_]\w*)\s*:=")
NUM_RX = re.compile(r"(?<![\w.$])(0[xX][0-9a-fA-F_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)[fFdDlLmMuU]*(?![\w.])")
NAMED_NUMBER_LINE = re.compile(r"\b(?:const|final|readonly|static\s+readonly|define|iota)\b|"
                               r"\b[A-Z][A-Z0-9_]+\s*[:=]|^\s*(?:import|package|using|#)")
NAMED_BY = re.compile(r"[A-Za-z_$\]'\"]\s*(?::|=>|=)\s*-?$")
CODEISH = re.compile(r";\s*$|^[{}]\s*[)\]};,]*$|^(?:if|for|while|return|const|let|var|import|function|public|"
                     r"private|protected|val|func|fun|def|throw|await|else)\b.*[;{})\]]\s*$|"
                     r"^[\w.$\[\]]+\s*[-+*/]?=\s*[^=].*[;)\]}\w'\"]\s*$|^(?:await\s+)?[\w.$]+\(.*\)\s*;?\s*$")


class Scan:
    """Source text with comments and string contents blanked out (newlines and positions kept)."""

    def __init__(self, text, lang):
        style = STYLE.get(lang, "slash")
        parts = [COMMENT_RX[style], STRING_RX] + ([r"`(?:\\.|[^`\\])*`"] if lang in BACKTICK else [])
        rx = re.compile("(?P<c>%s)|(?P<s>%s)" % (parts[0], "|".join(parts[1:])))
        self.starts = [0] + [m.end() for m in re.finditer("\n", text)]
        self.comments, self.strings, out, last = [], [], [], 0
        for m in rx.finditer(text):
            out.append(text[last:m.start()])
            s, line = m.group(), self.line(m.start())
            if m.lastgroup == "c":
                doc = s.startswith(("/**", "///"))
                inline = bool(text[self.starts[line - 1]:m.start()].strip())   # after code on the same line
                for i, row in enumerate(s.split("\n")):
                    body = re.sub(r"^\s*(?:/\*+|//+|#|\*+(?!/))\s?", "", row)
                    body = re.sub(r"\*+/\s*$", "", body).strip()
                    self.comments.append((line + i, body, doc or (inline and i == 0)))
                out.append(re.sub(r"[^\n]", " ", s))
            else:
                q = 3 if s.startswith('"""') else 1
                self.strings.append((line, s[q:-q]))
                out.append(s[:q] + re.sub(r"[^\n]", " ", s[q:-q]) + s[-q:])
            last = m.end()
        out.append(text[last:])
        self.code = "".join(out)

    def line(self, pos):
        return bisect.bisect_right(self.starts, pos)


def match_paren(s, i):
    """Index of the ')' matching '(' at s[i], or -1."""
    depth = 0
    for j in range(i, len(s)):
        if s[j] == "(":
            depth += 1
        elif s[j] == ")":
            depth -= 1
            if depth == 0:
                return j
    return -1


def count_params(p):
    depth, n, cur = 0, 0, ""
    for ch in p:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            n += bool(cur.strip())
            cur = ""
        else:
            cur += ch
    return n + bool(cur.strip())


def classify(head):
    """('fn', name, params) / ('ctl',) / ('type',) / None for the statement text just before a '{'."""
    h = ATTR_RX.sub("", " ".join(head.split()))
    h = re.sub(r"^\}\s*", "", h)
    if not h:
        return None
    first = re.match(r"[\w$]+", h)
    if first and first.group() in CONTROL:
        return ("ctl",)
    if h.endswith("=>") and "(" not in h:
        return None
    m = ARROW_RX.match(h)
    if m and m.group(1) not in KEYWORDS:
        close = match_paren(h, m.end() - 1)
        if close > 0 and (m.group("fn") or h[close + 1:].strip().endswith("=>")):
            tail = h[close + 1:].strip()
            if ";" not in tail:
                return ("fn", m.group(1), h[m.end():close])
    t = TYPE_RX.match(h)
    if t and "(" not in h[:t.start(1)]:
        return ("type",)
    m = GO_RX.match(h) or GENERIC_RX.match(h)
    if not m or m.group(1) in KEYWORDS:
        return None
    close = match_paren(h, m.end() - 1)
    if close < 0:
        return None
    tail = h[close + 1:].strip()
    angle = tail.count("<") - len(re.findall(r"[^=\-]>", " " + tail))
    if ";" in tail or re.search(r"(?<![=!<>])=(?![=>])|&&|\|\|", tail) or angle > 0 or len(tail) > 200 or \
            (tail.startswith((".", "+", "?", "-")) and not tail.startswith("->")):
        return None   # an open < means this brace is an object type inside a return type, not the body
    return ("fn", m.group(1), h[m.end():close])


TYPE_BRACE_AFTER = re.compile(r"\s*(?:=>|[>|&\[?])")


def head_start(code, pos, opener_of):
    """Position of the ; { } that ends the previous statement. Skips the ; inside for (...;...;...), braces
    inside parentheses ({ a }: Props, opts = {}) and object types in a return type: Promise<{ ok: boolean }>."""
    depth, i = 0, pos - 1
    while i >= 0:
        c = code[i]
        if c == "}" and depth == 0 and i in opener_of and TYPE_BRACE_AFTER.match(code, i + 1):
            i = opener_of[i] - 1
            continue
        if c == ")":
            depth += 1
        elif c == "(":
            depth -= 1
            if depth < 0:
                return i   # inside an open call: foo(() => {  is a callback, not a named function
        elif c in ";{}" and depth == 0:
            return i
        i -= 1
    return -1


def brace_functions(sc):
    """Functions in a brace language: [(name, head line, end line, params, body start, body end, nesting)]."""
    code = sc.code
    pairs, stack = {}, []
    for i, ch in enumerate(code):
        if ch == "{":
            stack.append(i)
        elif ch == "}":
            if not stack:
                return None
            pairs[stack.pop()] = i
    if stack:
        return None   # unbalanced braces: a mis-stripped string or regex; trusting them would invent functions
    opener_of = {v: k for k, v in pairs.items()}
    funcs, frames = [], []   # frames: [kind, ctl depth from the enclosing function, function index]
    opens = sorted(pairs)
    events = sorted([(i, "{") for i in opens] + [(pairs[i], "}") for i in opens])
    for pos, ch in events:
        if ch == "}":
            frames.pop()
            continue
        start = head_start(code, pos, opener_of)
        head_text = code[start + 1:pos]
        rows = [r for r in head_text.split("\n") if r.strip()]
        kind = None
        for k in range(1, min(len(rows), 60) + 1):
            kind = classify(" ".join(rows[-k:]))
            if kind:
                head_line = sc.line(start + 1 + head_text.rfind(rows[-k]))
                break
        parent = frames[-1] if frames else None
        if kind and kind[0] == "fn":
            funcs.append({"name": kind[1], "line": head_line, "end": sc.line(pairs[pos]),
                          "params": count_params(kind[2]), "body": (pos, pairs[pos]), "nesting": 0})
            frames.append(["fn", 0, len(funcs) - 1])
        else:
            ctl = bool(kind) and kind[0] == "ctl"
            rel = (parent[1] if parent else 0) + ctl
            fi = parent[2] if parent and kind != ("type",) else None
            if ctl and fi is not None:
                funcs[fi]["nesting"] = max(funcs[fi]["nesting"], rel)
            frames.append(["ctl" if ctl else "blk", rel, fi])
    return funcs


CC_RX = re.compile(r"\b(?:if|for|foreach|while|case|catch|guard|elsif|unless|until|when|rescue)\b|&&|\|\||\s\?\s")


def finish_brace_funcs(funcs, code):
    out = []
    for f in funcs:
        a, b = f["body"]
        inner = sorted(g["body"] for g in funcs if g is not f and a < g["body"][0] and g["body"][1] <= b)
        parts, cur = [], a
        for s, e in inner:
            if s >= cur:
                parts.append(code[cur:s])
                cur = e + 1
        parts.append(code[cur:b + 1])
        body = "".join(parts)
        out.append({"name": f["name"], "line": f["line"], "lines": f["end"] - f["line"] + 1,
                    "complexity": 1 + len(CC_RX.findall(body)), "nesting": f["nesting"], "params": f["params"],
                    "returns": len(re.findall(r"\breturn\b", body)), "method": "heuristic"})
    return out


RUBY_OPEN = re.compile(r"^(?:def|class|module|if|unless|while|until|case|begin|for)\b|=\s*(?:if|unless|case|begin)\b"
                       r"|\bdo\s*(?:\|[^|]*\|)?\s*$")
RUBY_CTL = re.compile(r"^(?:if|unless|while|until|case|begin|for)\b|=\s*(?:if|unless|case|begin)\b")


def ruby_functions(sc):
    lines = sc.code.split("\n")
    out = []
    for i, row in enumerate(lines):
        m = re.match(r"^\s*def\s+((?:self\.)?[\w]+[?!=]?)\s*(?:\(([^)]*)\)|([^\n;=]*))?\s*$", row)
        if not m:
            continue
        depth, ctl, deepest, body = 1, [], 0, []
        for j in range(i + 1, len(lines)):
            s = lines[j].strip()
            body.append(lines[j])
            if re.match(r"end\b", s):
                depth -= 1
                if ctl and ctl[-1] == depth:
                    ctl.pop()
                if depth == 0:
                    text = "\n".join(body)
                    out.append({"name": m.group(1), "line": i + 1, "lines": j - i + 1,
                                "complexity": 1 + len(CC_RX.findall(text)) + len(re.findall(r"\b(?:and|or)\b", text)),
                                "nesting": deepest, "params": count_params(m.group(2) or m.group(3) or ""),
                                "returns": len(re.findall(r"\breturn\b", text)), "method": "heuristic"})
                    break
            if RUBY_OPEN.search(s) and not re.search(r"\bend\s*$", s):
                if RUBY_CTL.search(s):
                    ctl.append(depth)
                    deepest = max(deepest, len(ctl))
                depth += 1
    return out


def generic_smells(sc, lang, text):
    smells = {k: [] for k in SMELLS}
    code = sc.code
    rows = code.split("\n")
    enum_lines = set()
    for m in re.finditer(r"\benum\b[^{;]*\{", code):
        close = code.find("}", m.end())
        enum_lines.update(range(sc.line(m.start()), sc.line(close if close > 0 else m.end()) + 1))
    for i, row in enumerate(rows, 1):
        if i in enum_lines or NAMED_NUMBER_LINE.search(row):
            continue
        for m in NUM_RX.finditer(row):
            v = m.group(1).replace("_", "")
            pre = row[:m.start()]
            if v in ALLOWED_NUMBERS or ("?" not in pre and NAMED_BY.search(pre)):
                continue   # `$code = 204;`, `amount: 4900`, `'id' => 5`, `timeout = 30`: the number has a name
            smells["magic_numbers"].append({"line": i, "detail": v})
    seen = set()
    for i, row in enumerate(rows, 1):
        loop = re.search(r"\b(?:for|foreach|range|catch)\b", row)
        for m in DECL_RX.finditer(row):
            name = next(g for g in m.groups() if g)
            why = None
            if len(name) == 1 and name != "_" and not loop:
                why = "single-letter name"
            elif ALLCAPS.match(name) and name != "GLOBALS" and re.search(r"\b(?:let|var)\s+\$?" + name + r"\b|\$" + name, row):
                why = "ALLCAPS name that is not a constant"
            elif not ALLCAPS.match(name):
                why = name_crime(name)
            if why and (name, why) not in seen:
                seen.add((name, why))
                smells["naming"].append({"line": i, "detail": "%s: %s" % (why, name)})
    for m in re.finditer(r"[^;{}]+", code):
        seg = m.group()
        ops = len(re.findall(r"&&|\|\|", seg)) + (len(re.findall(r"\b(?:and|or)\b", seg)) if lang in ("ruby", "php") else 0)
        if ops >= BOOL_CHAIN:
            smells["boolean_chains"].append({"line": sc.line(m.start() + len(seg) - len(seg.lstrip())),
                                             "detail": "%d operators" % ops})
        if len(re.findall(r"\s\?\s", seg)) >= 2 and seg.count(":") >= 2:
            smells["nested_ternaries"].append({"line": sc.line(m.start() + len(seg) - len(seg.lstrip())),
                                               "detail": "ternary inside ternary"})
    if lang == "ts":
        for m in re.finditer(r"(?::\s*|\bas\s+|<\s*|,\s*|\|\s*)any\b(?![\w$])", code):
            smells["ts_any"].append({"line": sc.line(m.start()), "detail": "any"})
    for m in re.finditer(SWALLOW_RX, code):
        smells["swallowed"].append({"line": sc.line(m.start()), "detail": "empty catch"})
    if DEBUG_RX.get(lang) and not (ENTRYPOINT_RX.get(lang) and re.search(ENTRYPOINT_RX[lang], code, re.M)):
        for m in re.finditer(DEBUG_RX[lang], code, re.M):
            smells["debug"].append({"line": sc.line(m.start()), "detail": m.group().strip().rstrip("(").strip()})
    code_lines = sum(1 for r in rows if r.strip())
    return smells, code_lines


# ---------------------------------------------------------------- shared per-file pass
def comment_smells(comments, lang, smells):
    run = []

    def flush():
        if run:
            smells["commented_code"].append({"line": run[0], "detail": "%d line(s)" % len(run), "lines": len(run)})
            run.clear()
    last = -2
    for line, body, doc in comments:
        if TODO_RX.search(body):
            smells["todos"].append({"line": line, "detail": TODO_RX.search(body).group()})
        is_code = (not doc and bool(body) and "://" not in body and
                   (py_comment_is_code(body) if lang == "python" else bool(CODEISH.search(body))))
        if is_code:
            if line != last + 1:
                flush()
            run.append(line)
            last = line
        elif line == last + 1 and not body:
            last = line
        else:
            flush()
            last = -2
    flush()


def dup_strings(strings, text_rows, smells):
    counts, first = Counter(), {}
    for line, s in strings:
        s = s.strip()
        row = text_rows[line - 1].lstrip() if line - 1 < len(text_rows) else ""
        if len(s) < DUP_STRING_MIN or re.fullmatch(r"[\w.\-:/]+", s) or re.match(r"(import|from|require|using|package|#include)\b", row):
            continue
        counts[s] += 1
        first.setdefault(s, line)
    for s, n in counts.most_common():
        if n >= DUP_STRING_TIMES:
            smells["dup_strings"].append({"line": first[s], "detail": "%r x%d" % (s[:30], n), "times": n})


def analyze_file(rel, text, lang):
    rows = text.split("\n")
    note = None
    funcs, smells, comments, strings, code_lines = [], None, [], [], 0
    if lang == "python":
        try:
            funcs, smells, comments, strings, code_lines = analyze_python(text)
        except (SyntaxError, ValueError, RecursionError, tokenize.TokenError, IndentationError) as e:
            note = "%s: Python did not parse (%s); file smells only, no functions" % (rel, type(e).__name__)
            funcs, smells = [], None
    if smells is None:
        sc = Scan(text, lang)
        smells, code_lines = generic_smells(sc, lang, text)
        comments, strings = sc.comments, sc.strings
        if lang == "ruby":
            funcs = ruby_functions(sc)
        elif lang != "python":
            raw = brace_functions(sc)
            if raw is None:
                note = "%s: braces do not balance after stripping strings and comments; functions skipped" % rel
                raw = []
            funcs = finish_brace_funcs(raw, sc.code)
    if TEST_RX.search(rel):
        smells["magic_numbers"] = []
    comment_smells(comments, lang, smells)
    dup_strings(strings, rows, smells)
    for f in funcs:
        f["file"] = rel
        f["shame"] = round(sum(w * f[k] for k, w in SHAME_WEIGHTS.items()), 2)
    longest = max(range(len(rows)), key=lambda i: len(rows[i])) if rows else 0
    return {"path": rel, "lang": lang, "lines": len(rows) - (rows[-1] == ""), "code_lines": code_lines,
            "longest_line": {"line": longest + 1, "chars": len(rows[longest]) if rows else 0},
            "god_file": len(rows) - (rows[-1] == "") > GOD_FILE_LINES, "functions": funcs, "smells": smells, "note": note}


# ---------------------------------------------------------------- collect, score, roast
def collect(root, excludes):
    def skipped(rel, name):
        return any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(name, g) for g in list(excludes) + GENERATED)

    def lang_of(name):
        return LANGS.get(name.rsplit(".", 1)[-1].lower()) if "." in name else None

    paths = []
    if os.path.isfile(root):
        if lang_of(root):
            paths.append((os.path.basename(root), root))
    else:
        for d, dirs, files in os.walk(root):
            dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in SKIP_DIRS
                             and not x.endswith(".egg-info")
                             and not skipped(os.path.relpath(os.path.join(d, x), root).replace(os.sep, "/"), x))
            for f in sorted(files):
                rel = os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")
                if lang_of(f) and not skipped(rel, f):
                    paths.append((rel, os.path.join(d, f)))
    out = []
    for rel, full in paths:
        try:
            if os.path.getsize(full) > MAX_BYTES:
                continue
            with open(full, "rb") as fh:
                data = fh.read()
        except OSError:
            continue
        if b"\0" in data[:8000]:
            continue
        text = data.decode("utf-8", "replace").replace("\r\n", "\n")
        if len(text) / (text.count("\n") + 1) > 300:   # minified or a data blob
            continue
        out.append((rel, text, lang_of(rel)))
    return out


def roast_line(metric, n, what):
    bank = ROASTS[metric]
    t = bank[n % len(bank)]
    return t.format(n="{:,}".format(n), what=what, What=what[0].upper() + what[1:])


def score(files, funcs):
    # shortcut: rates use at least 1000 lines, so one tiny file is not scored as if it were a huge codebase
    nf, kloc = max(1, len(funcs)), max(1.0, sum(f["code_lines"] for f in files) / 1000.0)
    counts = {"complex_functions": sum(f["complexity"] > LIMITS["complexity"] for f in funcs),
              "long_functions": sum(f["lines"] > LIMITS["lines"] for f in funcs),
              "deep_functions": sum(f["nesting"] > LIMITS["nesting"] for f in funcs),
              "wide_functions": sum(f["params"] > LIMITS["params"] for f in funcs),
              "god_files": sum(f["god_file"] for f in files)}
    for k in SMELLS:
        counts[k] = sum(sum(s.get("lines", 1) for s in f["smells"][k]) for f in files)
    penalties, offenders, tiered = {}, [], set()
    for k, (_, unit, per, cap, *each) in SCORE_RULES.items():
        if unit == "offender":
            hits = [f for f in funcs if id(f) not in tiered and (f["lines"] > per[0] or f["complexity"] > per[1])]
            tiered.update(id(f) for f in hits)
            counts[k] = len(hits)
            penalties[k] = float(min(cap, each[0] * len(hits)))
            offenders += [dict(f, tier=k, cost=each[0]) for f in sorted(hits, key=lambda f: -f["shame"])]
            continue
        rate = (100.0 * counts[k] / nf if unit == "pct" else
                100.0 * counts[k] / max(1, len(files)) if unit == "pct_files" else counts[k] / kloc)
        penalties[k] = round(min(cap, rate * per), 1)
    total = max(0, min(100, int(round(100 - sum(penalties.values())))))
    return total, counts, penalties, offenders


def roast(root, excludes=(), function=None):
    sources = collect(root, excludes)
    files = [analyze_file(rel, text, lang) for rel, text, lang in sources]
    if function:
        def hit(f):
            return f["name"] == function or f["name"].split(".")[-1] == function
        files = [dict(f, functions=[g for g in f["functions"] if hit(g)]) for f in files
                 if any(hit(g) for g in f["functions"])]
    funcs = [g for f in files for g in f["functions"]]
    total, counts, penalties, offenders = score(files, funcs)
    worst = max(funcs, key=lambda f: (f["shame"], f["lines"]), default=None)
    widest = max(funcs, key=lambda f: f["params"], default=None)
    values = {"god_files": counts["god_files"],
              "longest_line": max((f["longest_line"]["chars"] for f in files), default=0)}
    values.update({k: counts[k] for k in SMELLS})
    if worst:
        values.update(lines=worst["lines"], complexity=worst["complexity"], nesting=worst["nesting"])
    if widest:
        values["params"] = widest["params"]
    # the worst function's own numbers first (by how far over the limit), then smells by points they cost
    fn_keys = ("lines", "complexity", "nesting", "params")
    cand = sorted(((values[k] / float(ROAST_AT[k]), k, values[k]) for k in fn_keys
                   if k in values and values[k] >= ROAST_AT[k]), reverse=True)[:3]
    cand += sorted(((penalties.get(k, 0), values[k], k) for k in values
                    if k not in fn_keys and values[k] >= ROAST_AT[k]), reverse=True)
    cand = [(c[1], c[2]) if c[1] in fn_keys else (c[2], c[1]) for c in cand]
    roasts = []
    for k, v in cand[:5]:
        named = worst and k in ("lines", "complexity", "nesting")
        roasts.append({"metric": k, "value": v,
                       "text": roast_line(k, v, "`%s`" % worst["name"] if named else "your worst function"),
                       "card": roast_line(k, v, "your worst function")})
    langs = Counter(f["lang"] for f in files)
    heuristic = sorted({f["lang"] for f in files if f["lang"] != "python"} |
                       {"python (unparsed)" for f in files if f["lang"] == "python" and f["note"]})
    return {"root": os.path.basename(os.path.abspath(root)) or root, "files": len(files),
            "languages": dict(sorted(langs.items())), "code_lines": sum(f["code_lines"] for f in files),
            "functions": len(funcs), "score": total, "verdict": next(v for s, v in VERDICTS if total >= s),
            "score_formula": "score = min(100, max(0, 100 - sum of capped penalties)); " + "; ".join(
                ("%s: %d per function over %d lines or complexity %d, cap %d" % (k, r[4], per[0], per[1], cap))
                if u == "offender" else
                "%s: %s per %s, cap %d" % (k, per, {"pct": "% of functions", "pct_files": "% of files",
                                                    "kloc": "1000 code lines"}[u], cap)
                for k, r in SCORE_RULES.items() for (_, u, per, cap) in [r[:4]]),
            "offenders": [{k: o[k] for k in ("name", "file", "line", "lines", "complexity", "tier", "cost")}
                          for o in offenders],
            "counts": counts, "penalties": penalties, "hall_of_shame": worst,
            "shame_formula": "shame = " + " + ".join("%s x %s" % (w, k) for k, w in SHAME_WEIGHTS.items()),
            "worst_functions": sorted(funcs, key=lambda f: (-f["shame"], f["file"], f["line"])),
            "roasts": roasts, "complexity_rule": COMPLEXITY_RULE, "heuristic_languages": heuristic,
            "file_reports": files, "notes": [f["note"] for f in files if f["note"]]}


# ---------------------------------------------------------------- output
def fn_row(f):
    return "%s  %s:%d  lines %d, complexity %d, nesting %d, params %d, returns %d%s" % (
        f["name"], f["file"], f["line"], f["lines"], f["complexity"], f["nesting"], f["params"], f["returns"],
        "" if f["method"] == "ast" else " (heuristic)")


def examples(data, kind, n=3):
    hits = [(f["path"], s) for f in data["file_reports"] for s in f["smells"][kind]]
    return ", ".join("%s:%d" % (p, s["line"]) for p, s in hits[:n])


def report(data, top=10):
    out = ["ROAST MY CODE: %d file(s) (%s), %s code lines, %d function(s)" % (
        data["files"], ", ".join("%s %d" % kv for kv in data["languages"].items()),
        "{:,}".format(data["code_lines"]), data["functions"]),
        "SCORE: %d/100  %s" % (data["score"], data["verdict"]),
        "  penalties: " + ", ".join("%s -%s" % (k, v) for k, v in data["penalties"].items() if v)]
    for o in data["offenders"][:5]:
        out.append("  offender -%d: %s  %s:%d  %d lines, complexity %d" % (o["cost"], o["name"], o["file"], o["line"],
                                                                       o["lines"], o["complexity"]))
    if len(data["offenders"]) > 5:
        out.append("  ... and %d more offender(s), see --json" % (len(data["offenders"]) - 5))
    out.append("")
    w = data["hall_of_shame"]
    if w:
        out += ["HALL OF SHAME: " + fn_row(w), "  " + data["shame_formula"] + " = %s" % w["shame"], ""]
    out.append("ROAST")
    out += ["  - " + r["text"] for r in data["roasts"]] or ["  Nothing crossed a threshold. Annoyingly tidy."]
    out += ["", "WORST FUNCTIONS (top %d)" % top]
    out += ["  %d. %s" % (i + 1, fn_row(f)) for i, f in enumerate(data["worst_functions"][:top])] or ["  none found"]
    out += ["", "FILE SMELLS"]
    for k in SMELLS + ["god_files"]:
        if data["counts"][k]:
            ex = examples(data, k) if k != "god_files" else ", ".join(
                f["path"] for f in data["file_reports"] if f["god_file"])[:200]
            out.append("  %-17s %5d   e.g. %s" % (k, data["counts"][k], ex))
    lf = max(data["file_reports"], key=lambda f: f["longest_line"]["chars"], default=None)
    if lf:
        out.append("  %-17s %5d   %s:%d" % ("longest_line", lf["longest_line"]["chars"], lf["path"],
                                         lf["longest_line"]["line"]))
    out += ["", "Thresholds are heuristics (references/sources.md). Complexity: Python via ast (%s)"
            % data["complexity_rule"]]
    if data["heuristic_languages"]:
        out.append("Heuristic counters used for: " + ", ".join(data["heuristic_languages"]))
    out += ["Note: " + n for n in data["notes"]]
    return "\n".join(out) + "\n"


def markdown(data, top=10):
    w = data["hall_of_shame"]
    out = ["# Roast my code: %d/100" % data["score"], "", "> %s" % data["verdict"], "",
           "%d files, %s code lines, %d functions (%s)." % (data["files"], "{:,}".format(data["code_lines"]),
                                                          data["functions"], ", ".join(data["languages"])), ""]
    if w:
        out += ["## Hall of Shame", "", "`%s` in `%s:%d`: %d lines, complexity %d, nesting %d, %d params, %d returns"
                % (w["name"], w["file"], w["line"], w["lines"], w["complexity"], w["nesting"], w["params"],
                   w["returns"]), ""]
    out += ["## Roast", ""] + ["- " + r["text"] for r in data["roasts"]] + ["", "## Worst functions", "",
                                                                         "| # | Function | Where | Lines | Complexity | Nesting | Params |",
                                                                         "|---:|---|---|---:|---:|---:|---:|"]
    out += ["| %d | `%s` | `%s:%d` | %d | %d | %d | %d |" % (i + 1, f["name"], f["file"], f["line"], f["lines"],
                                                           f["complexity"], f["nesting"], f["params"])
            for i, f in enumerate(data["worst_functions"][:top])]
    out += ["", "## Penalties", "", "| Rule | Count | Points |", "|---|---:|---:|"]
    out += ["| %s | %d | -%s |" % (SCORE_RULES[k][0], data["counts"][k], v) for k, v in data["penalties"].items() if v]
    out += ["", "Thresholds are heuristics; non-Python complexity is a keyword count."]
    return "\n".join(out) + "\n"


CREDIT = "made with github.com/milad-ahmd/agent-skills"
THEMES = {"dark": dict(bg="#111318", panel="#1c1f27", fg="#f4f4f5", muted="#a1a1aa", accent="#ff5a36"),
          "light": dict(bg="#ffffff", panel="#f4f4f5", fg="#18181b", muted="#52525b", accent="#e0401f")}


def wrap(text, width, lines):
    rows, cur = [], ""
    for w in text.split():
        if cur and len(cur) + 1 + len(w) > width:
            rows.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    rows.append(cur)
    if len(rows) > lines:
        rows = rows[:lines]
        rows[-1] = rows[-1][:width - 3].rstrip() + "..."
    return [r[:width] for r in rows]


def svg_card(data, theme="dark", square=False, show_names=False, credit=True):
    """Numbers only. Function and file names only with show_names. Never code text."""
    t = THEMES[theme]
    W, H = (1080, 1080) if square else (1200, 630)
    el = ['<rect width="%d" height="%d" fill="%s"/>' % (W, H, t["bg"]),
          '<rect x="0" y="0" width="12" height="%d" fill="%s"/>' % (H, t["accent"])]

    def text(x, y, body, size, color, weight="400", anchor="start"):
        el.append('<text x="%d" y="%d" font-size="%d" font-weight="%s" fill="%s" text-anchor="%s">%s</text>'
                  % (x, y, size, weight, color, anchor, escape(body)))

    w = data["hall_of_shame"]
    text(60, 72, "ROAST MY CODE", 24, t["accent"], "700")
    text(60, 175 if not square else 200, "%d/100" % data["score"], 104 if not square else 140, t["fg"], "800")
    text(60, 225 if not square else 260, data["verdict"][:70], 26, t["accent"], "700")
    width, y, h, row = (80, 252, 82, 28) if not square else (62, 320, 96, 32)
    lines = [r["card"] for r in data["roasts"]][:3 if not square else 5]
    if not lines:
        text(60, y + 50, "Nothing crossed a threshold. Annoyingly tidy.", 30, t["fg"], "700")
    for i, line in enumerate(lines):
        el.append('<rect x="60" y="%d" width="%d" height="%d" rx="10" fill="%s"/>' % (y, W - 120, h, t["panel"]))
        text(84, y + 34 + (h - 82) // 2, "%d" % (i + 1), 30, t["accent"], "800")
        for j, part in enumerate(wrap(line, width, 2)):
            text(130, y + 34 + (h - 82) // 2 + j * row, part, 22 if not square else 23, t["fg"])
        y += h + 10
    if w:
        who = ("%s in %s" % (w["name"], os.path.basename(w["file"]))) if show_names else "your worst function"
        foot = "%s: %s lines, complexity %s" % (who, "{:,}".format(w["lines"]), "{:,}".format(w["complexity"]))
    else:
        foot = "no functions found"
    text(60, H - 56, foot[:90], 22, t["fg"], "700")
    text(60, H - 22, "%d files  ·  %s code lines  ·  %d functions" % (
        data["files"], "{:,}".format(data["code_lines"]), data["functions"]), 18, t["muted"])
    if credit:
        text(W - 40, 44, CREDIT, 16, t["muted"], anchor="end")
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
            'font-family="Inter, \'Helvetica Neue\', Arial, sans-serif">\n<title>%s</title>\n%s\n</svg>\n'
            % (W, H, W, H, escape("Roast my code: %d/100" % data["score"]), "\n".join(el)))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter,
                                epilog="Exit codes: 0 roasted, 1 SVG could not be written, 2 no source files")
    p.add_argument("path", nargs="?", default=".")
    p.add_argument("--function")
    p.add_argument("--exclude", action="append", default=[])
    p.add_argument("--top", type=int, default=10)
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--md", action="store_true")
    p.add_argument("--svg")
    p.add_argument("--square", action="store_true", help="1080x1080 card instead of 1200x630")
    p.add_argument("--theme", choices=sorted(THEMES), default="dark")
    p.add_argument("--no-credit", action="store_true", help="leave the \"made with agent-skills\" line off the card")
    p.add_argument("--show-names", action="store_true", help="put function and file names on the card")
    a = p.parse_args(argv)
    if not os.path.exists(a.path):
        print("roast_code: no such file or directory: %s" % a.path, file=sys.stderr)
        return 2
    data = roast(a.path, a.exclude, a.function)
    if not data["files"]:
        if a.function:
            print("roast_code: no function named %r under %s" % (a.function, a.path), file=sys.stderr)
        else:
            print("roast_code: no source files (%s) under %s" % (", ".join(sorted(set(LANGS))), a.path),
                  file=sys.stderr)
        return 2
    if a.svg:
        try:
            with open(a.svg, "w", encoding="utf-8") as fh:
                fh.write(svg_card(data, a.theme, a.square, a.show_names, not a.no_credit))
        except OSError as e:
            print("could not write %s: %s" % (a.svg, e), file=sys.stderr)
            return 1
    if a.json:
        print(json.dumps(data, indent=2))
    else:
        sys.stdout.write(markdown(data, a.top) if a.md else report(data, a.top))
        if a.svg:
            print("\ncard written to " + a.svg)
    return 0


if __name__ == "__main__":
    sys.exit(main())
