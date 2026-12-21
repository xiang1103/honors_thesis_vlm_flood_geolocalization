# release/ -- frozen public datasets

`make_social_release.py` freezes `data/youtube_social_shots.json` into
`social_flood_videos_<v>/`: one row per still-available VIDEO with its shots
(`video_id`, `url`, `published_utc`, `in_ny`, `in_nyc`, `lat`, `lon`,
`shot_count`, `shots: [{shot_id, start_s, end_s, frame_times_s}]`) +
`meta_data.json`. Hosting (Hugging Face / Zenodo) is undecided.

```bash
python3 release/make_social_release.py --version v2
```

- **A version directory is never overwritten.** New data = new version.
- Owner's choices: ids and times only, no pixels, no titles or descriptions;
  the only labels are `in_ny` / `in_nyc` (null = unknown); `lat` / `lon` only
  from the uploader's own location. No flood, scene or depth labels.
- `README.md` and `download.py` in each version are written by hand: copy them
  from the last version and update the numbers.
- Re-export `data/youtube_social_shots.json` first if the release should be
  current (the weekly cron keeps it fresh).
