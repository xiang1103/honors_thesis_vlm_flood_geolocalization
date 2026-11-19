#!/usr/bin/env python3
"""C6: the whole shot as VIDEO, on the geometry pilot's 46 shots, next to C1-C5.

C1-C5 see at most 3 frames per shot, and those are the scan's 320-px frames
(upscaled to 640). C6 gives the VLM (Qwen3.8-27B, native video input) the whole
shot instead. To tell "more of the shot" apart from "sharper pixels", one more
input is asked from the same download:

  C6   every frame of the shot at VIDEO_FPS (fewer if the shot is longer than
       MAX_FRAMES / VIDEO_FPS s: then MAX_FRAMES spread evenly), long side 640,
       from the video at its own resolution (<= 720p), passed as one video
  C2n  C2 on native pixels: the scan's 3 frame times, grabbed from the same
       download, long side 640, as 3 images with C2's text

So C2n - C2 is resolution only, and C6 - C2n is the rest of the shot. Every
condition asks the same QUESTION as C1-C5 (conditions.py).

Video bytes are transient (root CLAUDE.md): each video is downloaded to a
temporary directory (youtube_download.downloaded), its frames are read into
memory, the file is deleted, then the VLM is asked. No frame is written to disk.

    python3 flood_depth_experiments/flood_depth/run_video.py --plan
    python3 flood_depth_experiments/flood_depth/run_video.py                 # freest GPU, ~15 min load
    python3 flood_depth_experiments/flood_depth/run_video.py --compare       # no GPU

Output, scrape_data/experiments/flood_depth/video_c6/:
  run.json        model, prompt ids, sampling settings (a run with others refuses)
  answers.jsonl   one line per shot: {id, C6, C2n, n_frames, fps, src, long}
  compare.json    the comparison (--compare)
Exits 3 if YouTube blocks downloads; re-run later, it resumes.
"""
from __future__ import annotations

import os

for _var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_var, "4")

import argparse
import hashlib
import json
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(PROJECT))
import run_all  # noqa: E402  -- sets up the paths below and GPU ordering
from conditions import MULTI_INTRO, QUESTION  # noqa: E402
from levels import midpoint_cm  # noqa: E402
from run_all import (FULL_DIR, LONG_REPLY_TOKENS, direct_depth_range, final_depth_range,  # noqa: E402
                     pick_free_gpu, read_answers, read_jsonl)
from run_conditions import MAX_NEW_TOKENS  # noqa: E402
from sample_items import OUT_DIR  # noqa: E402
from scan_shots import LEDGER_DIR, read_ledger  # noqa: E402
from youtube_download import DownloadError, NeedsCookies, downloaded  # noqa: E402

OUT = OUT_DIR / "video_c6"
GEO_SUMMARY = OUT_DIR / "geometry" / "summary.json"
VIDEO_FPS = 2.0            # Qwen3-VL's own default sampling rate
MAX_FRAMES = 64            # 32 s at 2 fps; ~7k vision tokens at 640 x 360
LONG_SIDE = 640            # as conditions.IMAGE_LONG_SIDE
GAP_S = 10.0               # mean pause between downloads, as the scan
EXIT_BLOCKED = 3

VIDEO_INTRO = ("This is a video of ONE continuous camera shot of a flood ({seconds:.0f} seconds). "
               "The water depth does not change during the shot; use whichever moment shows it best.")
CONDS = ("C6", "C2n")


def prompt_id(cond: str) -> str:
    parts = ([VIDEO_INTRO, QUESTION, VIDEO_FPS, MAX_FRAMES, LONG_SIDE] if cond == "C6"
             else [MULTI_INTRO, QUESTION, LONG_SIDE, "native"])
    return hashlib.sha256("\n\x00\n".join(map(str, parts)).encode()).hexdigest()[:12]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def pilot_shots() -> list[dict]:
    """The 46 shots of the geometry pilot (scene-filtered), with start/end and frame times."""
    ledger = read_ledger(LEDGER_DIR)
    out = []
    for row in json.loads(GEO_SUMMARY.read_text())["per_shot"]:
        vid, k = row["id"].split(":shot")
        s = ledger[vid]["shots"][int(k) - 1]
        out.append({"id": row["id"], "video_id": vid, "start": s["start"], "end": s["end"],
                    "times": [f["t"] for f in s["frames"]]})
    return out


def sample_times(start: float, end: float) -> list[float]:
    n = int((end - start) * VIDEO_FPS)
    n = max(4, min(n, MAX_FRAMES))
    n -= n % 2                                  # the model packs frames in pairs
    step = (end - start) / n
    return [start + step * (i + 0.5) for i in range(n)]


