#!/usr/bin/env python3
"""Shortlist of flood shots for the water-depth TEST SET (owner, 2026-12-02).

The best test shots are ones a person could label: an everyday thing of
familiar size stands in the water and the picture is clear. A shot is a
candidate when
  - depth_readable.py answered yes (direct-view flood shot, not AI),
  - the video was uploaded in HD (YouTube API contentDetails.definition == "hd";
    our own downloads are capped at 720p, so their size says little), and
  - its TILE SHARPNESS >= SHARP_MIN.

Tile sharpness: each saved frame (320 px) in grayscale, cut into a 4 x 4 grid;
per tile the variance of the Laplacian (edge strength); the frame's score is
the MEDIAN tile, so crisp news banners / logos in a few tiles do not lift a
soft scene (they did with the whole-frame score). A shot's score is its worst
frame. Measured on the saved frames only -- no re-download (owner).

Then ONE shot per video and SHORTLIST_N shots spread as evenly as the pool
allows over rough depth bands from the VLM's C2 answer (full_5cm): diverse
depths, not one kind (owner, 2026-12-02). A video can fill any band it has a
shot in; scarce (deep) bands are filled first. The depth answer
only spreads the set; it never picks a shot inside a band (that would bias the
test toward what the model already answers). Sharpest first within a band.
The shortlist then goes to a human keep / reject pass.

Output (experiment only):
  scrape_data/experiments/flood_depth/depth_test/
    definition.json   video id -> "hd" / "sd" / null (gone), API cache
    sharpness.json    shot id -> tile sharpness, cache
    shortlist.json    the candidates, with counts

    python3 flood_depth_experiments/flood_depth/depth_test_shortlist.py
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scene_split"))
sys.path.insert(0, str(HERE))

import scene_filter  # noqa: E402  (sets up the project's import paths)
from scene_filter import PROJECT, now_iso  # noqa: E402
import depth_readable  # noqa: E402
from levels import midpoint_cm  # noqa: E402
from scan_shots import LEDGER_DIR, read_ledger  # noqa: E402

OUT = scene_filter.DEPTH_DIR / "depth_test"
ANSWERS = scene_filter.DEPTH_DIR / "full_5cm"
SHARP_MIN = 500
SHORTLIST_N = 400
GRID = 4
# rough bands of the C2 midpoint (cm), only to spread the set
BANDS = [("ankle <15", 0, 15), ("shin 15-30", 15, 30), ("knee 30-60", 30, 60), ("thigh-waist 60-100", 60, 100),
         ("deep >=100", 100, math.inf), ("no answer / X", None, None)]


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def tile_sharpness(path: Path) -> float:
    import cv2
    import numpy as np
    g = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    h, w = g.shape
    tiles = [g[i * h // GRID:(i + 1) * h // GRID, j * w // GRID:(j + 1) * w // GRID]
             for i in range(GRID) for j in range(GRID)]
    return float(np.median([cv2.Laplacian(t, cv2.CV_64F).var() for t in tiles]))


def sharpness(rows: dict[str, dict]) -> dict[str, float]:
    cache = read_json(OUT / "sharpness.json", {})
    for sid, r in rows.items():
        if sid not in cache:
            cache[sid] = round(min(tile_sharpness(PROJECT / p) for p in r["frames"]), 1)
    write_json(OUT / "sharpness.json", cache)
    return cache


def definitions(video_ids: set[str]) -> dict[str, str | None]:
    """YouTube's hd / sd per video, 1 quota unit per 50 ids, cached."""
    import requests
    from youtube_scrape import load_api_key  # path set up by scene_filter
    cache = read_json(OUT / "definition.json", {})
    todo = sorted(v for v in video_ids if v not in cache)
    if todo:
        key = load_api_key(PROJECT / ".env")
        if not key:
            raise SystemExit("no YOUTUBE_API_KEY in the environment or .env")
        for k in range(0, len(todo), 50):
            batch = todo[k:k + 50]
            resp = requests.get("https://www.googleapis.com/youtube/v3/videos", timeout=30,
                                params={"part": "contentDetails", "id": ",".join(batch), "key": key})
            resp.raise_for_status()
            got = {it["id"]: it["contentDetails"].get("definition") for it in resp.json().get("items", [])}
            for v in batch:
                cache[v] = got.get(v)  # None = no longer returned (deleted / private)
        write_json(OUT / "definition.json", cache)
    return cache


