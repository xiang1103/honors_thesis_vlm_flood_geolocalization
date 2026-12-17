# depth_detection/ -- water depth from geometry (MoGe-2 + SAM 3)

**Design, every measurement, and what works / what does not:
`docs/water_depth_segmentation.md`** -- start at "Where routes A and B stand".
Update that doc with every run (dated section + the summary table).

Three routes, all computed on every frame, stored side by side, none
overriding another:

- **A (plane)**: level water surface (median height of waterline points on
  objects + shore) minus a RANSAC plane on visible dry ground, along gravity.
- **B (table size)**: per object standing in water, its top height from
  `reference_sizes.json` (the VLM picks the entry) minus its visible height
  (mask top to its own waterline, rows x MoGe distance / focal).
- **V (VLM size)**: the same, with the VLM's own height estimate, asked
  separately and without the table.
- B / BU / R / BS per frame: objects weighed by 1 / err^2 (err = half the table size range
  + half the waterline seam, `err_cm`), weighted median as centre, outliers > 12.5 cm AND >
  their own err from it, abstain `objects_disagree` if the kept hold <= half the weight;
  answer = weighted mean +- 1/sqrt(sum w) (2026-12-02; `GEO_COMBINE=median` = the old plain
  median). V / VU (VLM sizes, no range): plain median, same drop rule. A wheel / tire mask whose free answer names a whole vehicle
  is not measured on V / VU (`wheel_named_vehicle`, 2026-12-17: it took the car's size).
- Per shot and route, a label (2026-12-16, `frames_agreement`): `agree` if more than half the answered
  frames are within max(12.5 cm, 20%) of the shot's median, else `disagree`; `one_frame`. Nothing dropped.
- An object is "in water" if >= 3 of its mask columns have water within `SEAM_PX`
  (6) below; the waterline is mid-seam, the seam stored as uncertainty.
- **BU / VU**: B / V with UniDepth v2's distance and focal (`DEPTH2_ID`; per object
  `*_u` fields), same masks and labels; route A stays MoGe-2 only.
- **R (ruler)**: B with cm per pixel from a licence plate (SAM 3 `PART_QUERY`) on the same
  vehicle, linked by position (`attach_parts`, mask containment), not MoGe. **Plates only**
  (owner, 2026-12-02): tyres were tried and dropped (`RULER_TYRES`), they vary and are seen at an
  angle. Stop signs measure their own post (face 76.2 cm tall, bottom 213 cm above the road;
  `stop_signs`, `stop_sign_rows`): 0 answers on the pilot -- posts stand at the water's edge,
  SAM 3 misses some posts. People not measured. 6 frames / 4 shots (doc, "Route R").
- **BS (single scale fix)**: B with MoGe's distances multiplied by one factor per frame,
  measured by any licence plate / stop sign in the frame (true size / MoGe's size at the
  part; `frame_rulers`, `scale_fix`). `scale_check` in the summary = the two-ruler test (one
  ruler's fix predicts the other's size). Doc, "Route BS".
- **Vehicle type, second ask** (2026-12-02): `object_sizes.py` also asks, for every object whose
  table pick is a vehicle, the best type + a second choice (`vehicle_types.jsonl`, keyed by the
  object, not the config). Where the best type differs from the table pick, the size's +- widens
  to cover both (`size_half_range`; `GEO_VEHICLE_TYPES=both` adds the second choice). Doc, "Vehicle type asked again".
- **Waterline**: both stored per object -- mid-seam (`line_px`) and the image edge in the seam
  (`line_edge_px`, `edge_waterline`); `GEO_WATERLINE=edge` makes every route read the edge
  (`summary_edge.json`, `report_edge.html`); default mid-seam. Doc, "Waterline from the image".
- **Shot sets**: `GEO_SET=testset` runs every step below on the 400-shot test-set shortlist
  (`geometry_testset/`); default `pilot` (`geometry/`). Native frames: `native_frames.py`
  with the same variable.