def resize(rgb: np.ndarray) -> np.ndarray:
    import cv2
    h, w = rgb.shape[:2]
    s = LONG_SIDE / max(h, w)
    return cv2.resize(rgb, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_CUBIC)


def grab(cap, times: list[float]) -> list[np.ndarray]:
    import cv2
    frames = []
    for t in times:
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, bgr = cap.read()
        if ok:
            frames.append(resize(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)))
    return frames


def run(args) -> int:
    import cv2
    from PIL import Image
    from local_vlm import DEFAULT_MODEL_PATH
    model = f"local:{Path(DEFAULT_MODEL_PATH).name}"
    head = {"model": model, "thinking": False, "prompt_ids": {c: prompt_id(c) for c in CONDS},
            "video_fps": VIDEO_FPS, "max_frames": MAX_FRAMES, "long_side": LONG_SIDE,
            "prompts": {"C6": [VIDEO_INTRO, QUESTION], "C2n": [MULTI_INTRO, QUESTION]}}
    run_file = OUT / "run.json"
    if run_file.exists():
        old = json.loads(run_file.read_text())
        if {k: old.get(k) for k in head} != head:
            print(f"{run_file} was written for other settings; move it aside or change OUT", flush=True)
            return 1
    shots = pilot_shots()
    ans_file = OUT / "answers.jsonl"
    done = {r["id"] for r in read_jsonl([ans_file])} if ans_file.exists() else set()
    todo = [s for s in shots if s["id"] not in done]
    if args.limit:
        todo = todo[:args.limit]
    print(f"=== {now_iso()} run_video: {len(todo)} of {len(shots)} shots to do", flush=True)
    if args.plan or not todo:
        return 0

    device = args.device_map
    if device == "free":
        gpu = pick_free_gpu(70)
        if gpu is None:
            print("no GPU has 70 GiB free; not starting", flush=True)
            return 1
        device = f"cuda:{gpu}"
    import torch
    torch.set_num_threads(4)
    from local_vlm.backend import LocalVLM
    vlm = LocalVLM(DEFAULT_MODEL_PATH, device_map=device, max_new_tokens=MAX_NEW_TOKENS)
    t0 = time.monotonic()
    vlm.load()
    print(f"VLM loaded on {device} in {time.monotonic() - t0:.0f} s", flush=True)

    OUT.mkdir(parents=True, exist_ok=True)
    if not run_file.exists():
        tmp = run_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({**head, "created": now_iso()}, indent=1))
        os.replace(tmp, run_file)

    def ask(parts) -> tuple[str | None, str | None]:
        text = vlm.generate_parts(parts)
        answer = direct_depth_range(text)
        if answer is not None:
            return answer, None
        vlm.max_new_tokens = LONG_REPLY_TOKENS
        try:
            text = vlm.generate_parts(parts)
        finally:
            vlm.max_new_tokens = MAX_NEW_TOKENS
        return direct_depth_range(text) or final_depth_range(text), text

    last = 0.0
    with ans_file.open("a", encoding="utf-8") as fh:
        for n, s in enumerate(todo, 1):
            wait = GAP_S * random.uniform(0.5, 1.5) - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            row = {"id": s["id"]}
            try:
                with downloaded(s["video_id"]) as video:          # deleted when the block ends
                    row["src"] = f"{video.width}x{video.height}"
                    cap = cv2.VideoCapture(str(video.path))
                    clip = grab(cap, sample_times(s["start"], s["end"]))
                    three = grab(cap, s["times"])
                    cap.release()
            except NeedsCookies as exc:
                print(f"  {s['id']}: blocked ({exc}); stopping, re-run later", flush=True)
                return EXIT_BLOCKED
            except DownloadError as exc:
                if "HTTP Error 403" in str(exc):
                    print(f"  {s['id']}: 403; stopping, re-run later", flush=True)
                    return EXIT_BLOCKED
                row["error"] = f"{type(exc).__name__}: {exc}"[:300]
                clip = three = []
            if len(clip) % 2:
                clip = clip[:-1]
            long = {}
            if len(clip) >= 2:
                fps = len(clip) / (s["end"] - s["start"])
                row["n_frames"], row["fps"] = len(clip), round(fps, 3)
                row["C6"], long["C6"] = ask([VIDEO_INTRO.format(seconds=s["end"] - s["start"]),
                                             {"video": np.stack(clip), "fps": fps}, QUESTION])
            if len(three) == 3:
                row["C2n"], long["C2n"] = ask([MULTI_INTRO.format(n=3), *(Image.fromarray(f) for f in three),
                                               QUESTION])
            row["long"] = {k: v for k, v in long.items() if v}     # raw reply only when it was not a bare answer
            row["at"] = now_iso()
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"[{n}/{len(todo)}] {s['id']} {row.get('src')} {row.get('n_frames')}f "
                  f"C6={row.get('C6')} C2n={row.get('C2n')} {row.get('error', '')}", flush=True)
    return 0


