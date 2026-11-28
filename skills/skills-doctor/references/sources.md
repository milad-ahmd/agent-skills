# Sources for the listing budget report

Checked 2026-11-28. Paraphrased; follow the links for the exact wording.

- **Skills, "Skill descriptions are cut short"**: https://code.claude.com/docs/en/skills#skill-descriptions-are-cut-short
  - The listing always contains every skill name. Over budget, descriptions are dropped starting with the least-invoked skills.
  - The budget scales at 1% of the model's context window.
  - `/doctor` estimates the listing's context cost and its biggest contributors.
  - Each entry's combined `description` + `when_to_use` is capped at 1,536 characters regardless of budget; put the key use case first.
  - Skills with `disable-model-invocation: true` keep their description out of context (invocation table on the same page).
- **Settings reference**: https://code.claude.com/docs/en/settings-reference
  - `skillListingBudgetFraction`: share of the context window for the listing; default `0.01`, a fraction above 0 and at most 1.
  - `skillListingMaxDescChars`: per-skill cap on `description` + `when_to_use` characters; default `1536`.
  - `skillOverrides`: per-skill `"on"`, `"name-only"` (listed without its description), `"user-invocable-only"` or `"off"`.
- **Environment variables**: https://code.claude.com/docs/en/env-vars
  - `SLASH_COMMAND_TOOL_CHAR_BUDGET`: overrides the budget with a fixed character count; the docs give a fallback of 8,000 characters.

What `skills_doctor.py` counts: `len(name) + len(description) + len(when_to_use)` per skill as parsed from the frontmatter, with no separators or listing formatting. The docs give no chars-per-token ratio, so the report stays in characters. It does not read settings files, so `skillOverrides` and a changed `skillListingMaxDescChars` are not applied.
