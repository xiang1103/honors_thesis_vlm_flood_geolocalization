# flood_depth_experiments/ -- shots and water depth from flood videos

```
scene_split/      flood videos -> shots -> 3 frames each -> flood shot? scene type? social view?
flood_depth/      the VLM asked the depth (cm) under input conditions C1-C5; the 400-shot test set
depth_detection/  depth measured from geometry (MoGe-2 + SAM 3): routes A, B, V
```

Flow: `scene_split/scan_shots.py` writes the shot ledger and frames
(`scrape_data/youtube_shot_scan/`) -> `flood_depth/` answers depth for every
eligible flood shot (shown on the site's `/videos.html`) -> `depth_detection/`
measures depth on a 50-shot pilot and the test set (local pages only).

## Rules for all three (owner)

- **Outputs only under `scrape_data/experiments/flood_depth/`** and
  `scrape_data/youtube_shot_scan/`. Nothing in `data/` (except the social-view
  export, `scene_split/`).
- **Depth in centimetres.** Human labels are wanted again (owner, 2026-12-03):
  they come from the shared `/annotate.html` page; pulling them into `data/`
  is open work.
- **Show, don't judge**: nothing has ground truth yet. Put every method's answer
  side by side; never call an answer right or wrong in docs or pages.
- **Labels, not filters**: the flood, scene, AI and social checks label shots;
  readers skip by rule (`scene_filter.skip_ids()`).
- **Resume ledgers are append + flush JSONL keyed by a prompt or config id.**
  A changed prompt or config is new work; old rows stay. Final JSON is atomic.
- Shot id everywhere: `<video_id>:shot<NNN>`, 1-based. Frame files:
  `scrape_data/youtube_shot_scan/frames/<video_id>/shot<NNN>_<j>.jpg`, 320 px
  wide, j = 0/1/2 at 10/50/90% (key frame j = 1).
- Video bytes are transient (root rule). VLM thinking off; GPUs picked at run
  time.
- Weekly cron runs `scene_split/run_scan.sh`, `scene_split/run_social.sh` and
  `flood_depth/run_new.sh`; test changes to them under
  `env -i HOME=$HOME PATH=/usr/bin:/bin` (no `$USER`, bare PATH broke them once).
  `depth_detection/` and the test-set scripts are run by hand.