# -- comparison (no GPU) ------------------------------------------------------

def diff_stats(pairs: list[tuple[float, float]]) -> dict:
    if not pairs:
        return {"n": 0}
    d = np.array([a - b for a, b in pairs])
    return {"n": len(d), "median": round(float(np.median(d)), 1),
            "abs_median": round(float(np.median(np.abs(d))), 1),
            "within_5cm": round(float(np.mean(np.abs(d) <= 5)), 2)}


def compare() -> int:
    mine = {r["id"]: r for r in read_jsonl([OUT / "answers.jsonl"])}
    full = read_answers(FULL_DIR)
    geo = {r["id"]: r for r in json.loads(GEO_SUMMARY.read_text())["per_shot"]}
    ids = [i for i in geo if i in mine and "error" not in mine[i]]

    def val(i: str, c: str):
        if c in ("C6", "C2n"):
            return mine[i].get(c)
        if c == "C1":
            return (full.get(i, {}).get("C1") or [None] * 3)[1]
        if c.startswith("geo_"):
            return geo[i].get(f"route_{c[4:]}_cm")
        return full.get(i, {}).get(c)

    def mid(i, c):
        v = val(i, c)
        return v if isinstance(v, (int, float)) else midpoint_cm(v)

    conds = ["C6", "C2n", "C1", "C2", "C3", "C4", "C5"]
    counts = {}
    for c in conds:
        vs = [val(i, c) for i in ids]
        ms = [m for m in (mid(i, c) for i in ids) if m is not None]
        counts[c] = {"interval": len(ms), "X": sum(v == "X" for v in vs), "none": sum(v is None for v in vs),
                     "median_cm": round(float(np.median(ms)), 1) if ms else None}
    pairs = [("C6", "C2n"), ("C2n", "C2"), ("C6", "C2"), ("C6", "C1"), ("C6", "C4"), ("C6", "C5"),
             ("C2", "C1"), ("C6", "geo_B"), ("C6", "geo_V"), ("C6", "geo_BU"), ("C6", "geo_VU"),
             ("C2n", "geo_B"), ("C2", "geo_B"), ("C4", "geo_B")]
    diffs = {}
    for a, b in pairs:
        diffs[f"{a} - {b}"] = diff_stats([(mid(i, a), mid(i, b)) for i in ids
                                          if mid(i, a) is not None and mid(i, b) is not None])
    c1_spread = [max(m) - min(m) for i in ids
                 for m in [[midpoint_cm(x) for x in (full.get(i, {}).get("C1") or []) if midpoint_cm(x) is not None]]
                 if len(m) == 3]
    out = {"generated_at": now_iso(), "shots": len(ids), "errors": len(mine) - len(ids),
           "frames_per_shot_median": float(np.median([mine[i].get("n_frames") or 0 for i in ids])) if ids else None,
           "answers": counts, "differences_cm": diffs,
           "c1_within_shot_spread_median_cm": round(float(np.median(c1_spread)), 1) if c1_spread else None,
           "per_shot": [{"id": i, **{c: val(i, c) for c in conds + ["geo_B", "geo_V", "geo_BU", "geo_VU"]},
                         "n_frames": mine[i].get("n_frames"), "src": mine[i].get("src")} for i in ids]}
    tmp = OUT / "compare.json.tmp"
    with tmp.open("w") as fh:
        json.dump(out, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, OUT / "compare.json")
    print(f"{len(ids)} shots ({out['errors']} download errors), median {out['frames_per_shot_median']} frames\n")
    print(f"{'cond':6} {'interval':>8} {'X':>4} {'none':>5} {'median cm':>10}")
    for c, v in counts.items():
        print(f"{c:6} {v['interval']:8} {v['X']:4} {v['none']:5} {str(v['median_cm']):>10}")
    print(f"\n{'pair':16} {'n':>3} {'median':>7} {'abs':>6} {'<=5cm':>6}")
    for k, v in diffs.items():
        if v["n"]:
            print(f"{k:16} {v['n']:3} {v['median']:7} {v['abs_median']:6} {v['within_5cm']:6}")
    print(f"\nC1 spread over the 3 frames of a shot, median: {out['c1_within_shot_spread_median_cm']} cm")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--device-map", default="free")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--plan", action="store_true")
    ap.add_argument("--compare", action="store_true")
    args = ap.parse_args()
    return compare() if args.compare else run(args)


if __name__ == "__main__":
    raise SystemExit(main())
