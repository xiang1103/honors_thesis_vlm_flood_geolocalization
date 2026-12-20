# Water depth from geometry + segmentation

Status: **pilot run** (2026-10-29), **dry-scene calibration** (2026-11-03), scene
filter and routes A / B / V (2026-11-04 to 11-05), code in
`flood_depth_experiments/depth_detection/`. **Start with "Where routes A and B
stand"** below -- the summary of what works and what does not; the dated
sections after it are the measurements it rests on. A non-VLM depth estimate for flood
shots, to be measured on its own first and then, if it holds up, given to the
VLM as extra context (a new condition, C7). It extends the water-depth benchmark
in `flood_depth_experiments/flood_depth/PLAN.md` (read that first; this is its
"Next" item 5, "metric monocular depth + water mask", made concrete).

## The idea in one paragraph

A monocular depth model alone cannot measure water depth: it measures distance
to the camera, and the ground under the water is never visible. But two models
together can measure **how high the water surface sits above the dry ground
around it**. A geometry model (MoGe-2) turns every pixel into a metric 3D point;
a segmentation model says which pixels are water, dry ground and objects. Fit a
plane to the dry ground, extend it under the water, find where the water surface
touches solid things (the waterline), and the height of the waterline above the
plane is the depth.

## Constraints from our data (measured 2026-10-29)

- **Single view, effectively.** Most flood shots are one camera position with
  small movement over a few frames -- little change of viewpoint. Multi-view
  reconstruction (VGGT, pi3, MapAnything, Depth Anything 3) needs parallax to
  beat a single view, so it would add cost without information here. MyCoast and
  other static photos are single images by definition.
- **Low resolution.** Shot-scan frames in `scrape_data/youtube_shot_scan/frames/`
  are 320 px wide: of 400 sampled key frames, 254 are 320x180 (landscape) and
  ~130 are ~320x569 (portrait/Shorts). A waterline on a curb may be a few pixels
  tall. Native-resolution frames depend on downloads working again (blocked
  since 2026-10-24, see `scraping/video_scraping/CLAUDE.md`).
- **3 frames per shot** (key frame = index 1), the same as the VLM conditions.
- **No human depth labels** (owner's decision, 2026-10-21). Accuracy can only be
  checked on the USGS STN high-water-mark photos (PLAN.md, Next item 7).

## Decision: MoGe-2, single view

| | MoGe-2 | VGGT-style multi-view |
|---|---|---|
| input | one image | several images of one scene |
| scale | **metric** (metres) | arbitrary; needs a metric model or known object to scale |
| focal length | estimated (YouTube gives none) | estimated |
| needs camera motion | no | yes -- static shots gain nothing |
| works on MyCoast photos | yes | no |

MoGe-2 outputs, per pixel: a metric 3D point, a surface normal, a validity mask;
plus the camera intrinsics. Each of a shot's 3 frames is processed independently,
which also gives the self-consistency check below for free.

Revisit multi-view only if (a) native-resolution frames with real camera motion
become available and (b) the single-view plane fit turns out to be the weak link.

## Segmentation: what it must find

The segmentation model does **not** find a plane. It labels pixels; the plane is
fitted afterwards from the 3D points of the pixels it labels. Three classes:

| class | used for |
|---|---|
| **water** | its boundary gives the waterline (2D), nothing else |
| **dry ground** -- road, sidewalk, curb top, lawn, parking lot | the ground plane |
| **objects** standing in the water -- vehicles, people, poles, walls, steps, hydrants | waterline points on vertical surfaces |

Candidates, first to try first:

1. **SAM 3**, text prompts ("flood water", "road", "sidewalk", "car", ...).
   Open-vocabulary, masks directly.
2. **Grounding DINO + SAM 2.** Grounding DINO already runs for C5
   (`detect_refs.py`), so its boxes can be reused as SAM prompts.
3. A fixed-class ADE20K model (Mask2Former / OneFormer): has water / road /
   sidewalk, but trained on normal scenes; flooded streets tend to come out as
   all road or all river.

Known hard case for every option: brown, still floodwater that looks like
asphalt. The water/dry-ground boundary is exactly where depth is read, so
segmentation quality there is measured directly (see Evaluation).

## Why not use the water's own 3D points

Pixels inside the water region give wrong 3D points and are **never used to
measure the water level**:

- a reflective surface shows a mirror image of the scene; depth models place
  that image *below* the street (inverted buildings under the road);
- murky, textureless water is filled in by the model's prior, often as a
  continuation of the road.

The water level is only measurable where the surface **touches something
solid**. That contact line is the waterline, and it is found in 2D (the edge of
the water mask), then looked up in the 3D point map at those pixels.

## Two measurements: water surface, and the ground under it

A contact point (where water touches a tyre, curb face, wall) fixes the **top**:
the height of the water surface. Depth also needs the **bottom**, the ground
under that point, which is never visible. Three ways to get it:

| route | ground reference | works when |
|---|---|---|
| **A. dry-ground plane** | fit a plane to visible dry road / sidewalk, extend it under the water; depth = water surface minus the plane below it | dry ground is in view and the street is roughly planar |
| **B. object of known size** | a wheel touches the road and is ~66 cm across, so tyre top minus 66 cm is the ground; likewise a curb (~15 cm), a step, a person's knee | the object is identified and partly above water; needs NO dry ground |
| **C. the object's base elsewhere** | a wall or pole whose bottom is visible where it leaves the water | rare, strong when present |

A is general but rests on the planar-street assumption; B rests on knowing what
the object is. Where both are available they check each other.

## The constraint that makes it robust: water is level

A flood surface is flat and horizontal, so **every waterline point in the frame
sits at the same height along gravity**: contacts on cars, curbs, walls, AND
the shore line where water meets dry ground (the shore is where the ground has
risen to the water level). So:

- one water level per frame: the robust median (3-MAD outliers dropped) of the
  gravity heights of all waterline points, not a per-contact measurement;
- contacts far off that level are segmentation errors (a mask edge ending on a
  shadow) and drop out automatically;
- the IQR of the waterline heights is a label-free confidence (3 cm believable,
  40 cm wrong); the gap between the contact level and the shore level is a
  second check (they should agree);
- depth anywhere = water level minus the ground below it, so depth can be read
  under water that touches nothing (rays through water pixels meet the level
  surface; the extended plane is below).

**Gravity is not the ground plane's normal.** On a sloped street the two differ,
and the slope is exactly what makes route A non-zero (on a flat street with a dry
shore, the water would be 0 cm deep). Gravity is estimated from vertical
surfaces (walls, car sides and poles have horizontal normals, so "up" is the
direction none of them have) and falls back to the plane normal, then to the
camera's up axis.

## Sampling at the contact line

- **Just off the edge, on the solid side.** Depth models blur across object
  boundaries, so the 3D point exactly on the mask edge mixes tyre with water (or
  its reflection). Masks are eroded by 1 px and the point is taken on the object
  / dry-ground side.
- **Water below, not beside or above.** A contact is an object pixel with water
  within 3 px directly BELOW it. Water above an object pixel is an occlusion (a
  car bonnet seen against the water behind it), not a contact.
- **On a vertical surface.** The surface normal at a contact must be roughly
  horizontal (`|n . g| < 0.5`). A "contact" on a horizontal surface is shore.
- **Many weak contacts over one sharp one.** At 320 px a curb waterline is 2-3
  pixels; the level constraint pools all of them.

## Pipeline, per frame

1. **Geometry.** MoGe-2 on the frame -> point map `P[y,x]` (metres, camera
   frame), normals `N[y,x]`, validity mask.
2. **Segmentation.** Water, dry ground, objects, wheels.
3. **Ground plane.** RANSAC on dry-ground points whose normals face up (within
   40 deg); threshold grows with distance (max(2 cm, 1.5% of range)); SVD refit
   on inliers. Record inlier fraction, residual (cm).
4. **Gravity**, as above; record which basis was used and the street slope.
5. **Waterline**: contacts and shore, sampled as above.
6. **Water level**: robust median of their gravity heights; IQR; contact-shore gap.
7. **Route A**: depth at each contact (moved onto the level) down to the plane;
   median and p90 over the water region via rays.
8. **Route B**: for each wheel mask touching water, tyre top (95th percentile
   height) minus 66 cm = ground; depth = level minus that.
9. **Abstain** (`abstain_reason()`, applied to stored numbers so thresholds can
   change without the GPU): no water; no dry ground; plane residual > 5 cm;
   < 8 contact px (`shore_only` if there is shore); waterline IQR > 20 cm;
   contact below the plane by > 5 cm (`contact_below_ground`: the dry surface is
   raised, e.g. a sidewalk above a flooded road); depth > 3 m.

Per shot: the 3 frames' depths, their median, and their spread.

## Segmentation backend actually used

**SAM 3 only** (`facebook/sam3`, owner's decision 2026-11-04). It was gated
until 2026-11-03, so the first flood pilot (2026-10-29) used Grounding DINO
base + SAM 2.1 hiera-large; that backend has since been removed from
`segment.py` to save compute and time. Overlaps resolve objects > water >
ground (a water mask around a half-submerged car otherwise swallows the car,
and its lower edge is the contact we want).

## What this cannot do

- **Deep water with no dry ground in view** -- no plane, abstain.
- **A flat street with nothing standing in the water** -- only shore points,
  which read ~0; abstain rather than answer 0.
- **Ground that changes slope under the water** (a dip, an underpass): the
  extended plane is wrong and the answer is too shallow. Not detectable from one
  frame.
- **Very low resolution**: at 320 px, one pixel can be several cm at 5-10 m;
  the error floor is set by that, not by the models.

It is a different failure profile from the VLM's, which is the point: where the
two agree, the answer is more trustworthy.

## Evaluation (no labels)

1. **Coverage** -- share of shots with a non-null depth, and the abstain reasons.
2. **Self-consistency** -- spread of depth across a shot's 3 frames, compared
   with C1's within-shot spread on the same shots (VLM: up to ~60 cm). This is the
   go / no-go number.
3. **Level checks** -- the waterline IQR, and the gap between the contact level
   and the shore level (`level_gap_cm`); both should be small if the water really
   is level and the masks are right. (Shore height above the plane is NOT a
   check: shore points are dry ground, so they are in the plane fit.)
4. **Agreement with C4/C5** on the same shots -- not accuracy, but large
   systematic gaps point at one side's failure mode.
5. **Overlays** -- write an image per frame (water / ground / object masks,
   waterline coloured by height, the number) and look at a sample by eye.
6. **Accuracy, later** -- USGS STN photos with high-water marks (PLAN.md item 7):
   the only measured ground truth in reach.

## C7: geometry as VLM context

Only if the pilot passes. Two variants, so the difference shows what the VLM
adds beyond the geometry:

| condition | input |
|---|---|
| C7a | C5 + overlay (water tinted, waterline drawn), no number |
| C7b | C7a + the computed depth as text, with confidence and basis, e.g. `geometry estimate: 25 cm (medium; waterline on a car tyre, 3 frames agree within 6 cm)` |

Not planned: giving the VLM a colour-mapped depth image (VLMs read false-colour
maps poorly). C7b anchors the model the way C3's uploader text does, so report it
separately and measure how often the answer simply repeats the given number.
When the geometry abstains, C7b says so rather than omitting the line.

## Code and outputs

`flood_depth_experiments/depth_detection/`:
- `segment.py` -- the masks (SAM 3), with a config id.
- `geometry_depth.py` -- MoGe-2, plane, gravity, waterline, route A, and the geometry half of
  routes B / V (every reference-able object standing in water, its visible height); computes
  B and V from the stored numbers + labels; overlays, summary. `--summary` re-scores without a GPU.
- `reference_sizes.json` -- route B's fixed size table (30 entries, top height above ground,
  range, basis, source, SAM 3 phrases). Edit it and re-run `--summary`; no GPU rerun needed.
- `object_sizes.py` -- the local VLM's two separate answers per object (table entry; own size).
- `calibrate_dry.py` -- measures known-size objects on dry scenes (see
  "Dry-scene calibration"); `--summary` likewise.
- `make_report.py` -- `geometry/report.html`: routes A, B and V per frame, the original frame
  and the masked overlay per frame, every object with its crop, both sizes and both depths,
  next to the VLM's C1-C5 (local only; the frames are
  YouTube stills and are never published).

MoGe is installed in `newEnv_local` as `moge` 3.0.0 + `utils3d_moge`, both
`--no-deps` (its full dependency list pulls gradio and a CUDA-compiled
`flex-gemm`, which MoGe-2 inference does not use).

