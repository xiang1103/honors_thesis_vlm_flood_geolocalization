#!/usr/bin/env python3
"""Re-extract the pilot's frames at the video's own resolution (up to 720p).

The shot scan keeps only 320-px frames, and resolution is the main limit on
routes B/V (docs/water_depth_segmentation.md). This downloads each pilot video
once (youtube_download.downloaded: a temporary file, deleted when done -- the
root CLAUDE.md's transient-bytes rule), grabs the SAME timestamps the scan
used (from the scan ledger), and saves them as JPEG, experiment only:

  scrape_data/experiments/flood_depth/geometry/native/<video>/shotNNN_<j>.jpg
  scrape_data/experiments/flood_depth/geometry/native/frames.jsonl   one line per video (resume)

Native frames are the default since 2026-11-14 (geometry_depth.DEFAULT_FRAMES), so
the usual steps read them; GEO_FRAMES=scan runs the same steps on the 320-px
scan frames (own config; report_scan.html, summary_scan.json):

    python3 flood_depth_experiments/depth_detection/native_frames.py
    python3 flood_depth_experiments/depth_detection/geometry_depth.py         # then object_sizes.py, --summary, make_report.py

Exits 3 if YouTube blocks downloads (as scan_shots.py does); re-run later, it resumes. A helper that
fails (the PO-token provider timing out) is retried per video, 3 times a minute apart; then exit 4, the
video left pending.
"""
from __future__ import annotations

import json
import random
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from geometry_depth import FRAMES_PER_SHOT, LEDGER_DIR, OUT_DIR, choose_shots, read_ledger  # noqa: E402
from youtube_download import DownloadError, NeedsCookies, downloaded  # noqa: E402

GAP_S = 10.0              # mean pause between downloads, as the scan
EXIT_BLOCKED = 3
EXIT_TRANSIENT = 4        # a helper kept failing (e.g. the PO-token provider timing out); the video is left
                          # pending, not recorded, so a re-run tries it again
TRANSIENT_TRIES = 3       # per video, TRANSIENT_WAIT_S apart
TRANSIENT_WAIT_S = 60


def main() -> int:
    import cv2
    out = OUT_DIR / "native"
    out.mkdir(parents=True, exist_ok=True)
    log = out / "frames.jsonl"
    done = {json.loads(l)["video_id"] for l in log.read_text().splitlines() if l.strip()} if log.exists() else set()
    ledger = read_ledger(LEDGER_DIR)
    by_video: dict[str, list[dict]] = {}
    for s in choose_shots(0, 0):
        by_video.setdefault(s["video_id"], []).append(s)
    todo = [v for v in by_video if v not in done]
    print(f"native_frames: {len(todo)} of {len(by_video)} videos to do", flush=True)
    last = 0.0
    with log.open("a", encoding="utf-8") as fh:
        for n, vid in enumerate(todo, 1):
            wait = GAP_S * random.uniform(0.5, 1.5) - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
            last = time.monotonic()
            for attempt in range(1, TRANSIENT_TRIES + 1):
                try:
                    row = grab(vid, by_video[vid], ledger, out, cv2)
                    break
                except NeedsCookies as exc:
                    print(f"  {vid}: blocked ({exc}); stopping, re-run later", flush=True)
                    return EXIT_BLOCKED
                except DownloadError as exc:
                    if "HTTP Error 403" in str(exc):
                        print(f"  {vid}: 403 ({exc}); stopping, re-run later", flush=True)
                        return EXIT_BLOCKED
                    row = {"video_id": vid, "error": f"{type(exc).__name__}: {exc}"}   # gone / private: not retried
                    break
                except Exception as exc:  # noqa: BLE001 -- e.g. subprocess.TimeoutExpired from the PO-token helper
                    print(f"  {vid}: {type(exc).__name__} (try {attempt}/{TRANSIENT_TRIES}): {str(exc)[:200]}",
                          flush=True)
                    if attempt == TRANSIENT_TRIES:
                        return EXIT_TRANSIENT
                    time.sleep(TRANSIENT_WAIT_S)
            row["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            print(f"[{n}/{len(todo)}] {vid}: {row.get('width')}x{row.get('height')} "
                  f"{row.get('frames_saved', row.get('error'))}", flush=True)
    return 0


def grab(vid: str, shots: list[dict], ledger: dict, out: Path, cv2) -> dict:
    """Download one video (temporary file), save its shots' frames at the scan's times -> log row."""
    row = {"video_id": vid}
    with downloaded(vid) as video:
        row.update(width=video.width, height=video.height, format_id=video.format_id)
        cap = cv2.VideoCapture(str(video.path))
        saved = 0
        for s in shots:
            times = [f["t"] for f in ledger[vid]["shots"][s["shot"] - 1]["frames"]]
            assert len(times) == FRAMES_PER_SHOT
            for j, t in enumerate(times):
                cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
                ok, bgr = cap.read()
                if ok:
                    dest = out / vid / f"shot{s['shot']:03d}_{j}.jpg"
                    dest.parent.mkdir(exist_ok=True)
                    tmp = dest.with_suffix(".tmp.jpg")
                    cv2.imwrite(str(tmp), bgr, [cv2.IMWRITE_JPEG_QUALITY, 92])
                    tmp.replace(dest)
                    saved += 1
        cap.release()
        row["frames_saved"] = saved
    return row


if __name__ == "__main__":
    sys.exit(main())
