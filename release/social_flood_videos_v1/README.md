# Social-view flood videos (v1)

Short shots of **flooding filmed the way people film it for social media**, cut
from public YouTube videos. The camera is close to the scene and films it
directly, like a phone held by someone standing there. Most videos are from
**New York**, and every video says whether it is.

**All videos are from YouTube.** "Social-media view" describes how a shot is
filmed, not where it was posted: none come from TikTok, Instagram, Facebook or X,
and a shot can come from any uploader, news channels included.

The dataset contains **no video, images or text**. It holds only YouTube video
ids and the start and end times of each shot. `download.py` fetches the videos
from YouTube and cuts the shots and frames on your own machine.

| | |
|---|---|
| Videos | 2,088 |
| Shots | 5,512 (14.8 hours) |
| Videos in New York State (`in_ny` true / false / unknown) | 1,457 / 414 / 217 |
| Videos in New York City (`in_nyc` true / false / unknown) | 934 / 699 / 455 |
| Videos with GPS set by the uploader | 415 |
| Upload years | 2007 to 2026 |

## Quick start

You need Python 3.9 or newer, [yt-dlp](https://github.com/yt-dlp/yt-dlp) and
[ffmpeg](https://ffmpeg.org/download.html).

```bash
pip install yt-dlp                 # ffmpeg: apt install ffmpeg / brew install ffmpeg
python download.py --limit 3       # try three videos first
python download.py                 # all videos -> data/videos/<video_id>.mp4
```

Common options (they combine):

```bash
python download.py --ny                      # New York State videos only
python download.py --nyc                     # New York City videos only
python download.py --gps                     # only videos with uploader GPS
python download.py --clips                   # also cut every shot -> data/clips/<video_id>_shotNNN.mp4
python download.py --frames                  # also save each shot's 3 frames -> data/frames/
python download.py --ny --clips --frames --delete-videos   # NY shots + frames, no full videos kept
python download.py --out /path/to/folder     # another output folder (default ./data)
```

If a run is interrupted, run the same command again: it skips everything
already on disk. Videos that can't be fetched (deleted, made private or blocked
in your region) are listed in `data/failed.txt`, and the run carries on. Every
video could be played when this release was built, but YouTube videos
disappear over time, so expect a few to fail.

## Files

| file | what it is |
|---|---|
| `videos.json` | the dataset: a JSON list with one entry per video, newest first |
| `meta_data.json` | the counts above |
| `download.py` | downloads videos and optionally cuts shots and frames |

## Format

Each entry in `videos.json` is one video with its shots:

```json
{
 "video_id": "RsG9sqMhHto",
 "url": "https://www.youtube.com/watch?v=RsG9sqMhHto",
 "published_utc": "2026-12-02T05:16:47+00:00",
 "in_ny": false,
 "in_nyc": false,
 "lat": 34.9592083,
 "lon": -116.419389,
 "shot_count": 5,
 "shots": [
  {"shot_id": "RsG9sqMhHto:shot001", "start_s": 0.0, "end_s": 3.73,
   "frame_times_s": [0.373, 1.865, 3.357]},
  ...
 ]
}
```

| field | type | meaning |
|---|---|---|
| `video_id` | str | YouTube video id |
| `url` | str | the YouTube watch page |
| `published_utc` | str | upload time, ISO 8601 UTC |
| `in_ny` | bool or null | filmed in New York State; `null` = unknown, which is **not** the same as `false` |
| `in_nyc` | bool or null | filmed in New York City (the five boroughs); `null` = unknown |
| `lat`, `lon` | float or null | location the uploader set on YouTube (WGS84); `null` when none was set. Never guessed |
| `shot_count` | int | number of shots listed |
| `shots[].shot_id` | str | `<video_id>:shotNNN`, where NNN is the shot's position among all shots detected in the video. Numbers can skip, because only the selected shots are listed |
| `shots[].start_s`, `end_s` | float | shot start and end, seconds from the start of the video |
| `shots[].frame_times_s` | list[float] | three times inside the shot (at 10%, 50% and 90% of its length), the frames used to select it |

To watch a shot in a browser, use
`https://www.youtube.com/embed/<video_id>?start=<int(start_s)>&end=<ceil(end_s)>`.

### Searching

```bash
jq '[.[] | select(.in_ny == true)]'  videos.json > ny.json     # New York
jq '[.[] | select(.in_nyc == true)]' videos.json > nyc.json    # New York City
jq '[.[] | select(.lat != null)]'    videos.json > gps.json    # has uploader GPS
jq '[.[] | .shots[]] | length'       videos.json               # count shots
```

```python
import json
videos = json.load(open("videos.json"))
ny = [v for v in videos if v["in_ny"] is True]
shots = [(v["video_id"], s["start_s"], s["end_s"]) for v in ny for s in v["shots"]]
```

`download.py --index ny.json` downloads only the videos in a filtered file.

## How it was built

1. **Collect.** Videos were found with the YouTube Data API using flood search
   terms, many of them aimed at New York (place names, dates of flood events,
   searches around map points). Only public, embeddable videos without an age
   restriction were kept, and only those of 300 s or less were scanned.
2. **Split into shots.** Each video was split into shots by combining the cuts
   found by two shot-boundary detectors, TransNetV2 and AutoShot.
3. **Find the flood shots.** For each shot, three frames (10%, 50%, 90%) went to a
   vision-language model (Qwen3.8-27B, run locally). A shot counts as a flood
   shot when the model sees flooding in at least 2 of the 3 frames. Shots from
   AI-generated videos were removed.
4. **Keep scenes filmed directly.** Shots of a studio, a filmed screen, a
   scene through a window, a picture-in-picture or a graphic were removed.
5. **Keep the social-media view.** The model looked at the three frames together
   and was asked whether the shot looks like footage people film and post on
   social media: close to the scene and filmed directly. It was told to judge only
   the camera view, not logos, captions or who uploaded the video. Shots it said
   yes to are in the dataset.
6. **Label New York.** `in_ny` and `in_nyc` come from the uploader's GPS when it
   is set. Otherwise they come from New York place names in the title,
   description or tags (place names that also exist elsewhere, such as
   "Queens", need a New York marker as well), or from a New York-only channel.
   They are `false` only when the text points somewhere else, and `null` when
   there is no evidence either way.

## Limitations

- **Every selection step is a model's judgement, with no human check.** A
  shot may show no flood, or a view that doesn't look like social-media
  footage.
- **Most New York labels come from text, not GPS.** About 1 in 6 New York videos
  has uploader GPS. The rest are labelled from place names or the channel, which
  can be wrong, for example a video about New York filmed somewhere else.
  For coordinates you can rely on, use `--gps`.
- **The videos lean towards recent years** (2023, 2025 and 2026 hold most of
  the shots) and towards New York, because that is where the searches aimed.
- **Videos disappear.** The set will shrink over time as uploaders delete videos
  or make them private.

## Terms

This release holds only ids, timestamps and labels. The videos belong to their
uploaders, and access to them is governed by
[YouTube's Terms of Service](https://www.youtube.com/t/terms). You are
responsible for how you download and use them. Please don't redistribute
downloaded videos or frames.

License of the annotations and citation: *to be added.*