- Per object `method`: `top` (size - visible), `pose` (people: ViTPose keypoints
  -> share of stature under water x stature; B uses people only this way),
  `hub` (tyre with its top hidden: diameter / 2 - hub row to waterline).

## Files and run order

```bash
conda activate /home/liu47/conda_envs/newEnv_local          # set -a; source .env  (HF_TOKEN)
python3 flood_depth_experiments/depth_detection/geometry_depth.py     # 1. MoGe + SAM 3 + route A + B/V objects (GPU, ~2 min load)
python3 flood_depth_experiments/depth_detection/object_sizes.py       # 2. VLM: two questions per object (GPU, ~15 min load)
python3 flood_depth_experiments/depth_detection/geometry_depth.py --summary   # 3. re-score, no GPU
python3 flood_depth_experiments/depth_detection/make_report.py        # 4. report.html, no GPU
python3 flood_depth_experiments/depth_detection/site_view.py          # 5. test set: data for data_view's /depth_test.html
cd scrape_data/experiments/flood_depth/geometry && python3 -m http.server 8770 --bind 127.0.0.1   # view
python3 flood_depth_experiments/depth_detection/calibrate_dry.py --summary     # dry-scene size calibration
```

| file | what |
|---|---|
| `segment.py` | SAM 3 only (Grounding DINO + SAM 2 removed 2026-11-04): water / dry ground / objects masks + every object instance with its phrase. Water fallback (2026-12-16): when the water phrases cover < 1% of the frame, `floodwater` / `flooded road` / `flooded street` at 0.25, masks > 80% of the frame dropped; rows carry `water_fallback` |
| `geometry_depth.py` | MoGe-2, plane, gravity, waterline, route A; B/V objects; `ref_objects`, `abstain_reason`, `depth_answer`, `summary`, `vlm_size_check` |
| `reference_sizes.json` | the size table: 30 entries, top height + range + basis + source + SAM 3 phrases. Edit it and re-run `--summary` -- no GPU rerun |
| `object_sizes.py` | VLM per object: free (what, top visible, height) and table (which entry, whole table, no phrase; red-box photo + close-up since 2026-12-16) |
| `calibrate_dry.py` | measures known-size objects on non-flood frames: MoGe scale and mask error. `--depth-model depthpro|unidepth` re-measures the moge2 run's frames with another depth model (`calibration/<model>/`), `--compare` puts them side by side; `--native N` re-grabs N of those frames at native resolution (temp download) and does the same in `calibration/native/` (2026-11-18: MoGe-2 tightest; Depth Pro ~0.5x even at 720p; UniDepth ~ MoGe on native); `--zoom` re-segments each instance on a crop (`Segmenter.zoom`) and measures both masks, paired: barely helps, not in the pipeline) |
| `marking_test.py` | 2026-12-16: the table question under four markings (red / green / blue box, red box + close-up) on the pilot's objects; colour changed nothing, the close-up cut "none" 114 -> 78 |
| `make_report.py` | the local viewer page |
| `site_view.py` | test set only: every route's answer per shot / frame / object, both waterlines, + the summaries' checks -> `geometry_testset/site_view.json`, read by data_view's **/depth_test.html** (`data_view_server.py`, overlays + crops served from `geometry_testset/`). Local only (owner, 2026-12-03): `export_site.py` does not copy the page. Re-run after every `--summary` |
| `slice_frames.py` | frames picked by content (owner, 2026-12-02): the shot cut into ~1 s slices (5-8; 3-4 for shots under 5 s), 3-5 candidates per slice (cap 8 until 2026-12-16; offline test in the doc, "Capping k"), SAM 3 keeps the one with the most objects routes B / V can measure (same test, `wet_columns`), else the slice's centre (`picked: false`). Candidates under 0.5 x the shot's median sharpness are out first (2026-12-03); kept frames are lossless PNG (on JPEG the pipeline's SAM 3 disagreed with selection). The selection id (`selection_id()`) is part of the slices geometry config. Video downloaded to a temp dir, deleted. Output `geometry/slices/` + `selection.jsonl`; then steps 1-4 with `GEO_FRAMES=slices` (own config; `summary_slices.json`, `report_slices.html`). Frames per shot vary: every reader uses `len(frame_paths(shot))`, never a fixed 3. Results: doc, "Frames picked per time slice" |
| `native_frames.py` | re-grabs the pilot's frames at native resolution (<= 720p; video downloaded to a temp dir, deleted) into `geometry/native/`; run it first for new shots. **Native is the default** (`DEFAULT_FRAMES`, 2026-11-14); `GEO_FRAMES=scan` runs steps 1-4 on the 320-px scan frames (own config, `report_scan.html`, `summary_scan.json`) |

Outputs, `scrape_data/experiments/flood_depth/geometry/`: `shots.jsonl` (the 50
pilot shots, written once), `frames.jsonl` (one row per shot, frame, config),
`object_labels.jsonl`, `overlays/`, `frames/` (unmasked copies), `crops/`,
`summary.json`, `report.html`, `calibration/`. Earlier runs' overlays and
summaries are in their own subfolders / `summary_<name>.json` -- keep them.

## Ids and resume

- Geometry rows are keyed by `config_id()` (hash of every geometry setting and
  `segmenter_id()`); current native `geo:4b239b64` (+ SAM 3 water fallback, 2026-12-16; before: `geo:692ccc73` + image-edge waterline, 2026-12-02, `geo:efa59b30` + frame rulers with MoGe distance for route BS, `geo:c7915b31` + licence-plate and stop-sign parts for route R, `geo:886213d9`, `geo:b50935f3` + UniDepth v2, `geo:c7fd7194`, scan `geo:97b6f4e6`). Changing anything there is a new
  config: a full rerun, old rows kept. Readers use the current config only.
- Object labels are keyed `(id, frame, k, config, prompt_id)`. `k` is the
  object's index in that config's `objects_b`, so labels are only valid for
  the config they were made on -- but `object_sizes.py` copies an answer to a new
  config when shot, frame, frame size, phrase and box are identical (`copied_from`; scan and native). Current prompt `objsize:9c59acb6` (2026-12-16: the table question also sees a close-up
  of the object; the free answer is copied from `objsize:cc8afede`, `FREE_SAME_AS`); `objsize:cc8afede` added the vehicle-type question; earlier
  ones (`objsize:5e36938d` anchored, `objsize:f97f4307`) are kept, not scored.
- Abstain rules and the size table are applied at read time: change them and
  re-run `--summary` + `make_report.py`.

## Gotchas (all measured, see the doc)

- **Scan frames are 320 px wide** (native re-grabs: `native_frames.py`; many pilot videos are only 360 x 640 or 568 x 320 natively). Resolution is the main limit on route B (wheels
  read 0.76 x true, IQR ~0.4). Native frames (2026-11-14, `geo:c7fd7194`): B 21 -> 25
  shots, V 25 -> 31 of 46; native is the default since then.
- **SAM 3's phrase is not the object's identity** (most "bollard" masks were
  other things). Do not map phrase -> table entry directly.
- **Do not lead the VLM**: naming the detector's word or offering only its
  entries made the VLM agree with the detector. Ask for identity without hints.
- **VLM heights can be garbage** (runaway digits, millimetres); `vlm_size()`
  drops anything <= 0 or > `MAX_VLM_SIZE_CM`.
- **Scene filter first**: studio / screen / through-glass shots break MoGe's
  scale; they are skipped by default (`--scene all` to include).
- Route A rarely applies: most flood shots show no dry ground.
- `report.html` and its images are local only; not part of the deployed site.
- Do not mark answers right or wrong (owner): nothing has ground truth.
