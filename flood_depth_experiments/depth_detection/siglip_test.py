#!/usr/bin/env python3
"""Can a SigLIP prompt choose slice_frames.py's candidates better than fixed times? (2026-12-03)

slice_frames.py looks at k evenly spaced moments per slice and lets SAM 3 keep the best; a good
moment between two of them is never seen. Proposal: decode the slice densely, score every frame
with ONE positive and ONE negative SigLIP prompt (score = cos(frame, positive) - cos(frame,
negative)), and hand SAM 3 the top k instead.

The test (no labels; SAM 3 is the referee): on a few pilot shots, every frame at DENSE_FPS goes
through the sharpness floor and then SAM 3 (slice_frames.score: usable objects in water, largest
visible height). That tells, per slice, where the usable moments actually are. Then, offline,
three ways of choosing the k candidates are compared on the same frames:

  fixed   -- slice_frames.py today: k evenly spaced times (nearest dense frame)
  siglip  -- the k best SigLIP scores, no two closer than half the even spacing
  random  -- k random frames above the floor (mean of RANDOM_DRAWS draws), the floor to beat

Per slice, the chosen candidate is the best of the k by SAM 3's ranking, as in slice_frames.py.

Video downloaded to a temp dir and deleted (root CLAUDE.md); no frames are kept. Output:
  scrape_data/experiments/flood_depth/geometry/siglip_test/dense.jsonl   one line per dense frame
  scrape_data/experiments/flood_depth/geometry/siglip_test/result.json   the comparison

    python3 flood_depth_experiments/depth_detection/siglip_test.py              # GPU, downloads
    python3 flood_depth_experiments/depth_detection/siglip_test.py --analyse    # comparison only
"""
from __future__ import annotations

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
sys.path.insert(0, str(HERE))
from geometry_depth import LEDGER_DIR, OUT_DIR, choose_shots, read_ledger, scene_kept  # noqa: E402
from slice_frames import (CANDIDATES_PER_S, GAP_S, MAX_CANDIDATES, MIN_CANDIDATES, SHARP_FLOOR,  # noqa: E402
                          score, sharpness, slices)
from youtube_download import DownloadError, NeedsCookies, downloaded  # noqa: E402

SIGLIP_ID = "google/siglip2-so400m-patch14-384"
POSITIVE = ("a street-level photo of a flood where the water reaches a person, a car or another everyday "
            "object standing in it, and the line where the water meets it is clearly visible")
NEGATIVE = "a blurry photo, an aerial view from above, an empty water surface, a news studio, or text on a screen"
DENSE_FPS = 10
N_SHOTS = 10
MAX_SHOT_S = 20.0         # the referee runs SAM 3 on every dense frame: keep shots short
RANDOM_DRAWS = 50
TEST_DIR = OUT_DIR / "siglip_test"
DENSE_FILE = TEST_DIR / "dense.jsonl"


def prompt_id() -> str:
    return "siglip:" + hashlib.sha256(json.dumps([SIGLIP_ID, POSITIVE, NEGATIVE]).encode()).hexdigest()[:8]


def test_shots() -> list[dict]:
    """N_SHOTS pilot shots (scene filter applied, <= MAX_SHOT_S), spread over their lengths."""
    ledger = read_ledger(LEDGER_DIR)
    shots, _ = scene_kept(choose_shots(0, 0), "real")
    for s in shots:
        led = ledger[s["video_id"]]["shots"][s["shot"] - 1]
        s["start"], s["end"] = led["start"], led["end"]
    shots = sorted((s for s in shots if s["end"] - s["start"] <= MAX_SHOT_S),
                   key=lambda s: (s["end"] - s["start"], s["id"]))
    idx = np.linspace(0, len(shots) - 1, N_SHOTS).round().astype(int)
    return [shots[i] for i in sorted(set(idx))]