Experiment outputs only, nothing in `data/` (same rule as PLAN.md):

```
scrape_data/experiments/flood_depth/geometry/
  shots.jsonl     the 50 chosen shots (written once, reused)
  frames.jsonl    one line per (shot, frame, config): every number + abstain reason
  overlays/<video>_shotNNN_<j>.jpg   current config, one per frame: water blue, dry ground
                  green, objects orange, A contacts red, A shore yellow, B/V objects magenta
                  (box, top-to-waterline line, number = the object's k)
  frames/<video>_shotNNN_<j>.jpg     the original frame, unmasked (copy, for the report)
  crops/<video>_shotNNN_<j>_<k>.jpg  each B/V object, cropped and enlarged
  object_labels.jsonl                object_sizes.py's answers, per (shot, frame, k, config, prompt)
  overlays/gdino-sam2/, overlays/sam3/, overlays/sam3-wheels/, summary_gdino-sam2.json,
  summary_sam3.json, summary_sam3-wheels.json   the earlier runs, kept as they were
  summary.json    per route: coverage, abstain reasons, spread vs C1, gap to C4/C5, per shot
  report.html     make_report.py: routes A and B next to the VLM's C1-C5, per shot
```

Ids match the shot-scan ledger and `full_5cm/`, so results join with the VLM
answers. Point maps are not stored (large, recomputable).

## Where routes A and B stand (2026-11-10)

A summary of everything measured so far (50-shot pilot, 46 shots / 138 frames
after the scene filter, frames 320 x 180 px, config `geo:299e6b18`, VLM sizes
prompt `objsize:f97f4307`). **No answer has been checked against ground
truth**; "works" below means the method runs, answers, and is self-consistent
or agrees with independent knowledge -- not that it is right. Every answer is
on `geometry/report.html` for people who know flooding to judge.

| | route A (plane) | route B (table size) | route V (VLM size) |
|---|---|---|---|
| depth = | water level - dry-ground plane, along gravity | table height of an object in water - its visible height | VLM's height of the object - its visible height |
| needs | visible dry ground + a waterline on objects | an object of known size standing in water, top visible | an object standing in water, top visible |
| frames answered (of 138) | 6 | 23 | 27 |
| shots with an answer (of 46) | 5 | 12 | 18 |
| shots answered on all 3 frames | 0 | 3 | 3 |
| within-shot spread, median (VLM C1, same shots) | -- | 13.6 cm (5.0) | 28.1 cm (10.0) |
| main reason for no answer | no dry ground (67), water touches only ground (27), ground not flat (18) | no reference object in water (68), not a table object (14), objects disagree (8) | no reference object in water (68), objects disagree (24) |

Where two routes answer the same frame: B vs V 9 frames, median |diff| 15 cm;
A vs B 4 frames, median |diff| 58 cm.

### Route A: what works

- **The geometry runs on every frame** and every intermediate is stored
  (plane, gravity basis, contacts, shore, level and its IQR), so thresholds
  change without a GPU (`--summary`).
- **It needs no assumed size.** Where it applies it is the only route that
  measures depth from the scene itself.
- **It has built-in self-checks**: water is level, so the contact and shore
  heights must agree (`level_iqr_cm`, `level_gap_cm`), and the ground plane
  must fit (`plane_resid_cm`). These catch bad frames rather than guess.
- **SAM 3 helped**: dry ground found went from 0.1% to 2.1% of the frame
  (median), answering frames from 2 to 5-6.
- A few answers look plausible against the VLM and the overlays (e.g.
  `G91_dMVieV8:shot025` 25-26 cm under the old segmenter, VLM 30-35 cm;
  `OAZKqcG2HTU:shot002` 6.9 cm at a hydrant).

### Route A: what does not work

- **Coverage is ~4% of frames, and that is structural.** Typical YouTube flood
  footage shows no dry ground: the road is under water from edge to edge, or
  the camera is in the water. 67 of 138 frames have no dry ground to fit; 27
  more have water meeting only ground, no object to put a waterline on. Better
  segmentation cannot create ground that is not in view.
- **The extended plane is the weak link.** The plane is fitted on whatever dry
  ground is visible -- lawns, a sloped driveway, a bank -- and extended under
  the water. 18 frames fail the flatness check; the calibration measured
  wheel-hub height above the plane at 0.67 x true with IQR 0.67, i.e. the plane
  extended to 20+ m is off by tens of centimetres. `E7knsQuTRLo:shot006` gave
  197 cm because the "ground" was a river bank.
- **The level constraint is usually violated.** Contact and shore heights
  differ by a median of 25 cm; water cannot do that, so the water mask, the
  contacts or the depth map is off in most frames. This gap is not yet an
  abstain rule (open).
- **No shot answered on all 3 frames**, so its consistency cannot be measured.

### Route B (table sizes): what works

- **3-4x route A's coverage** (23 frames, 12 shots), and it needs no ground
  plane, no gravity and no frame-wide level -- each object carries its own
  waterline.
- **Generalised beyond wheels** (2026-11-05): any object in the 30-entry
  `reference_sizes.json` (tyres, cars by type, buses, curbs, hydrants, cones,
  drums, barriers, guardrails, bollards, mailboxes, bins, garage doors). 182
  objects standing in water were found in 60 frames, against 12 frames with
  wheels.
- **MoGe's scale holds on real street scenes**: licence plates (flat, standard,
  fully visible) measured 1.07-1.09 x true in the dry calibration.
- **Objects in one frame mostly agree**: of 31 frames with usable objects, 8
  disagreed by more than 25 cm. Example, `G91_dMVieV8:shot025` frame 1: a car
  and two tyres gave 30-42 cm; route B answered 34 cm on all three frames
  (33.7, 32.9, 35.3; VLM C1 30-35, 10-15, 30-35).
- **The VLM's identification is usable when it is asked fairly**: offered the
  whole table without the detector's word, it names common objects (car, car
  tyre, person) consistently with its own free description.

### Route B: what does not work

- **Resolution.** At 320 px a wheel is 5-10 px across. The calibration read
  wheels 0.76 x true with IQR ~0.4 (~24 cm on a 64 cm tyre); only 40% landed
  within 20%. Depth = size - visible height inherits all of it: a visible
  height read 23% short makes the water look that much deeper.
- **SAM 3's word is often wrong.** Of 28 "bollard" masks the VLM called ~4
  bollards (the rest mailboxes, boats, trash cans, hydrants, mooring posts);
  most "door" masks were car doors or windows; "curb" masks were hydrants.
  The phrase cannot pick the table entry by itself.
- **The table question was anchored at first**: told the detector's word and
  offered only its entries, the VLM confirmed the detector (9 of 15 "bollard"
  picks were described as something else). Fixed (whole table, no word), but
  it shows the pick is sensitive to the prompt.
- **Less consistent than the VLM it was meant to check**: within-shot spread
  13.6 cm vs C1's 5.0 cm on the same 3 shots.
- **Occlusion and mask edges**: a car hidden behind another, a wheel arch, a
  wake or reflection at the waterline all move the visible height; there is
  no check for them beyond "top cut off by the frame" and the VLM's "top
  visible".
- **The table is unverified** (`checked: false` on all 30 entries) and US-only.

### Route V (VLM sizes): what works and what does not

- **Works**: widest coverage (27 frames, 18 shots), and it is the only route
  for objects not in the table. Where the VLM's free answer and its table pick
  name the same thing, its heights match the table closely: car tyres 70 vs
  64 cm, sedans 147.5 vs 145, people 175 vs 170, small SUVs 170 vs 170.
- **Does not work**: what the VLM thinks it is sizing is unstable. Asked
  freely it sometimes describes a different object than the box holds -- a
  tyre-sized mask called "car" and given 140 cm (depth 108), a heavy tyre
  called a wheel loader and given 300 cm. Hence 24 frames with objects
  disagreeing and a 28 cm within-shot spread. 10 of 182 answers were not
  heights at all (runaway digits, or 1500 for a car), now discarded
  (`MAX_VLM_SIZE_CM`). Route V also depends on the VLM, so it is not an
  independent check on the VLM benchmark.

### What would change the picture

1. **Native-resolution frames.** Downloads work again (since 2026-10-25), so
   this is now actionable: the 50 pilot videos and the calibration's videos
   re-downloaded (transient, per the video-bytes rule) and their frames kept
   at full size. Resolution is the main limit on route B and part of route A's.
2. **Agreement rule for B / V**: count an object only when the VLM's free
   answer and its table pick name the same thing (would remove most of V's
   outliers). Not built -- it decides which answers count.
3. **Contact-vs-shore gap as an abstain rule** for route A.
4. **A hand-picked set of shots with dry ground** to see route A's accuracy
   where it applies, instead of its coverage on random shots.
5. **Some ground truth** (STN high-water marks, PLAN.md step 7) -- until then
   every comparison here is consistency, not accuracy.

## Pilot results (2026-10-29)

50 random eligible flood shots (one per video, seed 0), 150 frames, config
`geo:8805ed22`, ~0.7 s per frame on one GPU.

| | frames |
|---|---|
| route A answered | **2** (1 shot) |
| no dry ground | 93 |
| shore only (no contacts) | 23 |
| no water found | 21 |
| plane fit poor | 10 |
| contact below ground | 1 |

The one answered shot (`G91_dMVieV8:shot025`, cars in a flooded residential
street): 25.4 and 26.0 cm on two frames; the VLM said 30-35 cm (C4, C5) and
10-15 / 30-35 cm across C1's frames. Plausible, but one shot is not evidence.

What the overlays show:
- **Most YouTube flood shots have no dry ground in view.** Of the 93
  `no_dry_ground` frames, 86 have under 1% dry ground. In 73 a ground class WAS
  detected but the water mask covered it, which is mostly correct (the road
  really is under water) and partly the water mask over-reaching onto wet dry
  road. Route A's precondition fails on the typical shot, not on a few.
- **A large share is not a scene at all**: news broadcasts with picture-in-
  picture and banners, split screens, TikTok text, reporters filling the frame,
  windscreen views. Geometry on those is meaningless; they need filtering
  before any depth method, VLM or geometric.
- **Contacts exist where route A cannot use them.** 27 frames have >= 8
  contact pixels (cars and people standing in water), mostly in frames without
  dry ground.
- **Route B (wheels) is not trustworthy yet.** It gave a number on 35 frames,
  but values range from -173 to 153 cm. Some shots are self-consistent
  (`fm3jEamEAvk`: 52 / 47 / 47 cm; `Wb0JQd86SoI`: 34 / 38) and some are not;
  the "wheel" box often covers the whole car, so the "tyre top" is the roof.

Within-shot spread could not be compared with the VLM: no shot was answered on
all 3 frames. The go / no-go question is therefore not answered yet; the
measured finding is that **route A covers ~1% of random flood frames**.

### SAM 3 rerun (2026-11-04)

Same 50 shots, same geometry, `--segmenter sam3` (config `geo:1f983847`);
scored on the 46 the scene filter keeps.

| | gdino-sam2 | sam3 |
|---|---|---|
| dry ground, median share of frame | 0.1% | 2.1% |
| frames with no dry ground | 84 | 67 |
| frames with no water | 19 | 10 |
| plane fit too poor (> 5 cm) | 10 | 18 |
| frames answered / shots with an answer | 2 / 1 | 5 / 4 |

SAM 3 finds far more ground and water; answering frames went from 2 to 5.
No answer has been checked against ground truth -- all of them are shown with
their overlays and the VLM's C1-C5 in `geometry/report.html` for people who
know flooding to judge. The stored numbers, without verdicts:

| shot | segmenter | answer | contact minus shore level | note |
|---|---|---|---|---|
| `G91_dMVieV8:shot025` | gdino-sam2 | 25.4, 26.0 cm (2 of 3 frames) | -5, 21 cm | sam3 declines it: its ground mask adds the lawns beside the road, plane error 7-13 cm |
| `OAZKqcG2HTU:shot002` | sam3 | 6.9 cm (frame 1) | -3 cm | night street, water around a hydrant |
| `uH6EqiDJb0U:shot001` | sam3 | 32.1 cm (frame 1) | 52 cm | |
| `_EkgRTOzd7E:shot009` | sam3 | -3.6, -3.0 cm (frames 2, 3) | 46, 32 cm | |
| `E7knsQuTRLo:shot006` | sam3 | 197.4 cm (frame 1) | -159 cm | river in woodland; "ground" is the bank |
| `iDiB4kzythQ:shot001` | sam3 | 233.9 cm (frame 1) | -165 cm | scene-filtered shot, not in the 46 |

