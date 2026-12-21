#!/usr/bin/env python3
"""Routes B and V, VLM part: what each object standing in the water is, and how tall.

geometry_depth.py stores, per frame, every SAM 3 object that can be a
reference and has water just below it (`objects_b`: box, visible height).
This script asks the local VLM (Qwen, thinking off) two SEPARATE questions
about each one, on the frame upscaled 3x with the object in a red box:

  free  (route V)  what is it, is its top visible, how high is its top above
                   the ground in cm -- the VLM is NOT shown the size table;
  table (route B)  which entry of reference_sizes.json is it, from the WHOLE
                   table plus "none / cannot tell" -- labels only, never
                   heights, and without the SAM 3 phrase (it anchored v1);
  vehicle          only when the table pick is none and the free answer names
                   a vehicle: which vehicle type, with a close-up (v3).

Neither question sees the other's answer or any height, so route V's sizes
can be compared with the table's for the entries the VLM picked
(geometry_depth.vlm_size_check). Depths are computed later from the stored
answers (geometry_depth.ref_objects), so editing the table needs no rerun.

Output (experiment only):
  scrape_data/experiments/flood_depth/geometry/
    object_labels.jsonl          one line per object, appended + flushed; resume key
                                 (id, frame, k, geometry config, prompt id)
    crops/<video>_shotNNN_<j>_<k>.jpg   the object, cropped and enlarged, for the report

    python3 flood_depth_experiments/depth_detection/object_sizes.py            # freest GPU
    python3 flood_depth_experiments/depth_detection/object_sizes.py --limit 5  # smoke test
"""
from __future__ import annotations

import os

for _var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_var, "4")

import argparse
import hashlib
import json
import re
import string
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from geometry_depth import (FRAME_SOURCE, OUT_DIR, PROJECT, REF_TABLE, choose_shots, config_id,  # noqa: E402
                            frame_paths, img_dir, read_frames, scene_kept)

PROMPT_FREE = (
    "Look at the object inside the red box in this photo.\n"
    "Answer in exactly three lines:\n"
    "object: <what it is, in a few words>\n"
    "top_visible: <yes or no -- yes only if the top of the object is inside the photo and not hidden "
    "behind something>\n"
    "top_height_cm: <how high the top of this object is above the ground it stands on, in centimetres, "
    "one number -- its normal size, as if there were no water>")
PROMPT_TABLE = (
    "The first image is a photo with an object inside the red box; the second is a close-up of that object.\n"
    "Look at the object inside the red box. Which of these is it? "
    "Answer with the letter(s) only.\n{choices}\n"
    "ZZ) none of these, or cannot tell")
# v5 (owner, 2026-12-16): the table question also gets the close-up (no box). A test on the
# pilot (box colours vs close-up): "none" 114 -> 78 of 285 objects, route B 26 -> 29 shots; the box colour changed nothing.
# Until then (objsize:cc8afede) it saw the red-box photo only. The free question is unchanged, so its
# answer is copied from the earlier prompt's row of the same object (FREE_SAME_AS; deterministic,
# measured: 285 of 285 identical when asked again) and only the table question is asked.
FREE_SAME_AS = "objsize:cc8afede"
# v1 (objsize:5e36938d, 2026-11-05) named the SAM 3 phrase and offered only that phrase's
# entries; the pick followed the detector (9 of 15 'bollard' picks were named something
# else by the free question). v2 offers the whole table and does not name the phrase.
PROMPT_VEHICLE = (
    "The first image is a photo with a vehicle inside the red box; the second is a close-up of it. "
    "Which type of vehicle is it? Answer with the letter only.\n{choices}\n"
    "ZZ) cannot tell")
# v3 (2026-11-10): the table question left 18 of the pilot's cars as "none" -- the VLM saw a car
# but would not commit to a type among 30 entries. When the table pick is none and the VLM's OWN
# free answer names a vehicle (never the detector's word), this focused question asks the type
# among the vehicle entries only, with a close-up.
PROMPT_VEHICLE_ALT = (
    "The first image is a photo with a vehicle inside the red box; the second is a close-up of it. "
    "Part of the vehicle may be hidden by water. Which type of vehicle is it? Give your best answer and, "
    "if it could also be another type, the second most likely one.\n{choices}\n"
    "ZZ) cannot tell\n"
    "Answer in exactly two lines:\n"
    "first: <letter>\n"
    "second: <letter, or ZZ if no other type is likely>")
