# Design directions

Eight starting points. Each one is a set of decisions, not a theme to paste in. Pick the one that fits the product and its audience, then change at least one thing so it becomes yours.

- **Fonts:** every family listed is on Google Fonts. Each name was checked against `fonts.googleapis.com/css2?family=<name>` (HTTP 200) in December 2026.
- **Contrast:** every ratio was computed with `contrast_ratio()` in `scripts/default_look_check.py`, which uses the WCAG 2.2 relative-luminance formula. AA needs 4.5:1 for body text, and 3:1 for large text (24px, or 18.66px bold) and for UI parts such as borders and focus rings.
- **Slugs:** the slug in each heading is the value for `--direction`.
- **Status:** the directions are opinion. Only the contrast numbers are measured.

## 1. Editorial / print (`editorial`)

**Use for:** long reads, journals, publishers, research tools, thoughtful B2B. It suits readers who stay.

- **Type:** Instrument Serif for display, Public Sans for text. Alternative: Newsreader with Libre Franklin. Body text 18px on a 1.25 scale (18 / 22 / 28 / 35 / 44 / 55). Headlines tight at 1.05 line-height, body at 1.6, measure about 65ch.

| role | hex | pair | ratio |
|---|---|---|---|
| paper | `#f7f3ea` | ink on paper | 15.71 |
| ink | `#1b1a17` | muted on paper | 6.48 |
| muted | `#5c574d` | accent on paper | 5.41 |
| rule | `#d9d2c3` | paper on accent | 5.41 |
| accent | `#b4371f` | rule on paper (decorative only) | 1.36 |

- **Layout:** a 12-column grid. Use a lead story over two narrow columns, a numbered list with hairline rules, pull quotes that break into the margin, and drop caps on long pieces.
- **Radius and depth:** 0 to 2px, no shadows. Separate things with 1px rules.
- **Motion:** almost none. Underline links on hover. Fade sections in for 150ms at most.
- **Signature detail:** small caps with letter-spacing for section labels, and a hairline rule above every heading.

## 2. Brutalist / utilitarian (`brutalist`)

**Use for:** developer tools, indie products, archives, anything that wants to look honest and fast.

- **Type:** Archivo Black for display, Space Mono for text. Alternative: Familjen Grotesk with JetBrains Mono. Headlines huge (64 to 120px), body 16px mono.

| role | hex | pair | ratio |
|---|---|---|---|
| paper | `#ffffff` | ink on paper | 21.00 |
| ink | `#000000` | muted on paper | 10.86 |
| muted | `#3d3d3d` | ink on accent | 6.31 |
| accent | `#ff4d00` | accent on paper (large text and borders only) | 3.33 |

- **Layout:** visible structure. Use tables with full borders, stacked rows and raw metadata beside headlines. Let one element break the grid on purpose.
- **Radius and depth:** 0 radius, 2px black borders, hard offset shadows (`4px 4px 0 #000`) instead of blur.
- **Motion:** instant state changes. A button press shifts 2px down and right, with no easing curves.
- **Signature detail:** bracketed labels like `[01]` and `[NEW]`, and the accent used as a full-width bar.

## 3. Soft / organic (`organic`)

**Use for:** wellness, food, craft, sustainability, community products. It suits calm audiences who are sceptical of tech.

- **Type:** Young Serif for display, Hanken Grotesk for text. Alternative: Fraunces with Work Sans. Body 17px, generous line-height (1.65).

| role | hex | pair | ratio |
|---|---|---|---|
| paper | `#f4efe6` | ink on paper | 12.14 |
| ink | `#22301f` | muted on paper | 5.76 |
| muted | `#56604f` | accent on paper | 5.49 |
| accent | `#2f6b4f` | paper on accent | 5.49 |

- **Layout:** staggered blocks of different widths, images that overlap a soft background shape, and asymmetric margins.
- **Radius and depth:** large but varied. Give buttons a pill shape, images 24px on one corner only, and cards none. Use tinted fills, no blur.
- **Motion:** slow and soft, 300 to 400ms ease-out. Elements rise 8px on scroll. Turn all of it off under `prefers-reduced-motion`.
- **Signature detail:** a subtle paper-grain texture (an SVG noise filter at 4% opacity) and hand-drawn underlines on key words.

## 4. Retro terminal (`terminal`)

**Use for:** CLIs, infra and security products, hacker events, games with a computer theme.

- **Type:** VT323 for display, IBM Plex Mono for text. Alternative: Martian Mono with IBM Plex Sans for long paragraphs. Display at 40 to 72px. VT323 is a bitmap face, so keep it big.

| role | hex | pair | ratio |
|---|---|---|---|
| screen | `#0b0f0c` | ink on screen | 16.24 |
| ink | `#c8f7d0` | muted on screen | 7.64 |
| muted | `#7fae88` | accent on screen | 14.37 |
| accent | `#33ff66` | screen on accent | 14.37 |
| border | `#1f3a26` | border on screen (decorative only) | 1.55 |

