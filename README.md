# Flood street-view dataset (`vlm_flood`)

Honors thesis project. The long-term goal is **visual geolocalization of flood
scenes**: given a street-level image, work out where it was taken. This repo
builds the data for that. It collects flood photos and videos, labels them with
a local vision-language model (VLM), and runs experiments that estimate how
deep the water is.

Most of the data is from New York State, except the news photos, which are
worldwide.

**New here?** Read [What is in the dataset](#what-is-in-the-dataset), then
[Setup](#setup), then open the [websites](#websites) to see the data.

## Contents

- [How it fits together](#how-it-fits-together)
- [What is in the dataset](#what-is-in-the-dataset)
- [Setup](#setup)
- [Repository layout](#repository-layout)
- [Websites](#websites)
- [Pipeline 1: YouTube videos](#pipeline-1-youtube-videos)
- [Pipeline 2: MyCoast and other public APIs](#pipeline-2-mycoast-and-other-public-apis)
- [Pipeline 3: news photos](#pipeline-3-news-photos)
- [Water depth experiments](#water-depth-experiments)
- [Public release](#public-release)
- [Rules to keep](#rules-to-keep)
- [Known problems](#known-problems)
- [What to do next](#what-to-do-next)
- [Where to read more](#where-to-read-more)

## How it fits together

```
SOURCE                     COLLECT                  LABEL / CLEAN                   RESULT
YouTube                    youtube_scrape.py   ->   text score + VLM on frames ->   flood videos
                                                    shot scan + view labels    ->   flood shots -> water depth, release
MyCoast, USGS, Commons,    mycoast_scrape.py   ->   dedupe_mycoast.py          ->   photos with GPS and time
  NAPSG                    gis_scrape.py
News outlets (29)          scrape.py           ->   text score + VLM + dedupe  ->   street-view news photos
```

| source | status | why it is here |
|---|---|---|
| YouTube | **active**, runs every Sunday from cron | camera is often at street or car level; many frames per clip |
| MyCoast (citizen flood reports) | **active**, updated by hand | best photo source: every report has GPS, time and "what is flooded" |
| USGS STN, Wikimedia Commons, NAPSG | collected once, refreshed with MyCoast | extra New York photos |
| News outlets | kept, not being extended | only about a third of the photos are street-level |

## What is in the dataset

> **The data files are not in git.** Only the small `*meta_data.json` summaries
> and the public release are. The full files are in the working copy on the lab server,
> `/home/liu47/vlm_flood/data/` and `/home/liu47/vlm_flood/scrape_data/`
> (about 4.6 GB). Copy both folders if you move the project.

Counts are from 2026-12-20; the metadata files have the details.

| file | one row is | size | metadata |
|---|---|---|---|
| `data/youtube_videos.json` | a YouTube video, flood or not (the master list) | 24,867 videos | `data/youtube_videos_meta_data.json` |
| `data/youtube_flood_videos.json` | a flood video (a subset of the master list) | 6,638 videos, 543 hours | `data/youtube_flood_videos_meta_data.json` |
| `data/youtube_social_shots.json` | a flood shot filmed close up, like social-media footage | 5,634 shots from 2,115 videos | `data/youtube_social_shots_meta_data.json` |
| `data/mycoast_data/mycoast.json` | a MyCoast report, with its photos inside | 1,938 reports, 3,025 photos | `data/mycoast_meta_data.json` |
| `data/gis_data/gis_flood_images.json` | a photo from any of the four public APIs | 7,192 photos | none yet |
| `data/news/news_scrape_results.json` | a news article, with its images | 11,219 articles, 18,273 images | `data/news/meta_data.json` |
| `data/news/verified_images_news.json` | a news image with the VLM's street-view yes/no | 12,611 images, 4,063 yes | `data/news/meta_data.json` |
| `data/map_view/` | which countries flooded, per article, plus maps | | none |

**No photos or videos are stored in these files**, only links, ids, times and
labels. The exact fields of the photo and video records are defined in
[CLAUDE.md](CLAUDE.md) ("REQUIRED data format").

`scrape_data/` holds everything in between: caches, logs, the frames sampled
from videos, and all experiment outputs. Some of it takes days to rebuild, so do
not treat it as scratch space.

### Words used in this repo

| word | meaning |
|---|---|
| flood video | text score of at least 0.3 **and** the VLM sees flooding in at least one of YouTube's 3 automatic frames |
| shot | one continuous camera take inside a video. Its id is `<video_id>:shot<NNN>` |
| flood shot | a shot where the VLM sees flooding in at least 2 of 3 sampled frames |
| social-view shot | a flood shot filmed close to the scene and directly. It is about the camera view, not who posted it |
| `in_ny` / `in_nyc` | in New York State / City: `true`, `false`, or `null` for **unknown** (not the same as `false`) |
| C1 to C5 | five ways of asking the VLM for the water depth (see [Water depth experiments](#water-depth-experiments)) |

## Setup

**On the lab server**, everything is installed (except `pycountry`, which only
`verification/make_iso_table.py` needs, and its output already exists):

```bash
conda activate /home/liu47/conda_envs/newEnv_local     # Python 3.10; the base Python will not work
```

**On another machine**, there is no `requirements.txt` yet. Main packages, with
the versions in use:

| needed for | packages |
|---|---|
| scraping | `requests`, `lxml` 6.1.3, `lxml_html_clean`, `trafilatura` 2.2.0, `shapely` 2.1.2, `pillow` |
| VLM labelling | `torch` 2.11.0, `torchvision`, `transformers` 5.6.1, `accelerate` 1.13.0, `huggingface_hub` |
| video download and shot detection | `yt-dlp`, `bgutil-ytdlp-pot-provider`, `deno`, `transnetv2-pytorch`, `ffmpeg-python`, `opencv-python`, and the `ffmpeg` program |
| depth from geometry | `moge` 3.0.0, `unidepth` 0.1 |
| maps and scoring | `plotly`, `pandas`, `scikit-learn`, `pycountry` |
| publishing the site | `rclone`, Node 18 |

**Keys.** Copy `.env.example` to `.env` and fill in what you need. Never commit
`.env`.

| key | needed for |
|---|---|
| `YOUTUBE_API_KEY` | the YouTube scrape |
| `HF_TOKEN` | downloading models (SAM 3 needs its licence accepted on Hugging Face), or the hosted VLM |
| `R2_*`, `VERCEL_*` | publishing the website |
| `YTDLP_PROXY` | optional, only if YouTube blocks downloads |

**Models.** The VLM is Qwen3.8-27B (52 GB on disk, about 55 GB of GPU memory).
Download it once with `python3 local_vlm/download_model.py`. Shot detection also
uses AutoShot and depth condition C5 uses Grounding DINO; both are in
`/home/liu47/models/` and have no download script.

**Paths to change if you move the project.** These are written into the code:

- Python: the `PY=` line in `deploy_site.sh`, `scraping/run_crawl.sh`,
  `scraping/update_mycoast.sh`, `scraping/video_scraping/run_weekly.sh`, and the
  `.sh` files in `flood_depth_experiments/`
- Models: `local_vlm/__init__.py`, `local_vlm/download_model.py`,
  `flood_depth_experiments/scene_split/methods.py`,
  `flood_depth_experiments/flood_depth/detect_refs.py`

Run every command in this README from the repo root.

## Repository layout

```
scraping/                     collect data
  video_scraping/               YouTube: scrape, labels, weekly job
  api_based_scraping/           MyCoast and the other public APIs
  scrape.py, adapters.py        news crawl (adapters.py has the per-outlet rules)
  update_mycoast.sh             the routine MyCoast update
verification/                 label and clean data: VLM checks, text scores, duplicates, countries
local_vlm/                    load and run the VLM on a local GPU
flood_depth_experiments/      water depth from flood videos
  scene_split/                  cut videos into shots, find the flood shots, label the camera view
  flood_depth/                  ask the VLM for the depth (C1 to C5)
  depth_detection/              measure the depth from 3D geometry
data_view_server.py           main website; its pages are in data_view_web/
image_review_server.py        news photo review website; its pages are in image_review_web/
export_site.py, deploy_site.sh   build and publish the main website
make_*_metadata.py            write the metadata summaries
map_countries.py              world map of the news articles
release/                      the public dataset release
docs/                         the geometry depth design and all its results
data/, scrape_data/           the data (not in git, see above)
```

Two scripts are old and not part of any pipeline:
`scraping/api_based_scraping/news_scrape.py` (an earlier news approach) and
`scraping/utility.py` (a small counting helper).

## Websites

Both run on the server and are only reachable from it. From your own computer,
open a tunnel first, for example `ssh -N -L 8768:localhost:8768 <server>`.

```bash
python3 data_view_server.py        # main site:   http://127.0.0.1:8768
python3 image_review_server.py     # news review: http://127.0.0.1:8765
```

| page on the main site | shows |
|---|---|
| `/` | MyCoast photos |
| `/videos.html` | flood videos, their shots, and the VLM's depth answers |
| `/annotate.html` | a page where people label the water depth of a shot, in cm |
| `/depth_test.html` | geometry depth results on the 400-shot test set (local only, not published) |

To publish the main site (pages on Vercel, video frames on Cloudflare R2):

```bash
DRY_RUN=1 ./deploy_site.sh         # preview: uploads nothing
./deploy_site.sh                   # publish
```

Things to know:

- Labels made on the published `/annotate.html` are in an Upstash Redis database,
  shared by everyone. Labels made on a local copy go to `scrape_data/annotate/`.
  The two are not synced; use the page's CSV/JSON buttons to export.
- Anyone with the link can add or change depth labels. There is no login.
- Decisions made on the news review site are saved **only in your browser**.
  Export them before clearing it.

## Pipeline 1: YouTube videos

`scraping/video_scraping/run_weekly.sh` does everything. Cron runs it on the lab
server every Sunday at 03:30, from `/home/liu47/vlm_flood`:

| step | script | what it does | log in `scrape_data/logs/` |
|---|---|---|---|
| 1 | `scraping/video_scraping/youtube_scrape.py` | search YouTube, save details, score the text for flood words, label New York | `youtube-cron.log` |
| 2 | `verification/verify_video_frames.py` | VLM checks 3 automatic frames per video for flooding | `youtube-frames-cron.log` |
| 3 | `flood_depth_experiments/scene_split/run_scan.sh` | download each new flood video (up to 5 minutes long), cut it into shots, find the flood shots, delete the video | `shot-scan.log` |
| 4 | `flood_depth_experiments/scene_split/run_social.sh` | label the camera view; write the social-view shots | `social-view-weekly.log` |
| 5 | `flood_depth_experiments/flood_depth/run_new.sh` | VLM water depth for new flood shots | `flood-depth-weekly.log` |
| 6 | `deploy_site.sh` | publish the website | `deploy-site.log` |

**To check that it worked:** `tail -12 scrape_data/logs/youtube-weekly.log`.
Every step should say `exit 0`. `shots: exit 3` means YouTube blocked the
downloads; the scan tries again the next week. A failed step does not stop the
later ones. Every step only works on what is new, so any of them can be re-run
by hand.

```bash
python3 scraping/video_scraping/youtube_scrape.py --plan        # show the searches and their cost, no API calls
python3 scraping/video_scraping/youtube_scrape.py               # step 1 by hand
python3 scraping/video_scraping/youtube_scrape.py --no-search   # only re-check and relabel known videos
```

YouTube allows 10,000 quota units a day and each search page costs 100, so the
scraper remembers every page it has fetched
(`scrape_data/youtube_searches.jsonl`) and continues from there. Once all pages
are fetched, it starts again from the oldest.

## Pipeline 2: MyCoast and other public APIs

The routine update (scrape, remove duplicates, refresh the metadata and the
website's data):

```bash
./scraping/update_mycoast.sh
```

**Use this script rather than the scraper alone.** Scraping brings back
duplicate photos that were removed earlier, and leaves the metadata out of date.
It is not in cron; it was last run on 2026-09-28.

| source | what it has | GPS |
|---|---|---|
| MyCoast | citizen flood reports with photos, "what is flooded", weather and tides | all |
| USGS STN | high-water-mark and sensor photos from New York flood events | all |
| Wikimedia Commons | New York flood photos; the only ones that can be redistributed | about 20% |
| NAPSG PhotoMappers | crowdsourced photos from tropical cyclones | all |

```bash
python3 scraping/api_based_scraping/gis_scrape.py                        # all four sources, about 8 minutes
python3 scraping/api_based_scraping/gis_scrape.py --sources mycoast,stn  # only some; the others are kept
```

`mycoast.json` has the full detail for each report. `gis_flood_images.json` has
only the fields all four sources share. A photo has the same `record_id` in
both.

## Pipeline 3: news photos

```bash
python3 scraping/scrape.py --list-outlets                                        # the 29 outlets
python3 scraping/scrape.py --outlets all                                         # 1. crawl articles
python3 verification/verify_images_vlm.py --workers 8 --device-map cuda:0        # 2. VLM: street-level view?
python3 verification/dedupe.py --dry-run                                         # 3. find duplicates
python3 verification/dedupe.py --apply                                           #    and remove them
```

The crawl and the VLM step can be stopped and restarted; they skip what is done.
For a long crawl, `./scraping/run_crawl.sh` runs it in tmux. Try the VLM step
with `--limit 20` first.

Optional extras:

```bash
python3 verification/filter_nyc.py --device-map cuda:0         # New York articles and photos
python3 verification/locate_articles.py --device-map cuda:0    # which countries flooded, per article
python3 verification/compile_countries.py                      # totals per country
python3 map_countries.py                                       # world map -> data/map_view/flood_map.html
```

## Water depth experiments

Goal: estimate the water depth, in cm, in each flood shot. There are two
approaches:

1. **Ask the VLM** (`flood_depth/`). The same question with different input:
   **C1** one frame, **C2** three frames, **C3** a frame plus the video's title
   and description, **C4** a frame plus a table of typical object heights, **C5**
   C4 plus boxes around reference objects. It has been run on all eligible flood
   shots, and the weekly job adds new ones.
2. **Measure it from geometry** (`depth_detection/`). MoGe-2 gives distances and
   SAM 3 outlines the water and objects. Depth then comes from the dry ground
   (route A) or from how much of a known-size object is hidden, using a size
   table (route B) or the VLM's estimate (route V). Run by hand on a 50-shot
   pilot and a 400-shot test set.

**None of these depths has been checked against real measurements.** Treat them
as estimates to compare, not as correct answers. Collecting human labels on
`/annotate.html` is the first step towards checking them.

Outputs are in `scrape_data/experiments/flood_depth/`. Start with
[flood_depth_experiments/CLAUDE.md](flood_depth_experiments/CLAUDE.md).

## Public release

[`release/social_flood_videos_v1/`](release/social_flood_videos_v1/README.md) is
a frozen copy of the social-view shots: 2,088 videos and 5,512 shots, as YouTube
ids and times, with a script that downloads the videos. It is in this repo but
has not been put on a dataset host (Hugging Face, Zenodo) yet.

```bash
python3 release/make_social_release.py --version v2    # make a new version; old ones are never overwritten
```

Then copy `README.md` and `download.py` from v1 and update the numbers.

## Rules to keep

- **Do not publish photos or videos, only links and ids.** Most news photos
  belong to agencies. The only images kept are small frames sampled from the
  videos, used for labelling and shown on our site.
- **Downloaded videos are temporary.** They are processed one at a time and
  deleted. Downloading is against YouTube's Terms of Service; the project
  accepted that risk on this condition.
- **Label, do not filter.** Scripts save the "no" answers too, so a threshold can
  change without starting over.
- **Keep the record formats.** The website reads them. See
  [CLAUDE.md](CLAUDE.md) before changing a field.
- **Update the metadata with the data.** The routine scripts do this for you.
- **Do not delete `.jsonl` files in `scrape_data/`.** They are either caches that
  are slow to rebuild or work that has not been merged yet.

## Known problems

- **YouTube sometimes blocks this server's downloads** (most recently on
  2026-12-20). It has cleared by itself before. Do not add more download workers;
  that caused a block. See
  [scraping/video_scraping/CLAUDE.md](scraping/video_scraping/CLAUDE.md).
- **Changing the news prompt does not re-label old images.** Move
  `verified_images_news.json` away first to start over.
- **Near-duplicate photos** (cropped or resized) are not detected. Do not use
  `dedupe.py --drop-near`: it merged different images.
- **AP photos** cannot be re-checked with the local VLM, because AP blocks our downloads.
- **35 MyCoast reports** have impossible dates (before 2000). They are listed in
  the metadata.
- **`map_countries.py --serve`** uses port 8768, like the main site. Give it
  another port: `--serve 8767`.

## What to do next

1. Check the flood labels and depth answers against human labels.
2. Run the street-view check on the MyCoast and other API photos. It only reads
   news photos today.
3. Collect MyCoast reports from other states.
4. Find similar sources: 311 flood complaints, road cameras, Mapillary.
5. Build a small hand-checked set with GPS to test geolocalization.
6. Host the public release.

## Where to read more

| topic | file |
|---|---|
| all decisions, record formats, known traps | [CLAUDE.md](CLAUDE.md) (written for an AI coding assistant, but the most complete reference) |
| YouTube: decisions and operation | [scraping/video_scraping/CLAUDE.md](scraping/video_scraping/CLAUDE.md) |
| YouTube: design and measurements | [scraping/video_scraping/design.md](scraping/video_scraping/design.md) |
| news crawl: outlets tried and rejected, past bugs | [scraping/design.md](scraping/design.md) |
| shot detection and camera-view labels | [flood_depth_experiments/scene_split/CLAUDE.md](flood_depth_experiments/scene_split/CLAUDE.md) |
| VLM depth benchmark | [flood_depth_experiments/flood_depth/PLAN.md](flood_depth_experiments/flood_depth/PLAN.md) |
| geometry depth: design and all results | [docs/water_depth_segmentation.md](docs/water_depth_segmentation.md) |

Most scripts also explain themselves: see the text at the top of the file, or run
them with `--help`.