# v4 (2026-12-02, owner: object size is the biggest error left): for every object whose table pick
# is a vehicle, a SEPARATE question -- best type and a second choice, or cannot tell -- stored in
# vehicle_types.jsonl, keyed by the object itself (shot, frame, frame size, phrase, box), not by the
# geometry config, so it survives config changes. The table pick stays the depth's centre; the
# answers only widen its +- to cover every type named (geometry_depth.size_half_range).
VEHICLE_WORDS = re.compile(r"\b(car|cars|sedan|hatchback|suv|crossover|jeep|truck|pickup|van|minivan|"
                           r"vehicle|bus|taxi|cab)\b", re.I)
VEHICLE_PART_WORDS = re.compile(r"\b(wheel|wheels|tire|tires|tyre|tyres|rim|door|window|windows|mirror|"
                                r"bumper|hood|roof|light|lights|plate|seat|loader|excavator|tractor)\b", re.I)
VEHICLE_ENTRIES = [e for e in REF_TABLE["entries"]
                   if e["id"].startswith(("car_", "pickup_", "minivan", "van_", "box_truck", "bus_"))]
MAX_NEW_TOKENS = 60
UPSCALE = 3          # for frames under UPSCALE_BELOW_PX wide (the 320-px scan frames); wider
UPSCALE_BELOW_PX = 640   # (native) frames are shown as they are. Every frame asked before
                         # 2026-11-14 was < 640 px, so the prompt id (hashing UPSCALE) still holds.


def prompt_id() -> str:
    labels = [(e["id"], e["label"], e["phrases"]) for e in REF_TABLE["entries"]]
    return "objsize:" + hashlib.sha256(json.dumps([PROMPT_FREE, PROMPT_TABLE, PROMPT_VEHICLE, UPSCALE, labels])
                                       .encode()).hexdigest()[:8]


def alt_prompt_id() -> str:
    labels = [(e["id"], e["label"]) for e in VEHICLE_ENTRIES]
    return "vehtype:" + hashlib.sha256(json.dumps([PROMPT_VEHICLE_ALT, UPSCALE, labels]).encode()).hexdigest()[:8]


def alt_key(sid: str, j: int, size, phrase: str, box) -> str:
    """The object itself, independent of the geometry config."""
    return json.dumps([sid, j, list(size or []), phrase, list(box)])


def parse_alt(text: str) -> dict:
    vs = letters(len(VEHICLE_ENTRIES))
    out = {"type_first": None, "type_second": None, "type_unsure": False}
    lines = [x for x in text.splitlines() if x.strip()]
    keyed = [x.partition(":") for x in lines if x.partition(":")[0].strip().lower() in ("first", "second")]
    if not keyed:                                  # the model often answers bare letters, one per line
        keyed = [(k, ":", v) for k, v in zip(("first", "second"), lines)]
    for key, _, val in keyed:
        key = key.strip().lower()
        l = parse_letter(val, len(VEHICLE_ENTRIES))
        if l in vs:
            out[f"type_{key}"] = VEHICLE_ENTRIES[vs.index(l)]["id"]
        elif l in ("Z", "ZZ") and key == "first":
            out["type_unsure"] = True
    return out


def read_alt() -> dict[str, dict]:
    """alt_key -> vehicle_types.jsonl answer, current alt prompt only."""
    path = OUT_DIR / "vehicle_types.jsonl"
    out = {}
    pid = alt_prompt_id()
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("prompt_id") == pid and "error" not in r:
            out[r["key"]] = dict(r, **parse_alt(r.get("raw") or ""))    # parsed again: the parser may have improved
    return out


def letters(n: int) -> list[str]:
    """A..Y, then AA, AB, ... (Z / ZZ is 'none')."""
    one = list(string.ascii_uppercase[:25])
    return (one + [a + b for a in "AB" for b in string.ascii_uppercase[:25]])[:n]


