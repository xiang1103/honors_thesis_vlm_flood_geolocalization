# vlm_flood

Honors thesis project. Goal: **visual geolocalization of flood scenes** (given a
street-level image, recover where it was taken). The repo builds the dataset:
flood photos and videos, mostly New York State, labelled by a local VLM, plus
water-depth experiments. Human overview: `README.md`. Each folder has its own
`CLAUDE.md`; read the one for the folder you work in.

## Priorities (owner)

- **Videos (YouTube)** are the main active pipeline: weekly cron, shot scan,
  social-view shots, water depth, public release.
- **MyCoast and sources like it** are the preferred photo sources: citizen or
  agency reports with a structured API, GPS + time per record, photos taken at
  ground level. Ideas to probe: other MyCoast states, 311 flood complaints,
  spotter reports, DOT road cameras, Mapillary.
- **News crawl**: kept as a supplement. Do not extend it unless asked.
- "Street-view" means Google-Street-View-like geometry: camera at person or
  vehicle height, road surface in view, recognisable surroundings. A caption
  saying "street" describes the event, not the camera; never infer geometry
  from text.

## Working rules

- **Git**: commit finished work straight to `main` with a message saying what
  and why. Stage files by name (never `git add -A` / `.`). Never commit
  `data/` (except the tracked metadata files), `scrape_data/` or `.env`.
  **Never `git push`** (the owner pushes). Never `checkout` / `restore` /
  `reset` over uncommitted work; ask.
- **Environment**: `conda activate /home/liu47/conda_envs/newEnv_local`
  (Python 3.10). The base `python3` lacks packages. Fresh install:
  `requirements*.txt` (see README).
- **Hardware**: 10 GPUs with 96 GB each; GPUs 4 and 5 are often used by others.
  Pick GPUs by free memory at run time (`verify_video_frames.pick_free_gpu`).
  `/home/liu47` is NFS: "97% used" is misleading, ~0.5 TB is free.
- **Local VLM**: Qwen3.8-27B at `/home/liu47/models/`, ~55 GB per GPU, ~15 min
  to load. **Thinking stays OFF**: with it on, answers get truncated and parsed
  wrongly (`local_vlm/CLAUDE.md`).
- **Ask before** changing a record format, a metadata key, or anything the
  owner decided (decisions are recorded in the folder `CLAUDE.md` files).

## Data rules (owner)

- **Labels, not filters.** Every verdict is stored, "no" included; readers
  apply thresholds. Only the dedupe scripts delete rows.
- **No pixels in released data.** Store URLs, ids, timestamps and labels. News
  photos belong to agencies. The only pixels kept are the shot scan's small
  frames in `scrape_data/` (for labelling and the site).
- **Video bytes are transient.** Download one video at a time
  (`scraping/video_scraping/youtube_download.py`'s `downloaded()`: a temp dir
  removed even on error), process it, delete it. Never keep a video file.
- **Writes are atomic and merge.** JSON files: `.tmp` + fsync + `os.replace`,
  merged into existing rows, never overwritten wholesale. A failed READ of an
  existing file must raise, never fall back to empty (that once wiped the
  news corpus).
- **Every run that changes a data file regenerates its metadata** in the same
  run, from the final file. Metadata files are tracked in git; their keys are a
  format: add keys, never rename or remove without asking.

| data file | metadata | written by |
|---|---|---|
| `data/mycoast_data/mycoast.json` | `data/mycoast_meta_data.json` | `make_mycoast_metadata.py` (via `update_mycoast.sh`) |
| `data/news/news_scrape_results.json`, `verified_images_news.json` | `data/news/meta_data.json` | `news_legacy/make_metadata.py` (end of scrape / verify / dedupe) |
| `data/youtube_videos.json` | `data/youtube_videos_meta_data.json` | `make_youtube_metadata.py` (end of `youtube_scrape.py`) |
| `data/youtube_flood_videos.json` | `data/youtube_flood_videos_meta_data.json` | `export_flood_videos.py` |
| `data/youtube_social_shots.json` | `data/youtube_social_shots_meta_data.json` | `export_social_shots.py` |
| `release/<name>_<v>/videos.json` | `meta_data.json` beside it | `release/make_social_release.py` |