The contact-minus-shore gap is the method's own consistency number: water is
level, so the two should agree. It is recorded but is not an abstain rule.
Whether to make it one is open; the threshold should not be picked from these
answers. Either way route A answers a handful of the 50 shots with either
segmenter.

### Routes A and B together, SAM 3 only (2026-11-04)

Owner's decisions: every prediction runs BOTH routes, stored side by side
(neither overrides the other), and segmentation is SAM 3 only -- the
Grounding DINO + SAM 2 backend is removed from `segment.py` (its pilot rows
stay in `frames.jsonl` under config `geo:8805ed22`). Grounding DINO is still
used by the VLM benchmark's C5 boxes (`detect_refs.py`), which is separate.

Route B was rewritten to be the known-size measurement on its own: per
wheel whose mask has water within 3 px below it, the wheel's waterline is
the median row of those pixels, visible height = (waterline row - top row) x
distance / focal length (MoGe-2's distance and focal), depth = 66 cm -
visible height; the frame's answer is the median over wheels. No ground
plane and no frame-wide water level. Abstains: `no_wheel`,
`no_wheel_in_water`, `wheels_disagree` (> 25 cm apart in one frame),
`visible_taller_than_tyre` (depth < -5 cm), `implausible` (>= 66 cm). The
2026-11-03 calibration measured wheels about 23% small with a wide spread at
320 px; that applies to these numbers too.

Config `geo:ad6cfddb`, the same 50 shots, scored on the 46 the scene filter
keeps:

| | route A | route B |
|---|---|---|
| frames answered (of 138) | 5 | 12 |
| shots with an answer | 4 | 6 |
| shots with all 3 frames answered | 0 | 3 |
| main abstain | no dry ground 67 | no wheel found 91 |
| within-shot spread, median (VLM C1 on the same shots) | -- | 12.7 cm (20.0) |

No frame got an answer from both routes. Every answering shot, without
verdicts (the page shows the overlays for judging):

| shot | route A (per frame) | route B (per frame) | VLM C1 | C4 / C5 |
|---|---|---|---|---|
| `G91_dMVieV8:shot025` | plane fit poor x3 | 35.0, 29.3, 30.0 | 30-35, 10-15, 30-35 | 30-35 / 30-35 |
| `fm3jEamEAvk:shot001` | no dry ground x3 | 44.2, 41.8, 31.5 | 45-50, 45-50, 40-45 | 50-55 / 50-55 |
| `QBIdCeHrNDE:shot001` | -- | 3.7, 14.9, 19.3 | 30-35, 10-15, 10-15 | 45-50 / 30-35 |
| `6sb8krWtsDY:shot001` | -- | 15.6, --, -- | 30-35, 20-25, 10-15 | 30-35 / 30-35 |
| `DLsDHu-0Ru0:shot002` | plane fit poor x3 | --, --, 36.0 | 10-15, 10-15, 20-25 | 30-35 / 30-35 |
| `by1rbFm-w1g:shot002` | -- | --, --, 61.3 | 40-45, 45-50, 20-25 | 100-105 / 100-105 |
| `E7knsQuTRLo:shot006` | 197.4, --, -- | no wheel | 20-25, 10-15, 20-25 | 100-105 / X |
| `OAZKqcG2HTU:shot002` | 7.0, --, -- | no wheel | 10-15 x3 | 30-35 / X |
| `_EkgRTOzd7E:shot009` | --, 0.0, 0.0 | -- | 10-15 x3 | X / X |

(`iDiB4kzythQ:shot001`, A 233.9 cm on frame 1, is a scene-filtered shot.)

### Route B generalised: any reference object, table sizes (B) and VLM sizes (V) (2026-11-05)

Owner's direction: route B must work for any object of known size, not only
wheels; keep a fixed, high-fidelity size table as the reference; also try
the VLM's own size estimate, and show how trustworthy it is.

**Geometry (no size assumed).** SAM 3's object query gained traffic cone,
traffic barrel, concrete barrier, guardrail, bollard, trash can (this also
adds route A contact candidates). Every instance whose phrase can be a table
entry and whose mask has water within 3 px below is kept (>= 20 px, IoU > 0.6
across phrases = one object, at most 10 per frame): top row, own waterline
row, distance, visible height = rows x distance / focal. Config `geo:299e6b18`.

**Size table.** `reference_sizes.json`: what height the object's TOP is above
the ground it stands on, with a range, a basis (standard / geometry from
tyre size codes / typical spec sheets / varies) and a source line. Used only
if the basis is not "varies", it stands on the flooded ground (house doors:
the doorstep is often above the street) and the half-range is <= 20 cm.
Persons, house doors, fences, full-size vans and box trucks are listed but
not used. All entries say `checked: false`: written from known standards and
spec sheets, not yet verified against the documents.

**VLM (object_sizes.py), two separate questions per object**, on the frame
upscaled 3x with a red box: (free) what is it, is its top visible, how high
is its top in cm -- no table shown; (table) which table entry it is -- labels
only, never heights. Route B = table height - visible; route V = VLM height -
visible; per frame, the median over usable objects, abstain if they spread
> 25 cm.

The first table prompt (`objsize:5e36938d`) named the SAM 3 phrase and offered
only that phrase's entries. The pick followed the detector: 9 of 15 objects
picked as "bollard" were named mailbox, trash can, mooring post or dock piling
by the free question. The current prompt (`objsize:f97f4307`) offers the whole
table and does not name the phrase; 128 of 182 picks stayed the same. Both
are kept in `object_labels.jsonl`; only the current prompt is scored.

**Results**, 46 kept shots (138 frames), 182 objects standing in water in 60
frames (car 41, wheel 40, bollard 28, person 19, door 17, guardrail 10, ...):

| | route A | route B (table) | route V (VLM size) |
|---|---|---|---|
| frames answered | 6 | 23 | 27 |
| shots with an answer | 5 | 12 | 18 |
| shots, all 3 frames | 0 | 3 | 3 |
| within-shot spread, median (VLM C1 same shots) | -- | 13.6 cm (5.0) | 28.1 cm (10.0) |
| main abstains | no dry ground 67 | no object in water 68, not in table 14, objects disagree 8 | no object in water 68, objects disagree 24 |

Same frame by two routes: B - V 9 frames, median |diff| 15 cm; A - B and A - V
4 frames each.

**How trustworthy the VLM's sizes are.** 10 of 182 free answers were not
heights (degenerate output like `15000000...`, or 1500 for a car -- millimetres);
sizes <= 0 or > 1000 cm are not answers (`MAX_VLM_SIZE_CM`). For the 109
objects where the VLM picked a table entry and gave a usable height: median
|VLM - table| 15 cm, 50% inside the table's range. It splits sharply by whether the two answers
agree on WHAT the object is:

| entry the VLM picked | n | table cm | VLM median cm | median abs diff |
|---|---|---|---|---|
| passenger-car tyre | 25 | 64 | 70 | 6 |
| adult person | 18 | 170 | 175 | 5 |
| sedan | 14 | 145 | 147.5 | 5 |
| small/mid SUV | 6 | 170 | 170 | 0 |
| bollard | 13 | 107 | 100 | 47 |
| curbside mailbox | 7 | 135 | 120 | 15 |
| SUV / pickup tyre | 7 | 76 | 150 | 74 |
| guardrail | 5 | 79 | 100 | 21 |
| heavy truck / bus tyre | 5 | 104 | 300 | 196 |
| curb | 3 | 15 | 70 | 55 |

Where the free answer names the same thing (car, car wheel, person) the
VLM's sizes sit within ~5 cm of the table. The large gaps are objects the two
questions identify differently: the free question called the "heavy tyre"
objects a wheel loader and sized the whole machine; the "curb" objects a fire
hydrant. So the VLM knows common sizes well, but which object it is sizing
is not stable between questions, and that is what route V's spread (28 cm)
reflects. Not yet a rule: abstaining when the two answers name different
objects.

### Coverage step 1: contact seam, car type, outliers (2026-11-10)

Diagnosis first (SAM 3 rerun on all 138 frames, measuring how far below each
instance the water starts): of 128 frames with water, only 60 had a reference
object counted "in water", although SAM 3 had found one in 44 more. SAM leaves
a 3-6 px seam between an object's mask and the water mask (the waterline
itself, splash, shadow), and the rule wanted water within 3 px. Allowing 6 px:
75 frames; 10 px: 80. A further ~23 frames have only non-table things in the
water (tree trunks, buildings, poles, walls, stairs); ~23 have nothing at all.

Three changes, config `geo:04ed7f18`, prompt `objsize:cc8afede`:

1. **Seam** (`SEAM_PX = 6`): per mask column, the first water row within 6 px
   below the column's bottom; waterline = middle of the seam; the seam width
   and cm per pixel are stored, so each object carries its +- uncertainty.
2. **Vehicle-type question**: when the table pick is "none" and the VLM's own
   free answer names a vehicle (not a part: wheel, door, window, loader ...),
   ask which vehicle type, with a close-up, among the vehicle entries only.
   Asked for 32 objects: sedan 17, small SUV 2, full pickup 1, can't tell 12.
   The sedan share is high -- worth checking on the page that it is not a
   default answer.
3. **Outliers dropped, not the frame**: objects more than 12.5 cm from the
   median are dropped when a strict majority stays; otherwise the frame still
   abstains. Dropped in 5 frames (B) and 9 (V); shown struck through on the page.

| | before (geo:299e6b18) | after (geo:04ed7f18) |
|---|---|---|
| frames with a reference object in water | 60 | 75 |
| objects in water | 182 | 266 |
| route B frames / shots answered | 23 / 12 | **32 / 19** |
| route V frames / shots answered | 27 / 18 | **41 / 25** |
| B vs V, same frame | 9 frames, median abs diff 15 cm | 19 frames, 10 cm |
| VLM size vs table (objects, median abs diff) | 109, 15 cm | 155, 10 cm |

Within-shot spread (shots answered on all 3 frames, only 3 per route): B
10.8 cm (VLM C1 on the same shots 20.0), V 15.5 cm (C1 5.0) -- too few shots
to read anything into. Remaining object losses (B): not in table 69, top
hidden 41 (mostly car wheels under the arch), size varies 32 (people),
visible taller than size 22.

Next candidates (built in step 2, below): pose keypoints for people (waterline as a
fraction of body height), wheel centre instead of tyre top, native-resolution
frames. Not built: standard building features (stair risers, block / brick courses).

### Coverage step 2: people by keypoints, tyres by hub, native frames (2026-11-14)

Two new ways to read an object, used only where "size - visible height" cannot be:

1. **People: pose keypoints** (`POSE_ID = usyd-community/vitpose-plus-base`,
   ViTPose top-down on every "person" box, run inside `geometry_depth.py`).
   Each keypoint above the person's waterline sits at a known share of standing
   height (Drillis & Contini: nose 0.90, shoulder 0.818, hip 0.52, knee 0.285,
   ankle 0.039), plus the head top (mask top, 1.0) when the VLM says the top is
   visible. Fitting row against share and reading off the waterline row gives the
   share of the body under water; depth = share x stature (table 170 cm for B, the
   VLM's height for V). The stature's spread now scales with depth (150-190 cm =
   +-12% of the depth) and MoGe's scale is not used. Gates: keypoint score >= 0.5,
   box >= 25 px tall, shoulders seen and hips or head top, landmarks spanning
   >= 0.18 of the body, shoulder-hip line within 30 deg of vertical, and no
   confident knee / ankle below the waterline (then the mask's waterline is not
   where the legs enter the water). B uses people only this way; V falls back to
   the VLM's height - visible when the keypoints fail.
2. **Tyres with a hidden top: the hub** (`wheel_hub`). The mask's per-row width
   (now stored for tyre / wheel masks) is widest at the hub when the hub is above
   water and the arch cuts the top above it; the hub is half the diameter above
   the ground, so depth = diameter / 2 - (waterline - hub row) x cm per px. Gates:
   the widest row >= 2 rows from the visible top and from the waterline, top and
   bottom rows <= 0.9 of the widest.

Plus answers carried over: `object_sizes.py` copies an earlier answer when the
object is the same (shot, frame, SAM 3 phrase, box) under the same prompt -- all
266 objects matched, so the VLM was not re-asked (rows carry `copied_from`).

320-px scan frames, config `geo:97b6f4e6` (step 1 was `geo:04ed7f18`):

| | step 1 | step 2 |
|---|---|---|
| route B frames / shots answered | 32 / 19 | **37 / 21** |
| route V frames / shots answered | 41 / 25 | **44 / 25** |
| shots answered on all 3 frames (B / V) | 3 / 3 | 4 / 4 |
| B vs V, same frame | 19 frames, median abs diff 10 cm | 25 frames, 6.7 cm |
| B objects with a depth: top / hub / keypoints | 96 / -- / -- | 96 / 18 / 10 |

People measured by keypoints look steady across a shot's frames (one shot
100-104 cm on all three frames, another 117-120 cm) -- steady, not checked.
People still lost (B, 37 picked as "adult person"): 8 the free question calls a
car / door (identity conflict, no keypoints because SAM 3's phrase was not
"person"), 6 too small at 320 px, 3 legs below the waterline, 2 torso not seen.
Remaining B losses overall: not in table 84 (now counted before "top hidden"),
visible taller than size 22, top hidden 7.

