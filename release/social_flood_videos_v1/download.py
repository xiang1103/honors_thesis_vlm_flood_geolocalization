#!/usr/bin/env python3
"""Download the videos of this dataset from YouTube, and optionally cut its shots and frames.

    pip install yt-dlp                  # plus ffmpeg on your PATH
    python download.py --limit 3        # try it on three videos
    python download.py                  # every video   -> data/videos/<video_id>.mp4
    python download.py --ny             # New York videos only (--nyc: New York City; --gps: uploader GPS)
    python download.py --clips          # + every shot  -> data/clips/<video_id>_shotNNN.mp4
    python download.py --frames         # + its 3 frames -> data/frames/<video_id>_shotNNN_<t>s.jpg
    python download.py --clips --frames --delete-videos   # keep only clips and frames

Re-running skips whatever is already on disk, so an interrupted run just
continues. Videos that cannot be fetched (deleted, private, blocked in your
region) are listed in <out>/failed.txt and the run goes on.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run_ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def fetch(video_id: str, url: str, out: Path) -> Path:
    import yt_dlp

    path = out / f"{video_id}.mp4"
    if path.exists():
        return path
    opts = {
        "format": "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
        "merge_output_format": "mp4",
        "outtmpl": str(out / "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    if not path.exists():
        raise RuntimeError("yt-dlp finished but no .mp4 was written")
    return path


def main() -> int:
    ap = argparse.ArgumentParser(description="Download this dataset's videos (and shots / frames).")
    ap.add_argument("--index", type=Path, default=HERE / "videos.json", help="the dataset file (default: videos.json)")
    ap.add_argument("--out", type=Path, default=Path("data"), help="output folder (default: ./data)")
    ap.add_argument("--ny", action="store_true", help="only videos with in_ny == true")
    ap.add_argument("--nyc", action="store_true", help="only videos with in_nyc == true")
    ap.add_argument("--gps", action="store_true", help="only videos with uploader lat/lon")
    ap.add_argument("--clips", action="store_true", help="cut every shot into its own clip")
    ap.add_argument("--frames", action="store_true", help="save each shot's frames at frame_times_s")
    ap.add_argument("--delete-videos", action="store_true", help="delete each full video once its clips/frames are cut")
    ap.add_argument("--limit", type=int, help="stop after this many videos")
    args = ap.parse_args()

    try:
        import yt_dlp  # noqa: F401
    except ImportError:
        sys.exit("yt-dlp is missing: pip install yt-dlp")
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg is missing: install it and make sure it is on your PATH")
    if args.delete_videos and not (args.clips or args.frames):
        sys.exit("--delete-videos only makes sense with --clips or --frames")

    videos = json.loads(args.index.read_text(encoding="utf-8"))
    if args.ny:
        videos = [v for v in videos if v["in_ny"] is True]
    if args.nyc:
        videos = [v for v in videos if v["in_nyc"] is True]
    if args.gps:
        videos = [v for v in videos if v["lat"] is not None]
    videos = videos[: args.limit]

    dirs = {k: args.out / k for k in ("videos", "clips", "frames")}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    failed = []
    print(f"{len(videos)} videos -> {args.out}/")

    for i, v in enumerate(videos, 1):
        vid = v["video_id"]
        try:
            todo = []
            for s in v["shots"]:
                name = s["shot_id"].replace(":", "_")          # ':' is not allowed in Windows file names
                clip = dirs["clips"] / f"{name}.mp4"
                if args.clips and not clip.exists():
                    todo.append(("clip", s, clip))
                for t in s["frame_times_s"]:
                    frame = dirs["frames"] / f"{name}_{t:.3f}s.jpg"
                    if args.frames and not frame.exists():
                        todo.append(("frame", t, frame))
            have_video = (dirs["videos"] / f"{vid}.mp4").exists()
            if args.delete_videos and not todo and not have_video:
                print(f"[{i}/{len(videos)}] {vid} done already")
                continue
            path = fetch(vid, v["url"], dirs["videos"])
            for kind, what, dest in todo:
                if kind == "clip":                            # re-encoded so cuts are frame-accurate
                    run_ffmpeg("-ss", str(what["start_s"]), "-to", str(what["end_s"]), "-i", str(path),
                               "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-c:a", "aac", str(dest))
                else:
                    run_ffmpeg("-ss", str(what), "-i", str(path), "-frames:v", "1", "-q:v", "2", str(dest))
            if args.delete_videos:
                path.unlink()
            print(f"[{i}/{len(videos)}] {vid} ok ({v['shot_count']} shots)")
        except Exception as e:  # keep going: one dead video should not stop the run
            failed.append(vid)
            print(f"[{i}/{len(videos)}] {vid} FAILED: {str(e).splitlines()[0][:150]}")

    if failed:
        (args.out / "failed.txt").write_text("\n".join(failed) + "\n")
        print(f"{len(failed)} failed, listed in {args.out / 'failed.txt'}")
    print(f"done: {len(videos) - len(failed)} of {len(videos)} videos")
    return 0


if __name__ == "__main__":
    sys.exit(main())
