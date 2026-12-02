# flood_depth/ -- the VLM water-depth benchmark (C1-C5)

**Read `PLAN.md` first**: goal, unit (one shot), conditions, metrics, full
runs, next steps. This file is the short version plus the gotchas.

The local VLM is asked one question -- how deep is the water, as a cm interval
at most 5 cm wide, or X -- under five input conditions:

| | input |
|---|---|
| C1 | one frame (asked of all 3 frames; the key frame j = 1 is the score, the others give within-shot spread) |
| C2 | all 3 frames together |
| C3 | key frame + uploader title / tags / description |
| C4 | key frame + a table of typical object heights (`levels.REFERENCE_HEIGHTS`) |
| C5 | C4 + detected reference objects drawn as numbered boxes (`detect_refs.py`, Grounding DINO) |
| C6 | the whole shot as VIDEO (native resolution, 2 fps, <= 64 frames, long side 640) -- `run_video.py`, 46-shot geometry pilot only |
| C2n | C2's 3 frame times grabbed from the native video (isolates resolution from "more of the shot") -- `run_video.py` |

| file | what |
|---|---|
| `conditions.py` | the prompts; every condition asks the same `QUESTION` |
| `levels.py` | answer parsing (`parse_depth_range`, `midpoint_cm`, `within_5cm`), legacy L0-L5 levels |
| `sample_items.py` | eligible items: flood shot, not AI video, 3 frames on disk |
| `detect_refs.py` | C5 boxes, cached per detector config. **Grounding DINO is still used here** -- it was removed only from `depth_detection/segment.py` |
| `run_conditions.py` | pilot runner, full replies kept, prompt-aware resume |
| `run_all.py` | full runner over every eligible shot, one compact line per shot |
| `run_all.sh` | detached launcher, one shard per GPU given |
| `run_new.sh` | weekly cron step 4: only shots not yet answered, GPUs picked at run time, foreground |
| `run_video.py` | C6 + C2n on the geometry pilot's 46 shots: temp download per video, frames in memory only; `--compare` puts them next to C1-C5 and routes B/V (`video_c6/compare.json`) |
| `make_video_labels.py` | per-video labels for the site (`video_labels.json`) |
| `evaluate.py` | label-free scoring (+ labels if a `labels.jsonl` ever exists); `--scene real` skips scene-filtered shots |
| `depth_review.py` | data behind the site's depth answers |
| `splits.py` | train/val/test hook by VIDEO, unused |
| `depth_readable.py` | TEST-SET pick (owner, 2026-12-02): VLM yes/no per direct-view flood shot, 3 frames -- could a person judge the depth against an everyday thing in the water? General wording on purpose (owner rejected a fixed object list as limiting). Labels in `depth_readable/` |
| `depth_test_shortlist.py` | test-set shortlist: readable yes + YouTube HD + tile sharpness >= 500 (median of 4x4 tiles of the 320 px frames, worst frame; banners don't lift it), one shot per video, 400 spread as evenly as possible over five C2 depth bands, vertical / landscape alternating -> `depth_test/shortlist.json`, then a human keep / reject pass |

Outputs, `scrape_data/experiments/flood_depth/`:
- `full_5cm/` -- **the current full run** (cm prompt): `answers_<i>of<n>.jsonl`,
  `refs_*`, `long_*`, `run.json`, `video_labels.json` (read by
  `data_view_server.py` /videos.html and the deployed site).
- `depth_readable/` -- the test-set yes / no labels (`labels_*.jsonl`, `summary.json`).
- `depth_test/` -- `shortlist.json` (the 400), `sharpness.json`, `definition.json` (caches).
- `full/` -- the earlier L0-L5 run, kept. `items.jsonl`, `predictions.jsonl`,
  `results.json` -- the 300-item pilot.

## C6, whole shot as video (2026-11-19, 46 pilot shots, `video_c6/`)

`LocalVLM.generate_parts` takes a video part `{"video": (T,H,W,3) uint8, "fps"}`;
the model sees the frames with timestamps (~220 tokens per 2 frames at 640 x 360).
Median 16 frames per shot. Results (midpoints, cm):

- C6 answers every shot (0 X); C1 2 X, C4 9 X, C5 21 X.
- Resolution alone changes little: C2n within 5 cm of C2 on 39 of 45 shots (abs diff median 0).
- C6 vs C2n: abs diff median 5, within 5 cm on 57%; > 10 cm apart on 15 shots
  (C6 higher on 10, often jumping to 100-105 or 150-155). C2 vs C1 is about the same
  (56% within 5 cm), so seeing the whole shot moves the answer about as much as
  going from one frame to three -- it does not make answers converge.
- C6 still clusters on a few values: 10-15 (13 shots), 25-30 (11), 100-105 (7).
- vs geometry: C6 - B median -8 (abs 33, n 25), C6 - V -16 (abs 21, n 31).

## Depth TEST SET shortlist (owner, 2026-12-02)

Goal: a few hundred shots to test water-depth detection on. Owner's rule:
the best shots are ones a PERSON could label -- an everyday thing of familiar
size stands in the water and shows where it reaches -- and they must be
DIVERSE, not one kind of depth or scene. Shots are picked by readability and
clarity, never by how well a depth method answers.

- `depth_readable.py`, prompt `readable:f73cf6e7`: "could a person judge the
  depth against some everyday thing in the water, clearly enough to see where
  the water meets it?" The owner chose this general wording over a prompt
  listing objects (person / car / ...), which was limiting. A first, stricter
  object-list prompt (`readable:df276e46`) said yes to 41 of 60 sample shots,
  about half of them weak; the general one 20 of 60, mostly good, losing some
  person-in-water shots. All 14,585 direct-view flood shots: 5,032 yes.
- Resolution: YouTube's `definition` (hd = uploaded at >= 720p). Our own
  downloads say little: capped at 720p tall, so vertical videos come down at
  ~360 px wide; saved frames are 320 px.
- Sharpness: TILE sharpness, median over a 4 x 4 grid of the Laplacian
  variance, worst of the 3 frames. The whole-frame score was fooled by crisp
  news banners over soft scenes. Cut 500. The owner judged it good enough: no
  full-resolution measuring, no scan change, no re-download.
- Diversity: five bands of the C2 answer (ankle < 15, shin 15-30, knee 30-60,
  thigh-waist 60-100, deep >= 100 cm), filled as evenly as the pool allows,
  scarcest first; one shot per video; vertical / landscape alternate.

Result (2026-12-02): 5,032 readable -> 4,489 HD -> 2,382 sharp (930 videos)
-> 400: ankle 89, shin 90, knee 90, thigh-waist 84, deep 47 (every deep video
there is); vertical 167; NY 304. Deep is the limit -- more would mean easing
HD or sharpness. Owner reviewed samples: "these pictures look good".

Next: a keep / reject page for the 400 (decisions read back from storage, not
browser-only). Whether the kept shots then get human DEPTH labels is the
owner's call -- it would reopen "no human labels" (2026-10-21) for this set only.

## Gotchas

- `run.json` pins the prompt ids: a run with different prompts refuses to
  write into the folder. New prompt = new folder.
- Resume reads every shard's answers file, so the shard count may change
  between runs.
- An answer counts only if the reply IS an interval or X; a number inside a
  sentence is not read. Wider-than-5 cm answers are kept (owner, 2026-10-21).
- C1 varies by up to ~60 cm across one shot's frames; answers cluster on a few
  values, two of which match the C4/C5 height table (100-105, 120-125 cm).
- `run_new.sh` runs under cron: no `$USER`, bare PATH (it died on `$USER`
  2026-11-01 and 11-08; fixed 2026-11-10 with `$(id -un)`). After a run, check
  its exit line in `scrape_data/logs/youtube-weekly.log`; log
  `scrape_data/logs/flood-depth-weekly.log`.
- GPUs are picked by free memory at start, but loading takes ~15 min and other
  users' jobs can fill the GPU meanwhile: on 2026-11-10 shard 1/3 died with CUDA
  OOM on GPU 1. Its shots are simply left unanswered (no retry); the next
  `run_new.sh` picks them up, since resume reads every shard's answers.
- Depths stay in cm; no human labels or labelling page are planned (owner),
  except possibly for the test-set shortlist above -- ask first.