class Siglip:
    def __init__(self, device: str) -> None:
        import torch
        from transformers import AutoModel, AutoProcessor
        self.torch, self.device = torch, device
        self.proc = AutoProcessor.from_pretrained(SIGLIP_ID)
        self.model = AutoModel.from_pretrained(SIGLIP_ID, dtype=torch.float16).to(device).eval()
        txt = self.proc(text=[POSITIVE, NEGATIVE], padding="max_length", max_length=64,
                        return_tensors="pt").to(device)
        with torch.inference_mode():
            t = self.model.get_text_features(**txt)
        t = getattr(t, "pooler_output", t)
        self.text = torch.nn.functional.normalize(t.float(), dim=-1)

    def __call__(self, rgbs: list[np.ndarray]) -> list[tuple[float, float]]:
        """(cos to positive, cos to negative) per frame."""
        out = []
        for i in range(0, len(rgbs), 32):
            inp = self.proc(images=rgbs[i:i + 32], return_tensors="pt").to(self.device)
            with self.torch.inference_mode():
                f = self.model.get_image_features(pixel_values=inp["pixel_values"].half())
            f = getattr(f, "pooler_output", f)
            sims = self.torch.nn.functional.normalize(f.float(), dim=-1) @ self.text.T
            out += [(round(a, 4), round(b, 4)) for a, b in sims.cpu().tolist()]
        return out


def run(device: str) -> int:
    import cv2
    from verify_video_frames import pick_free_gpu  # sets CUDA_DEVICE_ORDER before torch starts
    from segment import Segmenter
    TEST_DIR.mkdir(parents=True, exist_ok=True)
    done = set()
    if DENSE_FILE.exists():
        done = {json.loads(l)["id"] for l in DENSE_FILE.read_text().splitlines() if l.strip()}
    todo = [s for s in test_shots() if s["id"] not in done]
    print(f"siglip_test {prompt_id()}: {len(todo)} shots to do", flush=True)
    if not todo:
        return 0
    if device == "free":
        gpu = pick_free_gpu(14)
        if gpu is None:
            raise SystemExit("no GPU with 14 GiB free")
        device = f"cuda:{gpu}"
    seg, sig = Segmenter(device), Siglip(device)
    last = 0.0
    with DENSE_FILE.open("a", encoding="utf-8") as fh:
        for n, s in enumerate(todo, 1):
            wait = GAP_S * random.uniform(0.5, 1.5) - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            t0 = time.time()
            try:
                with downloaded(s["video_id"]) as video:
                    cap = cv2.VideoCapture(str(video.path))
                    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
                    step = max(1, round(fps / DENSE_FPS))
                    cap.set(cv2.CAP_PROP_POS_MSEC, s["start"] * 1000)
                    frames, i = [], 0
                    while True:                          # sequential read, every step-th frame
                        t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
                        ok, bgr = cap.read()
                        if not ok or t >= s["end"]:
                            break
                        if t >= s["start"] and i % step == 0:
                            frames.append((t, cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)))
                        i += 1
                    cap.release()
            except NeedsCookies as exc:
                print(f"  blocked ({exc}); re-run later", flush=True)
                return 3
            except DownloadError as exc:
                print(f"  {s['id']}: {exc}", flush=True)
                continue
            sharp = [sharpness(rgb) for _, rgb in frames]
            floor = SHARP_FLOOR * float(np.median(sharp)) if sharp else 0.0
            sims = sig([rgb for _, rgb in frames])
            for (t, rgb), sh, (pos, neg) in zip(frames, sharp, sims):
                row = {"id": s["id"], "t": round(t, 3), "sharp": sh, "floor_ok": sh >= floor,
                       "pos": pos, "neg": neg, "siglip": round(pos - neg, 4), "prompt_id": prompt_id()}
                if sh >= floor:
                    row.update(score(seg, rgb))          # the referee: n usable objects, px
                fh.write(json.dumps(row) + "\n")
            fh.flush()
            print(f"[{n}/{len(todo)}] {s['id']} {s['end'] - s['start']:.1f} s: {len(frames)} frames, "
                  f"{sum(x >= floor for x in sharp)} above the floor (SAM 3 on each), {time.time() - t0:.0f} s", flush=True)
    return 0


