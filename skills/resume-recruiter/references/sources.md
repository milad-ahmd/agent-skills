# Sources

What `scripts/keyword_gap.py` relies on. Add a row here before changing a rule. Every threshold below is this skill's heuristic and has not been measured.

| Rule | Basis |
|---|---|
| Terms are words and two-word phrases ranked by count in the postings | A term repeated across postings is more likely to be one recruiters filter on. Word counts measure wording, not meaning or importance; the agent reviews the list |
| Stopword list and posting-noise list | Hand-written in the script: common English function words plus words nearly every posting uses ("experience", "team", "ability"). Extend them when a run shows noise |
| No phrase across punctuation, line breaks or dropped words | Keeps phrases to words that were actually next to each other, so "design, and build" does not become "design build" |
| Plural folding (a trailing "s") | Crude: "APIs" matches "API", but "Kubernetes" is stored as "kubernete" internally (the original spelling is what is shown). Synonyms such as "k8s" are not merged |
| `buried` means only on lines under 8 words | Heuristic: a line of 8 or more words is treated as a sentence or bullet, a shorter one as a list item or heading. A keyword that appears only in a skills list is easy to filter for but shows no evidence of use |
| Live postings over memory | Posting language changes, so the skill asks the agent to search current postings and cite them, and to say so when it could not |