def c2_answers() -> dict[str, str | None]:
    out = {}
    for path in sorted(ANSWERS.glob("answers_*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                out[r["id"]] = r.get("C2")
    return out


def band(cm: float | None) -> str:
    for name, lo, hi in BANDS:
        if lo is None:
            if cm is None:
                return name
        elif cm is not None and lo <= cm < hi:
            return name
    return BANDS[-1][0]


def main() -> int:
    sys.path.insert(0, str(PROJECT / "scraping" / "video_scraping"))
    labels = depth_readable.read_labels()
    yes = {sid: r for sid, r in labels.items() if r.get("readable") is True}
    sharp = sharpness(yes)
    defs = definitions({sid.split(":")[0] for sid in yes})
    c2 = c2_answers()
    ledger = read_ledger(LEDGER_DIR)
    videos = {v["video_id"]: v for v in json.loads((PROJECT / "data" / "youtube_videos.json").read_text(encoding="utf-8"))}

    funnel = Counter(direct_flood_shots=len(depth_readable.direct_targets()), labelled=len(labels), readable_yes=len(yes))
    # best shot per (video, depth band): a video can fill whichever band it has a shot in
    cand: dict[tuple[str, str], dict] = {}
    for sid, r in yes.items():
        vid = sid.split(":")[0]
        if defs.get(vid) != "hd":
            continue
        funnel["and_hd"] += 1
        if sharp[sid] < SHARP_MIN:
            continue
        funnel["and_sharp"] += 1
        cm = midpoint_cm(c2.get(sid))
        key = (vid, band(cm))
        if key not in cand or sharp[sid] > cand[key]["sharpness"]:
            k = int(sid.rsplit("shot", 1)[1])
            shot = ledger[vid]["shots"][k - 1]
            start, end = float(shot["start"]), float(shot["end"])
            w, h = ledger[vid].get("width"), ledger[vid].get("height")
            cand[key] = {
                "shot_id": sid, "video_id": vid, "shot": k, "start_s": start, "end_s": end,
                "frames": r["frames"], "sharpness": sharp[sid], "definition": "hd",
                "orientation": None if not (w and h) else ("vertical" if h > w else "landscape"),
                "c2_answer": c2.get(sid), "c2_mid_cm": cm, "depth_band": key[1],
                "in_ny": videos.get(vid, {}).get("in_ny"), "in_nyc": videos.get(vid, {}).get("in_nyc"),
                "source_url": f"https://www.youtube.com/watch?v={vid}&t={int(start)}s",
                "embed_url": f"https://www.youtube-nocookie.com/embed/{vid}?start={int(start)}&end={math.ceil(end)}",
            }
    funnel["videos"] = len({v for v, _ in cand})

    # DIVERSE over depth (owner, 2026-12-02): bands as even as the pool allows.
    # Scarcest band first, each takes an equal share of what is left; a video
    # is used once. Inside a band vertical and landscape alternate, sharpest first.
    by_band = defaultdict(list)
    for row in cand.values():
        by_band[row["depth_band"]].append(row)
    pool_by_band = {b: len({r["video_id"] for r in by_band[b]}) for b, *_ in BANDS}
    used, pick = set(), []
    order = sorted((b for b, *_ in BANDS if by_band[b]), key=lambda b: pool_by_band[b])
    for n, b in enumerate(order):
        share = (SHORTLIST_N - len(pick)) // (len(order) - n)
        lanes = [sorted((r for r in by_band[b] if r["orientation"] == o), key=lambda r: -r["sharpness"])
                 for o in ("landscape", "vertical")]
        lanes.append(sorted((r for r in by_band[b] if r["orientation"] not in ("landscape", "vertical")),
                            key=lambda r: -r["sharpness"]))
        took, idx = 0, [0, 0, 0]
        while took < share and any(idx[j] < len(lanes[j]) for j in range(3)):
            for j in range(3):
                while idx[j] < len(lanes[j]) and lanes[j][idx[j]]["video_id"] in used:
                    idx[j] += 1
                if idx[j] < len(lanes[j]) and took < share:
                    row = lanes[j][idx[j]]
                    idx[j] += 1
                    used.add(row["video_id"])
                    pick.append(row)
                    took += 1
    funnel["shortlist"] = len(pick)

    tri = lambda key: dict(Counter(str(r[key]).lower() for r in pick).most_common())
    result = {
        "generated_at": now_iso(),
        "rule": f"depth_readable yes ({depth_readable.prompt_id()}) AND YouTube hd AND tile sharpness >= {SHARP_MIN}; "
                f"one shot per video; {SHORTLIST_N} spread as evenly as possible over C2 depth bands (scarcest first), vertical / landscape alternating, sharpest first",
        "funnel": dict(funnel),
        "pool_by_band": pool_by_band,
        "shortlist_by_band": dict(Counter(r["depth_band"] for r in pick)),
        "shortlist_orientation": tri("orientation"),
        "shortlist_in_ny": tri("in_ny"),
        "shortlist_in_nyc": tri("in_nyc"),
        "shots": pick,
    }
    write_json(OUT / "shortlist.json", result)
    print(json.dumps({k: v for k, v in result.items() if k != "shots"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
