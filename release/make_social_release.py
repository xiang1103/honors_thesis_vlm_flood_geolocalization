#!/usr/bin/env python3
"""Freeze the social-media-view flood shots as a publishable, ids-only release.

    python3 release/make_social_release.py              # writes release/social_flood_videos_v1/
    python3 release/make_social_release.py --version v2

Owner's decisions (2026-12-16): one row per VIDEO, carrying all of its shots;
every video in data/youtube_social_shots.json that is still available (owner,
2026-12-16 follow-up: unavailable ones dropped); the only labels are `in_ny` /
`in_nyc` (true / false / null = unknown) so the set can be searched for New
York; `lat` / `lon` only when the uploader set a location, else null. No
pixels, no titles, descriptions or channel names; no flood / scene / social /
depth labels.

A release is a frozen copy: an existing version directory is never overwritten.
It is built from data/youtube_social_shots.json, which the weekly cron keeps
regenerating -- re-export that first if it should be current.

It writes only videos.json and meta_data.json. The version directory also holds
README.md (counts are per version) and download.py, both written by hand: for a
new version, copy them from the last one and update the README's numbers.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
SHOTS = PROJECT / "data" / "youtube_social_shots.json"
VIDEOS = PROJECT / "data" / "youtube_videos.json"
FIELDS = ("video_id", "url", "published_utc", "in_ny", "in_nyc", "lat", "lon", "shot_count", "shots")


def write_json(path: Path, obj) -> None:
    tmp = path.with_name(path.name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def build(shots: list[dict], master: dict[str, dict]) -> list[dict]:
    videos: dict[str, dict] = {}
    for s in shots:
        m = master[s["video_id"]]
        if not m["available"]:
            continue
        v = videos.setdefault(s["video_id"], {
            "video_id": s["video_id"],
            "url": f"https://www.youtube.com/watch?v={s['video_id']}",
            "published_utc": s["published_utc"],
            "in_ny": m["in_ny"],
            "in_nyc": m["in_nyc"],
            "lat": m["lat"],
            "lon": m["lon"],
            "shots": [],
        })
        v["shots"].append({
            "shot_id": s["shot_id"],
            "start_s": s["start_s"],
            "end_s": s["end_s"],
            "frame_times_s": s["frame_times_s"],
        })
    for v in videos.values():
        v["shots"].sort(key=lambda x: x["start_s"])
        v["shot_count"] = len(v["shots"])
    out = sorted(videos.values(), key=lambda v: (v["published_utc"] or "", v["video_id"]), reverse=True)
    return [{k: v[k] for k in FIELDS} for v in out]


def tri(videos: list[dict], key: str) -> dict:
    return {"true": sum(v[key] is True for v in videos),
            "false": sum(v[key] is False for v in videos),
            "unknown": sum(v[key] is None for v in videos)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--version", default="v1")
    args = ap.parse_args()

    out_dir = PROJECT / "release" / f"social_flood_videos_{args.version}"
    if out_dir.exists():
        sys.exit(f"{out_dir.relative_to(PROJECT)} exists; a release is frozen -- pick a new --version")

    master = {v["video_id"]: v for v in json.loads(VIDEOS.read_text(encoding="utf-8"))}
    videos = build(json.loads(SHOTS.read_text(encoding="utf-8")), master)
    shots = [s for v in videos for s in v["shots"]]
    meta = {
        "version": args.version,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "built_from": str(SHOTS.relative_to(PROJECT)),
        "videos": len(videos),
        "shots": len(shots),
        "hours": round(sum(s["end_s"] - s["start_s"] for s in shots) / 3600, 2),
        "in_ny": tri(videos, "in_ny"),
        "in_nyc": tri(videos, "in_nyc"),
        "with_gps": sum(v["lat"] is not None for v in videos),
        "published_years": [videos[-1]["published_utc"][:4], videos[0]["published_utc"][:4]],
    }
    out_dir.mkdir(parents=True)
    write_json(out_dir / "videos.json", videos)
    write_json(out_dir / "meta_data.json", meta)
    print(json.dumps(meta, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
