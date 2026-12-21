# video_scraping/ -- YouTube

Collects flood videos via the YouTube Data API v3. Record format: root
`CLAUDE.md`, "Record format: videos". Measurements and the full design:
`design.md`. Shot scan, frames and depth live in `flood_depth_experiments/`.

| file | what |
|---|---|
| `youtube_scrape.py` | search -> details -> labels -> thumbnails -> `data/youtube_videos.json` (master, every video) + metadata; then calls the export |
| `video_signals.py` | flood text score, New York labels, AI-by-text; source-agnostic |
| `export_flood_videos.py` | `data/youtube_flood_videos.json`, the flood-only dataset, rebuilt in full from the master (`is_flood()`) |
| `youtube_download.py` | download ONE video to a temp dir deleted afterwards (`downloaded()`); retries, proxy fallback, block detection |
| `run_weekly.sh` | the weekly cron chain (6 steps, see below) |

```bash
python3 scraping/video_scraping/youtube_scrape.py --plan        # searches + quota cost, no API calls
python3 scraping/video_scraping/youtube_scrape.py               # routine run
python3 scraping/video_scraping/youtube_scrape.py --no-search   # re-check + relabel only, ~free
python3 scraping/video_scraping/export_flood_videos.py          # rebuild the flood file, no API
scraping/video_scraping/run_weekly.sh                           # the whole weekly chain by hand
```

## Owner's decisions

- **Keep every video, label it.** Master keeps all; the flood file is derived.
  Non-flood videos stay in the master so relabelling costs no quota.
- **Flood video = `flood_text_score >= 0.3` AND the VLM sees flooding in at
  least one of YouTube's 3 automatic frames** (`flood_visual`, written by
  `verification/verify_video_frames.py`), AND available, AND not AI by text.
  Text says a video is ABOUT a flood; only frames say flooding is VISIBLE.
- **New York is a label** (`in_ny` / `in_nyc`, null = unknown): coordinates if
  set, else place names (ambiguous ones such as Queens or Rochester need a NY
  marker), else a NY channel; `false` only on evidence of elsewhere.
- **Coordinates only from the uploader's location**, never from place names.
- **Search plan aims at New York** (event date windows, geo circles, flood
  term x NY place). Relevance order is kept: walk every page of every search
  breadth-first; when all are walked, re-walk oldest page first, forever.
  The ~500-results cap per query is accepted.
- **Runs weekly from cron on this server**, not GitHub Actions (all resume
  state is gitignored and lives here).
- **Videos are downloaded only transiently** (root rule), one at a time.
- **AI videos are dropped whole.** Text check (`ai_by_text`, title/tags,
  uploads from 2024 on) is already applied by `is_flood()`. The shot scan's
  per-video `ai_video` verdict waits in the ledger: once the whole scan is done,
  remove those videos from the flood file in one pass (not during the scan).
- Fields trimmed by the owner (channel, category, language, license, queries,
  raw API fields, text hits...) must not come back. The labels still use
  them in memory while computing.

Rejected (do not re-propose without a new reason): a date-sorted "what's new"
pass (loses relevance order); tiered re-walks; GitHub Actions; matching hard
negatives in descriptions (zeroed real flood news; title and tags only).

## Quota

10,000 units a day, reset at midnight Pacific. `search.list` costs 100 per
page, `videos.list` 1 per 50 ids, so searching is ~99% of the cost; nothing
stored costs extra. Manual runs share the quota with cron.

## Files in `scrape_data/` (never delete)

- `youtube_searches.jsonl`: every search page fetched, its ids and next-page
  token. The bookmark for the walk. Losing it costs quota, not videos.
- `youtube_frame_answers.jsonl`: the frame check's answers (resume ledger).
- `data/image_hashes.json`: thumbnail fingerprints shared with dedupe.

## Weekly chain (`run_weekly.sh`, Sunday 03:30)

1 scrape -> 2 frame check (`verification/verify_video_frames.py`) -> 3 shot
scan (`flood_depth_experiments/scene_split/run_scan.sh`) -> 4 social-view
labels (`run_social.sh`) -> 5 depth (`flood_depth/run_new.sh`) -> 6
`deploy_site.sh`. Each step has its own lock and log in `scrape_data/logs/`;
a failed step does not stop the rest. Check
`tail scrape_data/logs/youtube-weekly.log` for `exit 0` on every step.

## YouTube download blocks

YouTube sometimes refuses this server's IP (bot check, or HTTP 403 on every
stream). The scan then exits 3 and frees the GPU; under cron
(`BLOCK_WAIT_S=0`) it simply tries next week; by hand it probes every 2 h.
Blocks have lifted on their own.

- **Never add workers** to go faster: four workers caused the first block. One
  worker with a random gap between downloads is the owner's choice.
- **No account cookies** (owner declined: risks the account).
- PO-token provider is installed (`bgutil-ytdlp-pot-provider`, Deno, repo at
  `~/bgutil-ytdlp-pot-provider`); it did not lift an IP block.
- Proxy fallback: set `YTDLP_PROXY` in `.env`. Each run starts direct and
  switches to the proxy after the first refusal. Unset by default.
- yt-dlp's JavaScript runtime is the pip `deno` package (the system Node 18 is
  too old for it).

## Viewing

`python3 data_view_server.py` -> `/videos.html`: valid flood videos (scanned,
at least one flood shot, not AI). The server reads `youtube_videos.json` at
start-up: restart it after a scrape.