`gis_flood_images.json` has no metadata file yet (open work).

## Record format: static images (owner's contract)

Every photo source writes records shaped exactly like
`data/mycoast_data/mycoast.json`: a JSON list of report objects, newest
first. The website reads it, so do not rename, drop, re-type or re-nest
fields; if a source cannot fit, ask the owner. Every key is always present
(`null` / `{}` / `[]` when empty).

Report: `report_id` (int), `source_url`, `report_type`, `title`, `county`,
`place`, `state` (2 letters), `date_utc`, `local_time`, `local_time_text`,
`lat`, `lon` (required: no coordinates, no record), `in_nyc`, `nyc_basis`,
`image_count` (== len(images)), `images` (never empty), `text`,
`description`, `submitted` (form answers), `weather`, `tide_stations`,
`has_page_detail`, `api_fields` (raw API fields), `page_fetched_at`,
`scraped_at`, optional `duplicate_images`.

Image: `image_url`, `thumbnail_url`, `scaled_url`,
`record_id = sha256(source_url + "\n" + image_url)[:24]`, `image_sha256` and
`image_dhash` (set by dedupe after a successful download + decode), optional
`api_image_url`, `page_only`, `temporary_url`.

**Every image URL must display in a browser**: a direct link to the file,
permanent (no signed, staging or expiring URLs; re-check a new source days
apart), a public HTTP 200 `image/*` with no cookies, key or referrer, in
JPEG / PNG / WebP / GIF, remote https. An image without `image_sha256` is
unproven and a defect. After any scrape, dedupe must report 0 images without
a digest.

## Record format: videos (owner's contract)

Videos are kept for flood relevance; coordinates are optional. File
`data/<source>_videos.json`, a JSON list sorted by `published_utc` newest
first, same write rules. Field order: `VIDEO_FIELDS` in `youtube_scrape.py`.

`video_id`, `record_id` (`sha256(source_url)[:24]`), `source`, `source_url`,
`embed_url` (youtube-nocookie), `title`, `description`, `tags`,
`published_utc`, `recording_date`, `duration_s`, `thumbnails` (image objects
as above; only ones that decoded), `lat` / `lon` (only from the uploader's own
location, never guessed; else null), `in_ny` / `in_nyc` (true / false /
**null = unknown**, not false), `flood_text_score`, `flood_visual`,
`available`, `checked_at`, `scraped_at`. Fields removed by the owner
(channel, language, queries, raw API fields...) must not come back.

Every stored video must be playable: public, embeddable, not age-restricted.
A re-scrape never deletes a row; it sets `available: false`.

Derived video files (social-view shots, releases) are ids + timestamps +
labels; their fields are defined in the scripts that write them
(`SHOT_FIELDS` in `export_social_shots.py`, `make_social_release.py`).

## Weekly cron

One entry, Sunday 03:30 server time: `scraping/video_scraping/run_weekly.sh`,
run from `/home/liu47/vlm_flood`. Steps: scrape -> frame check -> shot scan ->
social-view labels -> depth -> deploy site. A failed step does not stop the
rest; each step's exit code is in `scrape_data/logs/youtube-weekly.log`.
Cron has no `$USER` and `PATH=/usr/bin:/bin`: test any cron step under
`env -i HOME=$HOME PATH=/usr/bin:/bin`.

## Layout

```
scraping/                  collect: api_based_scraping/ (MyCoast, GIS); video_scraping/ (YouTube)
verification/              judge and clean: video frame check, text scores, dedupe
local_vlm/                 the local VLM wrapper
flood_depth_experiments/   shots (scene_split/), VLM depth (flood_depth/), geometry depth (depth_detection/)
data_view_server.py        main site :8768, pages in data_view_web/; export_site.py + deploy_site.sh publish it
make_*_metadata.py         metadata generators (news: news_legacy/make_metadata.py)
news_legacy/               LEGACY news pipeline: crawl, street-view check, NY / country passes, review site :8765
release/                   frozen public releases
data/                      results (gitignored except metadata)
scrape_data/               caches, ledgers, logs, frames, experiment outputs (gitignored; never "tidy" it)
```
