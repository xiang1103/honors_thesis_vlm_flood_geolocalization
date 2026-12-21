# Flood street-view dataset (`vlm_flood`)

This repo builds a dataset of flood photos and videos for visual
geolocalization: working out where a street-level image was taken. It collects
the data, labels it with a local vision-language model (VLM), and estimates
water depth. Most data is from New York State.

| source | how we get it | data |
|---|---|---|
| YouTube | found with the YouTube Data API v3 | flood videos, cut into shots |
| MyCoast, USGS, Wikimedia Commons, NAPSG | their public APIs | flood photos with GPS and time (no longer updated) |
| 29 news sites | crawling their web pages | flood photos, worldwide (legacy, no longer updated) |

YouTube is the active pipeline. The photo sources are kept as they are: their
data stays on the website, but they are not scraped any more.

## Data

| file | contents |
|---|---|
| `data/youtube_videos.json` | every video found: 24,867 |
| `data/youtube_flood_videos.json` | the flood videos: 6,638 |
| `data/youtube_social_shots.json` | flood shots filmed close up: 5,634 |
| `data/mycoast_data/mycoast.json` | MyCoast reports: 1,938, with 3,025 photos |
| `data/gis_data/gis_flood_images.json` | photos from all four public APIs: 7,192 |
| `data/news/verified_images_news.json` | news photos with a street-view yes/no: 12,611 |

## Setup
```bash
conda create -n vlm_flood python=3.10 pip
conda activate vlm_flood
conda install -c conda-forge --file requirements-conda.txt   # ffmpeg, and rclone + Node to publish the site
pip install -r requirements.txt
pip install --no-deps -r requirements-geometry.txt           # only for depth_detection/
```
Download the VLM once with
`python3 local_vlm/download_model.py` (52 GB). If you move the project, change
the hardcoded paths: the `PY=` line in the `.sh` scripts, and the model folders
in `local_vlm/__init__.py`, `scene_split/methods.py` and `flood_depth/detect_refs.py`.

## Layout

| folder | used for |
|---|---|
| `scraping/` | collecting data. The top level holds the MyCoast update script |
| `scraping/video_scraping/` | YouTube: search, flood and New York labels, the weekly cron job |
| `scraping/api_based_scraping/` | MyCoast, USGS, Wikimedia Commons and NAPSG photos |
| `verification/` | labelling and cleaning: VLM check on video frames, text scores, duplicate removal |
| `local_vlm/` | loading and running the VLM on a local GPU (used by every VLM step) |
| `flood_depth_experiments/scene_split/` | cutting flood videos into shots, finding flood shots, labelling the camera view (social-media view) |
| `flood_depth_experiments/flood_depth/` | asking the VLM for the water depth; the 400-shot depth test set |
| `flood_depth_experiments/depth_detection/` | measuring water depth from 3D geometry |
| `data_view_web/` | pages of the main website (served by `data_view_server.py`) |
| `news_legacy/` | the old news pipeline (legacy, not extended): crawl, street-view check, New York and country labels, review website |
| `release/` | frozen public releases of the dataset, and the script that makes them |


## Running it

**YouTube**, every Sunday from cron job: `scraping/video_scraping/run_weekly.sh`.
It scrapes, checks frames for flooding, cuts new videos into shots, labels
them, estimates depth and publishes the site.

**Flood detection** (VLM on video shots):

```bash
flood_depth_experiments/scene_split/run_scan.sh
```

Each flood video (up to 5 minutes) is downloaded, cut into shots and deleted.
The VLM checks 3 frames per shot; a shot with flooding in at least 2 frames is
a flood shot. Results and frames go to `scrape_data/youtube_shot_scan/`.

**MyCoast and the other APIs** (no longer updated): `./scraping/update_mycoast.sh`.
Use this rather than the scraper alone: it also removes duplicates and updates
the summary.

**News** (legacy, `news_legacy/`):

```bash
python3 news_legacy/scrape.py --outlets all                                # crawl
python3 news_legacy/verify_images_vlm.py --workers 8 --device-map cuda:0   # street-view yes/no
python3 verification/dedupe.py --apply                                     # remove duplicates
```

Every step can be stopped and re-run; it skips what is done.

## Websites

**All the data can be browsed on the main website**, published at
https://vlmfloodingweb.vercel.app and updated every Sunday by the cron job:

| page | shows |
|---|---|
| `/` | every MyCoast photo, with its report details |
| `/videos.html` | every flood video cut into shots so far (not AI-generated), its flood shots and frames, and the VLM's depth answers; social-media-view shots are marked |
| `/annotate.html` | every social-media-view flood shot, for people to label the water depth in cm |
| `/depth_test.html` | the 400-shot depth test set: every geometry route's answer, the frames with SAM 3's masks, and the objects measured |

Anyone with the link can add or change depth labels (no login). The labels are
stored online and shared by everyone; download them with the CSV / JSON buttons
on `/annotate.html`.

Run it locally, or publish it:

```bash
python3 data_view_server.py                  # http://127.0.0.1:8768  the same pages
python3 news_legacy/image_review_server.py   # http://127.0.0.1:8765  news photos (legacy, local only)
./deploy_site.sh                             # publish the main site (DRY_RUN=1 to preview)
```

## Water depth

Two ways to estimate the water depth (cm) of each flood shot.

**1. Ask the VLM** (`flood_depth_experiments/flood_depth/`). Same question,
different input:

| condition | the VLM sees |
|---|---|
| C1 | one frame |
| C2 | three frames |
| C3 | one frame + the video's title and description |
| C4 | one frame + a table of typical object heights |
| C5 | C4 + boxes around reference objects (cars, people...) |

```bash
flood_depth_experiments/flood_depth/run_new.sh     # all flood shots not yet answered (weekly job)
```

**2. Measure it from geometry** (`flood_depth_experiments/depth_detection/`).
MoGe-2 gives each pixel's 3D position, SAM 3 outlines water, ground and objects,
and depth is read where the water meets something solid:

| route | depth = |
|---|---|
| A | water surface minus the visible dry ground, extended under the water |
| B | an object's known height (size table) minus how much of it is above water |
| V | same as B, with the VLM's estimate of the object's height |
| BU, VU | B and V with another depth model (UniDepth v2) |
| R, BS | B with the scale taken from a licence plate or stop sign |

```bash
python3 flood_depth_experiments/depth_detection/geometry_depth.py            # masks, 3D, routes (GPU)
python3 flood_depth_experiments/depth_detection/object_sizes.py              # VLM: what each object is, how tall (GPU)
python3 flood_depth_experiments/depth_detection/geometry_depth.py --summary  # combine into answers
python3 flood_depth_experiments/depth_detection/site_view.py                 # data for /depth_test.html
```

Run by hand on the 400-shot test set; results are shown on `/depth_test.html`
(local site). Outputs for both approaches: `scrape_data/experiments/flood_depth/`.

## Public release

`release/social_flood_videos_v1/`: 2,088 YouTube videos and 5,512 flood shots,
as ids and times, with a download script.
