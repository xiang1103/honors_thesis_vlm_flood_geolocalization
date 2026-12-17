#!/usr/bin/env python3
"""Does the red box drive route B's `not_in_table`? (2026-12-16)

object_sizes.py marks each object with a RED box and asks two questions (free, table). On the
native pilot (geo:692ccc73, objsize:cc8afede) the table answer is "none" (ZZ) for 114 of 285
objects, and the free answers of those name red things: "fire hydrant" 18, "traffic light" 9,
"fire truck" 2 -- for SAM 3 masks of wheels, people, curbs. Hypothesis: the model reads the red
box as part of the object.

Test: the same objects, the same two questions, only the marking changes:

  red        the pipeline today (re-asked, to see how stable the answers are)
  green      a green box, same width
  blue       a blue box, same width
  red_crop   the red-box photo plus a close-up of the object without any box

No ground truth (owner): the comparison is how often each marking ends in "none", what the free
question names, and whether the two questions agree (free answer names a vehicle and the table
pick is a vehicle entry, etc.). Nothing in the pipeline changes.

Output: scrape_data/experiments/flood_depth/geometry/marking_test/answers.jsonl (one line per
object x marking, append + flush, resumable) and result.json.

    python3 flood_depth_experiments/depth_detection/marking_test.py            # GPU (VLM), ~1 h
    python3 flood_depth_experiments/depth_detection/marking_test.py --analyse
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from geometry_depth import OUT_DIR, PROJECT, REF_TABLE, choose_shots, config_id, frame_paths, read_frames, scene_kept  # noqa: E402
from object_sizes import (MAX_NEW_TOKENS, PROMPT_FREE, UPSCALE, UPSCALE_BELOW_PX, VEHICLE_WORDS,  # noqa: E402
                          letters, parse_free, parse_letter, prompt_id)

PROMPT_TABLE = (                     # the table question as tested (objsize:cc8afede); object_sizes.py
    "Look at the object inside the red box in this photo. Which of these is it? "     # now uses red_crop
    "Answer with the letter(s) only.\n{choices}\n"
    "ZZ) none of these, or cannot tell")
TEST_DIR = OUT_DIR / "marking_test"
ANSWERS = TEST_DIR / "answers.jsonl"
COLOURS = {"red": (255, 0, 0), "green": (0, 255, 0), "blue": (0, 64, 255)}
MARKINGS = ("red", "green", "blue", "red_crop")
CROP_INTRO = "The first image is a photo with an object inside the red box; the second is a close-up of that object.\n"
RED_WORDS = ("fire hydrant", "traffic light", "fire truck", "stop sign", "fire extinguisher")


def prompts(marking: str) -> tuple[str, str]:
    free, table = PROMPT_FREE, PROMPT_TABLE
    if marking in ("green", "blue"):
        free, table = free.replace("red box", f"{marking} box"), table.replace("red box", f"{marking} box")
    if marking == "red_crop":
        free = CROP_INTRO + free.replace(" in this photo", "")
        table = CROP_INTRO + table.replace(" in this photo", "")
    return free, table


def objects() -> list[tuple]:
    """(shot id, frame j, k, path, box, phrase, stored label) for every labelled object of the native pilot."""
    cfg, pid = config_id(), prompt_id()
    labels = {}
    for line in (OUT_DIR / "object_labels.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r["config"] == cfg and r["prompt_id"] == pid and "error" not in r:
            labels[(r["id"], r["frame"], r["k"])] = r
    shots, _ = scene_kept(choose_shots(0, 0), "real")
    frames = read_frames(cfg)
    out = []
    for s in shots:
        for j, rel in enumerate(frame_paths(s)):
            for o in (frames.get((s["id"], j)) or {}).get("objects_b", []):
                lab = labels.get((s["id"], j, o["k"]))
                if lab:
                    out.append((s["id"], j, o["k"], rel, o["box"], o["phrase"], lab))
    return out


def images(rel: str, box, marking: str):
    from PIL import Image, ImageDraw
    with Image.open(PROJECT / rel) as im:
        frame = im.convert("RGB")
    x0, y0, x1, y1 = box
    up = UPSCALE if frame.width < UPSCALE_BELOW_PX else 1
    big = frame.resize((frame.width * up, frame.height * up), Image.BICUBIC)
    colour = COLOURS.get(marking, COLOURS["red"])
    ImageDraw.Draw(big).rectangle([x0 * up - 3, y0 * up - 3, x1 * up + 3, y1 * up + 3], outline=colour, width=3)
    if marking != "red_crop":
        return [big]
    pad = max(4, (x1 - x0) // 3, (y1 - y0) // 3)       # the same close-up object_sizes.py saves
    crop = frame.crop((max(0, x0 - pad), max(0, y0 - pad), min(frame.width, x1 + pad + 1), min(frame.height, y1 + pad + 1)))
    zoom = max(1, round(320 / max(crop.width, crop.height))) if up == 1 else 4
    return [big, crop.resize((crop.width * zoom, crop.height * zoom), Image.BICUBIC)]


def run(device: str) -> None:
    TEST_DIR.mkdir(parents=True, exist_ok=True)
    done = set()
    if ANSWERS.exists():
        for line in ANSWERS.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            done.add((r["id"], r["frame"], r["k"], r["marking"]))
    todo = [(o, m) for o in objects() for m in MARKINGS if (o[0], o[1], o[2], m) not in done]
    print(f"marking_test: {len(todo)} object x marking to ask", flush=True)
    if not todo:
        return
    if device == "free":
        from verify_video_frames import pick_free_gpu
        gpu = pick_free_gpu(58)
        if gpu is None:
            raise SystemExit("no GPU has 58 GiB free")
        device = f"cuda:{gpu}"
    sys.path.insert(0, str(PROJECT))
    from local_vlm import DEFAULT_MODEL_PATH
    from local_vlm.backend import LocalVLM
    vlm = LocalVLM(DEFAULT_MODEL_PATH, device_map=device, max_new_tokens=MAX_NEW_TOKENS)
    t0 = time.monotonic()
    vlm.load()
    print(f"VLM loaded on {device} in {time.monotonic() - t0:.0f} s", flush=True)
    cands = REF_TABLE["entries"]
    ls = letters(len(cands))
    choices = "\n".join(f"{l}) {e['label']}" for l, e in zip(ls, cands))
    with ANSWERS.open("a", encoding="utf-8") as fh:
        for n, ((sid, j, k, rel, box, phrase, _lab), m) in enumerate(todo, 1):
            row = {"id": sid, "frame": j, "k": k, "phrase": phrase, "marking": m}
            try:
                imgs = images(rel, box, m)
                free, table = prompts(m)
                raw_free = vlm.generate_parts([*imgs, free])
                raw_table = vlm.generate_parts([*imgs, table.format(choices=choices)])
                letter = parse_letter(raw_table, len(cands))
                row.update(parse_free(raw_free), raw_free=raw_free, raw_table=raw_table,
                           entry=cands[ls.index(letter)]["id"] if letter in ls else None)
            except Exception as exc:  # noqa: BLE001
                row["error"] = f"{type(exc).__name__}: {exc}"
            row["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            if n % 100 == 0 or n == len(todo):
                print(f"  [{n}/{len(todo)}] {time.monotonic() - t0:.0f} s", flush=True)


VEHICLE_ENTRY = ("car_", "pickup_", "minivan", "van_", "box_truck", "bus_")


def analyse() -> dict:
    rows = collections.defaultdict(dict)
    for line in ANSWERS.read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if "error" not in r:
            rows[(r["id"], r["frame"], r["k"])][r["marking"]] = r
    stored = {(o[0], o[1], o[2]): o[6] for o in objects()}
    keys = [k for k in rows if all(m in rows[k] for m in MARKINGS) and k in stored]
    res = {"objects": len(keys), "markings": {}}
    for m in ("stored", *MARKINGS):
        get = (lambda k: stored[k]) if m == "stored" else (lambda k, m=m: rows[k][m])
        ans = [get(k) for k in keys]
        obj = [(a.get("vlm_object") or "").lower() for a in ans]
        veh_said = [bool(VEHICLE_WORDS.search(o)) for o in obj]
        veh_pick = [bool(a.get("entry")) and a["entry"].startswith(VEHICLE_ENTRY) for a in ans]
        res["markings"][m] = {
            "table_none": sum(a.get("entry") is None for a in ans),
            "free_names_a_red_thing": sum(any(w in o for w in RED_WORDS) for o in obj),
            "free_fire_hydrant": sum("fire hydrant" in o for o in obj),
            "table_fire_hydrant": sum(a.get("entry") == "fire_hydrant" for a in ans),
            "free_says_vehicle_table_none": sum(v and a.get("entry") is None for v, a in zip(veh_said, ans)),
            "free_says_vehicle_table_vehicle": sum(v and p for v, p in zip(veh_said, veh_pick)),
            "top_free_objects": collections.Counter(obj).most_common(10),
            "same_entry_as_stored": sum(a.get("entry") == stored[k].get("entry") for a, k in zip(ans, keys)),
        }
    by_phrase = collections.defaultdict(lambda: collections.Counter())
    for k in keys:
        ph = rows[k]["red"]["phrase"]
        by_phrase[ph]["n"] += 1
        for m in MARKINGS:
            by_phrase[ph][f"none_{m}"] += rows[k][m].get("entry") is None
    res["table_none_by_phrase"] = {p: dict(c) for p, c in sorted(by_phrase.items(), key=lambda x: -x[1]["n"])}
    res["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    tmp = TEST_DIR / "result.json.tmp"
    tmp.write_text(json.dumps(res, indent=1))
    tmp.replace(TEST_DIR / "result.json")
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--device", default="free")
    ap.add_argument("--analyse", action="store_true")
    args = ap.parse_args()
    if not args.analyse:
        run(args.device)
    print(json.dumps(analyse(), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
