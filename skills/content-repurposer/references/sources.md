# Sources

What `scripts/check_posts.py` relies on. Add a row here before adding a finding. "Unverified" means no official page for the number is cited in this repo yet: confirm it in the platform's own composer, which shows a live counter, before trusting a borderline result.

| Rule | Limit | Source and what it says |
|---|---|---|
| X post length | 280 | Unverified. X's widely documented per-post limit for accounts without a paid plan; no official X page is cited in this repo |
| X character weights | URL 23, emoji 2, non-Latin 2 | Unverified. X's open-source twitter-text library (v3 config): code points 0-4351, 8192-8205, 8208-8223 and 8242-8247 weigh 1, all others 2; every URL counts 23; an emoji sequence counts 2. Default-emoji characters below U+10000 are the `Emoji_Presentation` ranges of https://www.unicode.org/Public/16.0.0/ucd/emoji/emoji-data.txt |
| LinkedIn post length | 3,000 | https://www.linkedin.com/help/lms/answer/a426534: 3,000 characters maximum. That page is about single image ad intro text, not organic posts; the organic post limit is believed to be the same but is unverified |
| Instagram caption, clip caption | 2,200 | Unverified. Instagram's long-standing caption limit. Clips go to Shorts, Reels and TikTok; the Instagram limit is used as the strictest commonly cited one. TikTok's own caption limit is not checked |
| Clip title (YouTube Shorts) | 100 | https://support.google.com/youtube/answer/57407: titles have a limit of 100 characters. Only checked when a clip has a `Title:` label |
| Instagram hashtags | 5 | instagram-growth-manager's rule (3-5 relevant hashtags). Instagram's own hard cap is unverified (long given as 30; lower caps have been reported) |
| LinkedIn hashtags | exactly 3 | This skill's spec ("3 hashtags") |
| Thread 6-10 posts, link not in the hook, link in the last post | | This skill's spec |
| Carousel 8-10 slides | | This skill's spec |
| 3 subject lines, newsletter body 200-400 words | | This skill's spec ("Subject line ×3", "about 300 words"); the 200-400 window is this script's heuristic |
| Subject line 50, preview text 90 | 50, 90 | email-campaign-writer's style rule. Heuristics, not email client limits |
| 5 quotes of 20 words or fewer, 3-5 clips | | This skill's spec |
| Clip end after start | | The `mm:ss–mm:ss` source timestamp format in this skill's spec |

## Not in the script

Pinterest, Threads, Facebook, the blog article and the schedule are listed as "Not checked". No official limit for them is cited in this repo.