def parse_free(text: str) -> dict:
    out = {"vlm_object": None, "top_visible": None, "vlm_top_cm": None}
    for line in text.splitlines():
        key, _, val = line.partition(":")
        key, val = key.strip().lower(), val.strip()
        if key == "object":
            out["vlm_object"] = val or None
        elif key == "top_visible":
            out["top_visible"] = True if val.lower().startswith("yes") else False if val.lower().startswith("no") \
                else None
        elif key == "top_height_cm":
            nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", val)][:2]   # "60-70" -> 65
            out["vlm_top_cm"] = round(sum(nums) / len(nums), 1) if nums else None   # sanity: geometry_depth.vlm_size
    return out


def parse_letter(text: str, n: int) -> str | None:
    ok = set(letters(n)) | {"Z", "ZZ"}
    found = [x for x in re.findall(r"\b([A-Z]{1,2})\b", text.upper()) if x in ok]
    return found[-1] if found else None


def carry_over(todo: list, cfg: str, pid: str) -> list:
    """Copy answers for objects the VLM already saw: same shot, frame, SAM 3 phrase and box,
    asked with the same prompt under an earlier geometry config on the same frames. The
    question and the image the VLM got are identical, so asking again would only add noise.
    Returns the objects still to ask; the copies carry `copied_from` (the earlier config).
    Same image = same frame size too (scan and native frames of a shot share ids)."""
    path = OUT_DIR / "object_labels.jsonl"
    old_rows = {}
    frames_old = {}
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("prompt_id") == pid and r.get("config") != cfg and "error" not in r:
            old_rows[(r["config"], r["id"], r["frame"], r["k"])] = r
    import shutil
    from geometry_depth import read_frames as rf
    size_now = {key: tuple(row.get("size") or ()) for key, row in rf(cfg).items()}
    for c in {k[0] for k in old_rows}:
        for key, row in rf(c).items():
            for o in row.get("objects_b", []):
                lab = old_rows.get((c, key[0], key[1], o["k"]))
                if lab:
                    frames_old[(key[0], key[1], tuple(row.get("size") or ()), o["phrase"],
                                tuple(o["box"]))] = (lab, o["k"])
    left, n = [], 0
    with path.open("a", encoding="utf-8") as fh:
        for shot, j, rel, o in todo:
            hit = frames_old.get((shot["id"], j, size_now.get((shot["id"], j), ()), o["phrase"],
                                  tuple(o["box"])))
            if hit is None:
                left.append((shot, j, rel, o))
                continue
            lab, k_old = hit
            row = dict(lab, config=cfg, k=o["k"], copied_from=lab["config"],
                       at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            vid, num = shot["id"].split(":")
            crops = OUT_DIR / img_dir("crops")
            src = crops / f"{vid}_{num}_{j}_{k_old}.jpg"
            dst = crops / f"{vid}_{num}_{j}_{o['k']}.jpg"
            if src.exists() and src != dst:
                shutil.copyfile(src, dst.with_suffix(".jpg.tmp"))
                os.replace(dst.with_suffix(".jpg.tmp"), dst)
            n += 1
        fh.flush()
    print(f"copied {n} answers from earlier configs (same frame, phrase, box, prompt)", flush=True)
    return left


def read_done() -> set[tuple]:
    path = OUT_DIR / "object_labels.jsonl"
    done = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            done.add((r["id"], r["frame"], r["k"], r["config"], r["prompt_id"]))
    return done


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--device", default="free")
    ap.add_argument("--limit", type=int, default=None, help="only this many objects (smoke test)")
    ap.add_argument("--scene", default="real", choices=["real", "all"])
    args = ap.parse_args()

    cfg, pid = config_id(), prompt_id()
    shots, _ = scene_kept(choose_shots(0, 0), args.scene)
    frames = read_frames(cfg)
    done = read_done()
    todo = []
    for shot in shots:
        for j, rel in enumerate(frame_paths(shot)):
            row = frames.get((shot["id"], j))
            for o in (row or {}).get("objects_b", []):
                if (shot["id"], j, o["k"], cfg, pid) not in done:
                    todo.append((shot, j, rel, o))
    todo = carry_over(todo, cfg, pid)
    if args.limit:
        todo = todo[:args.limit]
    print(f"object_sizes {pid} on {cfg}: {len(todo)} objects to do", flush=True)
    if not todo and not alt_todo(shots, frames, cfg, pid):
        return 0

    from verify_video_frames import pick_free_gpu  # sets CUDA_DEVICE_ORDER before torch starts
    device = args.device
    if device == "free":
        gpu = pick_free_gpu(58)
        if gpu is None:
            raise SystemExit("no GPU has 58 GiB free; not starting")
        device = f"cuda:{gpu}"
    import torch
    from PIL import Image, ImageDraw
    sys.path.insert(0, str(PROJECT))
    from local_vlm import DEFAULT_MODEL_PATH
    from local_vlm.backend import LocalVLM
    torch.set_num_threads(4)
    vlm = LocalVLM(DEFAULT_MODEL_PATH, device_map=device, max_new_tokens=MAX_NEW_TOKENS)
    t0 = time.monotonic()
    vlm.load()
    print(f"VLM loaded on {device} in {time.monotonic() - t0:.0f} s", flush=True)

    crops = OUT_DIR / img_dir("crops")
    crops.mkdir(parents=True, exist_ok=True)
    free_prev = {}                       # (id, frame, k) -> the same config's row under FREE_SAME_AS
    for line in (OUT_DIR / "object_labels.jsonl").read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("config") == cfg and r.get("prompt_id") == FREE_SAME_AS and "error" not in r and r.get("raw_free"):
            free_prev[(r["id"], r["frame"], r["k"])] = r
    with (OUT_DIR / "object_labels.jsonl").open("a", encoding="utf-8") as fh:
        for n, (shot, j, rel, o) in enumerate(todo, 1):
            vid, num = shot["id"].split(":")
            row = {"id": shot["id"], "frame": j, "k": o["k"], "config": cfg, "prompt_id": pid,
                   "model": vlm.name, "phrase": o["phrase"]}
            try:
                with Image.open(PROJECT / rel) as im:
                    frame = im.convert("RGB")
                x0, y0, x1, y1 = o["box"]
                up = UPSCALE if frame.width < UPSCALE_BELOW_PX else 1
                big = frame.resize((frame.width * up, frame.height * up), Image.BICUBIC)
                ImageDraw.Draw(big).rectangle([x0 * up - 3, y0 * up - 3, x1 * up + 3,
                                               y1 * up + 3], outline=(255, 0, 0), width=3)
                pad = max(4, (x1 - x0) // 3, (y1 - y0) // 3)
                crop = frame.crop((max(0, x0 - pad), max(0, y0 - pad), min(frame.width, x1 + pad + 1),
                                   min(frame.height, y1 + pad + 1)))
                zoom = max(1, round(320 / max(crop.width, crop.height))) if up == 1 else 4
                crop = crop.resize((crop.width * zoom, crop.height * zoom), Image.BICUBIC)
                crop.save(crops / f"{vid}_{num}_{j}_{o['k']}.jpg", quality=90)

                prev = free_prev.get((shot["id"], j, o["k"]))
                if prev is not None:             # same image, same question: copy, do not ask again
                    raw_free = prev["raw_free"]
                    row["free_from"] = FREE_SAME_AS
                else:
                    raw_free = vlm.generate_parts([big, PROMPT_FREE])
                row.update(parse_free(raw_free), raw_free=raw_free)
                cands = REF_TABLE["entries"]
                ls = letters(len(cands))
                choices = "\n".join(f"{l}) {e['label']}" for l, e in zip(ls, cands))
                raw_table = vlm.generate_parts([big, crop, PROMPT_TABLE.format(choices=choices)])
                letter = parse_letter(raw_table, len(cands))
                row.update(letter=letter, raw_table=raw_table,
                           entry=cands[ls.index(letter)]["id"] if letter in ls else None)
                said = row.get("vlm_object") or ""
                if row["entry"] is None and VEHICLE_WORDS.search(said) and not VEHICLE_PART_WORDS.search(said):
                    vs = letters(len(VEHICLE_ENTRIES))
                    raw_v = vlm.generate_parts([big, crop, PROMPT_VEHICLE.format(
                        choices="\n".join(f"{l}) {e['label']}" for l, e in zip(vs, VEHICLE_ENTRIES)))])
                    lv = parse_letter(raw_v, len(VEHICLE_ENTRIES))
                    row.update(raw_vehicle=raw_v, entry_vehicle=VEHICLE_ENTRIES[vs.index(lv)]["id"]
                               if lv in vs else None)
            except Exception as exc:  # noqa: BLE001 -- one bad object must not stop the run
                row["error"] = f"{type(exc).__name__}: {exc}"
            row["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            if n % 25 == 0 or n == len(todo) or n <= 3:
                print(f"  [{n}/{len(todo)}] {shot['id']} f{j} #{o['k']} {o['phrase']}: "
                      f"{row.get('vlm_object')!r} top {row.get('vlm_top_cm')} cm visible={row.get('top_visible')}"
                      f" | table {row.get('entry')} vehicle {row.get('entry_vehicle')}", flush=True)

    # second pass: vehicle type, best + second choice, for every object whose table pick is a vehicle
    alt = alt_todo(shots, frames, cfg, pid)
    print(f"vehicle types {alt_prompt_id()}: {len(alt)} objects to do", flush=True)
    vs = letters(len(VEHICLE_ENTRIES))
    choices = "\n".join(f"{l}) {e['label']}" for l, e in zip(vs, VEHICLE_ENTRIES))
    with (OUT_DIR / "vehicle_types.jsonl").open("a", encoding="utf-8") as fh:
        for n, (shot, j, rel, o, key, entry) in enumerate(alt, 1):
            row = {"key": key, "id": shot["id"], "frame": j, "phrase": o["phrase"], "box": o["box"],
                   "prompt_id": alt_prompt_id(), "model": vlm.name, "table_pick": entry}
            try:
                big, crop = views(PROJECT / rel, o)
                raw = vlm.generate_parts([big, crop, PROMPT_VEHICLE_ALT.format(choices=choices)])
                row.update(parse_alt(raw), raw=raw)
            except Exception as exc:  # noqa: BLE001
                row["error"] = f"{type(exc).__name__}: {exc}"
            row["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
            if n % 25 == 0 or n == len(alt) or n <= 3:
                print(f"  [{n}/{len(alt)}] {shot['id']} f{j} #{o['k']}: pick {entry} | first {row.get('type_first')} "
                      f"second {row.get('type_second')} unsure {row.get('type_unsure')}", flush=True)
    return 0


def views(path: Path, o: dict):
    """(frame with the object in a red box, close-up crop), as the table / vehicle questions see them."""
    from PIL import Image, ImageDraw
    with Image.open(path) as im:
        frame = im.convert("RGB")
    x0, y0, x1, y1 = o["box"]
    up = UPSCALE if frame.width < UPSCALE_BELOW_PX else 1
    big = frame.resize((frame.width * up, frame.height * up), Image.BICUBIC)
    ImageDraw.Draw(big).rectangle([x0 * up - 3, y0 * up - 3, x1 * up + 3, y1 * up + 3], outline=(255, 0, 0), width=3)
    pad = max(4, (x1 - x0) // 3, (y1 - y0) // 3)
    crop = frame.crop((max(0, x0 - pad), max(0, y0 - pad), min(frame.width, x1 + pad + 1),
                       min(frame.height, y1 + pad + 1)))
    zoom = max(1, round(320 / max(crop.width, crop.height))) if up == 1 else 4
    return big, crop.resize((crop.width * zoom, crop.height * zoom), Image.BICUBIC)


def alt_todo(shots: list[dict], frames: dict, cfg: str, pid: str) -> list:
    """Objects whose table pick (or vehicle-question pick) is a vehicle and have no vehicle-type answer."""
    path = OUT_DIR / "object_labels.jsonl"
    labs = {}
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if r.get("config") == cfg and r.get("prompt_id") == pid:
            labs[(r["id"], r["frame"], r["k"])] = r
    have = read_alt()
    vehicle_ids = {e["id"] for e in VEHICLE_ENTRIES}
    out = []
    for shot in shots:
        for j, rel in enumerate(frame_paths(shot)):
            row = frames.get((shot["id"], j)) or {}
            for o in row.get("objects_b", []):
                lab = labs.get((shot["id"], j, o["k"]), {})
                entry = lab.get("entry") or lab.get("entry_vehicle")
                key = alt_key(shot["id"], j, row.get("size"), o["phrase"], o["box"])
                if entry in vehicle_ids and key not in have:
                    out.append((shot, j, rel, o, key, entry))
    return out


if __name__ == "__main__":
    sys.exit(main())
