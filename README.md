# Flood street-view dataset (`vlm_flood`)

This repo builds a dataset of flood photos and videos for visual
geolocalization: working out where a street-level image was taken. It collects
the data, labels it with a local vision-language model (VLM), and estimates
water depth. Most data is from New York State.

| source | how we get it | data |
|---|---|---|
| YouTube | found with the YouTube Data API v3 | flood videos, cut into shots |
| MyCoast, USGS, Wikimedia Commons, NAPSG | their public APIs | flood photos with GPS and time |
| 29 news sites | crawling their web pages | flood photos, worldwide |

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
conda install -c conda-forge --file requirements-conda.txt   # ffmpeg, rclone, Node
pip install -r requirements.txt
pip install --no-deps -r requirements-geometry.txt           # only for geometry depth
cp .env.example .env                                         # then fill in your keys
python3 local_vlm/download_model.py                          # the VLM, once (52 GB)
```

If you move the project, update the hardcoded Python and model paths (search
the code for `/home/liu47`).

## Usage

Run every command from the repo root.

**Everything for YouTube, in one go** (what the weekly cron job runs):

```bash
scraping/video_scraping/run_weekly.sh
```

It finds new videos, checks them for flooding, cuts them into shots, estimates
the water depth and publishes the website.

**Find flood shots in videos:**

```bash
flood_depth_experiments/scene_split/run_scan.sh
```

Each flood video is downloaded, cut into shots and deleted. The VLM looks at 3
frames per shot; a shot with flooding in at least 2 of them is a flood shot.

**Estimate water depth:**

```bash
flood_depth_experiments/flood_depth/run_new.sh                               # ask the VLM
python3 flood_depth_experiments/depth_detection/geometry_depth.py            # measure from 3D geometry
python3 flood_depth_experiments/depth_detection/object_sizes.py
python3 flood_depth_experiments/depth_detection/geometry_depth.py --summary
```

The VLM is asked the depth in cm, given one frame, three frames, the video's
text, or a table of typical object heights. The geometry approach turns the
frame into 3D and measures depth where the water meets something solid:
against the dry ground nearby, or against an object of known height (a car, a
person) standing in the water.

**Update the MyCoast photos:**

```bash
./scraping/update_mycoast.sh
```

**News photos:**

```bash
python3 scraping/scrape.py --outlets all                                    # crawl the news sites
python3 verification/verify_images_vlm.py --workers 8 --device-map cuda:0   # street-view yes/no
python3 verification/dedupe.py --apply                                      # remove duplicates
```

Every command can be stopped and re-run; it skips what is already done.

## Website

All the data can be browsed at **https://vlmfloodingweb.vercel.app**, updated
every Sunday:

- **MyCoast photos** with their report details
- **Flood videos** with their flood shots and the VLM's depth answers
- **Annotate**: anyone with the link can label the water depth of the
  social-media-style flood shots; download the labels with the buttons on the page

```bash
python3 data_view_server.py      # run it locally: http://127.0.0.1:8768
./deploy_site.sh                 # publish it (DRY_RUN=1 to preview)
```

## Public release

`release/social_flood_videos_v1/`: 2,088 YouTube videos and 5,512 flood shots,
as ids and times, with a script to download them. See its README.

## More

Each folder has a `CLAUDE.md` with the details: what every file does, the
project's decisions and known problems.