**Native frames** (`native_frames.py`): each pilot video downloaded once (a
temporary file, deleted after), the scan's own timestamps re-grabbed at the
format the scan downloads (<= 720p), saved under `geometry/native/`. Many pilot
videos are small natively (portrait 360 x 640, 568 x 320), so the gain differs
per shot. Runs as its own config (`GEO_FRAMES=native`), page `report_native.html`.
All 50 videos downloaded (one 403 retried and passed; no block), 150 frames:
1280 x 720 for 25 videos, 360 x 640 for 12, the rest 406-960 px wide. Config
`geo:c7fd7194`, the VLM asked fresh (285 objects; native frames are not
upscaled, crops are).

| (46 shots after the scene filter) | 320-px scan (step 2) | native |
|---|---|---|
| frames with a reference object in water | 75 | 90 |
| objects in water | 266 | 285 |
| route B frames / shots answered | 37 / 21 | **43 / 25** |
| route V frames / shots answered | 44 / 25 | **63 / 31** |
| shots answered on all 3 frames (B / V) | 4 / 4 | 6 / 9 |
| within-shot spread, median (B / V; VLM C1 same shots) | 9.1 / 13.5 (12.5 / 7.5) | 5.7 / 16.5 (10.0 / 10.0) |
| B vs V, same frame | 25 frames, 6.7 cm | 37 frames, 5.3 cm |
| VLM size vs table (objects, median abs diff, inside range) | 155, 10 cm, 50% | 168, 6 cm, 58% |
| B objects with a depth: top / hub / keypoints | 96 / 18 / 10 | 118 / 20 / 5 |

Same shot, both resolutions: B on 18 shots, native - scan median +6.7 cm (abs
7.9); V on 24 shots, median +0.3 cm (abs 10.1). Fewer people pass the keypoint
gates at native (5 vs 10) -- not yet looked into (the VLM was asked again, so
`top_visible`, which decides whether the head top is used, can differ).

**Native frames are the default from 2026-11-14** (owner): `report.html` /
`summary.json` are native; the 320-px run is `report_scan.html` / `summary_scan.json`
(`GEO_FRAMES=scan`).

### Second depth model: routes BU / VU on UniDepth v2 (2026-11-18)

Owner: use MoGe-2 and UniDepth v2 side by side (the dry calibration below
puts them level on native frames). `geometry_depth.py` runs UniDepth v2
(`DEPTH2_ID`) on every frame next to MoGe-2; every object in water also gets
`dist_m_u`, `cm_per_px_u`, `visible_cm_u` (median over the same mask). Routes
**BU / VU** are B / V with those numbers: same SAM 3 masks, same objects, same
VLM labels, same pose / hub methods -- only distance and focal change. Route A
stays MoGe-2 (it needs normals). Config `geo:b50935f3` (native); the VLM
was not asked again: `object_sizes.py` carried all 285 answers over (carry-over
now works on native frames too, matched on frame size as well).

| route | frames / shots answered | within-shot spread | geometry - C4 (abs) | geometry - C5 (abs) |
|---|---|---|---|---|
| B (MoGe-2) | 43 / 25 | 5.7 cm | -13.5 (27.9), n 21 | -7.7 (23.5) |
| BU (UniDepth) | 43 / 25 | 18.5 cm | -14.9 (25.4), n 21 | -12.5 (22.9) |
| V (MoGe-2) | 63 / 31 | 16.5 cm | -15.7 (38.6), n 27 | -10.0 (50.1) |
| VU (UniDepth) | 55 / 33 | 17.9 cm | -19.4 (37.4), n 28 | -21.8 (32.5) |

Same frame, two depth models: **B - BU median -2.4 cm (abs 4.3) over 37
frames; V - VU 0.0 (abs 6.1) over 52.** The depth model moves a frame's answer
by ~4-6 cm, about as much as the size source does (B - V abs 5.3; BU - VU
abs 7.5). B and V answer the same frames as before (MoGe-2 rows unchanged).
VU answers 8 fewer frames but 2 more shots than V: with other visible heights
some objects pass or fail `visible_taller_than_size` and the outlier rule.
BU's within-shot spread is larger (18.5 vs 5.7 cm, few shots with all 3
frames answered).

### Route R: scale from a licence plate or tyre on the object (2026-12-02)

Config `geo:886213d9` (adds the SAM 3 part query `"license plate."`, kept out of
the water / object masks, so A / B / V / BU / VU are unchanged; all 285 object
labels copied, no VLM rerun). Idea: B's error is mostly MoGe's cm per pixel.
A part of the SAME object with a fixed real size is at the same distance, so
`cm/px = part cm / part px` needs no depth model.

- **Rulers and their sizes**: licence plate, US 30.5 cm wide (width/height
  1.2-3.5) or EU 52 cm (3.5-6); tyre diameter from the table (`tyre_car` /
  `tyre_suv` / `tyre_heavy`, picked from the vehicle's entry by `TYRE_FOR`).
- **Linking part -> object, by position, not by the VLM** (`attach_parts`):
  each plate / tyre mask goes to the object whose box holds >= 80% of it, the
  one whose mask holds most of it; used only if >= 50% lies inside the
  object's MASK, it is above the object's waterline, not cut by the frame, and
  >= 8 px. The object's own size is still the VLM's table pick, as in B.
- **Tyre in water measures itself**: its widest row is the hub and spans the
  diameter, so depth = D/2 - (waterline - hub) x D / widest px.
- Tyre checks: hub visible (`wheel_hub`), visible height <= widest row (a
  round tyre is never taller than wide), with the top visible not oval.
- People are not measured by R (pose in B uses no scale).

Results, 46 shots: **R answers 17 frames / 11 shots** (B 43 / 25); within-shot
spread 7.1 cm (2 shots with all 3 frames). Same frame: **B - R median +9.9 cm
(abs 9.9, n 11)**, V - R +11.1 (abs 12.8, n 10) -- R reads shallower. 57 objects
got a ruler: tyres 49, plates 8 (6 of them together with a tyre). Why the rest
did not: VLM picked no entry 89, no plate / tyre on the object 68, tyre seen
at an angle 23, person 19, top hidden 11.

**The ruler disagrees with MoGe, and plates disagree with tyres.** MoGe's cm/px
÷ ruler's: quartiles 0.46 / 0.62 / 0.87 overall; plates alone median 0.96 (8,
spread 0.17-1.72); tyres 0.4-0.55 before the height check, 0.62 after. Looking
at 12 tyre crops: side-on tyres give 0.6-1.15; the low ratios are tyres seen
from the front / back (they look narrow), dark blobs in spray, and angled dark
tyres. So a tyre's widest row is often NOT its diameter, which makes R's scale
too large and its depths too shallow. This also bears on the dry calibration's
"wheels read 0.76x": part of that is likely foreshortened tyres rather than
MoGe, since plates read ~1.0x there too. Not settled: R's tyre rulers need a
side-on check that works (a VLM yes/no on the crop, or rim ellipse shape);
plates are cleaner but rare (8 objects in 138 frames).

**Plates only (owner, same day; `RULER_TYRES = False`)**: tyres vary in size
and are seen at all angles, plates are standard. R then answers **6 frames / 4
shots** (8 plates, all US-shaped); B - R median -0.7 cm (abs 4.3, n 2), V - R
-5.0 (abs 7.7, n 3). Too few to judge; more fixed-size rulers are needed
(next step).

**Stop signs (owner, same day; config `geo:c7915b31`, `PART_QUERY` adds
"stop sign")**: a stop sign measures its own post. Face 76.2 cm (30 in, MUTCD
R1-1), its HEIGHT gives cm/px (turning shrinks the width only); bottom at
least 213.4 cm (7 ft) above the road edge in towns (MUTCD 2A.18); post = the
SAM 3 "pole" mask under the sign's middle third; waterline = where water
starts under the post. depth = 213.4 - (waterline - sign bottom) x cm/px.

How common: SAM 3 (score >= 0.5) finds a stop sign in **90 of 1,500 random
flood shots' key frames (6%)**, but mostly tiny (median ~11 px wide on the
320-px frames). In the pilot, 13 frames / 8 shots; looked at: those scoring
>= 0.85 are real stop signs (3 shots), the rest are distant red lights, a TV
graphic, a parking sign -> `STOP_MIN_SCORE = 0.8`.

