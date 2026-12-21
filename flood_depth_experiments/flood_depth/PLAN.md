# Flood water depth from street-level video -- VLM benchmark design

Outputs: `scrape_data/experiments/flood_depth/` (gitignored). Nothing here
writes to `data/`; publishing results needs the owner's decision on schema.

## Goal

Measure how well a VLM can estimate **flood water depth** in street-level
flood footage, and **which input helps**. The question and the answer format
stay fixed; only the model's input changes (conditions C1-C5). A separate
geometry approach (`../depth_detection/`) measures depth from 3D points and
is compared side by side, not merged.

## Why C4 and C5 give reference objects

The water surface reflects and hides the ground under it, so the most direct
cue in one picture is a **reference object of known height partly under
water**: a person (ankle, knee, waist), a vehicle (tyre, hub, bonnet), a curb,
a step. Prior work uses the same cue (Chaudhary et al. 2019/2020; MediaEval
2018/2019). C4 and C5 test whether giving the model those references helps.

## Unit: one shot

An item is one flood **shot** (a continuous camera take) from the shot scan
(`../scene_split/scan_shots.py`), id `<video_id>:shot<NNN>`. Depth does not
change inside one take, so a shot has ONE depth, and every condition is
compared against it. Per-frame labels would make conditions incomparable
(C1 and C2 would be graded on different things).

Each shot has 3 frames (10 / 50 / 90 %, 320 px wide); the key frame is
j = 1. `conditions.IMAGE_LONG_SIDE` upscales all conditions alike. 320 px is a
known limit: curbs and wheel hubs are hard to judge.

Eligible (`sample_items.py`): flood shot, video not `ai_video`, 3 frames on disk.

## The answer

Every condition asks the same `QUESTION` (`conditions.py`): an integer-cm
interval at most 5 cm wide (e.g. `35-40 cm`), or `X` if depth cannot be
judged. Thinking is off (root `CLAUDE.md`, "Local model: thinking stays OFF");
`--thinking` runs a separate, recorded variant.

`levels.parse_depth_range` reads a reply only if it IS an answer (never a
number inside a sentence) and normalises it: `"35-40 cm"`, a wider
`"30-40 cm"`, a single value `"35 cm"`, metres converted to cm, or `X`.
Answers wider than 5 cm are kept (owner); `levels.within_5cm()` says which
met the request. `null` = no answer could be read.

The L0-L5 levels in `levels.py` are legacy (run `full/`); `full_5cm/` is current.

## Conditions (`conditions.py`)

| | input | what it isolates |
|---|---|---|
| C1 | key frame (also asked of all 3 frames) | baseline; within-shot consistency |
| C2 | all 3 frames, in order | temporal context (a reference may be in one frame only) |
| C3 | key frame + uploader's title, tags, description | text priors ("waist-deep"); partly the uploader's answer, report separately |
| C4 | key frame + typical heights table (`levels.REFERENCE_HEIGHTS`) | explicit scale knowledge |
| C5 | C4 + detector boxes drawn and listed | automatic grounding; C5 - C4 = what the detector adds |

C5's detector (`detect_refs.py`): Grounding DINO base
(`/home/liu47/models/grounding-dino-base`), open-vocabulary query for objects
of known height (person, vehicles, hydrant, signs, door, stairs, curb...).
Curbs and hydrants are rarely found at 320 px.

`run_video.py` (pilot only) adds C6 (whole shot as video) and C2n (C2 at
native resolution), separating resolution from "more of the shot".

Prompt identity: `prompt_id` = hash of a condition's fixed text. An edited
prompt is new work; old answers stay and remain comparable.

## Full run (`run_all.py`) and weekly catch-up (`run_new.sh`)

`run_all.py` asks C1-C5 for every eligible shot, one shard per GPU
(`run_all.sh GPU [GPU ...]` launches them detached). Items are built in
memory from the scan ledger; C3's text is read from `data/youtube_videos.json`.
Output folder `full_5cm/`:

- `run.json` -- model, prompt ids, detector, image size. A run with other
  prompts refuses to write: **new prompt = new folder**.
- `answers_<i>of<n>.jsonl` -- one line per shot: `id`, `C1` (3 answers), `C2`-`C5`.
- `refs_<i>of<n>.jsonl` (C5 boxes); `long_<i>of<n>.jsonl` (replies that were
  not just an answer, re-asked; the answer is taken from the reply's end).
- `video_labels.json` -- what the site reads (`make_video_labels.py`, rebuilt
  per shard): shots with time ranges and answers, per condition `median_cm`,
  `answered`, `x`. No "deepest shot" (owner: one bad shot set the video).

Resume: a shot with a line in any `answers_*.jsonl` is skipped, so the shard
count may change. `run_new.sh` is cron step 5: it answers only shots the scan
added since the last run, picks up to 3 GPUs with >= 60 GiB free at run time,
waits for every shard, and exits without loading a model when nothing is
pending.

## Scoring (`evaluate.py`)

Label-free (works now): answer distribution, X rate, unparsed replies,
`within_5cm_rate`; C1's spread across a shot's 3 frames (depth cannot change
within a take); agreement between conditions (interval overlap, midpoint
distance). Scene-filtered shots (studio, screen, through-glass...) are left
out by default (`--scene all` keeps them). `--full --full-dir
scrape_data/experiments/flood_depth/full_5cm` scores the current run.

Against labels: `evaluate.py` still reads legacy level labels from
`labels.jsonl` (QWK, MAE, coverage, X-on-gold-X, inter-annotator ceiling).
Human cm labels now come from the shared `/annotate.html` page (owner,
2026-12-03); scoring cm answers against them is not built yet.

Splits (`splits.py`, not used yet) are by video, never by frame.

## Test set

400 shots a person could label (an everyday object of known size standing in
the water), sharp, HD, one per video, spread over five depth bands:
`depth_readable.py` then `depth_test_shortlist.py`. Picked by readability,
never by how well a method answers. Details: `CLAUDE.md` in this folder.

## Next steps

1. Keep / reject pass on the 400-shot test set.
2. Pull `/annotate.html` labels into a file `evaluate.py` can read, and score
   cm answers against them; a second annotator on a subset gives the human
   ceiling.
3. Compare VLM conditions with the geometry routes (`../depth_detection/`)
   on the test set.
4. Prompt variants: a reasoning chain (name the reference, place the
   waterline, then the depth); thinking on.
5. Non-VLM baselines (text-only, CLIP/SigLIP zero-shot, frozen features +
   small head); other VLMs; a LoRA fine-tune as the upper bound.
6. Measured-depth subset: USGS STN photos with a high-water mark (`hwm_id`
   in `gis_flood_images.json`), MyCoast reports (tide level minus ground
   elevation; coarse).
7. Native-resolution frames for C1-C5 (done for C2n and `depth_detection/`).
