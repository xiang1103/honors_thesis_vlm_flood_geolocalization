#!/usr/bin/env python3
"""Export the social-media-view flood shots as a dataset, and its metadata.

    python3 flood_depth_experiments/scene_split/export_social_shots.py

A shot is in the dataset when (owner, 2026-11-18):
  - the shot scan marked it a flood shot and the video is not AI
    (sample_items.eligible),
  - the scene filter labelled it "direct" (not through glass, studio, screen,
    picture-in-picture or graphic; scene_filter.py), and
  - the social-media-view prompt answered yes (viewpoint_filter.py).

Record shape (owner-approved 2026-11-18): video id + shot id + timestamps +
labels, NO pixels -- YouTube frames are not redistributable. A shot plays via
`embed_url` (?start=&end=), like the video dataset.

Writes, atomically (.tmp + fsync + os.replace), regenerated in full each run
from the label ledgers -- never edited by hand:
  data/youtube_social_shots.json             one row per shot, newest video first
  data/youtube_social_shots_meta_data.json   counts snapshot (tracked in git)
"""
from __future__ import annotations

import json
import math
import os
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import scene_filter  # noqa: E402  (sets up the project's import paths)
import viewpoint_filter  # noqa: E402
from scene_filter import PROJECT  # noqa: E402
from sample_items import FRAMES_DIR, eligible  # noqa: E402
from scan_shots import LEDGER_DIR, read_ledger  # noqa: E402

VIDEOS = PROJECT / "data" / "youtube_videos.json"
OUTPUT = PROJECT / "data" / "youtube_social_shots.json"
META = PROJECT / "data" / "youtube_social_shots_meta_data.json"

SHOT_FIELDS = [
    "shot_id", "video_id", "shot", "start_s", "end_s", "duration_s", "frame_times_s",
    "source_url", "embed_url", "published_utc", "orientation",
    "flood", "scene", "social", "in_ny", "in_nyc",
    "social_prompt_id", "model", "labelled_at",
]

NOTE = ("One row per flood SHOT inside a YouTube video whose camera view looks like social-media "
        "footage: close to the scene and filming it directly (owner's definition, 2026-11-18; "
        "decided by the view, not by who filmed it). In the set = flood shot, not AI, scene "
        "'direct', social-view prompt 'yes'. No pixels: ids + timestamps + labels; play a shot "
        "with embed_url. in_ny / in_nyc are the video's labels; null = unknown.")


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, indent=1)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def build() -> tuple[list[dict], dict]:
    ledger = read_ledger(LEDGER_DIR)
    items, _ = eligible(ledger, FRAMES_DIR)
    scenes = scene_filter.read_scenes()
    social = viewpoint_filter.read_labels()
    videos = {v["video_id"]: v for v in json.loads(VIDEOS.read_text(encoding="utf-8"))}

    rows, tally = [], Counter()
    for it in items:
        sid = it["item_id"]
        vid, k = it["video_id"], int(sid.rsplit("shot", 1)[1])
        lab = social.get(sid)
        ans = None if lab is None else lab.get("social")
        scene = scenes.get(sid)
        tally[f"{scene or 'unlabelled'}|{'unlabelled' if lab is None else {True: 'yes', False: 'no', None: 'no_answer'}[ans]}"] += 1
        if not (ans is True and scene == "direct"):
            continue
        shot = ledger[vid]["shots"][k - 1]
        start, end = float(shot["start"]), float(shot["end"])
        w, h = ledger[vid].get("width"), ledger[vid].get("height")
        v = videos.get(vid, {})
        rows.append({
            "shot_id": sid, "video_id": vid, "shot": k,
            "start_s": start, "end_s": end, "duration_s": round(end - start, 2),
            "frame_times_s": [f["t"] for f in it["frames"]],
            "source_url": f"https://www.youtube.com/watch?v={vid}&t={int(start)}s",
            "embed_url": f"https://www.youtube-nocookie.com/embed/{vid}?start={int(start)}&end={math.ceil(end)}",
            "published_utc": v.get("published_utc"),
            "orientation": None if not (w and h) else ("vertical" if h > w else "landscape"),
            "flood": True, "scene": scene, "social": True,
            "in_ny": v.get("in_ny"), "in_nyc": v.get("in_nyc"),
            "social_prompt_id": lab.get("prompt_id"), "model": lab.get("model"), "labelled_at": lab.get("at"),
        })
    rows.sort(key=lambda r: (r["published_utc"] or "", r["video_id"], -r["shot"]), reverse=True)
    rows = [{k: r[k] for k in SHOT_FIELDS} for r in rows]

    def tri(key):
        c = Counter(r[key] for r in rows)
        return {"true": c[True], "false": c[False], "unknown": c[None]}

    labelled = sum(v for k, v in tally.items() if not k.endswith("|unlabelled"))
    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_file": str(OUTPUT.relative_to(PROJECT)),
        "note": NOTE,
        "rule": "flood shot AND not AI AND scene == direct AND social-view answer == yes",
        "social_prompt_id": viewpoint_filter.prompt_id(),
        "social_prompt": viewpoint_filter.PROMPT,
        "flood_shots": len(items),
        "flood_shots_social_labelled": labelled,
        "flood_shots_not_yet_labelled": len(items) - labelled,
        "shots": len(rows),
        "videos": len({r["video_id"] for r in rows}),
        "hours": round(sum(r["duration_s"] for r in rows) / 3600, 2),
        "orientation": dict(Counter(r["orientation"] or "unknown" for r in rows).most_common()),
        "in_ny": tri("in_ny"),
        "in_nyc": tri("in_nyc"),
        "flood_shots_by_scene_x_social": dict(tally.most_common()),
        "by_year": dict(sorted(Counter((r["published_utc"] or "unknown")[:4] for r in rows).items())),
    }
    return rows, meta


def export() -> dict:
    rows, meta = build()
    _write_json(OUTPUT, rows)
    _write_json(META, meta)
    return meta


def main() -> int:
    meta = export()
    print(json.dumps({k: meta[k] for k in ("shots", "videos", "hours", "flood_shots",
                                          "flood_shots_not_yet_labelled", "orientation")}, indent=1))
    print(f"wrote {OUTPUT.relative_to(PROJECT)} and {META.relative_to(PROJECT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
