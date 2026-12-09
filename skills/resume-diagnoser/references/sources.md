# Sources

What `scripts/check_resume.py` relies on. Add a row here before adding a finding. None of these numbers comes from an ATS vendor: ATS products parse documents differently and most do not publish their rules. Every threshold below is this skill's heuristic and has not been measured.

| Rule | Basis |
|---|---|
| Standard headings (Experience, Education, Skills) | Common practice in resume guidance: parsers map sections by heading name, so unusual names risk content landing in the wrong field or none. Heuristic, unverified against specific products |
| Email and phone in the body | Contact details in a document header or footer are a common parsing failure in resume guidance. The script can only check that they exist somewhere in the text |
| One date format, month and year | Consistency helps both parsers and readers compute tenure; seasons and 2-digit years are easy to misread. Heuristic |
| 50% of bullets with a number | This skill's heuristic for "most bullets show a measured result". Not a measured benchmark |
| 30-word bullet limit | About two lines at common resume widths. Heuristic; `--max-bullet-words` changes it |
| First-person pronouns | Resume convention is implied first person ("Led...", not "I led..."). Style rule, not a parser rule |
| Tables, columns, images, icon characters | Common resume guidance: multi-column layouts and tables can be read out of order, and images and icon fonts carry no extractable text. The column check is a guess from runs of spaces or tabs |
| 500 words per page, 2 pages | Heuristic: a dense one-page resume holds roughly 400 to 600 words; two pages is the usual ceiling outside academia. `--max-pages` changes it, for example 1 for junior roles |
