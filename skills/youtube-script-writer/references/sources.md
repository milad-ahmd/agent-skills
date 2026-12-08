# Sources

What `scripts/check_script.py` relies on. Add a row here before adding a finding.

| Rule | Source and what it says |
|---|---|
| 190 words per minute | Measured on 2026-12-08: auto-captions of 10 public YouTube videos (creator-growth, tech review and tutorial searches), words divided by video length, gave 157-228 wpm, median about 196. Video length includes pauses and B-roll, so real speech is a little faster. 150 wpm, the usual figure for scripted reading, overestimated every one of them by about 25%. `--wpm` changes it; time a real read of the creator's last script to get theirs |
| Filler rate 4 per 1,000 words | Same 10 videos: "just" ran 2.6-6.9 per 1,000 words and "actually" up to 5.7, in unscripted speech. A count of 3 alone flagged 9 of 10; with the rate, 7 of 10 are still flagged, which fits speech that was not scripted. Heuristic |
| Promo code means a code read out | The same sample included a Shopify tutorial that explains promo codes; matching "promo code" alone flagged it. Only "use code X"-style reads count |
| Sponsor disclosure | FTC, "Disclosures 101 for Social Media Influencers" (https://www.ftc.gov/business-guidance/resources/disclosures-101-social-media-influencers): disclose a material connection with a brand clearly, in the video itself and not only in the description. YouTube's paid promotion policy (https://support.google.com/youtube/answer/154235) asks creators to tick the paid promotion box as well. The script only checks that some disclosure wording exists when a promo code or discount is read; it can't tell if it is clear enough |
| Slow openings, 25-word sentences, filler, 12-word Short hook | This skill's own style rules (no "Hey guys, welcome back" before value; one idea per sentence; hook in the first second). The numbers are heuristics, not measured retention data |
| Shorts 45 seconds or less | This skill's target for one-idea Shorts; YouTube allows longer Shorts. Not a platform limit |
