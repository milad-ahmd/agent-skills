# Sources and thresholds

## Cyclomatic complexity

T. J. McCabe, "A Complexity Measure", IEEE Transactions on Software Engineering, vol. SE-2, no. 4, pp. 308-320, December 1976. DOI: https://doi.org/10.1109/TSE.1976.233837 (bibliographic data checked against the Crossref record on 11 December 2026). An open copy of the paper: http://www.literateprogramming.com/mccabe.pdf (read on 11 December 2026).

What the script takes from it, with quotes from that copy:

- The measure: "The cyclomatic number V(G) of a graph G with n vertices, e edges, and p connected components is v(G) = e - n + p" (Definition 1), and for structured programs "the cyclomatic complexity of a structured program equals the number of predicates plus one". The script counts decision points plus one rather than building a control-flow graph.
- Compound conditions: "In practice compound predicates such as IF "C1 AND C2" THEN are treated as contributing two to complexity", and "it has been found to be more convenient to count conditions instead of predicates". This is why each extra `and`/`or` (or `&&`/`||`) adds one.
- The limit of 10: "The particular upper bound that has been used for cyclomatic complexity is 10 which seems like a reasonable, but not magical, upper limit." The paper also allows an exception for large case statements. The script uses 10 as `LIMITS["complexity"]`, and the roast template that mentions McCabe says "suggested", not "required".

The exact Python counting rule (`COMPLEXITY_RULE` in the script, also printed in every report): 1, plus one per `if`/`elif`, conditional expression, `for`, `while`, `except` clause, comprehension `for` and comprehension `if`, non-wildcard `match` case, and one per extra operand of `and`/`or`. Nested `def`/`class` bodies are their own functions; lambdas count toward the function that contains them. `with`, `try`, `else`, `finally` and `assert` add nothing. Other tools (radon, mccabe, lizard, SonarQube) count some of these differently, so their numbers can differ by a few points on the same function.

For JS/TS, Java, C#, Go, PHP, Kotlin and Swift the script counts the keywords `if`, `for`, `foreach`, `while`, `case`, `catch`, `guard`, `when`, `elsif`, `unless`, `until`, `rescue`, plus `&&`, `||` and spaced ternaries ` ? ` in the function body (comments and strings blanked first; nested named functions are subtracted). Ruby also counts `and`/`or`. That is a heuristic: `when` counts once per `when` keyword, not per Kotlin branch; `??` and pattern matching are missed; regex literals can mislead it. Function heads are found by pattern (declarations, methods, `const f = (...) =>`, Go receivers); anonymous callbacks are not separate functions, and an object type inside a return type (`Promise<{ ok: boolean }>`) is handled only when the brace is followed by `>`, `|`, `&`, `[`, `?` or `=>`. If braces do not balance after blanking strings and comments, the file's functions are skipped and a note says so, instead of inventing a giant function.

## Heuristic thresholds (no source claims these)

Every number below is a judgement chosen for this skill, not a standard. The output labels them as heuristics.

| Setting | Value | Where |
|---|---|---|
| long function | over 50 lines | `LIMITS["lines"]` |
| deep nesting | over 4 levels of control blocks | `LIMITS["nesting"]` |
| many parameters | over 5 (`self`/`cls` not counted) | `LIMITS["params"]` |
| god file | over 1,000 lines | `GOD_FILE_LINES` |
| long boolean chain | 4+ operators in one condition | `BOOL_CHAIN` |
| duplicate string | the same literal of 4+ characters, not identifier-like, 4+ times in one file | `DUP_STRING_TIMES`, `DUP_STRING_MIN` |
| allowed numbers | 0, 1, -1, 2, 100 | `ALLOWED_NUMBERS` |
| long line roast | 160+ characters | `LONG_LINE` |
| Hall of Shame weights | 2 x complexity + 0.25 x lines + 4 x nesting + 1.5 x params + 0.5 x returns | `SHAME_WEIGHTS` |
| score | 100 minus capped penalties, per share of functions or per 1,000 code lines (at least 1,000 assumed). Functions over complexity 10 cost 1 point per percent of functions, up to 30 | `SCORE_RULES` |
| huge-function penalties | 10 points per function over 600 lines or complexity 100 (at most 30); 5 per function over 300 lines or complexity 50 (at most 20); each function in one tier only. A few huge functions are what a reader meets first, so they cost the score directly instead of being diluted by a share. The 50 and 100 are multiples of McCabe's 10 chosen for this skill, not from the paper | `SCORE_RULES` (`huge_functions`, `big_functions`) |
| roast lines | fixed templates with the real number filled in; the verdicts are a joke scale | `ROASTS`, `VERDICTS` |

Detection heuristics, also unsourced: commented-out code outside Python is a regex for code shapes (ends with `;`, starts with `if`/`return`/`const`..., a bare call); naming crimes use a fixed word list (`BAD_NAMES`) and a Hungarian-prefix pattern; debug leftovers skip files with an entry point (`__main__`, `static void main`, `package main`, `fun main`), where printing is the job.

## Not measured

Test coverage, runtime behaviour, duplication across files (`copy-paste-detector`), dependency structure (`architecture-doctor`), security (`code-vuln-hunter`). The score is a joke scale with a stated formula, not a quality measurement.