def analyse() -> dict:
    rows: dict[str, list[dict]] = {}
    for l in DENSE_FILE.read_text().splitlines():
        r = json.loads(l)
        if r.get("prompt_id") == prompt_id():
            rows.setdefault(r["id"], []).append(r)
    shots = {s["id"]: s for s in test_shots()}
    rng = random.Random(0)
    key = lambda r: (r["n"], r["px"], r["sharp"])        # SAM 3's ranking, as slice_frames.py
    stats = {m: {"usable": 0, "best_found": 0, "px": []} for m in ("fixed", "siglip", "random")}
    n_slices = n_with_usable = 0
    auc_pairs = auc_hits = 0
    for sid, frs in rows.items():
        s = shots[sid]
        frs = sorted(frs, key=lambda r: r["t"])
        for a, b, times in slices(s["start"], s["end"]):
            inside = [r for r in frs if a <= r["t"] < b and r["floor_ok"]]
            if not inside:
                continue
            n_slices += 1
            k = min(max(round(CANDIDATES_PER_S * (b - a)), MIN_CANDIDATES), MAX_CANDIDATES)
            best = max(inside, key=key)
            has = best["n"] > 0
            n_with_usable += has
            pos = [r["siglip"] for r in inside if r["n"] > 0]
            neg = [r["siglip"] for r in inside if r["n"] == 0]
            auc_pairs += len(pos) * len(neg)
            auc_hits += sum((p > q) + 0.5 * (p == q) for p in pos for q in neg)
            fixed = {min(inside, key=lambda r: abs(r["t"] - t))["t"]: None for t in times}
            fixed = [r for r in inside if r["t"] in fixed]
            gap = (b - a) / k / 2
            sig = []
            for r in sorted(inside, key=lambda r: -r["siglip"]):
                if all(abs(r["t"] - q["t"]) >= gap for q in sig):
                    sig.append(r)
                if len(sig) == k:
                    break
            for m, cands in (("fixed", fixed), ("siglip", sig)):
                pick = max(cands, key=key)
                stats[m]["usable"] += pick["n"] > 0
                stats[m]["best_found"] += key(pick)[:2] == key(best)[:2]
                stats[m]["px"].append(pick["px"])
            u = f = 0.0
            for _ in range(RANDOM_DRAWS):
                pick = max(rng.sample(inside, min(k, len(inside))), key=key)
                u += pick["n"] > 0
                f += key(pick)[:2] == key(best)[:2]
            stats["random"]["usable"] += u / RANDOM_DRAWS
            stats["random"]["best_found"] += f / RANDOM_DRAWS
    res = {"prompt_id": prompt_id(), "positive": POSITIVE, "negative": NEGATIVE, "model": SIGLIP_ID,
           "shots": len(rows), "slices": n_slices, "slices_with_a_usable_frame": n_with_usable,
           "siglip_auc_usable_vs_not": round(auc_hits / auc_pairs, 3) if auc_pairs else None,
           "methods": {m: {"slices_picking_a_usable_frame": round(v["usable"], 1),
                           "slices_finding_the_best_frame": round(v["best_found"], 1),
                           "median_px_of_pick": float(np.median(v["px"])) if v["px"] else None}
                       for m, v in stats.items()},
           "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    tmp = TEST_DIR / "result.json.tmp"
    tmp.write_text(json.dumps(res, indent=1))
    tmp.replace(TEST_DIR / "result.json")
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--device", default="free")
    ap.add_argument("--analyse", action="store_true", help="only compare, from dense.jsonl")
    args = ap.parse_args()
    if not args.analyse:
        rc = run(args.device)
        if rc:
            return rc
    print(json.dumps(analyse(), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
