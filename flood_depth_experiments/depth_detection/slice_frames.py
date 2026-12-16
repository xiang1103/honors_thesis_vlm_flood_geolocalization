#!/usr/bin/env python3
"""Pick each pilot shot's frames by content, one per time slice (owner, 2026-12-02).

native_frames.py re-grabs the scan's 3 fixed times (10 / 50 / 90 % of the shot);
routes B / V then abstain on any frame with no object standing in water, which
on the native pilot was the commonest reason (41 of 138 frames). Here the shot
is cut into equal time slices and each slice keeps ONE frame: the candidate
where SAM 3 finds the most objects routes B / V can measure. The frames still
cover the shot's whole length, like the fixed times did; only the moment inside
each slice is chosen.

Slices: one per full second of the shot, at least 5 and at most 8; a shot under
5 s cannot hold five 1-s slices, so it gets max(floor(duration), 3) (3 or 4).

Candidates: evenly spaced inside each slice, 4 per second of slice, at least 3,
at most 8.

Sharpness floor (2026-12-03): every candidate's sharpness (variance of the Laplacian) is
measured first; a candidate below SHARP_FLOOR x the shot's median candidate sharpness is out
before SAM 3 sees it. Relative to the shot, not absolute: sharpness depends on resolution and
content (calm water is smooth), and an absolute floor would drop whole low-res videos. A slice
where every candidate is below the floor keeps its sharpest candidate (`below_floor: true`).

Score, from SAM 3 masks only (no MoGe, no VLM; the same test routes B / V use,
geometry_depth.wet_columns):
  1. usable objects: reference phrase, >= MIN_OBJ_PX, >= MIN_OBJ_WATER_PX columns with
     water just below, top not cut off by the frame edge, a person at least
     POSE_MIN_BOX_PX tall (else the pose model has nothing to work with);
     same-object duplicates (DEDUP_IOU) counted once;
  2. tie-break: the largest usable object's visible height in px (top to waterline);
  3. tie-break: sharpness (variance of the Laplacian).
A slice with no usable object keeps its centre candidate (among those above the floor),
marked `picked: false` (fallback), so every slice is still represented.

Frames are saved as lossless PNG (2026-12-03; JPEG before): the pipeline re-runs SAM 3 on the
saved file, and on the JPEG it disagreed with the selection's masks on 16 of 222 picked
frames (`no_object_in_water` / `no_water`).

The video is downloaded once per shot (youtube_download.downloaded: a temporary
file, deleted when done -- the root CLAUDE.md's transient-bytes rule). Output,
experiment only:

  scrape_data/experiments/flood_depth/geometry/slices/<video>/shotNNN_<j>.png   the kept frames
  scrape_data/experiments/flood_depth/geometry/slices/selection.jsonl          one line per shot (resume):
      {id, video_id, shot, start_s, end_s, width, height, config, sharp_floor, frames: [{j, file,
       slice, t, picked, below_floor, n_in_water, max_visible_px, sharpness,
       candidates: [{t, sharp, floor_ok, n, px}]}], at}     (n / px only for candidates SAM 3 scored)

Then the usual steps with GEO_FRAMES=slices (own config id; summary_slices.json,
report_slices.html):

    python3 flood_depth_experiments/depth_detection/slice_frames.py            # freest GPU, ~10 GiB
    GEO_FRAMES=slices python3 flood_depth_experiments/depth_detection/geometry_depth.py
    GEO_FRAMES=slices python3 flood_depth_experiments/depth_detection/object_sizes.py
    GEO_FRAMES=slices python3 flood_depth_experiments/depth_detection/geometry_depth.py --summary
    GEO_FRAMES=slices python3 flood_depth_experiments/depth_detection/make_report.py

Exits 3 if YouTube blocks downloads (as scan_shots.py does); re-run later, it resumes. A helper that
fails (the PO-token provider timing out) is retried per shot, 3 times a minute apart; then exit 4, the
shot left pending.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from geometry_depth import (DEDUP_IOU, LEDGER_DIR, MIN_OBJ_PX, MIN_OBJ_WATER_PX, OUT_DIR,  # noqa: E402
                            POSE_MIN_BOX_PX, REF_PHRASES, SEAM_PX, choose_shots, read_ledger,
                            wet_columns)
from segment import segmenter_id  # noqa: E402
from youtube_download import DownloadError, NeedsCookies, downloaded  # noqa: E402

SLICE_S = 1.0             # a slice is at least this long (when the shot allows)
MIN_SLICES = 5            # shots >= MIN_SLICES * SLICE_S long
MIN_SLICES_SHORT = 3      # shorter shots: max(floor(duration), this)
MAX_SLICES = 8
CANDIDATES_PER_S = 4
MIN_CANDIDATES = 3
MAX_CANDIDATES = 5         # owner, 2026-12-16 (was 8): offline on the pilot, 226 vs 228 slices
                          # with a usable pick, 24% fewer SAM 3 calls (doc, "Capping k")
SHARP_FLOOR = 0.5         # x the shot's median candidate sharpness; pilot 2026-12-02: drops ~8%
FRAME_EXT = ".png"        # lossless, so the pipeline's SAM 3 sees the pixels selection scored
GAP_S = 10.0              # mean pause between downloads, as the scan
EXIT_BLOCKED = 3
EXIT_TRANSIENT = 4        # a helper kept failing (e.g. the PO-token provider timing out); the shot is left
                          # pending, not recorded, so a re-run tries it again (as native_frames.py)
TRANSIENT_TRIES = 3       # per shot, TRANSIENT_WAIT_S apart
TRANSIENT_WAIT_S = 60
SEL_DIR = OUT_DIR / "slices"
SEL_FILE = SEL_DIR / "selection.jsonl"


def selection_id() -> str:
    """Every setting that changes which frames are kept."""
    cfg = json.dumps([SHARP_FLOOR, FRAME_EXT, SLICE_S, MIN_SLICES, MIN_SLICES_SHORT, MAX_SLICES, CANDIDATES_PER_S,
                      MIN_CANDIDATES, MAX_CANDIDATES, segmenter_id(), MIN_OBJ_PX, MIN_OBJ_WATER_PX,
                      SEAM_PX, DEDUP_IOU, POSE_MIN_BOX_PX, REF_PHRASES])
    return "slices:" + hashlib.sha256(cfg.encode()).hexdigest()[:8]


def n_slices(duration_s: float) -> int:
    if duration_s >= MIN_SLICES * SLICE_S:
        return min(int(duration_s // SLICE_S), MAX_SLICES)
    return max(int(duration_s // SLICE_S), MIN_SLICES_SHORT)


def slices(start: float, end: float) -> list[tuple[float, float, list[float]]]:
    """[(slice start, slice end, candidate times)], candidates evenly spaced, edges avoided."""
    n = n_slices(end - start)
    width = (end - start) / n
    out = []
    for i in range(n):
        a = start + i * width
        k = min(max(round(CANDIDATES_PER_S * width), MIN_CANDIDATES), MAX_CANDIDATES)
        out.append((a, a + width, [a + (c + 0.5) * width / k for c in range(k)]))
    return out


def sharpness(rgb: np.ndarray) -> float:
    """Variance of the Laplacian: higher = sharper."""
    import cv2
    return round(float(cv2.Laplacian(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY), cv2.CV_64F).var()), 1)


def score(seg, rgb: np.ndarray) -> dict:
    """Objects routes B / V could measure in this frame, by their own in-water test."""
    from PIL import Image
    water, instances = seg.water_and_objects(Image.fromarray(rgb))
    kept, px = [], []
    for phrase, _score, m in sorted(instances, key=lambda x: -x[1]):
        if phrase not in REF_PHRASES or m.sum() < MIN_OBJ_PX:
            continue
        lines = wet_columns(m, water)[0]
        if len(lines) < MIN_OBJ_WATER_PX:
            continue
        if any((m & k).sum() / (m | k).sum() > DEDUP_IOU for k in kept):
            continue
        ys = np.nonzero(m)[0]
        top, bottom = int(ys.min()), int(ys.max())
        if top == 0:                                     # top cut off: no visible height
            continue
        if phrase == "person" and bottom - top + 1 < POSE_MIN_BOX_PX:
            continue
        kept.append(m)
        px.append(float(np.median(lines)) - top + 1)
    return {"n": len(kept), "px": round(max(px), 1) if px else 0.0}


def select_shot(seg, video, led: dict, num: str, vid: str, cv2) -> dict:
    """One downloaded video -> {width, height, sharp_floor, frames} for one shot; writes the kept frames."""
    out = {"width": video.width, "height": video.height}
    cap = cv2.VideoCapture(str(video.path))
    plan = slices(led["start"], led["end"])
    grabbed = []                                 # per slice: [(t, bgr, rgb, sharpness)]
    for _a, _b, times in plan:
        cands = []
        for t in times:
            cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
            ok, bgr = cap.read()
            if ok:
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                cands.append((t, bgr, rgb, sharpness(rgb)))
        grabbed.append(cands)
    cap.release()
    all_sharp = [c[3] for cands in grabbed for c in cands]
    floor = SHARP_FLOOR * float(np.median(all_sharp)) if all_sharp else 0.0
    out["sharp_floor"] = round(floor, 1)
    kept = []
    for (a, b, _), cands in zip(plan, grabbed):
        if not cands:
            continue
        ok_c = [c for c in cands if c[3] >= floor]
        below = not ok_c
        if below:                                # all blurry: the sharpest stands in
            ok_c = [max(cands, key=lambda c: c[3])]
        scored = {c[0]: score(seg, c[2]) for c in ok_c}
        best = max(ok_c, key=lambda c: (scored[c[0]]["n"], scored[c[0]]["px"], c[3]))
        picked = scored[best[0]]["n"] > 0
        if not picked:                           # fallback: the slice's centre
            best = min(ok_c, key=lambda c: abs(c[0] - (a + b) / 2))
        kept.append((best[1], {
            "slice": [round(a, 3), round(b, 3)], "t": round(best[0], 3), "picked": picked,
            "below_floor": below, "n_in_water": scored[best[0]]["n"],
            "max_visible_px": scored[best[0]]["px"], "sharpness": best[3],
            "candidates": [{"t": round(c[0], 3), "sharp": c[3], "floor_ok": c[3] >= floor,
                            **scored.get(c[0], {})} for c in cands]}))
    frames = []
    for j, (bgr, info) in enumerate(kept):
        name = f"{num}_{j}{FRAME_EXT}"
        dest = SEL_DIR / vid / name
        dest.parent.mkdir(exist_ok=True)
        tmp = dest.with_suffix(".tmp" + FRAME_EXT)
        cv2.imwrite(str(tmp), bgr)
        tmp.replace(dest)
        frames.append({"j": j, "file": name, **info})
    out["frames"] = frames
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--device", default="free", help="'free' = GPU with the most free memory, or cuda:N")
    ap.add_argument("--limit", type=int, default=None, help="only this many shots (smoke test)")
    args = ap.parse_args()

    from verify_video_frames import pick_free_gpu  # sets CUDA_DEVICE_ORDER before torch starts
    import cv2
    from segment import Segmenter

    sel = selection_id()
    SEL_DIR.mkdir(parents=True, exist_ok=True)
    done = set()
    if SEL_FILE.exists():
        for line in SEL_FILE.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue                                 # a killed run's last line
            if row.get("config") == sel:
                done.add(row["id"])
    ledger = read_ledger(LEDGER_DIR)
    todo = [s for s in choose_shots(0, 0) if s["id"] not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"slice_frames {sel}: {len(todo)} shots to do", flush=True)
    if not todo:
        return 0
    device = args.device
    if device == "free":
        gpu = pick_free_gpu(10)
        if gpu is None:
            raise SystemExit("no GPU with 10 GiB free")
        device = f"cuda:{gpu}"
    seg = Segmenter(device)
    print(f"SAM 3 on {device}", flush=True)

    last = 0.0
    with SEL_FILE.open("a", encoding="utf-8") as fh:
        for n, shot in enumerate(todo, 1):
            vid, num = shot["id"].split(":")
            led = ledger[vid]["shots"][shot["shot"] - 1]
            row = {"id": shot["id"], "video_id": vid, "shot": shot["shot"],
                   "start_s": led["start"], "end_s": led["end"], "config": sel}
            wait = GAP_S * random.uniform(0.5, 1.5) - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            t0 = time.time()
            for attempt in range(1, TRANSIENT_TRIES + 1):
                try:
                    with downloaded(vid) as video:
                        row.update(select_shot(seg, video, led, num, vid, cv2))
                    break
                except NeedsCookies as exc:
                    print(f"  {vid}: blocked ({exc}); stopping, re-run later", flush=True)
                    return EXIT_BLOCKED
                except DownloadError as exc:
                    if "HTTP Error 403" in str(exc):
                        print(f"  {vid}: 403 ({exc}); stopping, re-run later", flush=True)
                        return EXIT_BLOCKED
                    row["error"] = f"{type(exc).__name__}: {exc}"      # gone / private: recorded, not retried
                    break
                except Exception as exc:  # noqa: BLE001 -- e.g. subprocess.TimeoutExpired from the PO-token helper
                    print(f"  {vid}: {type(exc).__name__} (try {attempt}/{TRANSIENT_TRIES}): {str(exc)[:200]}",
                          flush=True)
                    if attempt == TRANSIENT_TRIES:
                        return EXIT_TRANSIENT
                    time.sleep(TRANSIENT_WAIT_S)
            row["seconds"] = round(time.time() - t0, 1)
            row["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            fr = row.get("frames") or []
            print(f"[{n}/{len(todo)}] {shot['id']} {led['end'] - led['start']:.1f} s: "
                  f"{len(fr)} frames, {sum(f['picked'] for f in fr)} picked, in water "
                  f"{[f['n_in_water'] for f in fr]}, {row['seconds']} s"
                  + (f" -- {row['error']}" if "error" in row else ""), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
