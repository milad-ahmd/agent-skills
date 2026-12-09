# Sources

Where each signal in `scripts/census.py` comes from, checked in December 2026. Tiers:

- **verified**: the tool's own docs or source code say it writes this.
- **observed**: seen in public commits or vendor forums, but not in official docs.
- **heuristic**: a plausible match that could not be confirmed. A wrong heuristic can only add disclosed-looking commits, so keep this list short and say so when one of them drives the number.

Add a row here before adding a signal to the script.

## Co-authored-by trailers

| Tool | What the script matches | Tier | Source |
|---|---|---|---|
| Claude Code | `<noreply@anthropic.com>` | verified | Claude Code settings reference, `attribution.commit`: the default adds `Co-Authored-By: <name> <noreply@anthropic.com>`, where the name is the model in use (for example `Claude Sonnet 5`), or `Claude` / `Claude Code` when the exact model is unknown. https://code.claude.com/docs/en/settings-reference#attribution-commit |
| Codex (OpenAI) | `<noreply@openai.com>` | verified | openai/codex source: `codex-rs/ext/git-attribution/src/world_state.rs` and `codex-rs/app-server/tests/suite/v2/git_attribution.rs` use `Co-authored-by: Codex <noreply@openai.com>`. https://github.com/openai/codex |
| Aider | `<aider@aider.chat>`, or a name like `aider (model)` at `@aider.chat` | verified | Aider docs: `--attribute-co-authored-by` appends a Co-authored-by trailer (https://aider.chat/docs/git.html). The address is in `aider/repo.py`: `Co-authored-by: aider (<model>) <aider@aider.chat>`. HISTORY.md says the trailer is now on by default. https://github.com/Aider-AI/aider |
| Aider | `<noreply@aider.chat>` | heuristic | Not found in the Aider source; kept for hand-written variants. |
| Cursor | `<cursoragent@cursor.com>` | observed | Cursor forum: agent commits get `Co-authored-by: Cursor <cursoragent@cursor.com>`, controlled by the Commit Attribution setting and `attribution.attributeCommitsToAgent` in `~/.cursor/cli-config.json`. https://forum.cursor.com/t/disable-auto-co-authored-by-cursor-on-agent-commits-or-make-it-opt-in/168258 |
| Devin | `<158243242+devin-ai-integration[bot]@users.noreply.github.com>` | observed | Public commits found with GitHub commit search carry `Co-Authored-By: Devin AI <158243242+devin-ai-integration[bot]@users.noreply.github.com>`. The account belongs to the `usacognition` GitHub App "Devin.ai Integration" (`gh api apps/devin-ai-integration`). |
| Windsurf | `<noreply@windsurf.com>`, `windsurf-bot[bot]` | heuristic | Seen in a public commit search result. Not in Windsurf docs that could be checked. |
| GitHub Copilot (editor) | `<…+Copilot@users.noreply.github.com>` | heuristic | Reports say VS Code adds a Copilot co-author trailer; the exact address was not confirmed in GitHub or VS Code docs. |
| Gemini, Amazon Q, Codeium, Jules | trailer display names `Gemini`, `Gemini CLI`, `Gemini Code Assist`, `Amazon Q`, `Amazon Q Developer`, `Codeium`, `Google Jules` (also `GitHub Copilot`, `Copilot`, `Claude Code`, `Cursor Agent`, `Devin AI`, `Codex`, `OpenAI Codex`, `Windsurf`) | heuristic | Product names, matched only as the whole trailer name. No vendor doc for a default trailer was found. Plain first names that people have (`Claude`, `Jules`, `Devin`) are never matched by name alone; they need the tool's address. |

## Bot accounts (author, committer, or co-author address)

Every login below exists as a GitHub `Bot` account (`gh api users/<login>`). The app owner comes from `gh api apps/<slug>`. Owning an app does not prove it authors commits. The tool addresses in the trailer table also count when they are the author or committer, since Cursor cloud agents, for example, commit as the agent.

| Login | Tool | App owner | Tier | Note |
|---|---|---|---|---|
| `copilot-swe-agent[bot]` | Copilot | github | observed | GitHub changelog, 2026-03-20, as summarized by web search (the page itself could not be fetched): every Copilot coding agent commit is authored by Copilot with the requesting human as co-author, and carries an `Agent-Logs-Url` trailer. https://github.blog/changelog/2026-03-20-trace-any-copilot-coding-agent-commit-to-its-session-logs. A CPython discussion shows such a commit with author `copilot-swe-agent[bot]`. https://discuss.python.org/t/cla-bot-and-ai-agents/106635 |
| `devin-ai-integration[bot]` | Devin | usacognition | observed | See the Devin trailer above. |
| `claude[bot]` | Claude | anthropics | heuristic | The Claude GitHub App. Commits authored by it are expected but not documented here. |
| `chatgpt-codex-connector[bot]` | Codex | openai | heuristic | OpenAI's Codex GitHub App. |
| `codex[bot]` | Codex | none found | heuristic | The account exists, but no GitHub App has the slug `codex`. Kept because the brief asked for it; drop it if it ever matches non-Codex commits. |
| `cursor[bot]` | Cursor | cursor | heuristic | Cursor's app; often a reviewer (Bugbot) rather than a committer. |
| `google-labs-jules[bot]` | Jules | google-labs-code | heuristic | Google Labs Jules app. |
| `gemini-code-assist[bot]` | Gemini | google | heuristic | Mostly reviews pull requests. |
| `amazon-q-developer[bot]` | Amazon Q | Amazon-Q-Developer | heuristic | Amazon Q Developer app. |

## Name and message markers

| Signal | Tool | Tier | Source |
|---|---|---|---|
| author or committer name ends in `(aider)` | Aider | verified | Aider docs: aider appends "(aider)" to the git author and committer name when it authored the change, and to the committer name when it committed your dirty changes. https://aider.chat/docs/git.html |
| subject starts with `aider: ` | Aider | verified | Aider docs: `--attribute-commit-message-author` and `--attribute-commit-message-committer` prefix the message with "aider: ". https://aider.chat/docs/git.html |
| `Claude-Session:` trailer | Claude | verified | Claude Code settings reference, `attribution.sessionUrl`: cloud and Remote Control sessions add a `Claude-Session` trailer to commits. |
| `Generated with [Claude Code]` or `Generated with Claude Code` in the message | Claude | observed | The current docs give `🤖 Generated with [Claude Code](https://claude.com/claude-code)` as the default pull request text (`attribution.pr`), not commit text. Older Claude Code versions also put it in commit messages, and squash merges copy PR text into commits, so it is common in real histories. |
| `Agent-Logs-Url:` trailer | Copilot | observed | The GitHub changelog above (search summary, page not fetched). |

## Automation bots (counted separately, never as AI)

`dependabot[bot]`, `dependabot-preview[bot]`, `renovate[bot]`, `renovate-bot`, `github-actions[bot]`, `pre-commit-ci[bot]`, `greenkeeper[bot]`, `snyk-bot`, `mergify[bot]`, `allcontributors[bot]`, `imgbot[bot]`, `semantic-release-bot`, `release-please[bot]`, and the addresses `bot@renovateapp.com` and `support@dependabot.com`. If a commit has an AI signal too, the AI signal wins.

## Method notes

- Blame is `git blame --line-porcelain -w HEAD`, as in bus-factor, so whitespace-only reformatting keeps the earlier commit. A line counts as AI-assisted when the last commit that changed it is.
- Lines whose commit is not in `git log HEAD` (for example a shallow clone's boundary) are reported as unclassified, never as human.
- Excluded files (lockfiles, vendored, minified, generated, binary) match bus-factor's list, without its docs skip.
