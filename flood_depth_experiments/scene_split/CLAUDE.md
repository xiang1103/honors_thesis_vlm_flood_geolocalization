# scene_split/ -- shots, flood shots, scene and view labels

| file | what |
|---|---|
| `scan_shots.py` | per flood video (<= 300 s): download (temp) -> shots from TransNetV2 + AutoShot (union) -> 3 frames per shot -> VLM "flood?" per frame -> AI check per shot -> ledger + frames. `--probe` tests downloading |
| `run_scan.sh` | the routine launcher (cron step 3): one slow worker; on a YouTube block waits `BLOCK_WAIT_S` and retries (`0` = stop) |
| `methods.py` | the two shot detectors and `combine()`. AutoShot code + checkpoint live in `/home/liu47/models/AutoShot` |
| `compare_shot_detectors.py` | side-by-side of detectors on one video |
| `scene_filter.py` | VLM label per shot: A direct view, B studio, C multi-picture, D filmed screen, E through glass, F graphic |
| `viewpoint_filter.py` | VLM yes/no per flood shot (3 frames together): does the view look like social-media footage? |
| `run_social.sh` | cron step 4: scene filter + viewpoint for new flood shots, then the export |
| `export_social_shots.py` | `data/youtube_social_shots.json` + metadata: flood shot AND not AI AND scene direct AND social yes. Regenerated in full, never edited |

Outputs: `scrape_data/youtube_shot_scan/shard_<i>of<n>.jsonl` (the ledger,
one line per video, one file per worker because of NFS; the record of the
scan, never delete), its `frames/`, and labels in
`scrape_data/experiments/flood_depth/{scene_filter,social_view}/labels_*.jsonl`.

## Owner's decisions

- **Shots = UNION of TransNetV2 and AutoShot** ("more shots the better, never
  lose a shot"): split where either splits; edges within 0.2 s are one cut;
  only 1-frame shots are removed. Other detectors (PySceneDetect, OmniShotCut)
  were tried and removed.
- **Flood shot = at least 2 of 3 frames say yes** to `SHOT_PROMPT` (real
  flooding seen from street level, surroundings visible, not AI / graphics /
  interviews / aerial / indoor). Each ledger line records its prompt.
- **AI videos are dropped whole**: a video is AI if >= half its shots are
  judged not real footage (`ai_video`). It is kept in the ledger; removal from
  the flood file happens in one pass after the scan.
- **Social-media view is decided by the VIEW** (camera close to the scene,
  filming it directly), not by who filmed or uploaded it, not phone-only, no
  street required. Through-glass shots do not count (scene filter). The prompt is
  deliberately general and ignores logos and banners; the owner accepted it as
  is: do not re-tune it without asking.
- Records are ids + timestamps + labels, no pixels.
- **One download worker, never more** (four tripped YouTube's bot check). On a
  block `scan_shots.py` exits 3 and frees the GPU. See
  `scraping/video_scraping/CLAUDE.md`, "YouTube download blocks".

Why the scene filter exists: MoGe-2 and the VLM assume one real scene through
one lens; studio screens, picture-in-picture and through-glass views break the
scale. Unlabelled shots are kept.