- **Layout:** a character grid. Use key/value rows, command logs, `$ prompt` lines and box-drawing dividers.
- **Radius and depth:** 0. Use 1px phosphor borders, and a faint scanline overlay if anything.
- **Motion:** a typewriter reveal for the headline only and a blinking cursor. Under reduced motion, show the full text and a steady cursor.
- **Signature detail:** the primary action written as a command (`> start trial`) with a blinking block cursor.

## 5. Luxury / minimal (`luxury`)

**Use for:** fashion, hospitality, architecture, premium physical products.

- **Type:** Cormorant Garamond for display, Manrope for text. Alternative: Bodoni Moda with Epilogue. Display set light and large. Labels small, uppercase, with 0.2em tracking.

| role | hex | pair | ratio |
|---|---|---|---|
| paper | `#faf8f5` | ink on paper | 17.74 |
| ink | `#14110f` | muted on paper | 6.61 |
| muted | `#5f5850` | accent on paper | 4.71 |
| accent | `#8a6a3b` | paper on accent | 4.71 |

- **Layout:** one idea per screen, wide margins (10 to 15vw), long scroll, full-bleed photography and very few words.
- **Radius and depth:** 0 radius, no shadows, thin keylines.
- **Motion:** slow crossfades (600ms) and gentle image scale on hover (1.03). Nothing bounces.
- **Signature detail:** an oversized serif numeral or initial as a section marker, and extreme whitespace.

## 6. Playful / toy (`playful`)

**Use for:** kids' and family products, casual games, consumer apps that should feel fun.

- **Type:** Fredoka for display, Rubik for text. Alternative: Unbounded with Outfit. Big, chunky headings and a 16 to 18px body.

| role | hex | pair | ratio |
|---|---|---|---|
| paper | `#fff8ec` | ink on paper | 15.62 |
| ink | `#1f1a3d` | muted on paper | 7.88 |
| muted | `#4f4a6b` | ink on accent | 5.40 |
| accent | `#ff5a5f` | accent on paper | 2.89 (fill only, never text or a lone border) |

- **Layout:** a bento grid with tiles of different sizes, a slightly rotated sticker badge and a headline that overlaps an illustration.
- **Radius and depth:** chunky radius on buttons (12 to 20px), sharp on photos. Use 2px ink outlines and flat offset shadows.
- **Motion:** springy and quick. Buttons squash on press, and icons wiggle once on hover. Under reduced motion, change colour only.
- **Signature detail:** custom thick-stroke SVG icons in ink with an accent fill. Never emoji as the icon set.

## 7. Swiss / grid (`swiss`)

**Use for:** design studios, cultural institutions, data journalism, conferences.

- **Type:** Schibsted Grotesk for display, Libre Franklin for text. Alternative: Darker Grotesque with Chivo Mono for captions. Strong size contrast, for example a 96px headline over 16px text.

| role | hex | pair | ratio |
|---|---|---|---|
| paper | `#ffffff` | ink on paper | 18.88 |
| ink | `#111111` | muted on paper | 7.46 |
| muted | `#555555` | accent on paper | 4.90 |
| accent | `#e3001b` | paper on accent | 4.90 |

- **Layout:** an asymmetric 12-column grid. Text flush left and ragged right, a caption column, and a strong baseline grid. Let the whitespace be uneven on purpose.
- **Radius and depth:** 0, no shadows. One block of solid accent per screen.
- **Motion:** none, or hard cuts between states.
- **Signature detail:** oversized numbers and arrows set in the typeface, with no pictograms.

## 8. Instrument panel (`instrument`)

**Use for:** dashboards, trading, monitoring, ops tools, and anyone who looks at the screen all day.

- **Type:** IBM Plex Sans for display and UI, IBM Plex Mono for text and numbers. Use tabular figures. Alternative: Atkinson Hyperlegible with Recursive. Base size 14px with a tight 4-step scale (12 / 14 / 16 / 20).

| role | hex | pair | ratio |
|---|---|---|---|
| panel | `#14171c` | ink on panel | 14.63 |
| ink | `#e6e8eb` | muted on panel | 7.03 |
| muted | `#9aa3ad` | accent on panel | 9.80 |
| accent | `#ffb000` | panel on accent | 9.80 |
| grid | `#2a2f37` | grid on panel (decorative only) | 1.33 |

- **Layout:** no hero. Open on the data. The key number goes top-left, with dense tables, sparklines inline with the numbers and a filter sidebar.
- **Radius and depth:** 2 to 4px. Layer greys for depth, with no blur and no glow.
- **Motion:** value changes flash the accent for 400ms. No decorative animation, and none at all under reduced motion.
- **Signature detail:** amber used only for "needs attention", so the colour means something.

## Making it yours

- Swap one font in the pairing, or keep both and change the scale ratio.
- Move the accent hue by 10 to 20 degrees, then check the ratio again with the script's `contrast_ratio()`.
- Choose one signature detail of your own: a texture, a layout break or a typographic move. Use it in no more than three places.
