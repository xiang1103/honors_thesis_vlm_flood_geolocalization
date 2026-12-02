#!/usr/bin/env python3
"""Depth-readable label: could a person tell the water depth from this shot?

For the water-depth TEST SET (owner, 2026-12-02): the best shots are ones a
human could label, because an object of known height stands in the water and
shows where the water reaches. Shots are picked by that, never by how well a
depth method answers (that would bias the test).

Per shot the local VLM (thinking off) sees the shot's 3 frames in one turn and
answers yes / no to PROMPT. Shots: eligible flood shots (flood, not AI, 3
frames saved) whose scene label is "direct" (scene_filter.py) -- studio,
screen, through-glass and graphic views are not test material. LABELS, NOT A
FILTER: the selection of the test set is the reader's.

Output (experiment only):
  scrape_data/experiments/flood_depth/depth_readable/
    labels_<i>of<n>.jsonl   one line per shot, append + flush; resume key
                            (id, prompt_id): editing PROMPT re-labels
    summary.json            counts

    python3 flood_depth_experiments/flood_depth/depth_readable.py --sample 60     # prompt check
    python3 flood_depth_experiments/flood_depth/depth_readable.py --shard 0/3     # one of 3 workers
    python3 flood_depth_experiments/flood_depth/depth_readable.py --summary       # counts, no GPU
"""
from __future__ import annotations

import os

for _var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_var, "4")

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scene_split"))

import scene_filter  # noqa: E402  (sets up the project's import paths)
from scene_filter import PROJECT, now_iso  # noqa: E402
from viewpoint_filter import parse_answer, targets  # noqa: E402

OUT_DIR = scene_filter.DEPTH_DIR / "depth_readable"

PROMPT = """These are three frames from one shot of a flood video, in order. Could a person looking at these frames tell how deep the water is? They could if the water reaches some everyday thing whose size most people know well from daily life, so they can judge the depth against it at a glance, and the frames are clear enough to see where the water meets it. Answer no if nothing familiar stands in the water, or if you cannot see clearly where the water reaches.

Answer with a single word: yes or no."""

MAX_NEW_TOKENS = 8


def prompt_id() -> str:
    return "readable:" + hashlib.sha256(PROMPT.encode()).hexdigest()[:8]


def read_labels(folder: Path = OUT_DIR) -> dict[str, dict]:
    """id -> row, current prompt only; later lines win."""
    pid, out = prompt_id(), {}
    for path in sorted(folder.glob("labels_*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("prompt_id") == pid:
                    out[row["id"]] = row
    return out


def direct_targets() -> list[tuple[str, list[str]]]:
    scenes = scene_filter.read_scenes()
    return [t for t in targets() if scenes.get(t[0]) == "direct"]


def run(args) -> None:
    from verify_video_frames import pick_free_gpu  # sets CUDA_DEVICE_ORDER before torch starts

    shard_i, shard_n = (int(x) for x in args.shard.split("/"))
    done = read_labels()
    todo = [t for k, t in enumerate(direct_targets()) if k % shard_n == shard_i and t[0] not in done]
    if args.sample:
        step = max(1, len(todo) // args.sample)
        todo = todo[::step][:args.sample]
    elif args.limit:
        todo = todo[:args.limit]
    print(f"=== {now_iso()} depth_readable shard {args.shard}: {len(todo)} shots to do "
          f"({len(done)} labelled, all shards)", flush=True)
    if not todo:
        return
    device = args.device
    if device == "free":
        gpu = pick_free_gpu(58)
        if gpu is None:
            raise SystemExit("no GPU has 58 GiB free; not starting")
        device = f"cuda:{gpu}"
    import torch
    from PIL import Image
    from local_vlm import DEFAULT_MODEL_PATH
    from local_vlm.backend import LocalVLM
    torch.set_num_threads(4)
    vlm = LocalVLM(DEFAULT_MODEL_PATH, device_map=device, max_new_tokens=MAX_NEW_TOKENS)
    t0 = time.monotonic()
    vlm.load()
    print(f"VLM loaded on {device} in {time.monotonic() - t0:.0f} s", flush=True)

    pid, model = prompt_id(), vlm.name
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    t_start = time.monotonic()
    with (OUT_DIR / f"labels_{shard_i}of{shard_n}.jsonl").open("a", encoding="utf-8") as fh:
        for n, (iid, paths) in enumerate(todo, start=1):
            row = {"id": iid, "frames": paths, "prompt_id": pid, "model": model}
            try:
                images = []
                for p in paths:
                    with Image.open(PROJECT / p) as im:
                        images.append(im.convert("RGB"))
                text = vlm.generate_parts([*images, PROMPT])
                row.update(readable=parse_answer(text), raw=text)
            except Exception as exc:  # noqa: BLE001 -- one unreadable frame must not stop the run
                row.update(readable=None, error=f"{type(exc).__name__}: {exc}")
            row["at"] = now_iso()
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            if n % 200 == 0 or n == len(todo):
                el = time.monotonic() - t_start
                print(f"  [{n}/{len(todo)}] {n / el * 3600:.0f} shots/h, "
                      f"eta {(len(todo) - n) / (n / el) / 3600:.1f} h", flush=True)
    print(f"=== {now_iso()} shard {args.shard} done", flush=True)


def summary() -> dict:
    labels = read_labels()
    ids = [i for i, _ in direct_targets()]

    def lab(i: str) -> str:
        if i not in labels:
            return "unlabelled"
        r = labels[i].get("readable")
        return "no_answer" if r is None else ("yes" if r else "no")

    yes = [i for i in ids if lab(i) == "yes"]
    res = {
        "generated_at": now_iso(), "prompt_id": prompt_id(),
        "direct_flood_shots": len(ids),
        "by_answer": dict(Counter(lab(i) for i in ids).most_common()),
        "readable_shots": len(yes),
        "readable_videos": len({i.split(":")[0] for i in yes}),
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = OUT_DIR / "summary.json.tmp"
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, OUT_DIR / "summary.json")
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--shard", default="0/1", help="i/n: this worker takes every n-th shot starting at i")
    ap.add_argument("--device", default="free", help="'free' = GPU with the most free memory, or cuda:N")
    ap.add_argument("--limit", type=int, default=None, help="only the first N shots (smoke test)")
    ap.add_argument("--sample", type=int, default=None, help="N shots spread evenly over the list (prompt check)")
    ap.add_argument("--summary", action="store_true", help="only counts, no GPU")
    args = ap.parse_args()
    if not args.summary:
        run(args)
    print(json.dumps(summary(), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
