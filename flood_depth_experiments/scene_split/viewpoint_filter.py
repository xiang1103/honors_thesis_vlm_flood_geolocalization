#!/usr/bin/env python3
"""Social-media view label: does a flood shot look like social-media footage?

Owner's definition (2026-11-18): social-media footage is decided by the VIEW,
not by who filmed or uploaded it -- the camera is close to the scene, filming
it directly, the way people film and post clips. A phone view is a strong
sign but not required; a news camera on the ground can count; no street is
required. Shots reaching this step already passed the flood check and the AI
check, so the question is only about the view, and it is kept general on
purpose (owner: a detailed prompt becomes limiting).

Through-glass views do not count (owner, 2026-11-18: they hurt the depth
models). That is the scene filter's job (scene_filter.py, E = through_glass),
so a social-media shot is:

    scene == "direct"  (scene_filter.py)  AND  social is True  (this file)

`social_ids()` returns exactly that set. LABELS, NOT A FILTER: every shot
keeps its label; the cut is the reader's.

Per shot, the local VLM (thinking off) sees all 3 of the shot's frames (10 /
50 / 90 %) in one turn, so motion and handheld movement can count, and
answers yes or no to PROMPT. Shots: every eligible flood shot
(sample_items.eligible: flood, not an AI video, 3 frames saved).

Output (experiment only, nothing in data/):
  scrape_data/experiments/flood_depth/social_view/
    labels_<i>of<n>.jsonl   one line per shot, appended + flushed; resume key
                            is (id, prompt_id): editing PROMPT re-labels
    summary.json            counts, and the social-media set size
  then export_social_shots.export() rewrites the dataset and its metadata:
    data/youtube_social_shots.json, data/youtube_social_shots_meta_data.json

    python3 flood_depth_experiments/scene_split/viewpoint_filter.py --sample 60     # prompt check
    python3 flood_depth_experiments/scene_split/viewpoint_filter.py --shard 0/3     # one of 3 workers
    python3 flood_depth_experiments/scene_split/viewpoint_filter.py --summary       # counts, no GPU
"""
from __future__ import annotations

import os

for _var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_var, "4")

import argparse
import hashlib
import json
import re
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scene_filter  # noqa: E402  (sets up the project's import paths)
from scene_filter import PROJECT, THINK_RE, now_iso  # noqa: E402
from sample_items import FRAMES_DIR, eligible  # noqa: E402
from scan_shots import LEDGER_DIR, read_ledger  # noqa: E402

OUT_DIR = scene_filter.DEPTH_DIR / "social_view"

PROMPT = """These are three frames from one shot of a video, in order. Does this shot look like social-media footage, the kind of clip people film and post on TikTok, Instagram, Facebook, X or YouTube? It does if the camera is close to the scene and filming it directly, the way a person there would film it. A phone view (vertical, handheld) is a strong sign, but other close, direct views count too, whoever filmed them. Ignore logos, captions, banners and any text on the picture, and whether it comes from a news channel; judge only how the camera films the scene.

Answer with a single word: yes or no."""

MAX_NEW_TOKENS = 8
ANSWER_RE = re.compile(r"\b(yes|no)\b", re.IGNORECASE)


def prompt_id() -> str:
    return "social:" + hashlib.sha256(PROMPT.encode()).hexdigest()[:8]


def parse_answer(text: str) -> bool | None:
    """Last yes/no outside any <think> block (root CLAUDE.md: never the first)."""
    hits = ANSWER_RE.findall(THINK_RE.sub(" ", text))
    return hits[-1].lower() == "yes" if hits else None


# -- reading the labels --------------------------------------------------------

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


def social_ids() -> set[str]:
    """Social-media flood shots: scene direct AND social yes. A shot missing
    either label is NOT in the set (unknown is not accepted)."""
    scenes = scene_filter.read_scenes()
    return {i for i, r in read_labels().items() if r.get("social") is True and scenes.get(i) == "direct"}


# -- which shots ---------------------------------------------------------------

def targets() -> list[tuple[str, list[str]]]:
    """(id, the 3 frame paths relative to the project), sorted by id."""
    items, _ = eligible(read_ledger(LEDGER_DIR), FRAMES_DIR)
    return [(it["item_id"], [f["path"] for f in it["frames"]])
            for it in sorted(items, key=lambda it: it["item_id"])]


# -- labelling -----------------------------------------------------------------

def run(args) -> None:
    from verify_video_frames import pick_free_gpu  # sets CUDA_DEVICE_ORDER before torch starts

    shard_i, shard_n = (int(x) for x in args.shard.split("/"))
    done = read_labels()
    todo = [t for k, t in enumerate(targets()) if k % shard_n == shard_i and t[0] not in done]
    if args.sample:
        step = max(1, len(todo) // args.sample)
        todo = todo[::step][:args.sample]
    elif args.limit:
        todo = todo[:args.limit]
    print(f"=== {now_iso()} viewpoint_filter shard {args.shard}: {len(todo)} shots to do "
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
                row.update(social=parse_answer(text), raw=text)
            except Exception as exc:  # noqa: BLE001 -- one unreadable frame must not stop the run
                row.update(social=None, error=f"{type(exc).__name__}: {exc}")
            row["at"] = now_iso()
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            if n % 200 == 0 or n == len(todo):
                el = time.monotonic() - t_start
                print(f"  [{n}/{len(todo)}] {n / el * 3600:.0f} shots/h, "
                      f"eta {(len(todo) - n) / (n / el) / 3600:.1f} h", flush=True)
    print(f"=== {now_iso()} shard {args.shard} done", flush=True)


# -- summary -------------------------------------------------------------------

def summary() -> dict:
    labels = read_labels()
    scenes = scene_filter.read_scenes()
    ids = [i for i, _ in targets()]

    def lab(i: str) -> str:
        if i not in labels:
            return "unlabelled"
        s = labels[i].get("social")
        return "no_answer" if s is None else ("yes" if s else "no")

    social = social_ids()
    res = {
        "generated_at": now_iso(), "prompt_id": prompt_id(),
        "rule": "scene == direct (scene_filter) AND social == yes (this prompt)",
        "flood_shots": len(ids),
        "by_answer": dict(Counter(lab(i) for i in ids).most_common()),
        "by_scene_x_answer": dict(Counter(f"{scenes.get(i, 'unlabelled')}|{lab(i)}" for i in ids).most_common()),
        "social_shots": len(social),
        "social_videos": len({i.split(":")[0] for i in social}),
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
    # the dataset + its metadata follow the labels (root CLAUDE.md: a run that
    # changes a data file regenerates its metadata)
    from export_social_shots import export
    meta = export()
    print(f"dataset: {meta['shots']} social-view shots in {meta['videos']} videos")
    return 0


if __name__ == "__main__":
    sys.exit(main())
