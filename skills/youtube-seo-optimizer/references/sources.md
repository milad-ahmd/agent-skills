# Sources

Every limit in `scripts/copy_limits.py`, checked against the platform's own help page in November 2026. The same script ships in ad-copy-generator, app-store-optimizer and youtube-seo-optimizer. Add a row here before adding a field to it.

| Field | Limit | Source and what it says |
|---|---|---|
| `google-ads.headline` | 30 | https://support.google.com/google-ads/answer/7684791: responsive search ad headline fields "support up to 30 characters"; 3 to 15 headlines per ad |
| `google-ads.description` | 90 | Same page: description fields "support up to 90 characters each"; 2 to 4 per ad |
| `google-ads.path` | 15 | Same page, and https://support.google.com/google-ads/answer/7046795: each of the 2 path fields takes up to 15 characters |
| Google Ads double width | counts 2 | Same page: every character in a double-width language (Korean, Japanese, Chinese) counts as two |
| `google-play.title` | 30 | https://support.google.com/googleplay/android-developer/answer/9859152: app name, 30 |
| `google-play.short-description` | 80 | Same page: short description, 80 |
| `google-play.full-description` | 4,000 | Same page: full description, 4,000; the limits apply to full-width and half-width characters alike |
| `youtube.title` | 100 | https://support.google.com/youtube/answer/57407: titles have a limit of 100 characters |
| `youtube.description` | 5,000 | Same page: descriptions have a limit of 5,000 characters |
| YouTube chapters | 0:00, 3+, 10 s | https://support.google.com/youtube/answer/9884579: the first timestamp is 00:00, at least three timestamps in ascending order, each chapter at least 10 seconds |
| `linkedin.intro` | 150 recommended, 3,000 max, 10 emoji | https://www.linkedin.com/help/lms/answer/a426534 (single image ads): up to 150 characters to avoid truncation, 3,000 maximum, up to 10 emoji |
| `linkedin.headline` | 70 recommended, 200 max | Same page |
| `linkedin.description` | 100 recommended, 300 max | Same page. LinkedIn's ads guide gives 70 for Audience Network descriptions; the help page is used because it states both numbers |
| Emoji | flagged CHECK | No page above says how emoji count. Default-emoji characters below U+10000 are the `Emoji_Presentation` ranges of https://www.unicode.org/Public/16.0.0/ucd/emoji/emoji-data.txt |

## Not in the script

The official pages for these could not be fetched when the script was written (blocked or erroring from the build machine), so their numbers are not checked. Check them in App Store Connect, Meta Ads Manager or TikTok Ads Manager, which show a live counter.

- Apple App Store: app name, subtitle, keywords, promotional text, description.
- Meta (Facebook and Instagram) ads: primary text, headline, description.
- TikTok ads: ad text.
- YouTube tags: no official page found gives a length limit.