Result on the pilot: **0 answers**. Of the 7 real sign-frames: post not in
water 4 (the posts stand on the grass / sidewalk at the water's edge), no
pole mask under the sign 2 (`R17a23SZcws`, where the post clearly stands in
water -- SAM 3 did not mask it), and 1 reached water but read 251 cm from
sign bottom to waterline, more than the 213 cm mount (`OAZKqcG2HTU` f0: the
sign is mounted higher, or the post stands above road level). So the
7-ft rule is a minimum, not a value, and posts are rarely IN the water.
R overall: 6 frames / 4 shots (plates; 1 stop sign got a scale but no depth).

### Route BS: one scale fix per frame, and the two-ruler test (2026-12-02)

Owner's question: why not use a stop sign (or plate) of known size to fix the
pixel-to-cm ratio for everything? A ruler's own cm per px only holds at its own
distance, so it cannot be lent to an object elsewhere in the frame. What CAN
be lent is MoGe's overall scale: MoGe gets the frame's shape (which things are
nearer, by what ratio) mostly from texture and perspective, but its absolute
size is a guess, and a wrong guess scales every distance by the same factor.
A ruler measures that factor:

    fix = true size / (ruler px x MoGe's distance AT the ruler / focal)

and route **BS** is route B with every object's visible height (and cm per
px, distance) multiplied by the frame's fix (median over its rulers). Sizes
are still B's table entries; people by pose are unchanged (no scale).

- Rulers: every licence plate (width; US 30.5 / EU 52 cm by shape; SAM 3 score
  >= 0.6) and stop sign (face height 76.2 cm; score >= 0.8, shape check) in
  the frame, on an object in water or not, not cut off, >= 15 px
  (`SCALE_MIN_PX`). Stored at GPU time with MoGe's median z over the part's own
  pixels (`frame_rulers`, `s["rulers"]`; config adds "frame-rulers").
- It assumes MoGe's error is the same at every object. **Two-ruler test**
  (`scale_check`): in a frame with two rulers, ruler a's fix applied to ruler b
  predicts b's size; predicted / true = fix_a / fix_b. 1 = the error is shared
  and the fix carries over; far from 1 = MoGe's shape differs between them.
- `GEO_SET=testset` runs every step on the 400-shot depth test-set shortlist
  (`flood_depth/depth_test_shortlist.py`) in `geometry_testset/`; default
  `pilot` = `geometry/`.

Pilot (`geo:efa59b30`, 46 shots): 16 frames have a ruler (plates 12, stop
signs 7 -- frame-wide, so plates on cars not in water and stop signs without a
post now count). Fix per frame: 10/25/50/75/90th = 0.77 / 0.92 / 1.02 / 1.11 /
3.14; 5 frames outside x0.8-1.25. The large ones: `by1rbFm-w1g` (vertical
360 x 640 phone video, x4.8-5.5: MoGe puts cars 5 m away, the plates say
~24 m) and `QBIdCeHrNDE` (x6.5 -- a split-screen studio shot the scene filter
missed; its "plates" are red blobs). Two-ruler pairs: 3 frames, 6 ordered
pairs; two at the same distance (by1rbFm, 5.0 / 5.1 m: x0.88 / x1.14), the
split-screen frame (x0.83 / 1.21), and `czg2Znr0H1s` f1 at 16 vs 29 m (x0.50 /
x1.99; the far "US plate" is a blurry car, likely not a plate). BS answers 7
frames / 5 shots; B - BS on 4 shared frames: median +8 cm.

### Waterline from the image, not mid-seam (2026-12-02)

SAM 3 leaves a 3-6 px seam between an object's mask and the water; the line
was put mid-seam, a guess. Now, per seam column (`edge_waterline`): the colour
change (CIE Lab, delta E, averaged over 3 columns) between each pair of rows,
from 3 px above the mask's bottom to 2 px below the first water row; the
column's waterline is the FIRST local peak from the top at >= half the
column's strongest change and >= 8 (calm water mirrors the object, so the
strongest edge can be the reflection's). A straight line is fitted over the
clear columns and columns > 2 px off it dropped. The object's line = median
over all its seam columns of the edge row (clear columns) or the mid-seam row
(the rest), so the two lines differ only where the image shows an edge. Fewer
than 3 clear columns -> mid-seam. Both lines are stored (`line_px`,
`line_edge_px`, `visible_*_edge`); `GEO_WATERLINE=edge` makes every route read
the image edge (`summary_edge.json`, `report_edge.html`); default stays
mid-seam. Overlays draw the edge points cyan.

(A first version read the fitted line at the clear columns' median x, not
over the same columns as mid-seam: on wide, tilted objects that moved the line
by ~30 px. Fixed before any result was used.)

Pilot (`geo:692ccc73`, 285 objects): a clear edge on **164 (58%)**; murky
water the colour of the object gives none. Edge - mid-seam, px, 10/25/50/75/90th:
-2.5 / -1.5 / -0.5 / 0 / 0 -- the edge is at or just above the mid-seam line
(nearer the mask's bottom), and inside the seam for 138 of 164. In cm: median
|change| of the visible height 0.7 cm, 90th 4 cm, max 18; 10 objects move
>= 5 cm. Looked at (crop sheets): on clear cases -- a black bollard, a red
hydrant, a grey car -- the edge sits on the visible object / water boundary
and mid-seam 1-3 px into the water. Consistency barely moves: objects in one
frame, median range of their depths, B 23.2 -> 24.9 cm, V 51.5 -> 51.5, BU
25.6 -> 25.6, VU 48.9 -> 45.2; objects_disagree B 9 -> 9, V 15 -> 16. So the
seam is not what makes objects disagree; the sizes and MoGe's scale are bigger
errors. Both reports are built; the 400-shot test set will say more.

Added the same day: a frame whose rulers' fixes differ by more than 1.5x abstains
(`rulers_disagree`, `SCALE_MAX_RULER_RATIO`). Pilot pairs: real plates 1.14x and
1.21x apart; a blurry car read as a plate 1.99x (now caught). It does NOT catch
the split-screen: its two red blobs read as plates agree with each other (x5.9,
x7.1); that one is the scene filter's to catch.

### Objects weighed by how well their size is known, with a +- on every answer (2026-12-02)

After the waterline (above) and the scale fix (route BS), the object's own size
is the biggest error left: a sedan / SUV / pickup mix-up is 25-50 cm, and the
table's ranges run from +-2 cm (cones, barriers) to +-17 cm (hydrants). Two
read-time changes (no GPU, `bv_frame`):

1. **Every object's depth carries a +- (`err_cm`)**: half its table entry's
   size range + half its waterline seam in cm; tyres by hub add the hub row's
   own uncertainty (half the span of the widest rows + 1 px); people by pose
   use the stature range x the fraction under water; route R adds the ruler's
   1-px error. Route V / VU use the VLM's own size, which has no range -> no +-.
2. **The frame weighs its objects by 1 / err^2** (`COMBINE = "weighted"`,
   `GEO_COMBINE=median` for the old rule). Centre = weighted median; an object is
   an outlier when it is more than 12.5 cm from the centre AND farther than its
   own +-; the frame abstains (objects_disagree) when the kept objects hold half
   the weight or less; answer = weighted mean of the kept, +- 1 / sqrt(sum of
   weights) (independent objects). V / VU frames keep the plain median.

Tried first and dropped: tolerance 12.5 cm + the object's own +- (kept objects
from 20 to 51 cm in one frame); the tolerance alone at 12.5 (dropped a bollard
15 cm from a mailbox although its own +- is 16); hubs without their row error
(a hub at +-3.4 cm outvoted three cars).

Pilot (46 shots; `summary.json` `combine_check`): route B 43 -> 46 frames
(objects_disagree 9 -> 6), BU 43 -> 48; on frames both rules answer, the answer
moves a median 0.2 cm, >= 5 cm on 5 of 43 (B). R and BS are single-object
frames, unchanged. The +- on a B frame answer: quartiles 4.2 / 7.2 / 9.8 cm; R
+-17 cm (vehicle size ranges + plate px). Most multi-object frames hold
objects of similar range (36 frames with >= 2 objects, 9 mixing ranges 2x
apart), so weighting rarely moves an answer; where it does, a tighter object
decides: e.g. `s0eAgfxMfXg` f2, a bus tyre (26.6 +- 6.9) over two bus bodies
(102 +- 23.5); `HAjn-D7TXKk` f1, one mailbox over another farther off.

### Vehicle type asked again, with a second choice (2026-12-02)

A wrong vehicle type (sedan 145 / small SUV 170 / pickup 195 cm) is the largest
size error, and the object's +- (above) did not include it. New, separate
question (`object_sizes.py`, `PROMPT_VEHICLE_ALT`, `vehtype:61d8ff63`) for every
object whose table pick is a vehicle: the frame with the red box + a close-up,
"part may be hidden by water; best type and, if it could be another, the second
most likely; or cannot tell". Stored in `vehicle_types.jsonl`, keyed by the
object itself (shot, frame, frame size, phrase, box), not the geometry config;
parsed again at read time (the model answers bare letters, one per line, more
often than "first: X"). Runs in the same model load as the labels.

The table pick stays the depth's centre. The size's +- widens to the farthest
size of every type in play (`size_half_range`): the pick, the best answer, and
with `GEO_VEHICLE_TYPES=both` the second choice; "cannot tell" = all passenger
types. A side effect: entries with an asymmetric range (van 205-285 around 250)
now use their far side.

Pilot, 67 vehicles: best answer = the table pick on **50 (75%)**; the 17 others
are mostly sedan -> small SUV (11) and sedan -> pickup (4). A second choice on
**51 of 67**, even when the best answer matches -- so the second choice says
little about doubt, and default `first` widens only where the two questions
disagree. 0 "cannot tell".

| | plain median | weighted, `first` (default) | weighted, `both` |
|---|---|---|---|
| route B frames answered | 43 | 47 | 50 |
| B objects_disagree | 9 | 5 | 2 |
| vehicle +-, median | -- | 7.8 -> 9.4 cm (25 widened) | 7.8 -> 35.3 cm (49) |
| B frame +-, quartiles | -- | 5.0 / 8.0 / 12.0 | 6.5 / 9.6 / 19.8 |
| R +-, median | -- | 18 | 37 |

Wider +- also loosens the outlier rule (an object is kept within its own +-),
which is why `both` "answers" more frames: those are frames whose objects
disagree by up to the sedan-SUV gap. Answers on frames both rules answer move a
median 0.2 cm.

### Frames picked per time slice (2026-12-02)

**Why.** The three frames were the scan's fixed times (10 / 50 / 90 % of the shot), chosen for
the old per-shot "flood?" check, not for geometry. On the native pilot `no_object_in_water`
was the commonest abstain (41 of 138 frames), 21 shots had no B answer, and 13 of B's 26
answered shots rested on ONE frame. An object can stand in the water at some other moment of
the shot.

**What** (`slice_frames.py`, owner's design). The shot is cut into equal time slices -- one per
full second, 5-8 (shots under 5 s: 3-4, so a slice is never much under 1 s) -- and each slice
keeps ONE frame, so the frames still cover the shot from start to end. Inside a slice, 3-8
candidates (4 per second) are scored by SAM 3 alone with routes B / V's own in-water test
(`wet_columns`): usable objects (reference phrase, in water, top not cut off, people >= 25 px),
then the largest one's visible height in px, then sharpness (Laplacian variance). No usable
object -> the slice's centre (`picked: false`). The video is downloaded to a temp dir and
deleted. Pilot: 1,948 candidates -> 315 kept frames (284 after the scene filter), 236 picked
and 79 fallbacks; SAM 3 ~1 s per candidate; one YouTube bot check after 2 videos, cleared on
the first 2-h retry.

**Result** (46 shots, same code `geo:692ccc73` vs `geo:1f0e4357` -- only the frames differ):

| route | shots answered, fixed 3 -> slices | frames answered | shots with >= 2 frames answered | within-shot IQR median, cm |
|---|---|---|---|---|
| B  | 26 -> **33** | 34% -> 44% | 13 -> 26 | 5.4 -> 7.4 |
| V  | 31 -> **40** | 46% -> 42% | 23 -> 34 | 16.5 -> 8.9 |
| BU | 28 -> 33 | 35% -> 42% | | 13.7 (slices) |
| VU | 33 -> 38 | 40% -> 39% | | 13.4 (slices) |
| R  | 4 -> 8 | 4% -> 5% | | |
| BS | 5 -> 9 | 6% -> 7% | | |
| A  | 2 -> 5 | 1% -> 2% | | |

- `no_object_in_water` per frame 30% -> 24%. B gained 8 shots and lost 1; V gained 10, lost 1.
- Where both answer, the shot's B answer moved by a median 5.7 cm (p90 37); V by 23.3 cm
  (p90 91.5) -- V rests on the VLM's free size guesses, which change with the frame.
- V's `objects_disagree` rose 11% -> 21% of frames: the score favours frames with MORE
  objects, and V's sizes (no range) disagree more often when there are several. B's weighted
  combine did not (4% -> 3%).
- Cost: 2.1x the frames for geometry, 2.8x the objects for the VLM (168 -> 467).
- Nothing is checked against ground truth: more answers, and answers from more than one
  moment, not "better" ones.

**Lossless frames + sharpness floor (2026-12-03, selection `slices:3ff00cb9`, `geo:6641aaae`).**
Frames saved as PNG: the pipeline re-runs SAM 3 on the saved file, and on the JPEG it disagreed
with selection on 16 picked frames (`no_object_in_water` / `no_water`); on PNG 6. Sharpness
floor: a candidate under 0.5 x the shot's median candidate sharpness (variance of the
Laplacian) is out before SAM 3 -- relative to the shot, because sharpness depends on resolution
and content; 149 of 1,728 candidates (9%), 5 slices fell back to their sharpest candidate;
SAM 3 time per shot ~62 -> ~45 s. Same 46 shots, same code:

| | fixed 3 | slices v1 (JPEG) | slices v2 (PNG + floor) |
|---|---|---|---|
| picked frames that answer (B or V) | -- | 164 / 222 (74%) | 167 / 214 (78%) |
| fallback slices | -- | 62 | 70 |
| B shots / frames answered / shots >= 2 frames / IQR | 26 / 34% / 13 / 5.4 | 33 / 44% / 26 / 7.4 | 33 / 45% / 28 / 6.7 |
| V shots / frames answered / shots >= 2 frames / IQR | 31 / 46% / 23 / 16.5 | 40 / 42% / 34 / 8.9 | 38 / 41% / 31 / 14.7 |

The floor costs some fallbacks (fewer candidates left per slice); at shot level v1 and v2 are
within what 46 shots can tell apart. v2 stays: it removes a measured defect (selection and
pipeline seeing different pixels) and never picks a blurred frame. Selection rows from
`slices:576e1c3d` (v1) are kept; readers use the current selection only.

**Choosing candidates with SigLIP: tested, not adopted (2026-12-03, `siglip_test.py`,
`siglip:a9267366`).** Idea: decode each slice at 10 fps, score every frame with ONE positive and
ONE negative SigLIP 2 prompt (so400m, 384 px; score = cos to positive - cos to negative), give
SAM 3 the top k instead of k fixed times. Referee: SAM 3 on EVERY 10-fps frame of 10 pilot shots
(1.7-19.5 s; 654 frames above the floor, 268 with a usable object; 54 slices, 35 with one).

| candidates (k per slice, as the formula) | slices ending on a usable frame (of 35) | median px of the picked object |
|---|---|---|
| fixed times (today) | 33 | 44.5 |
| SigLIP top k | 31 | 48.5 |
| random k (mean of 50) | 31.9 | -- |

- SigLIP tells SCENES apart (all frames pooled: AUC 0.81 for "has a usable object"), not MOMENTS:
  within a slice its AUC is 0.42, i.e. no signal. Its score barely moves inside a shot
  (range ~0.02-0.07) and tracks the shot's look, not where a person or car stands.
- The blind spot was small to begin with: usable moments are not brief spikes. Fixed times find
  a usable frame in 23/35 slices with k = 1, 29 with k = 2, 31 with k = 4, 33 with k = 5 or 8.
- So: candidates stay at fixed times. Where SigLIP could help is per SHOT (which shots are worth
  slicing at all), not per frame -- untested.

**Capping k, offline on the full pilot (2026-12-16).** Today k reaches the cap of 8 in 144 of
315 slices (`slices:3ff00cb9`, 50 shots; mean 6.2). No rerun: each slice is re-picked from the
subset of its recorded candidates nearest the evenly spaced times a lower cap would use
(SAM 3's per-candidate n / px are in `selection.jsonl`). Approximate: the true times differ by up
to 1/16 of the slice, and the sharpness floor is the cap-8 one.

| cap | SAM 3 calls | slices with a picked frame (cap 8: 228) | same frame as cap 8 | shots with >= 1 picked (cap 8: 45) |
|---|---|---|---|---|
| 8 (today) | 1,800 | 228 | 315 | 45 |
| 5 | 1,371 (-24%) | 226 | 262 | 45 |
| 4 | 1,164 (-35%) | 219 | 190 | 44 |
| 3 | 880 (-51%) | 205 | 182 | 43 |

At cap 5, 53 slices keep a different frame; in 37 of the 135 slices picked under both, SAM 3
ranks the new frame lower (fewer objects or a smaller visible height). What routes B / V answer
on those changed frames is unmeasured (needs a rerun into its own folders: the frame files are
named by shot and slice, not by selection id, so a rerun would overwrite cap 8's).

**Owner, 2026-12-16: the cap is 5** (`MAX_CANDIDATES`; selection `slices:36da325f`, slices
geometry `geo:630e91c7`). Cap 8's rows (`slices:3ff00cb9`) stay in the ledgers; the slices
from here on have no frames until `slice_frames.py` is run again.

Real rerun at cap 5, stopped by the owner after 18 of 50 shots (YouTube's bot check blocked it
twice; 2026-12-16), selection only -- no geometry / VLM on it. Same 18 shots, 109 slices, cap 8
vs cap 5: slices with a usable pick 83 vs 82 (3 lost, 2 gained); shots with one 17 vs 17;
SAM 3 calls 642 vs 477 (-26%); objects in water over the kept frames 297 vs 279. Only 45 slices
kept a frame within 0.02 s of cap 8's (81 within 1/8 of the slice): the new times are not cap 8's,
so the offline test's "262 same frames" overstated how much carries over. Those 18 shots' frame
PNGs are now cap 5's (cap 8's geometry rows and overlays are kept).

Geometry + VLM on those shots (`geo:630e91c7`, 16 after the scene filter, 93 frames; cap 8's
summary / report / images copied to `summary_slices_cap8.json`, `report_slices_cap8.html`,
`*_slices_cap8/`). `summary_slices.json` now holds these 16 shots only. Same 16 shots:

| route | frames answered, cap 8 -> 5 | shots answered | shots with >= 2 frames | shot answer moved, median (max) |
|---|---|---|---|---|
| B | 33 -> 36 | 10 -> 11 | 7 -> 7 | 1.4 cm (40.6) |
| V | 42 -> 47 | 14 -> 14 | 12 -> 12 | 0.0 cm (107.4) |
| BU | 33 -> 35 | 10 -> 11 | 7 -> 6 | 0.2 cm (10.8) |
| VU | 44 -> 48 | 15 -> 15 | 13 -> 13 | 0.0 cm (265.6) |
| R / BS | 0 -> 2 / 0 -> 3 | 0 -> 1 / 0 -> 1 | | |

9 of the 16 shots are short enough that k was <= 5 already: identical frames, identical answers.
The large moves are on shots whose frames already disagreed widely under cap 8 (8TF_6EzfUwk V
218 -> 147, VU 330 -> 64; 65IHdLfQT0A V 155 -> 48): a different frame changes which answers are
in the median. `not_in_table` for B fell 25 -> 21. Small sample; no ground truth.

Open: score by the single best object instead of the count (may undo V's extra
disagreement); whether to make `slices` the default and run it on the test set
(`GEO_SET=testset` works with it unchanged).

### The 400-shot test set (2026-12-03)

Every step on the depth TEST SET shortlist (`GEO_SET=testset`, `geometry_testset/`, config
`geo:692ccc73`, native frames; 400 videos downloaded, 399 shots / 1,197 frames after the scene
filter). Same code and thresholds as the pilot; nothing tuned on these shots.

| route | frames answered (of 1,197) | shots (of 399) | within-shot spread, median | geometry - VLM C4, median | main reason for no answer |
|---|---|---|---|---|---|
| A | 18 | 16 | -- | -40.0 cm | no dry ground (524) |
| B | 731 | 322 | 12.7 cm | -23.7 cm | no object in water (118) |
| V | 501 | 273 | 14.5 cm | -23.0 cm | objects disagree (418) |
| BU | 719 | 315 | 15.9 cm | -24.9 cm | no object in water (118) |
| VU | 483 | 271 | 12.3 cm | -25.1 cm | objects disagree (428) |
| R | 179 | 87 | 14.2 cm | -16.2 cm | no ruler (297) |
| BS | 187 | 101 | 12.4 cm | -19.2 cm | no scale ruler (713) |

The shortlist was picked for an everyday object in the water, so route B answers 61% of frames
(pilot: 47 of 138).

- **Rulers and MoGe's scale.** 325 frames hold a ruler (482 US plates, 8 EU plates, 53 stop
  signs). The per-frame fix (true size / MoGe's size), q10-90: 0.72, 0.91, 1.01, 1.31, 2.51;
  134 frames outside 0.8-1.25. The median frame needs no fix; the tails are wide.
- **Two-ruler test.** 125 frames with two or more rulers, 726 ordered pairs. One ruler's fix
  predicts the other's size, predicted / true q10-90: 0.70, 0.87, 1.00, 1.15, 1.43; within 10%
  on 266 pairs (37%), within 25% on 478 (66%). So one fix per frame removes the shared part of
  MoGe's error for about two pairs in three; the rest is local (per object) error the frame fix
  cannot remove.
- **Waterline.** Image edge found on 4,053 of 5,111 objects; edge - mid-seam q10-90 -3.5, -2.5,
  -1.0, 0, 0 px; 2,945 inside the seam. Reading the edge (`report_edge.html`) changes route
  counts by under 3% (B 731 -> 723, R 179 -> 173) and the B spread from 12.7 to 12.5 cm. Default
  stays mid-seam.
- **Weighted combine.** B: 731 frames weighted vs 563 with the plain median (multi-object frames
  that the median abstained on now answer); where both answer (550) the answer moves 0.2 cm
  median, >= 5 cm on 63. Frame +- quartiles: B 3.9 / 5.6 / 9.0 cm, BS 3.9 / 5.1 / 6.9, R 11.1 /
  14.8 / 21.2.
- **Vehicle type, second ask.** 1,787 vehicles; best type = table pick on 1,395 (78%); a second
  choice on 1,555; "cannot tell" 0. The size range widened on 825; median object err 8.8 cm with
  the table range alone, 11.0 cm with the types.

Pages: `geometry_testset/report.html`, `report_edge.html` (local only). No answer checked
against ground truth.

### Do a shot's frames agree? A label (2026-12-16)

A shot's answer per route is the median of its frames' answers, and some shots' frames scatter
widely (slices `8TF_6EzfUwk`, V: 33 to 853 cm). Each shot now carries, per route, a label
(`frames_agreement`, owner: a label, nothing dropped): **agree** when more than half of the
answered frames lie within max(12.5 cm, 20% of the median) of the median -- the objects' rule
(`MAX_REF_SPREAD_CM` / 2), widened for deep water -- **disagree** otherwise, **one_frame** when
only one frame answers. Summary: `per_shot[].route_X_frames_label` / `_frames_within` ("4/7"),
`routes.X.shots_by_frame_agreement`; the report has a "shot answer" row per shot.

| set | route | agree | disagree | one frame |
|---|---|---|---|---|
| pilot, native 3 frames (46 shots) | B | 11 | 2 | 13 |
| | V | 15 | 8 | 8 |
| | VU | 12 | 5 | 16 |
| test set, native 3 frames (399 shots) | B | 214 | 44 | 64 |
| | V | 131 | 33 | 109 |
| | VU | 117 | 32 | 122 |
| pilot, cap-5 slices (16 shots) | B | 4 | 3 | 4 |
| | V | 8 | 4 | 2 |

With 3 frames, "one frame" is common: the label only says something on shots with 2+ answers.
On the test set, 44 of 322 B shots (14%) and 33 of 273 V shots (12%) disagree.

### Is the red box behind `not_in_table`? Tested (2026-12-16)

`marking_test.py`: the 285 labelled objects of the native pilot (`geo:692ccc73`, `objsize:cc8afede`),
both questions asked again with only the marking changed. No ground truth: counts of answers,
and whether the two questions agree with each other.

| marking | table "none" | free names a red thing (fire hydrant) | free says vehicle, table none | free says vehicle, table vehicle | same table pick as stored |
|---|---|---|---|---|---|
| red box (today, asked again) | 114 | 50 (34) | 32 | 42 | 285 |
| green box | 127 | 49 (31) | 37 | 42 | 259 |
| blue box | 124 | 47 (30) | 36 | 42 | 262 |
| red box + close-up without a box | **78** | 46 (35) | **16** | **55** | 230 |

- Asked again, the red box gave the identical answer for all 285: the answers are deterministic.
- **The box colour is not the cause.** Green and blue give slightly MORE "none", and "fire
  hydrant" stays (30-31). The fire-hydrant answers sit mostly on SAM 3 "bollard" masks (10-12):
  short posts the model names hydrants whatever the box.
- **The close-up helps the table question**: "none" 114 -> 78. 15 earlier picks change, among
  them 3 `tyre_car` -> `car_sedan` (a wheel's mask read as a whole car: the crop's margin shows the body).
- Routes with the close-up's answers swapped in (offline, same frames): B frames 47 -> 52, shots
  26 -> 29 (none lost), `not_in_table` frames 26 -> 18, shot answers moved median 0.5 cm (6 shots
  > 10 cm); V frames 63 -> 60, shots 31 -> 32, `objects_disagree` 15 -> 19.
- Not adopted yet: it is a new prompt id (every object asked again, pilot and test set).

**Adopted by the owner, same day: `objsize:9c59acb6`** (`object_sizes.py`: the table question
gets the red-box photo AND the close-up). Only the table question was asked again; the free
answer is the same question as before, so it was copied from `objsize:cc8afede` (`free_from` on
each row), which is why route V/VU do not move. 0 errors on either set.

| set | route | frames answered | shots answered | `not_in_table` frames | `objects_disagree` frames | agree / disagree / one frame |
|---|---|---|---|---|---|---|
| pilot, native (46 shots; 285 objects, "none" 114 -> 78) | B | 47 -> 56 | 26 -> 30 | 26 -> 18 | | 11/2/13 -> 14/3/13 |
| pilot, cap-5 slices (16 shots) | B | 36 -> 42 | 11 -> 12 | 21 -> 16 | | |
| test set, native (399 shots; 5,111 objects, "none" 1,645 -> 802) | B | 731 -> 745 | 322 -> 326 | 89 -> 62 | 94 -> 101 | 214/44/64 -> 208/51/67 |
| | BU | 719 -> 733 | 315 -> 325 | 90 -> 60 | 92 -> 96 | 213/37/65 -> 203/48/74 |
| | V, VU | unchanged (501 / 483) | unchanged (273 / 271) | -- | | unchanged |

- **Test set, the table picks.** 1,421 of 5,111 picks change; 924 objects go from "none" to an
  entry (car_sedan 316, tyre_car 177, person_adult 94, tyre_suv 57, car_suv_small 56, ...), 81 go
  the other way. Wheel/car swaps as on the pilot: tyre_car -> car_sedan 44, tyre_suv -> tyre_car 61.
- **Halving "none" adds few answers** (B +14 frames, +4 shots: 10 gained, 6 lost). Most frames
  with a newly named object already answered from other objects; a new object more often adds a
  second, differing reading (`objects_disagree` 94 -> 101).
- **Shot answers, B, 316 shots answered both times**: 154 unchanged, median move 0.1 cm, >= 10 cm
  on 53, >= 25 cm on 23. 50 shots change frames-agreement label (agree -> disagree 14, disagree ->
  agree 11). B's within-shot spread median 12.7 -> 15.6 cm; BU 15.9 -> 15.3 cm. Geometry - VLM C4
  median B -23.7 -> -24.2 cm.
- The old-prompt test-set numbers were re-scored offline from the stored answers
  (`summary()` with the old prompt id); they reproduce the 12-03 table exactly. No answer checked
  against ground truth.

### Water fallback: frames where SAM 3 found no water (2026-12-16)

On the test set (`geo:692ccc73`) 99 of 1,197 frames abstained `no_water` on every route (water < 1%
of the frame): 92 had no water phrase at all at SAM 3's 0.40 threshold. In those frames "ground"
covered a median 33% of the frame -- the floodwater was read as road.

**Probe** (the 99 frames, scratch scripts, not in the repo): union of `floodwater`, `flooded road`,
`flooded street` found water on 84 at threshold 0.20, ~68 at 0.25, 61 at 0.30. Checked by eye on
contact sheets: the masks are mostly the flooded road. `flooded street` sometimes covers 80-100% of the
frame (sky, captions included); dropping masks over 80% of the frame lost no frame. The control set
of "dry" calibration frames could not be used (they come from flood videos), so false positives
were judged by eye only.

**Rule** (`segment.py`, `Segmenter._water`): when the water phrases cover under 1% of the frame
(`WATER_MIN_FRAC`), ask the three phrases at 0.25 (`WATER_FALLBACK_THRESHOLD`), drop masks over 80%
(`WATER_FALLBACK_MAX_FRAC`), use them as water if any remain. Frames with water at 0.40 are
untouched. Part of `segmenter_id()`, so a new config: native test set **`geo:4b239b64`**, rows carry
`water_fallback`. Also used by `slice_frames.py`'s frame choice (`water_and_objects`). Rerun:
2.1 s/frame; object labels `objsize:9c59acb6` (5,111 copied, 591 new objects asked, 22 vehicle types).

| route | frames answered, before -> after | shots answered (of 399) |
|---|---|---|
| A | 18 -> 22 | 16 -> 18 |
| B | 745 -> **810** | 326 -> **350** |
| BU | 733 -> 800 | 325 -> 348 |
| V | 501 -> 533 | 273 -> 289 |
| VU | 483 -> 515 | 271 -> 285 |
| R | 181 -> 212 | 89 -> 101 |
| BS | 189 -> 211 | 97 -> 110 |

- 86 of the 99 frames now have water (median 35% of the frame); `no_water` 99 -> 13 on every route.
- Shots with an answer from any route: **354 -> 373**. Shots with no B frame: 73 -> 49.
- No shot lost an answer. B: 24 shots gained one; of the 326 answered before, 15 moved (7 by
  >= 10 cm) because a newly answered frame joined the shot's median. V: 16 gained, 11 moved (2 >= 10 cm).
- The next blocker in the recovered frames: `objects_disagree` B 101 -> 114, V 418 -> 464; B
  `no_object_in_water` 118 -> 120. B frames agreement agree / disagree / one frame 208/51/67 ->
  228/57/65; B within-shot spread median 15.6 -> 15.4 cm.
- "Before" is `geo:692ccc73` re-scored with `objsize:9c59acb6` (`summary_pre-fallback_objsize9c59.json`;
  reproduces the 12-16 table above). Older outputs kept: `summary_pre-fallback.json`
  (`objsize:cc8afede`), `report_pre-fallback.html`, `overlays_native_pre-fallback/`. No answer
  checked against ground truth.

**Time slices on the test set: started, stopped.** `slice_frames.py` on the 400 shots (selection
`slices:dd8d861d`, with the fallback) picked frames for 53 shots, then YouTube refused downloads
(403, twice, 2026-12-16); stopped by the owner. Resumes from `slices/selection.jsonl`; no geometry
run on slices yet.

### Wheels named as vehicles: why route V's objects disagree (2026-12-17)

`objects_disagree`: each object in the water gives its own depth (its size - the height showing);
objects more than 12.5 cm (B: or their own +-) from the frame's centre are outliers, and the frame
abstains when the outliers hold half the weight or more. On the test set (`geo:4b239b64`) it was B's
second and V's first reason: B 114 frames, V 464. These are not near misses: most have 6+ usable
objects, and the shallowest-to-deepest gap is a median 77 cm (B) / 103 cm (V).

- **Wheels sized as cars (V).** SAM 3's `wheel` / `tire` masks are often small, blurry patches; asked
  "what is in the red box", the VLM names the vehicle ("car", 150 cm) on 551 of them, while the table
  question picks a tyre on most (`tyre_car` 298). Route V takes the free answer's size, so these wheels
  read a median 28 cm too deep against their frame (72% outliers). Where V abstained but B answered,
  the VLM's size for objects B calls `tyre_car` was a median +51 cm over the table's. 364 of V's 464
  abstaining frames had a B answer: V's sizes, not the geometry, were the problem.
- **Not the cause:** distance from the camera and object size in pixels (35-50% of objects lie > 12.5 cm
  from their frame's median at every distance and size). The tolerance is tight against ordinary
  per-object scatter (`car_sedan`: 39% beyond 12.5 cm).
- **Smaller:** tyres measured from the hub read shallow (median -13 cm); on V, people without a usable
  pose read deep.

Offline what-ifs (no GPU), frames / shots answered:

| change | B | V | objects_disagree B / V |
|---|---|---|---|
| none | 810 / 350 | 533 / 289 | 114 / 464 |
| wheel named as a vehicle not measured (V) | 812 / 350 (applied to B too) | 593 / 305 | 110 / 399 |
| tolerance max(12.5 cm, 15% of depth) | 819 / 351 | 563 / 299 | 105 / 434 |
| both | 820 / 351 | 616 / 313 | 102 / 376 |
| hub readings dropped | 816 / 352 (+29 / -23 frames) | 534 / 286 | 96 / 458 |

None of these change the shots answered by any route (373 of 399): every rescued frame's shot already
had an answer from another route, mostly B.

**Adopted (owner, 2026-12-17): the wheel rule on V / VU only** (`VEHICLE_WORDS`, `WHEEL_PHRASES`,
abstain `wheel_named_vehicle`). Read time, same config. V frames 533 -> 593, shots 289 -> 305 (20
gained, 4 lost; 20 of 285 move >= 10 cm); VU 515 -> 591, 285 -> 312. V `objects_disagree` 464 -> 399.
V within-shot spread median 14.0 -> 11.4 cm. V against B on the same shots: |V - B| median 10.0 ->
8.7 cm, within 10 cm on 150 of 289 shots (before 137 of 273). Route B unchanged. Previous summary kept as
`summary_pre-wheelfix.json`. No answer checked against ground truth.

### The 26 test-set shots with no answer from any route (2026-12-20)

After the water fallback and the wheel rule, 373 of 399 shots have an answer from some route; 26 have
none. Read per frame (`abstain_reason` on B and V) and by eye on the overlays; the in-water test was
re-run on the GPU for the doubtful ones. No code changed.

| what the shot shows | shots | examples |
|---|---|---|
| something in the water with no size in the table / not a SAM 3 phrase | ~13 | boats with people (4), picnic tables (2), house / mobile home (2), tree trunks (3), poles and sign posts (3), disc-golf basket, porch items |
| a usable object, measurement fails | ~5 | mailbox and curb `visible_taller_than_size`, downspout `top_hidden` |
| not usable footage | 4 | social-media screenshot with a tiny inset, Instagram text card (no water even with the fallback), news graphic, lawn with nothing in it |
| a measurable object excluded | 2 | below |

- **Submerged car (`GHcpnpoHkyU:shot006`)**: SAM 3's water stops 13-15 px below the car's mask, past
  `SEAM_PX` (6). Widening the seam would also pass people sitting in boats (water 9-17 px below them:
  the boat is between) and a log read as a concrete barrier, so it is not widened.
- **Night cars (`hu5s-D93PTs:shot040`)**: they pass the in-water test, but MoGe puts them at ~70 m,
  past `MAX_RANGE_M` (60), so they are not measured -- reasonable at several cm per pixel.
- Cars parked beside a flooded street (`Fkp1dr53R3Y`, `EJP_0bP5uFk`) stand on ground: correctly not
  in water.
- Possible small gains: a picnic-table entry (~76 cm to the top, 1-2 shots); `VxSY0_iLvOA:shot008`
  shows a staff gauge with metre marks, which needs a reading method, not a size. Otherwise 373 / 399
  is near what object sizes can give on this set.

## Dry-scene calibration (2026-11-03)

Question: can SAM 3 + MoGe-2 measure objects of known size correctly? Tested
on dry street scenes, where every reference is fully visible, so measured /
nominal is the error route B would carry into a flood frame. No labels needed.

Run: `calibrate_dry.py --n 0`, the key frame of one random NON-flood shot per
video: 3,073 frames, 1,193 skipped because SAM 3 found flood water anyway, 539
with at least one reference, 0.47 s per frame. Outputs in
`scrape_data/experiments/flood_depth/geometry/calibration/` (`summary.json`,
`sheet_<class>.jpg` crops sorted by measured / nominal, `crops/`).

Detected and kept by the shape checks:

| reference | detected | kept | main rejections |
|---|---|---|---|
| wheel | 1,702 | 1,034 | 408 not on a car mask, 136 too small, 119 too thin |
| license plate | 386 | 273 | 69 wrong aspect, 44 too small |
| curb | 331 | 331 | (no check) |
| stop sign | 54 | 38 | 15 not square |
| fire hydrant | 24 | 19 | 5 wider than tall |

**Finding 1: MoGe's scale breaks on composite and through-glass frames.**
Objects MoGe placed under 5 m measured at 8-25% of their real size (wheels: 141
instances in 71 videos, median 0.09). The frames: TV studio screens,
picture-in-picture, filming through a windscreen or window, phones held up to
the camera. MoGe anchors its scale on the glass, the frame or the presenter,
and shrinks everything behind it. The few genuine close-ups among them (a van,
a car in a garage) measured 0.90-0.93. The same scene filter the flood pilot
called for would remove most of these; until it exists, the numbers below
use objects at >= 10 m from the camera as a stand-in.

**Finding 2: on real street scenes the sizes are roughly right but loose**
(measured / nominal, objects >= 10 m away, shape checks passed):

| measure | n | median | IQR | within 10% | within 20% |
|---|---|---|---|---|---|
| license plate width, 2d | 219 | 1.09 | 0.42 | 32% | 54% |
| license plate height, 3d | 219 | 1.07 | 0.37 | 31% | 54% |
| wheel diameter, ellipse | 777 | 0.77 | 0.37 | 22% | 40% |
| wheel diameter, 2d | 777 | 0.76 | 0.43 | 21% | 42% |
| wheel diameter, 3d | 777 | 0.65 | 0.40 | 11% | 28% |
| wheel hub above road plane | 759 | 0.67 | 0.67 | 11% | 23% |
| stop sign width, 2d | 28 | 0.83 | 0.53 | 25% | 32% |
| fire hydrant height, 3d | 14 | 0.74 | 0.70 | 14% | 29% |
| curb height, 3d | 222 | 3.25 | 5.96 | 5% | 9% |

- **MoGe's metric scale is about right on real scenes.** License plates are
  flat, standard (30.5 x 15.2 cm in the US) and fully visible, so they test the
  scale more than the masks: median 1.07-1.09, i.e. MoGe's distances are within
  ~10% on average.
- **Wheels read ~23% small**, consistently across methods. Plates being right
  points at the masks, not MoGe. The crop sheet shows why: most wheels are 5-10
  px across at 320 px; masks catch the dark lower part of the tyre, and oblique
  or partly hidden wheels come out as slivers.
- **Spread is the real problem.** An IQR of 0.37 on a 66 cm wheel is ~24 cm;
  only 40% of wheels land within 20% (13 cm). Depth = known size − visible
  height inherits that, before adding the waterline's own error. That is no
  more precise than the VLM (C1's median within-shot spread is ~10 cm on the
  pilot's shots).
- **2d beats 3d.** Pixel extent x (distance / focal) is better than the extent
  of the object's own 3D points, which bleed into the background at the edges
  (worst for stop signs, which stand against the sky: 3d median 8.6).
- **Hub height above the road plane is unusable** (median 0.67, IQR 0.67):
  the plane extended out to a car 20+ m away is off by tens of centimetres.
- **Curbs as masked are unusable**: the "curb" mask includes the curb's top
  and the sidewalk edge, so its vertical extent is mostly the ground receding.

**Verdict.** At 320 px, route B is limited by resolution, not by the idea:
the references are there, and MoGe's scale holds on real scenes, but the
objects are too few pixels for a centimetre-level measurement. Route B
(and route A) should be re-tested on native-resolution frames once YouTube
downloads work again; the calibration is a one-command rerun on them.

### Other depth models on the same frames (2026-11-18)

`calibrate_dry.py --depth-model {depthpro,unidepth}` re-measures the 539 frames
where the MoGe-2 run found a reference and no water (same SAM 3 masks, only the
depth and focal change); `--compare` prints all models on the frames each has
done (`calibration/compare.json`). Scene filter on: 451 frames, 320-px scan
frames. Measured / nominal, median (IQR), share within 20 %:

| measure | n | MoGe-2 | Depth Pro (`apple/DepthPro-hf`) | UniDepth v2 (ViT-L) |
|---|---|---|---|---|
| wheel diameter, 2d | 872 | 0.72 (0.51) 39 % | 0.37 (0.33) 6 % | 0.84 (0.56) 32 % |
| wheel diameter, ellipse | 872 | 0.76 (0.45) 38 % | 0.41 (0.31) 6 % | 0.89 (0.53) 36 % |
| wheel hub height | ~800 | 0.70 (0.71) 23 % | 0.45 (0.49) 13 % | 0.85 (1.03) 22 % |
| licence plate width, 2d | 230 | 1.03 (0.46) 50 % | 0.58 (0.38) 15 % | 1.13 (0.66) 36 % |
| licence plate height, 2d | 230 | 1.19 (0.44) 38 % | 0.66 (0.41) 28 % | 1.29 (0.64) 29 % |
| stop sign width, 2d | 32 | 0.72 (0.55) 28 % | 0.48 (0.34) 3 % | 0.96 (0.78) 16 % |
| fire hydrant height, 2d | 12 | 0.91 (0.90) 33 % | 0.60 (0.42) 25 % | 1.09 (0.53) 33 % |
| curb height, 2d | 304 | 4.8 | 2.5 | 6.7 (unusable for all, see above) |

- **Depth Pro reads everything at about half size** (~0.55x MoGe-2, every
  class). Not a conversion bug: transformers' post-processing matches Apple's
  code, and in it the focal length cancels out of size = px x depth / focal, so
  the size is the model's own depth. Likely cause, untested: it resizes every
  input to 1536 px, ~5x for these 320-px frames.
- **UniDepth v2 reads ~10-15 % larger than MoGe-2** -- closer to nominal on
  wheels, further on plates -- with a wider spread (IQR up to 1.0).
- **MoGe-2 has the tightest spread and the most readings within 20 %** on
  every class with n > 30, so it stays the pipeline's depth model.
- Native-resolution check below.

**Native resolution, small set (2026-11-18).** `calibrate_dry.py --native 40`
re-grabbed 40 of these frames at the video's own resolution (random, scene
filter passed, a reference found; videos in a temp dir, deleted): 22 are
1280 x 720 or 960 x 720, 18 are 360 x 640 or smaller (barely more pixels than
the scan). All three models ran on them (`calibration/native/<model>/`);
`--native 0 --compare` puts them next to the 320-px runs on the same 36
frames (scene filter). Native SAM 3 finds more objects (wheels 122 vs 89,
plates 50 vs 22), so the instance sets differ. Median (IQR) within-20 %:

| measure | MoGe-2 native | MoGe-2 320 | Depth Pro native | Depth Pro 320 | UniDepth native | UniDepth 320 |
|---|---|---|---|---|---|---|
| wheel diameter, ellipse | 0.76 (0.36) 44 % | 0.78 (0.33) 46 % | 0.47 (0.45) 9 % | 0.45 (0.38) 7 % | 0.77 (0.42) 42 % | 0.90 (0.72) 29 % |
| licence plate width, 2d | 0.92 (0.36) 54 % | 0.94 (0.50) 46 % | 0.63 (0.48) 20 % | 0.50 (0.46) 9 % | 0.91 (0.41) 48 % | 1.05 (0.60) 36 % |
| licence plate height, 2d | 1.13 (0.46) 46 % | 1.22 (0.40) 41 % | 0.67 (0.50) 20 % | 0.64 (0.45) 23 % | 1.01 (0.44) 48 % | 1.21 (0.54) 36 % |

- **Depth Pro's half size is not the small frames**: it stays at 0.4-0.7 on
  720p. The cause is untested (its training data, or street scenes at this
  range); it is not a candidate for routes B/V as is.
- **UniDepth v2 gains most from resolution**: on native frames it lands on
  MoGe-2 (wheels 0.77 vs 0.76, plates 0.91 vs 0.92) with a similar spread.
- **MoGe-2 barely moves**; plates within 20 % rise 46 -> 54 %.
- 40 frames: wheels and plates only; stop signs / hydrants n <= 1.

Setup notes: UniDepth is installed `--no-deps` (`unidepth-0.1`, plus timm,
h5py, tables, tabulate, termcolor, trimesh); it imports `wandb` for training
logs, which is not installed (needs pydantic) -- `load_depth()` puts an empty
stand-in in `sys.modules`. xformers is optional and not installed.

### Zoom-and-segment: is the mask edge SAM 3's grid? (2026-11-18)

Small wheels read short (ellipse: 0.72 under 10 px, 1.02 over 40 px, under
MoGe-2 and UniDepth alike), so the scale is right and the loss is in the
mask. SAM 3 resizes every image to 1008 x 1008 and predicts masks on a 288 x
288 grid: on a 569 x 320 frame a cell is ~2 px wide. `Segmenter.zoom()` re-runs
SAM 3 on a crop around one instance (box + 1x its size each side, so a wheel
keeps its car) and returns the mask at the crop's 1008-px scale; edges land
between original pixels. Prompt = phrase + the instance's box: phrase alone
scored 0.1-0.4 on crops and matched 4 of 20; with the box ~0.9, IoU ~0.8.
`calibrate_dry.py --zoom` measures each instance with both masks, same depth,
same distance, same shape checks (paired; `<model dir>/zoom/zoom_report.json`).
MoGe-2; zoom matched 1,448 of 1,450 instances (320 px) and 207 of 208 (native).

| measure, object size | 320 px: full -> zoomed | native: full -> zoomed |
|---|---|---|
| wheel ellipse, all | 0.76 (38 %) -> 0.80 (43 %), n 871 | 0.76 (44 %) -> 0.79 (44 %), n 122 |
| wheel ellipse, < 10 px | 0.71 (33 %) -> 0.77 (40 %), n 517 | 0.72 (27 %) -> 0.72 (32 %), n 22 |
| wheel ellipse, 10-20 px | 0.81 (43 %) -> 0.83 (43 %), n 243 | 0.70 (30 %) -> 0.69 (26 %), n 46 |
| wheel diameter 2d, all | 0.72 (39 %) -> 0.68 (36 %) | 0.73 (39 %) -> 0.70 (34 %) |
| licence plate width, all | 1.03 (50 %) -> 1.02 (49 %), n 230 | 0.92 (55 %) -> 0.92 (51 %), n 49 |

(median measured / nominal, within 20 % in brackets)

- **Zooming barely moves anything.** Small wheels on 320-px frames gain ~0.05
  on the ellipse fit; the 2d extent gets slightly worse; native frames and
  plates do not change. SAM 3's grid is a small part of the shortfall.
- **Much of the shortfall is not mask edges.** Split by distance, wheels read
  ~1.04 when >= 20 px at 10-20 m and 0.92 at 10-20 px beyond 20 m, but 0.1-0.57
  under 10 m: a "wheel" a few pixels wide 5 m away is not a car wheel (toys,
  logos, screens, a hub cap). These drag the medians; in flood frames the VLM's
  identity question is the check against them. What remains on genuinely small
  wheels (0.75 at < 10 px beyond 20 m) is the image itself: blur, compression,
  the tyre's dark lower edge merging with its shadow -- zooming cannot add that.
- Possible bias: the box prompt comes from the coarse mask and may pull the
  zoomed mask towards it. Text alone was not usable on crops, so untested.
- **Not added to the pipeline** (one extra SAM 3 pass per object for ~0.05).
  Better levers: a minimum object size, and the edge uncertainty (+-1 px at
  the top and at the waterline, in cm) shown next to every B/V answer.

## Scene filter (2026-11-04)

`flood_depth_experiments/scene_split/scene_filter.py`: the local VLM (thinking
off) sees each shot's key frame and picks one letter -- A direct view, B TV
studio, C several pictures in one frame, D a filmed screen, E through a
windscreen / window with the glass or interior in frame, F graphic. Labels,
not a filter: one row per shot in
`scrape_data/experiments/flood_depth/scene_filter/labels_*.jsonl`, nothing
deleted. `geometry_depth.py`, `calibrate_dry.py` and `evaluate.py` leave out
B-F by default (`SKIP`); `--scene all` puts them back. Unlabelled shots are
kept. 17,895 shots labelled in ~1 h on 2 GPUs (5,000-9,500 shots/h per GPU),
every reply a letter.

| set | shots | direct | multi-picture | through glass | studio | screen | graphic | left out |
|---|---|---|---|---|---|---|---|---|
| flood shots (eligible) | 14,822 | 13,395 | 661 | 587 | 96 | 60 | 23 | 9.6% |
| calibration frames (dry) | 3,073 | 2,352 | 122 | 220 | 120 | 18 | 241 | 23.5% |
| geometry pilot | 50 | 46 | 1 | 3 | 0 | 0 | 0 | 8% |

**Check against MoGe's measured scale** (calibration, kept masks, measured /
true size, median):

| scene | license plate width | wheel diameter | instances under 5 m |
|---|---|---|---|
| direct | 1.03 (n 230) | 0.76 (n 872) | 9% |
| through glass | 0.90 (n 38) | **0.46** (n 124) | 28% |
| multi-picture | 0.44 (n 3) | **0.09** (n 23) | 68% |
| studio | 0.20 (n 1) | **0.14** (n 15) | 78% |
| graphic | 0.25 (n 1) | -- | 100% |

The flagged scenes are exactly where the scale breaks, through-glass included
(wheels at half size), so it stays in `SKIP`. The filter is not complete:
79 "direct" wheels under 5 m still measure 0.09 -- broken scenes the VLM
called direct. A second, geometric check (MoGe distance < 5 m together with a
reference object at a fraction of its size, or a large flat surface close
to the camera) would catch those; not built. With the filter, the
calibration's >= 10 m numbers barely move (plates 1.01 / 1.13 at 10-20 / 20+ m,
wheels 0.75 / 0.81): the earlier verdict -- scale fine, route B
resolution-limited -- stands. The geometry pilot keeps 46 of 50 shots and
still answers the same 1 shot.

## Next

1. **Scene filter** -- built, see "Scene filter". Open: the geometric second
   check for broken scenes the VLM calls direct.
2. **Native-resolution frames.** The calibration says resolution is the
   bottleneck for route B; rerun `calibrate_dry.py` on full-size frames when
   downloads work. If wheels then land within ~10%, build route B on the flood
   frames with contacts.
3. **Wheel bias**: if the -23% survives at native resolution, correct it
   with the measured ratio or fit the ellipse to the rim edge, not the mask.
4. ~~Rerun the flood pilot with SAM 3~~ -- done, see "SAM 3 rerun": more
   ground and water found, no more usable answers. Open: whether to make
   the contact-vs-shore level gap an abstain rule.
5. A hand-picked pilot of shots that DO show dry ground, to test route A's
   accuracy where it applies.
6. Only then: C7a / C7b in `run_conditions.py`, and the STN high-water-mark
   subset for accuracy.

7. Routes B / V: verify `reference_sizes.json` against the standards / spec
   sheets (`checked: true`); decide whether an object counts only when the
   free and table answers name the same thing.

## Open questions

- Pilot shot selection: random (done: honest coverage, ~1%) vs hand-picked
  with dry ground (not done: tests accuracy where it applies). Report both.
- Upscaling 320 px frames before MoGe-2 / SAM 3: helps the models' input size,
  adds no information. Try both on the pilot.
- Whether contact points on people are usable (legs move, partly occluded) or
  only rigid objects count.
