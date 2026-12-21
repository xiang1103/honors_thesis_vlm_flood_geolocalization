# depth_detection/ -- water depth from geometry

Measures depth without asking the VLM for a number: MoGe-2 turns each pixel
into a metric 3D point, SAM 3 segments water, dry ground and objects, and
depth is read where water touches something solid (the waterline). Water
pixels' own 3D points are never used (reflections, murky water).

Routes, all computed and stored side by side, none overriding another:

| route | depth = |
|---|---|
| A | water level minus a plane fitted to visible dry ground |
| B | an object's height from `reference_sizes.json` (the VLM picks the entry) minus its visible height above the waterline |
| V | same, with the VLM's own height estimate |
| BU, VU | B, V with UniDepth v2 distances |
| R | B with scale from a licence plate (or stop sign) on the object |
| BS | B with MoGe's scale corrected by any plate / stop sign in the frame |

What has been learned: route A rarely applies (flood footage seldom shows dry
ground) and its plane is the weak link; B and V answer more often. Resolution
is the main limit, so frames are re-grabbed at native resolution
(`native_frames.py`, the default). MoGe-2 measured known sizes best of the
depth models tried.

## Run order

```bash
python3 flood_depth_experiments/depth_detection/geometry_depth.py            # 1. MoGe + SAM 3 + routes (GPU)
python3 flood_depth_experiments/depth_detection/object_sizes.py              # 2. VLM: what each object is and how tall (GPU)
python3 flood_depth_experiments/depth_detection/geometry_depth.py --summary  # 3. re-score, no GPU
python3 flood_depth_experiments/depth_detection/site_view.py                 # 4. data for /depth_test.html, no GPU
```

Environment switches: `GEO_SET` (default `testset`, the 400-shot test set in
`geometry_testset/`; `pilot` = 50 random shots in `geometry/`, outputs deleted), `GEO_FRAMES`
(`native` default, `scan`, `slices`), `GEO_WATERLINE=edge`. Needs `HF_TOKEN`
(SAM 3 is gated) and `requirements-geometry.txt`.

| file | what |
|---|---|
| `segment.py` | SAM 3 masks: water (with a fallback phrase set), dry ground, objects, wheels |
| `geometry_depth.py` | MoGe-2, plane, gravity, waterline, all routes, `--summary` |
| `reference_sizes.json` | the size table. Edit it, then re-run `--summary` (no GPU) |
| `object_sizes.py` | VLM per object: free answer + table pick (red-box photo + close-up) |
| `native_frames.py`, `slice_frames.py` | re-grab frames at native resolution / pick frames by content |
| `calibrate_dry.py` | measures known-size objects on dry scenes (MoGe vs Depth Pro vs UniDepth); its outputs were deleted 2026-12-21, the findings are in the scene filter's rules |
| `site_view.py` | data for `/depth_test.html` (local and published site) |

## Rules and traps

- The test set's input frames (`native/`, `frames_native/`, `slices/`) were
  deleted 2026-12-21; only the results, overlays and crops the site shows are
  kept. A re-run must first re-grab frames (`native_frames.py` /
  `slice_frames.py`, which download the videos again).

- Rows are keyed by `config_id()` (a hash of every geometry setting). Any
  change is a new config and a full re-run; old rows stay; readers use the
  current config. Object labels are valid only for the config they were made on
  (`object_sizes.py` copies identical ones forward).
- Abstain rules and the size table apply at read time: re-run `--summary` and
  `site_view.py` after changing them.
- **A script run without the GPU steps rebuilds pages from whatever config is
  current.** If the current config has no rows for a shot set, its page shows
  "not run" everywhere; do not run `site_view.py` blindly.
- **SAM 3's phrase is not the object's identity**; never map phrase -> table
  entry directly.
- **Do not lead the VLM**: naming the detector's word or offering only its
  entries made the VLM agree with the detector. Ask for identity without hints.
- VLM heights can be garbage; `vlm_size()` drops anything <= 0 or too large.
- Studio / screen / through-glass shots are skipped (scene filter); `--scene all`
  includes them.
- `/depth_test.html` is published: the weekly deploy copies `site_view.json`
  and uploads the overlays (shrunk to 960 px) and crops to R2. Whatever
  `site_view.py` last wrote is what the public site shows.
