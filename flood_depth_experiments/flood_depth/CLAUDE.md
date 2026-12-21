# flood_depth/ -- the VLM water-depth benchmark

The local VLM is asked one question, how deep the water is (a cm interval at
most 5 cm wide, or X for can't tell), under different inputs. Background and
design: `PLAN.md`.

| condition | input |
|---|---|
| C1 | one frame (asked of all 3; the key frame j = 1 is the score) |
| C2 | all 3 frames together |
| C3 | key frame + the video's title, tags, description |
| C4 | key frame + a table of typical object heights (`levels.REFERENCE_HEIGHTS`) |
| C5 | C4 + reference objects boxed and numbered (Grounding DINO, `detect_refs.py`) |
| C6, C2n | whole shot as video / C2 at native resolution (`run_video.py`, pilot only) |

| file | what |
|---|---|
| `conditions.py` | the prompts; every condition asks the same `QUESTION` |
| `levels.py` | answer parsing (`parse_depth_range`, `midpoint_cm`), legacy L0-L5 levels |
| `sample_items.py` | eligible shots: flood shot, not AI, 3 frames on disk |
| `run_all.py`, `run_all.sh` | C1-C5 over every eligible shot, one shard per GPU (detached) |
| `run_new.sh` | cron step 5: only shots not yet answered, GPUs picked at run time, foreground |
| `run_conditions.py` | the earlier pilot runner (full replies kept) |
| `detect_refs.py` | C5 boxes; weights in `/home/liu47/models/grounding-dino-base` |
| `make_video_labels.py`, `depth_review.py` | data for the site's depth display |
| `evaluate.py` | label-free scoring, plus labels when they exist; `--scene real` skips scene-filtered shots |
| `depth_readable.py` | test-set step 1: VLM yes/no, could a person judge the depth from an everyday thing in the water? |
| `depth_test_shortlist.py` | test-set step 2: readable + YouTube HD + sharp -> 400 shots, one per video, spread over five depth bands |
| `splits.py` | train/val/test by video; not used yet |

Outputs in `scrape_data/experiments/flood_depth/`: `full_5cm/` is **the
current full run** (read by the site); `depth_readable/`, `depth_test/`
(`shortlist.json` = the 400-shot test set); `full/` and the top-level
`items.jsonl` / `predictions.jsonl` are older runs, kept.

## Rules and traps

- `run.json` pins a run's prompt ids: a run with other prompts refuses to write
  into the folder. **New prompt = new folder.**
- Resume reads every shard's answers file, so the shard count may change.
- An answer counts only if the reply IS an interval or X; a number inside a
  sentence is not read. Answers wider than 5 cm are kept.
- C1 answers vary a lot between frames of one shot, and answers cluster on a
  few values: compare methods, do not trust one answer.
- GPUs can fill up during the ~15 min model load (CUDA OOM). The shard's shots
  stay unanswered and the next `run_new.sh` picks them up.
- **Test set** (owner): shots a PERSON could label (an everyday thing of known
  size stands in the water), DIVERSE in depth and scene, picked by readability
  and sharpness, never by how well a method answers. The `depth_readable.py`
  prompt is deliberately general (an object list was too limiting).
