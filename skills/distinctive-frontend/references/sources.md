# Sources

What is measured against a standard and what is opinion. Fetched December 2026.

## Standards (measured)

| Topic | Source | What the checker or skill uses |
|---|---|---|
| Relative luminance | WCAG 2.2, glossary "relative luminance", https://www.w3.org/TR/WCAG22/#dfn-relative-luminance | `L = 0.2126 * R + 0.7152 * G + 0.0722 * B`. Each channel is `c/12.92` when `c <= 0.04045`, else `((c+0.055)/1.055) ^ 2.4`, with `c = 8bit/255`. The spec notes that the threshold was 0.03928 before May 2021 and that the change "has no practical effect". `rel_luminance()` uses 0.04045. |
| Contrast ratio | WCAG 2.2, glossary "contrast ratio", https://www.w3.org/TR/WCAG22/#dfn-contrast-ratio | `(L1 + 0.05) / (L2 + 0.05)`, where L1 is the lighter colour. The range is 1 to 21. `contrast_ratio()` implements this and blends a translucent foreground over the background first. |
| AA text contrast | WCAG 2.2 SC 1.4.3 Contrast (Minimum), Level AA, https://www.w3.org/TR/WCAG22/#contrast-minimum | At least 4.5:1, and 3:1 for large-scale text. `low-contrast` uses these two thresholds. |
| Large-scale text | WCAG 2.2 glossary "large scale (text)", https://www.w3.org/TR/WCAG22/#dfn-large-scale | Large-scale text is "at least 18 point or 14 point bold". The checker converts this to 24px, or 18.66px bold. For Tailwind it uses `text-2xl` and up, or `text-xl` and up with `font-bold` or heavier. Semibold (600) is not counted as bold. |
| Non-text contrast | WCAG 2.2 SC 1.4.11 Non-text Contrast, Level AA, https://www.w3.org/TR/WCAG22/#non-text-contrast | UI components and graphical objects need 3:1 against adjacent colours. `directions.md` uses this for accent borders and focus rings. |
| Focus visible | WCAG 2.2 SC 2.4.7 Focus Visible, Level AA, https://www.w3.org/TR/WCAG22/#focus-visible | "Any keyboard operable user interface has a mode of operation where the keyboard focus indicator is visible." This is the reason for `no-focus-style`. The check is a heuristic: it cannot see the cascade or which element really gets focus. |
| Animation from interactions | WCAG 2.2 SC 2.3.3, Level AAA, https://www.w3.org/TR/WCAG22/#animation-from-interactions | Motion triggered by interaction "can be disabled, unless the animation is essential". SKILL.md step 5 asks for this as good practice; it is AAA, not an AA requirement. |
| Reduced motion | MDN, `prefers-reduced-motion`, https://developer.mozilla.org/en-US/docs/Web/CSS/@media/prefers-reduced-motion | The media feature detects "if a user has enabled a setting on their device to minimize the amount of non-essential motion". It has two values, `no-preference` and `reduce`, and `@media (prefers-reduced-motion)` is equivalent to `reduce`. MDN rates it Baseline "widely available" since January 2020. |
| Tailwind v3 default palette | `tailwindcss@3.4.17`, `lib/public/colors.js` (unpkg) | These are the hex values in `TW_PALETTE`. Tailwind v4 defines its defaults in OKLCH, so v4 shades differ slightly and ratios near a threshold can shift. |
| Google Fonts families | `https://fonts.googleapis.com/css2?family=<name>` | Every family named in `directions.md` returned HTTP 200. An unknown family returns 400. |

## Heuristics and opinion (not standards)

Every "generic look" rule is a judgement about what reads as a default template in 2026. None of them is an accessibility or quality standard. A page can trigger all of them and still be right for its audience. Each rule can be turned off with `--allow <rule>` when the choice is deliberate.

| Rule | Heuristic |
|---|---|
| default-font | Inter, Roboto, Arial, Helvetica, Geist and the system stack are the defaults of popular starters and UI kits. Declaring only these, or nothing, signals that nobody chose a face. Monospace families are ignored. |
| purple-gradient | An indigo, violet or purple to pink or blue gradient is the most common decorative default in generated UIs. Hue range: all stops between 195 and 345 degrees, with one between 235 and 300. |
| glass-everywhere | Backdrop blur on 4 or more elements. Full-screen modal overlays are not counted. |
| card-grid-reflex | A 3-column grid of static icon + heading + paragraph cards. Photo cards and cards over fetched data are not counted. |
| centred-hero | The first `<h1>` sits in a `text-center` block with two or more buttons, and there is no `text-left` at any breakpoint. |
| emoji-icons | Three or more emoji used as icons: an `icon:`/`emoji:` field, or an element that holds only one or two emoji. Only characters that default to emoji presentation count. Text dingbats, stars, chess pieces, card suits and flags do not. |
| rounded-everything | 60% or more of 8 or more rounded elements use a radius of 16px or more. `rounded-full` is ignored. |
| uniform-spacing | One padding, margin or gap value covers 45% or more of 30 or more uses. Values under 8px are ignored. |
| stock-copy | A list of template phrases: "unlock the power of", "seamless", "revolutionize", "elevate your", "supercharge", "next level", "cutting-edge", "game-changer", "transform/streamline/empower your", "unleash", lorem ipsum. |
| score | `SCORE` in the script: points per rule and hits for full points, 100 in total. The weights are a judgement call. |
