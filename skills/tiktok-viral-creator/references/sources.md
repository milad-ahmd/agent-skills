# Sources

What `scripts/check_tiktok.py` relies on. Add a row here before adding a finding.

| Rule | Source and what it says |
|---|---|
| 190 words per minute | Measured on 2026-12-08 on auto-captions of 10 public YouTube videos: 157-228 wpm, median about 196 (see youtube-script-writer's sources). No TikTok sample was measured. `--wpm` changes it; time a real read of the creator's last video to get theirs |
| `slow-hook`: first sentence said in 2.5 seconds | This skill's hook lab (section 2: the first 1–2 seconds), plus half a second of grace so the skill's own 7-word example hook passes. Heuristic: 7 words at 190 wpm, not measured retention data |
| `slow-open`: "hey guys", "welcome back", "follow for more" in the first 10 seconds | This skill's own style rule (open on the hook, not a greeting). The phrase list and the 10-second window are heuristics |
| `shot-overrun`: spoken words fit the shot | Arithmetic on the shot's stated time and the chosen pace. Real delivery and edits vary |
| `too-long`: runtime vs target | The target the script states ("Length 15–45s", upper bound used) or `--seconds`. This skill's target, not a TikTok limit |
| `text-too-long`: 3 words per second of on-screen text | Heuristic reading speed, chosen to leave time to watch the picture too. Not a TikTok rule |
| `caption-too-long`: 150 characters | This skill's rule (section 4, post package). TikTok allows longer captions; the short caption is a style choice, not a platform limit |
| `hashtag-count`: 3–5 hashtags | This skill's rule (section 4: niche + topic + broad, no #fyp spam). Not a TikTok limit |
