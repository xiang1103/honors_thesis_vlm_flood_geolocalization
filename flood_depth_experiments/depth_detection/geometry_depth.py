#!/usr/bin/env python3
"""Water depth from geometry + segmentation -- the 50-shot pilot.

Overview: depth_detection/CLAUDE.md (read it first). Per
frame:

  1. MoGe-2 (Ruicheng/moge-2-vitl-normal): a metric 3D point and a surface
     normal per pixel, camera at the origin (OpenCV axes: x right, y down).
  2. segment.py (SAM 3): water / dry ground / objects / wheels masks.
  3. Ground plane: RANSAC on dry-ground points whose normals face up.
  4. Gravity: the direction perpendicular to vertical surfaces (walls, car
     sides); falls back to the plane's normal, then to the camera's -y.
  5. Waterline, found in 2D and looked up in 3D, never from water pixels:
       contact = object pixels (masks eroded 1 px, i.e. sampled just off the
                 edge) with water within 3 px BELOW them, on a vertical surface;
       shore   = dry-ground pixels (eroded) within 3 px of water.
     Water is level, so every waterline point should sit at one height along
     gravity: the water level is their robust median, the IQR is its spread.
  6. Route A (plane): depth = water level minus the extended ground plane,
     at the contacts (evidence) and over the water region (rays through the
     water pixels meet the level water surface; the plane is below).
  7. Route B (known size), per object standing in the water, independent of
     route A (no ground plane, no frame-wide level): every SAM 3 instance
     whose phrase can be a reference (reference_sizes.json) and whose mask
     has water just below it; its own waterline is where the mask meets that
     water; visible height = top of the mask to that waterline, in pixels x
     distance / focal length (MoGe's). Stored per object, no size assumed.
     object_sizes.py then asks the local VLM about each object, twice and
     separately: which table entry it is (route B: depth = the table's
     height - visible) and, without the table, how high its top is (route V:
     depth = the VLM's height - visible). A frame's answer per route is the
     median over its usable objects.

All routes are computed for every frame and stored side by side; neither
overrides the other. Every number is stored, abstaining or not;
`abstain_reason(s, route)` decides from the stored numbers, so thresholds
can be changed and `--summary` re-run without a GPU.

Shots: random eligible flood shots (sample_items.eligible: flood, not
ai_video, 3 frames on disk), one per video, fixed seed -- an honest coverage
number, not hand-picked scenes. The list is written once (shots.jsonl) and
reused, so reruns and resumes measure the same shots.

Output (experiment only, nothing in data/):
  scrape_data/experiments/flood_depth/geometry/
    shots.jsonl     the chosen shots
    frames.jsonl    one line per (shot, frame, config), appended + flushed; resume key
    overlays/<video>_shotNNN_<j>.jpg   one per frame: masks, route A waterline, route B objects (numbered)
    frames/<video>_shotNNN_<j>.jpg     the original frame, unmasked (copied, for the report)
    object_labels.jsonl                object_sizes.py's VLM answers per object (routes B and V)
    summary.json    per route: coverage, within-shot spread vs the VLM's C1, agreement with C4/C5

    python3 flood_depth_experiments/depth_detection/geometry_depth.py                # 50 shots, freest GPU
    python3 flood_depth_experiments/depth_detection/geometry_depth.py --limit 2      # smoke test
    python3 flood_depth_experiments/depth_detection/geometry_depth.py --summary      # re-score, no GPU

Segmentation is SAM 3 only (owner, 2026-11-04). Rows from the earlier
Grounding DINO + SAM 2 and SAM 3 runs stay in frames.jsonl under their own
config ids; summary and report read the current config only.

Scene filter: shots that scene_split/scene_filter.py labels as studio, screen,
picture-in-picture, through-glass or graphic are left out of the run and the
summary (MoGe's scale breaks on them). Their stored rows are kept; --scene all
puts them back.
"""
from __future__ import annotations

import os

for _var in ("OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS"):
    os.environ.setdefault(_var, "4")

import argparse
import hashlib
import json
import re
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(PROJECT / "flood_depth_experiments" / "flood_depth"))
sys.path.insert(0, str(PROJECT / "flood_depth_experiments" / "scene_split"))
sys.path.insert(0, str(PROJECT / "verification"))
sys.path.insert(0, str(PROJECT / "scraping" / "video_scraping"))
sys.path.insert(0, str(PROJECT / "scraping" / "api_based_scraping"))

from levels import midpoint_cm  # noqa: E402
from sample_items import FRAMES_DIR, FRAMES_PER_SHOT, OUT_DIR as DEPTH_DIR, eligible, select  # noqa: E402
from scan_shots import LEDGER_DIR, read_ledger  # noqa: E402
from scene_filter import skip_ids  # noqa: E402
from segment import segmenter_id  # noqa: E402

REF_TABLE_PATH = HERE / "reference_sizes.json"
REF_TABLE = json.loads(REF_TABLE_PATH.read_text(encoding="utf-8"))
REF_ENTRIES = {e["id"]: e for e in REF_TABLE["entries"]}
REF_PHRASES = sorted({p for e in REF_TABLE["entries"] for p in e["phrases"]})

#: which shot set: "testset" (default; the 400-shot depth test-set shortlist,
#: flood_depth/depth_test_shortlist.py, geometry_testset/) or "pilot" (50 random shots, geometry/;
#: its outputs were deleted 2026-12-21); env GEO_SET, every script reads it
SHOT_SETS = {"pilot": "geometry", "testset": "geometry_testset"}
SHOT_SET = os.environ.get("GEO_SET", "testset")
OUT_DIR = DEPTH_DIR / SHOT_SETS[SHOT_SET]
TESTSET_SHORTLIST = DEPTH_DIR / "depth_test" / "shortlist.json"
VLM_DIR = DEPTH_DIR / "full_5cm"
MOGE_ID = "Ruicheng/moge-2-vitl-normal"
MOGE_REVISION = "cb0e8bbd6b1e243589717c78e750b1ba4c093acf"   # the weights every run used; the repo's
                                      # main dropped model.pt (404 on 2026-12-16), so pin the commit
#: Second depth model for routes B/V (owner, 2026-11-18: "use both"). Same masks, same
#: objects, same VLM labels; only distance and focal length come from it -> routes BU / VU.
#: Route A (plane, needs normals) stays MoGe-2 only. Dry calibration: docs, "Other depth models".
DEPTH2_ID = "lpiccinelli/unidepth-v2-vitl14"

UP0 = np.array([0.0, -1.0, 0.0])      # camera "up" (OpenCV y points down)
GROUND_NORMAL_MAX_DEG = 40            # ground pixels: normal within this of UP0
PLANE_MAX_TILT_DEG = 40               # a fitted plane tilted more than this is not ground
SLOPE_MAX_DEG = 15                    # walls-gravity vs plane normal: more = distrust walls
RANSAC_ITERS = 300
WATERLINE_PX = 3                      # how close to the water a waterline pixel must be
VERTICAL_MAX_COS = 0.5                # contact surface: |normal . gravity| below this
MAX_RANGE_M = 60.0                    # ignore points farther than this

# Abstain rules (applied to stored numbers; see abstain_reason)
MIN_GROUND_PX = 300
MAX_PLANE_RESID_CM = 5.0
MIN_CONTACT_PX = 8
MIN_SHORE_PX = 15
MAX_LEVEL_IQR_CM = 20.0
MIN_DEPTH_CM = -5.0
MAX_DEPTH_CM = 300.0
MIN_OBJ_PX = 20                       # routes B/V: object mask pixels
MIN_OBJ_WATER_PX = 3                  # routes B/V: mask columns whose bottom has water within SEAM_PX
SEAM_PX = 6                           # routes B/V: SAM leaves a 3-6 px seam between object and water
                                      # (the waterline itself, splash, shadow); 2026-11-10, measured:
                                      # 3 px -> 60 frames with an object in water, 6 px -> 75
# Waterline from the image (2026-12-02): SAM 3 leaves a 3-6 px seam between an object's mask and
# the water, and the mid-seam line is a guess. Per mask column, the row where the colour changes
# most sharply (CIE Lab, averaged over 3 columns), searched from EDGE_ABOVE_PX above the mask's
# bottom to EDGE_BELOW_PX below the first water row; the FIRST strong peak from the top (calm
# water mirrors the object below the real line). A straight line is fitted over the columns,
# columns off it by > EDGE_FIT_PX dropped; the object's line = median over ALL its seam columns of
# the edge row (clear columns) or the mid-seam row (the rest); too few clear columns -> mid-seam.
# Both lines are stored; WATERLINE (env GEO_WATERLINE) picks which one the routes read.
EDGE_ABOVE_PX = 3
EDGE_BELOW_PX = 2
EDGE_MIN_LAB = 8.0                    # a column's edge: colour change >= this (delta E, Lab)
EDGE_STRONG = 0.5                     # first local peak >= this share of the column's strongest
EDGE_FIT_PX = 2.0
WATERLINES = ("mid", "edge")
WATERLINE = os.environ.get("GEO_WATERLINE", "mid")
MAX_OBJECTS = 10                      # routes B/V: per frame, highest SAM 3 score first
DEDUP_IOU = 0.6                       # two phrases' masks overlapping more = one object
MAX_VLM_SIZE_CM = 1000.0              # route V: a VLM size above this (or <= 0) is not an answer
# Frame answer, weighted (owner, 2026-12-02): each object's depth carries a +- range (err_cm) =
# half its table entry's size range (+ ruler error for R) + half the waterline seam in cm; the
# frame weighs objects by 1 / err^2, so a cone (+-2 cm) counts far more than a car (+-5) or a
# hydrant (+-17). Centre = weighted median; an object is an outlier when it is more than
# MAX_REF_SPREAD_CM / 2 from it AND farther than its own err; the frame abstains (objects_disagree) when the kept
# objects hold half the weight or less; answer = weighted mean of the kept, +- 1 / sqrt(sum w).
# Route V / VU sizes are the VLM's own, with no range: those frames keep the plain median.
# GEO_COMBINE=median brings back the plain median everywhere.
COMBINE = os.environ.get("GEO_COMBINE", "weighted")
MIN_ERR_CM = 2.0                      # floor on an object's err (no object is exact)
MAX_REF_SPREAD_CM = 25.0              # routes B/V: objects kept within +-half of this of the median;
                                      # the rest are dropped as outliers if a majority is kept
ROUTES = ("A", "B", "V", "BU", "VU", "R", "BS")  # A plane, B table sizes, V VLM sizes; BU / VU = B / V on
                                      # UniDepth v2; R = B with the scale from a plate on the object (below);
                                      # BS = B with MoGe's scale fixed by a plate / stop sign anywhere in the frame
# Route BS, the single scale fix (2026-12-02): MoGe's distances can all be off by one factor
# (the pilot's plates: x0.95 to x5.5). A licence plate or stop sign of known size ANYWHERE in the
# frame measures that factor -- true size / (its px x MoGe's distance AT the part / focal) -- and
# every object's visible height is multiplied by it; the object's size is still B's table entry.
# It assumes MoGe's error is the same at every object ("shape" right); `scale_check` tests that
# on frames with two rulers (one predicts the other's size). Rulers are stored per frame at GPU
# time (`frame_rulers`, with MoGe's distance at the part); the checks below are read-time.
SCALE_MIN_PX = 15                     # plate width / stop-sign face height, px (1 px = <= 7%)
SCALE_MIN_PLATE_SCORE = 0.6           # SAM 3 score for a plate to set a frame's scale
SCALE_MAX_RULER_RATIO = 1.5           # a frame whose rulers' fixes differ by more than this abstains
                                      # (rulers_disagree): one is not a plate / sign, or MoGe's shape is off.
                                      # Pilot pairs: real plates 1.14x, 1.21x apart; a blurry car read as a plate
                                      # 1.99x (caught). NOT caught: a split-screen's two red blobs read as plates
                                      # agree with each other (x5.9, x7.1) -- the scene filter's job
# Route R (2026-12-02): "size - visible height" like B, but cm per pixel comes from a part of
# the SAME object whose real size is fixed (a licence plate, a tyre), not from MoGe's distance /
# focal. Part and object are at the same distance, so the depth model's scale error cancels.
# Parts are linked to their object by POSITION (their mask inside the object's), never by the
# VLM; the object's own size is still the VLM's table pick, as in B. At GPU time route_b stores
# every candidate part on its best parent (`parts`); the checks below are applied at read time.
RULER_TYRES = False                   # owner, 2026-12-02: plates only. Tyres vary in size and are often
                                      # seen at an angle (doc, "Route R"); True brings back tyre rulers
                                      # and tyres measuring themselves
RULER_MIN_MASK_PX = 12                # stored: part mask pixels
RULER_STORE_BOX = 0.8                 # stored: share of the part inside the parent's box
RULER_MIN_INSIDE = 0.5                # used: share of the part's mask inside the parent's MASK
RULER_MIN_PX = 8                      # used: plate width / tyre widest row in px
PLATES = {"us": (30.5, (1.2, 3.5)), "eu": (52.0, (3.5, 6.0))}   # width cm, width/height px range
# Stop signs (2026-12-02): a stop sign measures its own post. The face is 30 in (76.2 cm) across
# flats on conventional roads (MUTCD R1-1; 36 in on multi-lane roads), and its bottom is at least
# 7 ft (213.4 cm) above the near edge of the road in business / residential areas (MUTCD
# 2A.18). The face's HEIGHT gives cm per px (turning the sign shrinks its width, not its height);
# the post is the SAM 3 "pole" mask right under the sign; the waterline is where water starts
# under the post. depth = mount height - (waterline row - sign bottom row) x cm per px.
STOP_FACE_CM = 76.2
STOP_MOUNT_CM = (213.4, 213.4, 243.8)  # (used, min, max): 7 ft minimum; often a little higher
STOP_MIN_SCORE = 0.8                  # used: below this SAM 3's "stop signs" were red lights, graphics
STOP_SHAPE = (0.4, 1.25)              # used: face width / height (turned signs are narrower)
STOP_POST_GAP_PX = 4                  # stored: pole pixels must start within this below the sign
#: tyre entry per vehicle entry: the tyre a vehicle part is measured against
TYRE_FOR = {"car_sedan": "tyre_car", "car_suv_small": "tyre_suv", "car_suv_large": "tyre_suv",
            "pickup_full": "tyre_suv", "pickup_mid": "tyre_suv", "minivan": "tyre_suv",
            "van_full": "tyre_suv", "box_truck": "tyre_heavy", "bus_transit": "tyre_heavy",
            "bus_school": "tyre_heavy"}
WHEEL_MAX_OVAL = 1.2                  # tyre with its top visible: (hub - top) / half its widest row;
                                      # more = seen at an angle, its width shrunk
WHEEL_MAX_TALL = 1.0                  # any tyre: visible height / widest row; a round tyre's visible
                                      # part is never taller than its diameter (front / back views are)

# People (2026-11-14): a person's height varies too much for "size - visible", but WHERE on
# the body the water reaches does not: ViTPose keypoints above the water give the body's
# rows; fitting row against the fraction of stature each keypoint sits at (standing adult,
# Drillis & Contini 1966) and reading off the waterline row gives the fraction of the body
# under water, depth = fraction x stature. The stature's spread then scales with the depth
# (+-12% of depth for 150-190 cm) instead of being +-20 cm on every answer, and MoGe's
# scale is not used at all.
POSE_ID = "usyd-community/vitpose-plus-base"
POSE_FRACTION = {0: 0.90, 5: 0.818, 6: 0.818, 11: 0.52, 12: 0.52, 13: 0.285, 14: 0.285,
                 15: 0.039, 16: 0.039}       # COCO keypoint -> height above the feet / stature
POSE_MIN_SCORE = 0.5                  # keypoints below this are not used
POSE_MIN_BOX_PX = 25                  # person box height; smaller people give noise keypoints
POSE_MIN_SPAN = 0.18                  # the landmarks used must span this much of the body
                                      # (head top + shoulders = 0.18: chest-deep people)
POSE_MAX_TILT_DEG = 30                # shoulder-to-hip line within this of vertical (standing)
# Wheels (2026-11-14): a tyre whose top is hidden by the wheel arch still shows its widest
# row, the hub's height; the hub is half the tyre's diameter above the ground, so
# depth = diameter / 2 - (waterline - hub row) x cm per px. Read from the mask's per-row width.
WHEEL_ENTRIES = ("tyre_car", "tyre_suv", "tyre_heavy", "wheel_bicycle")
WHEEL_MIN_ROWS = 2                    # widest row at least this far below the visible top
                                      # and above the waterline
WHEEL_NARROW = 0.9                    # top and bottom rows at most this share of the widest
FRAME_SOURCES = ("scan", "native", "slices")   # 320-px scan frames; native_frames.py's re-extracted
                                      # frames (the scan's 3 times); slice_frames.py's (one per ~1 s
                                      # slice, picked by SAM 3 for objects in water; 3-8 per shot)


DEFAULT_FRAMES = "native"             # owner, 2026-11-14 (was "scan" until then)
FRAME_SOURCE = os.environ.get("GEO_FRAMES", DEFAULT_FRAMES)   # which frames readers and runs use


def out_name(stem: str, ext: str) -> str:
    """summary / report file name: plain for the default frames and waterline, else suffixed
    (report_scan.html, report_edge.html)."""
    if FRAME_SOURCE != DEFAULT_FRAMES:
        stem += f"_{FRAME_SOURCE}"
    if WATERLINE != "mid":
        stem += f"_{WATERLINE}"
    return f"{stem}.{ext}"


def config_id(frames: str | None = None) -> str:
    frames = frames or FRAME_SOURCE
    parts = [MOGE_ID, segmenter_id(), GROUND_NORMAL_MAX_DEG, PLANE_MAX_TILT_DEG,
             SLOPE_MAX_DEG, RANSAC_ITERS, WATERLINE_PX, VERTICAL_MAX_COS,
             MAX_RANGE_M, "route-b-objects-seam", REF_PHRASES, MIN_OBJ_PX, MIN_OBJ_WATER_PX, SEAM_PX,
             MAX_OBJECTS, DEDUP_IOU, "pose+widths", POSE_ID, "depth2", DEPTH2_ID,
             "parts", RULER_MIN_MASK_PX, RULER_STORE_BOX, "stop", STOP_POST_GAP_PX, "frame-rulers",
             "edge-waterline-per-column", EDGE_ABOVE_PX, EDGE_BELOW_PX, EDGE_MIN_LAB, EDGE_STRONG, EDGE_FIT_PX]
    if frames != "scan":
        parts.append(f"frames:{frames}")
    if frames == "slices":                  # which frames were picked is part of the config
        from slice_frames import selection_id
        parts.append(selection_id())
    return "geo:" + hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:8]


def img_dir(kind: str) -> str:
    """Folder under OUT_DIR for 'frames' / 'overlays' / 'crops' of FRAME_SOURCE."""
    return kind if FRAME_SOURCE == "scan" else f"{kind}_{FRAME_SOURCE}"


_SLICE_FILES: dict[str, list[str]] | None = None


def slice_files() -> dict[str, list[str]]:
    """shot id -> file names of the frames slice_frames.py kept under the CURRENT selection
    settings (its selection.jsonl; latest row per shot). Rows before 2026-12-03 carry no
    `file` and were JPEG."""
    global _SLICE_FILES
    if _SLICE_FILES is None:
        from slice_frames import selection_id
        sel = selection_id()
        _SLICE_FILES = {}
        path = OUT_DIR / "slices" / "selection.jsonl"
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue                     # a killed run's last line
                if row.get("frames") and row.get("config") == sel:
                    num = row["id"].split(":")[1]
                    _SLICE_FILES[row["id"]] = [f.get("file") or f"{num}_{f['j']}.jpg" for f in row["frames"]]
    return _SLICE_FILES


def frame_paths(shot: dict) -> list[str]:
    """The shot's frames (project-relative) for FRAME_SOURCE. 'slices' varies per shot
    (3-8), and is [] for a shot slice_frames.py has not done."""
    if FRAME_SOURCE == "scan":
        return shot["frames"]
    vid, num = shot["id"].split(":")
    if FRAME_SOURCE == "slices":
        return [str((OUT_DIR / "slices" / vid / f).relative_to(PROJECT))
                for f in slice_files().get(shot["id"], [])]
    return [str((OUT_DIR / FRAME_SOURCE / vid / f"{num}_{j}.jpg").relative_to(PROJECT))
            for j in range(len(shot["frames"]))]


# --------------------------------------------------------------------------
# geometry, pure numpy
# --------------------------------------------------------------------------

def _shift_down_any(mask: np.ndarray, k: int) -> np.ndarray:
    """True where `mask` holds at any of the k pixels directly BELOW."""
    out = np.zeros_like(mask)
    for i in range(1, k + 1):
        out[:-i] |= mask[i:]
    return out


def _erode(mask: np.ndarray, px: int = 1) -> np.ndarray:
    import cv2
    return cv2.erode(mask.astype(np.uint8), np.ones((2 * px + 1, 2 * px + 1), np.uint8)).astype(bool)


def _dilate(mask: np.ndarray, px: int) -> np.ndarray:
    import cv2
    return cv2.dilate(mask.astype(np.uint8), np.ones((2 * px + 1, 2 * px + 1), np.uint8)).astype(bool)


def fit_ground_plane(pts: np.ndarray, nrm: np.ndarray, rng: np.random.Generator):
    """RANSAC plane through dry-ground points -> (normal (up), d, inlier frac, residual cm)
    with normal . x = d on the plane, or None."""
    up_ok = np.abs(nrm @ UP0) > np.cos(np.radians(GROUND_NORMAL_MAX_DEG))
    pts = pts[up_ok]
    if len(pts) < MIN_GROUND_PX:
        return None
    if len(pts) > 6000:
        pts = pts[rng.choice(len(pts), 6000, replace=False)]
    thr = np.maximum(0.02, 0.015 * pts[:, 2])          # noise grows with distance
    best, best_n = None, 0
    cos_tilt = np.cos(np.radians(PLANE_MAX_TILT_DEG))
    for _ in range(RANSAC_ITERS):
        a, b, c = pts[rng.choice(len(pts), 3, replace=False)]
        n = np.cross(b - a, c - a)
        norm = np.linalg.norm(n)
        if norm < 1e-9:
            continue
        n /= norm
        if n @ UP0 < 0:
            n = -n
        if n @ UP0 < cos_tilt:
            continue
        inl = np.abs(pts @ n - n @ a) < thr
        if inl.sum() > best_n:
            best, best_n = inl, int(inl.sum())
    if best is None or best_n < MIN_GROUND_PX // 2:
        return None
    q = pts[best]
    centre = q.mean(0)
    n = np.linalg.svd(q - centre, full_matrices=False)[2][-1]
    if n @ UP0 < 0:
        n = -n
    d = float(n @ centre)
    resid = float(np.median(np.abs(q @ n - d))) * 100
    return n, d, best_n / len(pts), resid


def estimate_gravity(normals: np.ndarray, plane_n: np.ndarray | None) -> tuple[np.ndarray, str]:
    """Gravity 'up' from vertical surfaces (their normals are horizontal, so up
    is the direction they all lack); else the plane's normal; else the camera."""
    ref = plane_n if plane_n is not None else UP0
    vert = normals[np.abs(normals @ ref) < 0.34]          # within ~20 deg of vertical
    if len(vert) >= 500:
        g = np.linalg.eigh(vert.T @ vert)[1][:, 0]       # smallest eigenvalue
        if g @ ref < 0:
            g = -g
        if np.degrees(np.arccos(np.clip(g @ ref, -1, 1))) <= SLOPE_MAX_DEG:
            return g, "walls"
    return (plane_n, "plane") if plane_n is not None else (UP0.copy(), "camera")


def _robust(values: np.ndarray) -> tuple[float, float, np.ndarray]:
    """Median and IQR after dropping points beyond 3 MAD; also the kept mask."""
    med = np.median(values)
    mad = np.median(np.abs(values - med)) * 1.4826 + 1e-3
    keep = np.abs(values - med) <= 3 * mad
    v = values[keep]
    q1, q3 = np.percentile(v, [25, 75])
    return float(np.median(v)), float(q3 - q1), keep


def _pct(v: np.ndarray, q: float) -> float | None:
    return round(float(np.percentile(v, q)) * 100, 1) if len(v) else None


def measure(points: np.ndarray, normals: np.ndarray, valid: np.ndarray, masks, rng,
            fy: float, second=None, rgb: np.ndarray | None = None) -> tuple[dict, dict]:
    """One frame -> (stored numbers, drawing info). Heights are along gravity, metres;
    fy = MoGe's vertical focal length in pixels (route B)."""
    h, w = valid.shape
    valid = valid & (np.linalg.norm(points, axis=-1) < MAX_RANGE_M)
    water = masks.water & valid
    ground = _erode(masks.ground) & valid
    objects = _erode(masks.objects) & valid
    s: dict = {"water_frac": round(float(masks.water.mean()), 3),
               "ground_frac": round(float(masks.ground.mean()), 3),
               "object_frac": round(float(masks.objects.mean()), 3),
               "valid_frac": round(float(valid.mean()), 3),
               "ground_px": int(ground.sum())}
    draw = {"contact": np.zeros((h, w), bool), "shore": np.zeros((h, w), bool),
            "obj_line": np.zeros((h, w), bool), "objects": []}
    route_b(s, draw, points, valid, masks, fy, second, rgb)

    plane = fit_ground_plane(points[ground], normals[ground], rng) if ground.sum() else None
    plane_n = plane_d = None
    if plane:
        plane_n, plane_d, frac, resid = plane
        s.update(plane_inliers=round(frac, 3), plane_resid_cm=round(resid, 2),
                 plane_tilt_deg=round(float(np.degrees(np.arccos(np.clip(plane_n @ UP0, -1, 1)))), 1))
    g, g_basis = estimate_gravity(normals[valid & ~masks.water], plane_n)
    s["gravity"] = g_basis
    if plane_n is not None:
        s["slope_deg"] = round(float(np.degrees(np.arccos(np.clip(g @ plane_n, -1, 1)))), 1)

    vertical = np.abs(normals @ g) < VERTICAL_MAX_COS
    contact = objects & vertical & _shift_down_any(water, WATERLINE_PX)
    shore = ground & _dilate(water, WATERLINE_PX)
    draw.update(contact=contact, shore=shore)
    s.update(n_contact=int(contact.sum()), n_shore=int(shore.sum()))
    height = points @ g                                   # metres along gravity
    hc, hs = height[contact], height[shore]
    if len(hc):
        s["contact_level_m"] = round(float(np.median(hc)), 3)
    if len(hs):
        s["shore_level_m"] = round(float(np.median(hs)), 3)
    if len(hc) and len(hs):
        # water is level: contacts and shore should sit at the same height
        s["level_gap_cm"] = round((float(np.median(hc)) - float(np.median(hs))) * 100, 1)
    line = np.concatenate([hc, hs])
    if len(line) == 0:
        return s, draw
    level, iqr, _ = _robust(line)
    s.update(level_m=round(level, 3), level_iqr_cm=round(iqr * 100, 1))
    if (contact.sum() >= MIN_CONTACT_PX):
        _, iqr_c, _ = _robust(hc)
        s["contact_iqr_cm"] = round(iqr_c * 100, 1)

    if plane_n is not None:
        ng = float(plane_n @ g)

        def depth_at(surface_pts: np.ndarray) -> np.ndarray:
            # ground under a point on the water surface, along gravity
            return (surface_pts @ plane_n - plane_d) / ng

        if len(hc):
            surf = points[contact] + (level - hc)[:, None] * g   # each contact moved onto the level
            dc = depth_at(surf)
            s.update(depth_contact_cm=_pct(dc, 50), depth_contact_p90_cm=_pct(dc, 90))
        # water region: the ray through each water pixel meets the level surface
        rays = points[water]
        gr = rays @ g
        ok = gr < -1e-6
        if level < 0 and ok.any():
            lam = level / gr[ok]
            surf = rays[ok] * lam[:, None]
            near = np.linalg.norm(surf, axis=1) < MAX_RANGE_M
            dw = depth_at(surf[near])
            if len(dw):
                s.update(depth_water_cm=_pct(dw, 50), depth_water_p90_cm=_pct(dw, 90))
        s["camera_height_m"] = round(float(-plane_d / ng), 2)

    return s, draw


def wet_columns(m: np.ndarray, water: np.ndarray) -> tuple[list[float], list[int], np.ndarray, list]:
    """Routes B/V's "in water" test for one object mask: per mask column, its bottom row b
    and the first water row w within SEAM_PX below. The waterline is taken mid-seam,
    (b + w) / 2, and the seam width is kept as uncertainty. Returns (waterline rows,
    seams, the wet bottom pixels, (x, b, w) per column); the object stands in water if >= MIN_OBJ_WATER_PX
    columns qualify. Shared with slice_frames.py, so frames are picked by the same test."""
    h = water.shape[0]
    ys, xs = np.nonzero(m)
    lines, seams, wet, cols = [], [], np.zeros_like(m), []
    for x in np.unique(xs):
        b = int(ys[xs == x].max())
        w = np.nonzero(water[b + 1:min(h, b + 1 + SEAM_PX), x])[0]
        if len(w):
            lines.append(b + (w[0] + 1) / 2)
            seams.append(int(w[0]))
            wet[b, x] = True
            cols.append((int(x), b, int(w[0])))
    return lines, seams, wet, cols


def route_b(s: dict, draw: dict, points: np.ndarray, valid: np.ndarray, masks, fy: float,
            second=None, rgb: np.ndarray | None = None) -> None:
    """Routes B/V, geometry part: every object that can be a reference and stands in
    water -> its visible height (mask top to its own waterline). No size is assumed
    here; the size comes later from the table (B) or the VLM (V).
    second = (points, valid, fy) of the second depth model: the same objects also get
    dist_m_u / cm_per_px_u / visible_cm_u (routes BU / VU)."""
    h = masks.water.shape[0]
    kept, objs = [], []
    lab = None
    if rgb is not None:
        import cv2
        lab = cv2.cvtColor(rgb.astype(np.float32) / 255.0, cv2.COLOR_RGB2LAB)
    draw.setdefault("obj_edge", np.zeros(masks.water.shape, bool))
    for phrase, score, m in sorted(masks.instances, key=lambda x: -x[1]):
        if phrase not in REF_PHRASES:
            continue
        wv = m & valid
        if wv.sum() < MIN_OBJ_PX:
            continue
        ys, xs = np.nonzero(m)
        lines, seams, wet, cols = wet_columns(m, masks.water)
        if len(lines) < MIN_OBJ_WATER_PX:
            continue
        if any((m & k).sum() / (m | k).sum() > DEDUP_IOU for k in kept):
            continue
        kept.append(m)
        top = int(ys.min())
        line = float(np.median(lines))                    # the object's own waterline row
        z = float(np.median(points[wv][:, 2]))
        k = len(objs)
        cm_px = z / fy * 100
        objs.append({"k": k, "phrase": phrase, "score": score,
                     "box": [int(xs.min()), top, int(xs.max()), int(ys.max())],
                     "top_px": top, "line_px": round(line, 1), "visible_px": round(line - top + 1, 1),
                     "seam_px": float(np.median(seams)), "contact_cols": len(lines),
                     "cm_per_px": round(cm_px, 2),
                     "dist_m": round(z, 2), "visible_cm": round((line - top + 1) * cm_px, 1),
                     "top_at_edge": top == 0})
        if second is not None:
            p2, v2, fy2 = second
            m2 = m & v2
            if m2.sum() >= MIN_OBJ_PX:
                z2 = float(np.median(p2[m2][:, 2]))
                objs[-1].update(dist_m_u=round(z2, 2), cm_per_px_u=round(z2 / fy2 * 100, 2),
                                visible_cm_u=round((line - top + 1) * z2 / fy2 * 100, 1))
        if lab is not None:
            e = edge_waterline(lab, cols)
            for x, y in e.pop("_pts", []):
                draw["obj_edge"][min(h - 1, int(y)), x] = True
            vis_e = e["line_edge_px"] - top + 1
            objs[-1].update(e, visible_px_edge=round(vis_e, 1), visible_cm_edge=round(vis_e * cm_px, 1))
            if "visible_cm_u" in objs[-1]:
                objs[-1]["visible_cm_u_edge"] = round(vis_e * objs[-1]["cm_per_px_u"], 1)
        if phrase in ("tire", "wheel"):                   # per-row mask width, top to waterline
            objs[-1]["widths"] = [int(m[y].sum()) for y in range(top, int(line))]
        draw["obj_line"] |= wet
        draw["objects"].append((top, int(round(line)), int(xs.min()), int(xs.max()), k))
        if len(objs) == MAX_OBJECTS:
            break
    attach_parts(objs, kept, masks)
    s["objects_b"] = objs
    s["stop_signs"] = stop_signs(masks)
    s["rulers"] = frame_rulers(masks, points, valid)


def edge_waterline(lab: np.ndarray, cols: list[tuple[int, int, int]]) -> dict:
    """The waterline from the image: cols = [(x, mask bottom row, first water row offset)].
    -> {line_edge_px, edge_ok, edge_cols, edge_fallback_cols, edge_slope, _pts}; when too few
    columns show a clear edge, edge_ok False and line_edge_px = the mid-seam line."""
    h, w, _ = lab.shape
    xs, ys, fall = [], [], 0
    for x, b, wf in cols:
        y0, y1 = max(0, b - EDGE_ABOVE_PX), min(h - 1, b + 1 + wf + EDGE_BELOW_PX)
        strip = lab[y0:y1 + 1, max(0, x - 1):min(w, x + 2)].mean(1)
        d = np.linalg.norm(np.diff(strip, axis=0), axis=1)      # d[i]: rows y0+i -> y0+i+1
        if not len(d) or d.max() < EDGE_MIN_LAB:
            fall += 1
            continue
        thr = max(EDGE_MIN_LAB, EDGE_STRONG * float(d.max()))
        i = next(i for i in range(len(d)) if d[i] >= thr and (i == 0 or d[i] >= d[i - 1])
                 and (i == len(d) - 1 or d[i] >= d[i + 1]))
        xs.append(x)
        ys.append(y0 + i + 0.5)                                  # the boundary between the two rows
    mid = float(np.median([b + (wf + 1) / 2 for _, b, wf in cols]))
    out = {"line_edge_px": round(mid, 1), "edge_ok": False, "edge_cols": 0, "edge_fallback_cols": fall}
    if len(xs) < MIN_OBJ_WATER_PX:
        return out
    xs, ys = np.array(xs, float), np.array(ys)
    keep = np.ones(len(xs), bool)
    for _ in range(2):
        if len(np.unique(xs[keep])) < 2:
            break
        k, c = np.polyfit(xs[keep], ys[keep], 1)
        keep = np.abs(ys - (k * xs + c)) <= EDGE_FIT_PX
        if keep.sum() < MIN_OBJ_WATER_PX:
            return out
    k = np.polyfit(xs[keep], ys[keep], 1)[0] if len(np.unique(xs[keep])) >= 2 else 0.0
    edge_at = dict(zip(xs[keep].astype(int).tolist(), ys[keep].tolist()))
    # per column: the image edge where it is clear and on the line, else the mid-seam row;
    # the same columns and the same median as the mid-seam line, so the two differ only locally
    line = float(np.median([edge_at.get(x, b + (wf + 1) / 2) for x, b, wf in cols]))
    out.update(line_edge_px=round(line, 1), edge_ok=True, edge_cols=int(keep.sum()), edge_slope=round(float(k), 3),
               _pts=list(edge_at.items()))
    return out


def frame_rulers(masks, points: np.ndarray, valid: np.ndarray) -> list[dict]:
    """Route BS, geometry part: every licence plate and stop sign SAM 3 found in the frame, on an
    object or not, with MoGe's distance (z) at the part's own pixels. Checks are read-time."""
    h, w = masks.water.shape
    out, seen = [], []
    for ph, sc, m in sorted(masks.parts, key=lambda x: -x[1]):
        kind = {"license plate": "plate", "stop sign": "stop_sign"}.get(ph)
        if kind is None or m.sum() < RULER_MIN_MASK_PX:
            continue
        if any(kk == kind and (m & q).sum() / (m | q).sum() > DEDUP_IOU for kk, q in seen):
            continue
        seen.append((kind, m))
        ys, xs = np.nonzero(m)
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
        rec = {"kind": kind, "score": round(float(sc), 3), "box": [x0, y0, x1, y1],
               "w_px": x1 - x0 + 1, "h_px": y1 - y0 + 1,
               "edge": x0 == 0 or y0 == 0 or x1 == w - 1 or y1 == h - 1}
        mv = m & valid
        if mv.sum() >= 4:
            rec["dist_m"] = round(float(np.median(points[mv][:, 2])), 3)
        out.append(rec)
    return out


def stop_signs(masks) -> list[dict]:
    """Route R, stop signs, geometry part: per stop sign, its face box and, if a SAM 3 "pole"
    mask runs down from it, the post's bottom and the waterline under it (mid-seam, as objects)."""
    h, w = masks.water.shape
    poles = [m for ph, _, m in masks.instances if ph == "pole"]
    out = []
    for ph, sc, m in masks.parts:
        if ph != "stop sign":
            continue
        ys, xs = np.nonzero(m)
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
        rec = {"score": sc, "box": [x0, y0, x1, y1], "w_px": x1 - x0 + 1, "h_px": y1 - y0 + 1,
               "edge": x0 == 0 or y0 == 0 or x1 == w - 1 or y1 == h - 1}
        out.append(rec)
        third = max(1, (x1 - x0 + 1) // 3)
        band = slice(x0 + third, x1 - third + 1)            # the middle third: where the post is
        best = None
        for pm in poles:
            below = pm[y1 + 1:, band]
            rows = np.nonzero(below.any(1))[0]
            if len(rows) and rows[0] < STOP_POST_GAP_PX:
                run = np.nonzero(np.diff(rows) > 1)[0]       # the post: rows down to the first gap
                bottom = y1 + 1 + int(rows[run[0]] if len(run) else rows[-1])
                if best is None or bottom > best[0]:
                    best = (bottom, pm)
        if best is None:
            rec["why"] = "no_post"
            continue
        bottom, pm = best
        lines, seams = [], []
        for x in range(band.start, band.stop):
            col = np.nonzero(pm[y1 + 1:bottom + 1, x])[0]
            if not len(col):
                continue
            b = y1 + 1 + int(col.max())
            wr = np.nonzero(masks.water[b + 1:min(h, b + 1 + SEAM_PX), x])[0]
            if len(wr):
                lines.append(b + (wr[0] + 1) / 2)
                seams.append(int(wr[0]))
        rec["post_bottom_px"] = bottom
        if not lines:
            rec["why"] = "post_not_in_water"
            continue
        rec.update(line_px=round(float(np.median(lines)), 1), seam_px=float(np.median(seams)))
    return out


def stop_sign_rows(s: dict) -> list[dict]:
    """Route R rows (ref_objects shape) for the frame's stop signs."""
    out = []
    used, lo, hi = STOP_MOUNT_CM
    for i, g in enumerate(s.get("stop_signs", [])):
        r = {"k": f"stop{i}", "phrase": "stop sign", "visible_cm": None, "size_cm": None, "entry": "stop_sign",
             "method": None, "depth_cm": None, "why": None}
        out.append(r)
        ratio = g["w_px"] / g["h_px"]
        if g["score"] < STOP_MIN_SCORE:
            r["why"] = "stop_low_score"
        elif g["edge"]:
            r["why"] = "ruler_cut_off"
        elif not STOP_SHAPE[0] <= ratio <= STOP_SHAPE[1]:
            r["why"] = "ruler_wrong_shape"
        elif g["h_px"] < RULER_MIN_PX:
            r["why"] = "ruler_too_small"
        elif "line_px" not in g:
            r["why"] = g.get("why", "no_post")
        else:
            scale = STOP_FACE_CM / g["h_px"]
            vis = round((g["line_px"] - g["box"][3]) * scale, 1)
            d = round(used - vis, 1)
            r.update(size_cm=used, method="stop_sign", visible_cm=vis, ruler="stop_sign",
                     cm_per_px=round(scale, 3), moge_cm_per_px=None,
                     err_cm=round(vis / g["h_px"] + (hi - lo) / 2, 1))
            if d < MIN_DEPTH_CM:
                r["why"] = "visible_taller_than_size"
            else:
                r["depth_cm"] = max(0.0, d)
    return out


def attach_parts(objs: list[dict], obj_masks: list[np.ndarray], masks) -> None:
    """Route R, geometry part: every licence plate and tyre SAM 3 found, stored on the object
    whose box holds it most (>= RULER_STORE_BOX), with its share inside that object's mask and
    its pixel size. Tyres: per-row widths, for the hub row and the widest row."""
    h, w = masks.water.shape
    cands = [("plate", sc, m) for ph, sc, m in masks.parts if ph == "license plate"]
    cands += [("wheel", sc, m) for ph, sc, m in masks.instances if ph in ("tire", "wheel")]
    seen: list[tuple[str, np.ndarray]] = []
    for kind, sc, pm in sorted(cands, key=lambda x: -x[1]):
        n = int(pm.sum())
        if n < RULER_MIN_MASK_PX or not objs:
            continue
        if any(kk == kind and (pm & q).sum() / (pm | q).sum() > DEDUP_IOU for kk, q in seen):
            continue
        seen.append((kind, pm))
        ys, xs = np.nonzero(pm)
        x0, x1, y0, y1 = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
        in_box = []
        for o in objs:
            bx0, by0, bx1, by1 = o["box"]
            in_box.append(float(pm[by0:by1 + 1, bx0:bx1 + 1].sum()) / n)
        in_mask = [float((pm & om).sum()) / n for om in obj_masks]
        order = sorted(range(len(objs)), key=lambda i: (in_mask[i], in_box[i]), reverse=True)
        k = next((i for i in order if in_box[i] >= RULER_STORE_BOX
                  and (pm & obj_masks[i]).sum() / (pm | obj_masks[i]).sum() <= DEDUP_IOU), None)
        if k is None:                                  # (IoU > DEDUP_IOU: the object IS this part)
            continue
        rec = {"kind": kind, "score": sc, "box": [x0, y0, x1, y1], "w_px": x1 - x0 + 1, "h_px": y1 - y0 + 1,
               "in_mask": round(in_mask[k], 2), "in_box": round(in_box[k], 2),
               "parents": sum(b >= RULER_STORE_BOX for b in in_box),
               "edge": x0 == 0 or y0 == 0 or x1 == w - 1 or y1 == h - 1}
        if kind == "wheel":
            rec.update(top_px=y0, widths=[int(pm[y].sum()) for y in range(y0, y1 + 1)])
        objs[k].setdefault("parts", []).append(rec)


# --------------------------------------------------------------------------
# routes B / V from stored objects + the VLM's labels (no GPU)
# --------------------------------------------------------------------------

def ref_usable(entry: dict) -> bool:
    return (entry["basis"] != "varies" and entry["on_ground"]
            and (entry["max_cm"] - entry["min_cm"]) / 2 <= REF_TABLE["max_half_range_cm"])


_LABELS: dict | None = None


def object_labels() -> dict[tuple[str, int, int], dict]:
    """(shot id, frame, object k) -> object_sizes.py's answers, for the current config."""
    global _LABELS
    if _LABELS is None:
        _LABELS = {}
        path = OUT_DIR / "object_labels.jsonl"
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if r.get("config") == config_id() and r.get("prompt_id") == _object_prompt_id():
                    _LABELS[(r["id"], r["frame"], r["k"])] = r
    return _LABELS


def _object_prompt_id() -> str:
    from object_sizes import prompt_id
    return prompt_id()


def vlm_size(lab: dict) -> float | None:
    v = lab.get("vlm_top_cm")
    return v if v is not None and 0 < v <= MAX_VLM_SIZE_CM else None


PERSON_WORDS = re.compile(r"\b(person|people|man|men|woman|women|boy|girl|child|children|kid|pedestrian|"
                          r"wader|resident|rescuer|firefighter|worker)\b", re.I)
WHEEL_WORDS = re.compile(r"\b(wheel|wheels|tire|tires|tyre|tyres)\b", re.I)
#: Route V / VU (2026-12-17): a SAM 3 wheel / tire mask that the VLM's free answer names as a whole
#: vehicle ("car", "red car", ~150 cm) is not measured -- the size is the vehicle's, the visible height
#: the wheel's, so it read a median 28 cm too deep and drove most of V's objects_disagree (doc, "Wheels
#: named as vehicles"). The table question names the tyre on these; route B is unchanged.
VEHICLE_WORDS = re.compile(r"\b(car|cars|suv|truck|van|bus|vehicle|sedan|jeep|taxi|pickup|minivan|hatchback)\b", re.I)
WHEEL_PHRASES = ("wheel", "tire")


def wheel_hub(o: dict) -> float | None:
    """Row of a tyre's widest visible row (its hub height), or None when the widest row is
    not clearly inside the visible part (top cut below the hub, or hub under water)."""
    w = o.get("widths")
    if not w or len(w) < 2 * WHEEL_MIN_ROWS + 1:
        return None
    mx = max(w)
    rows = [i for i, v in enumerate(w) if v >= mx - 1]       # the widest rows (1 px tolerance)
    i = (rows[0] + rows[-1]) / 2
    if i < WHEEL_MIN_ROWS or len(w) - 1 - i < WHEEL_MIN_ROWS:
        return None
    if w[0] > WHEEL_NARROW * mx or w[-1] > WHEEL_NARROW * mx:
        return None
    return o["top_px"] + i


def pose_fraction(o: dict, head_top: bool = False) -> tuple[float | None, str | None]:
    """(share of the person's stature under water, None) or (None, why). head_top: the
    mask's top row is the top of the head (VLM: top visible, not cut by the frame), used
    as a landmark at 1.0 -- without it a chest-deep person shows only head and shoulders."""
    kp = o.get("pose")
    if not kp:
        return None, "no_pose"
    if o["box"][3] - o["box"][1] + 1 < POSE_MIN_BOX_PX:
        return None, "person_too_small"
    line = o["line_px"]
    ok = {i: (x, y) for i, (x, y, c) in enumerate(kp) if c >= POSE_MIN_SCORE}
    if any(i in ok and ok[i][1] > line + 3 for i in (13, 14, 15, 16)):
        return None, "legs_below_waterline"        # the mask's 'waterline' is not where the legs meet water
    above = {i: xy for i, xy in ok.items() if i in POSE_FRACTION and xy[1] < line - 1}
    sh = [above[i] for i in (5, 6) if i in above]
    hp = [above[i] for i in (11, 12) if i in above]
    if not sh or not (hp or head_top):
        return None, "torso_not_seen"
    if hp:
        (sx, sy), (hx, hy) = np.mean(sh, 0), np.mean(hp, 0)
        if hy <= sy or np.degrees(np.arctan2(abs(hx - sx), hy - sy)) > POSE_MAX_TILT_DEG:
            return None, "not_upright"
    f = [POSE_FRACTION[i] for i in above] + ([1.0] if head_top else [])
    y = [xy[1] for xy in above.values()] + ([o["top_px"]] if head_top else [])
    f, y = np.array(f), np.array(y)
    if f.max() - f.min() < POSE_MIN_SPAN:
        return None, "torso_not_seen"
    slope, icpt = np.polyfit(f, y, 1)                  # row = icpt + slope * fraction
    if slope >= 0:
        return None, "not_upright"
    return round(float(max(0.0, (line - icpt) / slope)), 3), None


def tyre_scale(o: dict, diameter_cm: float, top_visible: bool) -> tuple[float | None, float | None, str | None]:
    """(cm per px, hub row, None) from a tyre's own widest row = its diameter, or (None, None, why).
    The widest row must be the hub (wheel_hub: narrower above and below). With the top visible
    the tyre must look round, not oval -- an angled tyre's width shrinks, its height does not."""
    hub = wheel_hub(o)
    if hub is None:
        return None, None, "no_hub"
    widest = max(o["widths"])
    if widest < RULER_MIN_PX:
        return None, None, "ruler_too_small"
    if len(o["widths"]) > WHEEL_MAX_TALL * widest or \
            (top_visible and (hub - o["top_px"]) / (widest / 2) > WHEEL_MAX_OVAL):
        return None, None, "wheel_oblique"
    return diameter_cm / widest, hub, None


def rulers(o: dict, entry: dict) -> tuple[list[dict], str | None]:
    """The usable rulers on object o (table entry `entry`): plates and tyres stored by
    attach_parts that sit inside its mask, entirely above its waterline, not cut by the frame,
    and pass the shape checks. -> ([{kind, cm_per_px, rel_err}], why none)."""
    out, whys = [], []
    for p in o.get("parts", []):
        if p["in_mask"] < RULER_MIN_INSIDE:
            whys.append("ruler_not_inside")
            continue
        if p["edge"]:
            whys.append("ruler_cut_off")
            continue
        if p["kind"] == "plate":
            if p["box"][3] >= o["line_px"] - 1:
                whys.append("ruler_under_water")
                continue
            ratio = p["w_px"] / max(p["h_px"], 1)
            kind = next((k for k, (_, (lo, hi)) in PLATES.items() if lo <= ratio < hi), None)
            if kind is None:
                whys.append("ruler_wrong_shape")
                continue
            if p["w_px"] < RULER_MIN_PX:
                whys.append("ruler_too_small")
                continue
            out.append({"kind": f"plate_{kind}", "cm_per_px": PLATES[kind][0] / p["w_px"],
                        "rel_err": 1 / p["w_px"]})
        elif RULER_TYRES:
            tyre = REF_ENTRIES.get(TYRE_FOR.get(entry["id"], ""))
            if tyre is None:
                whys.append("no_tyre_size")
                continue
            scale, _, why = tyre_scale(p, tyre["top_cm"], top_visible=False)
            if scale is None:
                whys.append(why)
                continue
            out.append({"kind": tyre["id"], "cm_per_px": scale,
                        "rel_err": (tyre["max_cm"] - tyre["min_cm"]) / 2 / tyre["top_cm"] + 1 / max(p["widths"])})
    if out:
        return out, None
    from collections import Counter
    return [], Counter(whys).most_common(1)[0][0] if whys else "no_ruler"


def ref_objects(s: dict, route: str) -> list[dict]:
    """Per object: {k, phrase, size_cm, entry, method, depth_cm or None, why}.
    method: 'top' (size - visible height), 'pose' (people: fraction under water x stature),
    'hub' (tyres with the top hidden: diameter / 2 - hub to waterline)."""
    out = []
    second = route.endswith("U")
    fix = None
    if route == "BS":
        fix, why = scale_fix(s)
        if fix is None:
            return [{"k": o["k"], "phrase": o["phrase"], "visible_cm": None, "size_cm": None, "entry": None,
                     "method": None, "depth_cm": None, "why": why} for o in s.get("objects_b", [])]
    route = route[0]                              # BU / VU: the logic of B / V, the second depth; BS: B
    for o in s.get("objects_b", []):
        if WATERLINE == "edge" and "line_edge_px" in o:
            o = dict(o, line_px=o["line_edge_px"], visible_px=o["visible_px_edge"], visible_cm=o["visible_cm_edge"],
                     **({"visible_cm_u": o["visible_cm_u_edge"]} if "visible_cm_u_edge" in o else {}))
        if fix is not None:
            o = dict(o, visible_cm=round(o["visible_cm"] * fix, 1), cm_per_px=round(o["cm_per_px"] * fix, 3),
                     dist_m=round(o["dist_m"] * fix, 2))
        if second:
            if "visible_cm_u" not in o:
                out.append({"k": o["k"], "phrase": o["phrase"], "visible_cm": None, "size_cm": None,
                            "entry": None, "method": None, "depth_cm": None, "why": "no_second_depth"})
                continue
            o = dict(o, visible_cm=o["visible_cm_u"], cm_per_px=o["cm_per_px_u"], dist_m=o["dist_m_u"])
        lab = object_labels().get((s.get("id"), s.get("frame"), o["k"]))
        r = {"k": o["k"], "phrase": o["phrase"], "visible_cm": o["visible_cm"], "size_cm": None,
             "entry": None, "method": None, "depth_cm": None, "why": None}
        out.append(r)
        if lab is None:
            r["why"] = "top_cut_off" if o["top_at_edge"] else "not_labelled"
            continue
        said = lab.get("vlm_object") or ""
        if route in ("B", "R"):
            e = REF_ENTRIES.get(lab.get("entry") or lab.get("entry_vehicle") or "")
            if e is None:
                r["why"] = "not_in_table"
                continue
            r["entry"] = e["id"]
            person, wheel = e["id"].startswith("person"), e["id"] in WHEEL_ENTRIES
            size = e["top_cm"]
        else:
            person = bool(PERSON_WORDS.search(said)) and o["phrase"] == "person"
            wheel = bool(WHEEL_WORDS.search(said))
            if o["phrase"] in WHEEL_PHRASES and not wheel and VEHICLE_WORDS.search(said):
                r["why"] = "wheel_named_vehicle"
                continue
            size = vlm_size(lab)
            if size is None:
                r["why"] = "no_vlm_size"
                continue
        if route == "R":
            ruler_depth(r, o, e, lab, s)
            continue
        if person:
            frac, why = pose_fraction(o, head_top=not o["top_at_edge"] and lab.get("top_visible") is True)
            if frac is not None:
                r.update(size_cm=size, method="pose", fraction=frac)
                r["depth_cm"] = round(frac * size, 1)
                if route == "B":
                    r["err_cm"] = round(frac * (e["max_cm"] - e["min_cm"]) / 2 + seam_cm(o), 1)
                continue
            if route == "B":                    # the table's stature is too loose for size - visible
                r["why"] = why
                continue
            # route V: no usable keypoints -> the VLM's own height - visible, as for any object
        if o["top_at_edge"] or lab.get("top_visible") is False:
            hub = wheel_hub(o) if wheel else None
            if hub is None:
                r["why"] = "top_cut_off" if o["top_at_edge"] else "top_hidden"
                continue
            vis = round((o["line_px"] - hub) * o["cm_per_px"], 1)
            r.update(size_cm=size, method="hub", visible_cm=vis)
            d = round(size / 2 - vis, 1)
            if route == "B":                    # + the hub row's own uncertainty: half the widest rows' span + 1 px
                mx = max(o["widths"])
                rows = [i for i, v in enumerate(o["widths"]) if v >= mx - 1]
                hub_cm = ((rows[-1] - rows[0]) / 2 + 1) * o["cm_per_px"]
                r["err_cm"] = round((e["max_cm"] - e["min_cm"]) / 4 + seam_cm(o) + hub_cm, 1)
        else:
            if route == "B" and not ref_usable(e):
                r["why"] = "size_varies"
                continue
            r.update(size_cm=size, method="top")
            d = round(size - o["visible_cm"], 1)
            if route == "B":
                r["err_cm"] = round(size_half_range(e, s, o) + seam_cm(o), 1)
                r["types"] = size_types(e, s, o)
        if d < MIN_DEPTH_CM:
            r["why"] = "visible_taller_than_size"
            continue
        r["depth_cm"] = max(0.0, d)
    if route == "R":
        out += stop_sign_rows(s)
    return out


def scale_rulers(s: dict) -> list[dict]:
    """Route BS: the frame's usable rulers, each with its correction = true size / MoGe's size
    (MoGe's size = px x distance at the part / focal). Plates: width, US or EU by shape; stop
    signs: face height (turning shrinks the width)."""
    out = []
    fy = s.get("fy_px")
    for r in s.get("rulers", []):
        if r["edge"] or not r.get("dist_m") or not fy:
            continue
        if r["kind"] == "plate":
            ratio = r["w_px"] / max(r["h_px"], 1)
            kind = next((k for k, (_, (lo, hi)) in PLATES.items() if lo <= ratio < hi), None)
            if kind is None or r["score"] < SCALE_MIN_PLATE_SCORE or r["w_px"] < SCALE_MIN_PX:
                continue
            true, px, name = PLATES[kind][0], r["w_px"], f"plate_{kind}"
        else:
            if r["score"] < STOP_MIN_SCORE or not STOP_SHAPE[0] <= r["w_px"] / r["h_px"] <= STOP_SHAPE[1] \
                    or r["h_px"] < SCALE_MIN_PX:
                continue
            true, px, name = STOP_FACE_CM, r["h_px"], "stop_sign"
        moge_cm = px * r["dist_m"] / fy * 100
        out.append({"kind": name, "px": px, "dist_m": r["dist_m"], "moge_cm": round(moge_cm, 1),
                    "fix": round(true / moge_cm, 3), "box": r["box"]})
    return out


def scale_fix(s: dict) -> tuple[float | None, str | None]:
    """Route BS: (the frame's MoGe scale correction, None) = median over its usable rulers,
    or (None, why)."""
    if "rulers" not in s:
        return None, "not_measured"
    rs = scale_rulers(s)
    if not rs:
        return None, "no_scale_ruler"
    fixes = [r["fix"] for r in rs]
    if max(fixes) / min(fixes) > SCALE_MAX_RULER_RATIO:
        return None, "rulers_disagree"
    return float(np.median(fixes)), None


def ruler_depth(r: dict, o: dict, e: dict, lab: dict, s: dict) -> None:
    """Route R for one object, in place on its ref_objects row r. Tyres measure themselves
    (diameter / 2 - waterline to hub, scaled by their own widest row); any other object needs a
    ruler on it and its top visible: size - visible px x the ruler's cm per px. People are not
    measured by R (their pose method in B uses no scale at all)."""
    top_vis = not o["top_at_edge"] and lab.get("top_visible") is not False
    if e["id"].startswith("person"):
        r["why"] = "person_no_ruler"
        return
    if e["id"] in WHEEL_ENTRIES and not RULER_TYRES:
        r["why"] = "tyre_not_ruler"
        return
    if e["id"] in WHEEL_ENTRIES:
        scale, hub, why = tyre_scale(o, e["top_cm"], top_visible=top_vis and lab.get("top_visible") is True)
        if scale is None:
            r["why"] = why
            return
        vis = round((o["line_px"] - hub) * scale, 1)
        rel = (e["max_cm"] - e["min_cm"]) / 2 / e["top_cm"] + 1 / max(o["widths"])
        r.update(size_cm=e["top_cm"], method="tyre_self", visible_cm=vis, ruler=e["id"],
                 cm_per_px=round(scale, 3), moge_cm_per_px=o["cm_per_px"])
        d = round(e["top_cm"] / 2 - vis, 1)
        r["err_cm"] = round(e["top_cm"] / 2 * rel + vis * rel, 1)
    else:
        if not top_vis:
            r["why"] = "top_cut_off" if o["top_at_edge"] else "top_hidden"
            return
        if not ref_usable(e):
            r["why"] = "size_varies"
            return
        rs, why = rulers(o, e)
        if not rs:
            r["why"] = why
            return
        scale = float(np.median([x["cm_per_px"] for x in rs]))
        rel = float(np.median([x["rel_err"] for x in rs]))
        vis = round(o["visible_px"] * scale, 1)
        r.update(size_cm=e["top_cm"], method="ruler", visible_cm=vis,
                 ruler="+".join(sorted({x["kind"] for x in rs})), cm_per_px=round(scale, 3),
                 moge_cm_per_px=o["cm_per_px"],
                 err_cm=round(vis * rel + size_half_range(e, s, o) + o.get("seam_px", 0) / 2 * scale, 1),
                 types=size_types(e, s, o))
        d = round(e["top_cm"] - vis, 1)
    if d < MIN_DEPTH_CM:
        r["why"] = "visible_taller_than_size"
        return
    r["depth_cm"] = max(0.0, d)


VEHICLE_IDS = {e["id"] for e in REF_TABLE["entries"]
               if e["id"].startswith(("car_", "pickup_", "minivan", "van_", "box_truck", "bus_"))}
#: which vehicle-type answers widen the size's +-: "first" = only when the best answer differs from the
#: table pick (two independent questions disagree); "both" = also the second choice (the VLM names one for
#: 51 of the pilot's 67 vehicles, even when sure). Env GEO_VEHICLE_TYPES.
VEHICLE_TYPES = os.environ.get("GEO_VEHICLE_TYPES", "first")
PASSENGER_IDS = ("car_sedan", "car_suv_small", "car_suv_large", "pickup_full", "pickup_mid", "minivan")
_ALT: dict | None = None


def vehicle_alt(s: dict, o: dict) -> dict | None:
    """object_sizes.py's vehicle-type answer for this object (best + second choice), or None."""
    global _ALT
    from object_sizes import alt_key, read_alt
    if _ALT is None:
        _ALT = read_alt()
    return _ALT.get(alt_key(s.get("id"), s.get("frame"), s.get("size"), o["phrase"], o["box"]))


def size_types(e: dict, s: dict, o: dict) -> list[str]:
    """The table entries an object's size could be: its table pick, and for a vehicle every type the
    vehicle-type question named (first, second; 'cannot tell' = every passenger type)."""
    ids = [e["id"]]
    a = vehicle_alt(s, o) if e["id"] in VEHICLE_IDS else None
    if a:
        more = [a.get("type_first")] + ([a.get("type_second")] if VEHICLE_TYPES == "both" else []) \
            + (list(PASSENGER_IDS) if a.get("type_unsure") else [])
        ids += [i for i in more if i and i not in ids]
    return ids


def size_half_range(e: dict, s: dict, o: dict) -> float:
    """The size's +- around the table pick: half the entry's range, or, when the vehicle-type
    question named other types, the farthest of their ranges from the pick's size."""
    ids = size_types(e, s, o)
    lo = min(REF_ENTRIES[i]["min_cm"] for i in ids)
    hi = max(REF_ENTRIES[i]["max_cm"] for i in ids)
    return max((e["max_cm"] - e["min_cm"]) / 2, e["top_cm"] - lo, hi - e["top_cm"])


def seam_cm(o: dict) -> float:
    """Half the object's waterline seam in cm: the waterline's own uncertainty."""
    return o.get("seam_px", 0) / 2 * o["cm_per_px"]


def _weighted_median(d: np.ndarray, w: np.ndarray) -> float:
    i = np.argsort(d)
    c = np.cumsum(w[i])
    return float(d[i][np.searchsorted(c, c[-1] / 2)])


def bv_frame(s: dict, route: str, combine: str | None = None) -> dict:
    """Route B or V for one frame: {depth, why, spread, used: [k], dropped: [k]}.
    Objects more than MAX_REF_SPREAD_CM / 2 from the median are dropped as outliers
    when a strict majority stays; otherwise the frame abstains (objects_disagree)."""
    res = {"depth": None, "why": None, "spread": None, "used": [], "dropped": [], "err_cm": None, "combine": "median"}
    if "objects_b" not in s:
        res["why"] = "not_measured"                  # a row from before the general route B
        return res
    objs = ref_objects(s, route)
    if not objs:
        res["why"] = "no_object_in_water"
        return res
    ok = [o for o in objs if o["depth_cm"] is not None]
    if not ok:
        from collections import Counter
        res["why"] = Counter(o["why"] for o in objs).most_common(1)[0][0]
        return res
    if (combine or COMBINE) == "weighted" and all(o.get("err_cm") is not None for o in ok):
        d = np.array([o["depth_cm"] for o in ok])
        u = np.array([max(MIN_ERR_CM, o["err_cm"]) for o in ok])
        w = 1 / u ** 2
        centre = _weighted_median(d, w)
        k = np.abs(d - centre) <= np.maximum(MAX_REF_SPREAD_CM / 2, u)
        if len(ok) > 1 and w[k].sum() <= w.sum() / 2:
            res.update(why="objects_disagree", spread=round(float(d.max() - d.min()), 1), combine="weighted")
            return res
        res.update(depth=round(float((w[k] * d[k]).sum() / w[k].sum()), 1),
                   spread=round(float(d[k].max() - d[k].min()), 1), err_cm=round(float(w[k].sum() ** -0.5), 1),
                   used=[o["k"] for o, x in zip(ok, k) if x], dropped=[o["k"] for o, x in zip(ok, k) if not x],
                   combine="weighted")
        return res
    med = float(np.median([o["depth_cm"] for o in ok]))
    keep = [o for o in ok if abs(o["depth_cm"] - med) <= MAX_REF_SPREAD_CM / 2]
    if 2 * len(keep) <= len(ok) and len(ok) > 1:
        res.update(why="objects_disagree", spread=round(max(o["depth_cm"] for o in ok)
                                                         - min(o["depth_cm"] for o in ok), 1))
        return res
    d = [o["depth_cm"] for o in keep]
    res.update(depth=round(float(np.median(d)), 1), spread=round(max(d) - min(d), 1),
               used=[o["k"] for o in keep], dropped=[o["k"] for o in ok if o not in keep])
    return res


def _route_bv(s: dict, route: str) -> tuple[float | None, str | None, float | None]:
    """(frame depth, abstain reason, spread) for route B or V."""
    r = bv_frame(s, route)
    return r["depth"], r["why"], r["spread"]


def abstain_reason(s: dict, route: str = "A") -> str | None:
    """Why this frame gives no depth by `route` ("A" plane, "B" table sizes,
    "V" VLM sizes), from its stored numbers (+ object labels); None = answer."""
    if s.get("error"):
        return "error"
    if s.get("water_frac", 0) < 0.01:
        return "no_water"
    if route != "A":
        return _route_bv(s, route)[1]
    if "plane_resid_cm" not in s:
        return "no_dry_ground"
    if s["plane_resid_cm"] > MAX_PLANE_RESID_CM:
        return "plane_fit_poor"
    if s.get("n_contact", 0) < MIN_CONTACT_PX:
        return "shore_only" if s.get("n_shore", 0) >= MIN_SHORE_PX else "no_waterline"
    if s.get("level_iqr_cm", 1e9) > MAX_LEVEL_IQR_CM:
        return "level_not_flat"
    d = s.get("depth_contact_cm")
    if d is None:
        return "no_waterline"
    if d < MIN_DEPTH_CM:
        return "contact_below_ground"
    if d > MAX_DEPTH_CM:
        return "implausible"
    return None


def depth_answer(s: dict, route: str = "A") -> float | None:
    if abstain_reason(s, route):
        return None
    return max(0.0, s["depth_contact_cm"]) if route == "A" else _route_bv(s, route)[0]


# --------------------------------------------------------------------------
# drawing
# --------------------------------------------------------------------------

def overlay(rgb: np.ndarray, masks, draw: dict, s: dict, scale: int = 2) -> np.ndarray:
    import cv2
    img = rgb.astype(np.float32)
    for mask, colour in ((masks.water, (40, 110, 255)), (masks.ground, (40, 200, 70)),
                         (masks.objects, (255, 150, 30))):
        img[mask] = img[mask] * 0.6 + np.array(colour) * 0.4
    img[draw["shore"]] = (255, 235, 0)
    img[draw["contact"]] = (255, 0, 0)
    img[draw["obj_line"]] = (255, 0, 255)
    if "obj_edge" in draw:
        img[draw["obj_edge"]] = (0, 255, 255)
    img = cv2.resize(img.clip(0, 255).astype(np.uint8), None, fx=scale, fy=scale,
                     interpolation=cv2.INTER_NEAREST)
    why_a = abstain_reason(s, "A")
    lines = [f"A {s['depth_contact_cm']} cm" if not why_a else f"A -- ({why_a})",
             f"B/V objects in water: {len(s.get('objects_b', []))}"]
    bgr = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
    for top, line, x0, x1, k in draw.get("objects", []):   # routes B/V: object top to its waterline
        x = (x0 + x1) * scale // 2
        cv2.rectangle(bgr, (x0 * scale, top * scale), (x1 * scale, line * scale), (255, 0, 255), 1)
        cv2.line(bgr, (x, top * scale), (x, line * scale), (255, 0, 255), 2)
        for colour, thick in (((0, 0, 0), 3), ((255, 255, 255), 1)):
            cv2.putText(bgr, str(k), (x0 * scale + 2, top * scale + 12), cv2.FONT_HERSHEY_SIMPLEX, 0.45,
                        colour, thick, cv2.LINE_AA)
    for o in s.get("objects_b", []):                       # people: keypoints used; wheels: hub row
        for x, y, c in o.get("pose", []):
            if c >= POSE_MIN_SCORE:
                cv2.circle(bgr, (int(x * scale), int(y * scale)), 2, (0, 255, 255), -1)
        hub = wheel_hub(o)
        if hub is not None:
            x0, _, x1, _ = o["box"]
            cv2.line(bgr, (x0 * scale, int(hub * scale)), (x1 * scale, int(hub * scale)), (0, 255, 255), 1)
    for i, text in enumerate(lines):
        y = 16 + 16 * i
        cv2.putText(bgr, text, (6, y), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 0), 3, cv2.LINE_AA)
        cv2.putText(bgr, text, (6, y), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
    return bgr


# --------------------------------------------------------------------------
# run
# --------------------------------------------------------------------------

def scene_kept(shots: list[dict], scene: str) -> tuple[list[dict], int]:
    """Shots the scene filter keeps (all of them with scene='all'), and how many it left out."""
    if scene == "all":
        return shots, 0
    skip = skip_ids()
    kept = [s for s in shots if s["id"] not in skip]
    return kept, len(shots) - len(kept)


def choose_shots(n: int, seed: int) -> list[dict]:
    path = OUT_DIR / "shots.jsonl"
    if path.exists():
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    if SHOT_SET == "testset":
        rows = [{"id": x["shot_id"], "video_id": x["video_id"], "shot": x["shot"], "frames": x["frames"]}
                for x in json.loads(TESTSET_SHORTLIST.read_text(encoding="utf-8"))["shots"]]
    else:
        items, _ = eligible(read_ledger(LEDGER_DIR), FRAMES_DIR)
        chosen = select(items, n, per_video=1, seed=seed)
        rows = [{"id": it["item_id"], "video_id": it["video_id"], "shot": it["shot"],
                 "frames": [f["path"] for f in it["frames"]]} for it in chosen]
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return rows


def read_frames(cfg: str) -> dict[tuple[str, int], dict]:
    path = OUT_DIR / "frames.jsonl"
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue                     # a killed run's last line
            if row.get("config") == cfg:
                out[(row["id"], row["frame"])] = row
    return out


class Pose:
    """ViTPose (top-down): COCO keypoints [[x, y, score] x 17] per person box."""

    def __init__(self, device: str) -> None:
        import torch
        from transformers import AutoProcessor, VitPoseForPoseEstimation
        self.torch, self.device = torch, device
        self.proc = AutoProcessor.from_pretrained(POSE_ID)
        self.model = VitPoseForPoseEstimation.from_pretrained(POSE_ID).to(device).eval()

    def __call__(self, image, boxes: list[list[int]]) -> list[list[list[float]]]:
        if not boxes:
            return []
        xywh = [[x0, y0, x1 - x0 + 1, y1 - y0 + 1] for x0, y0, x1, y1 in boxes]
        inp = self.proc(image, boxes=[xywh], return_tensors="pt").to(self.device)
        with self.torch.inference_mode():
            out = self.model(**inp, dataset_index=self.torch.zeros(len(xywh), dtype=self.torch.long,
                                                                     device=self.device))   # 0 = COCO head
        res = self.proc.post_process_pose_estimation(out, boxes=[xywh])[0]
        return [[[round(float(x), 1), round(float(y), 1), round(float(c), 3)]
                 for (x, y), c in zip(p["keypoints"].tolist(), p["scores"].tolist())] for p in res]


def run(args) -> None:
    from verify_video_frames import pick_free_gpu  # sets CUDA_DEVICE_ORDER before torch starts
    import cv2
    import torch
    from PIL import Image
    from moge.model.v2 import MoGeModel
    from segment import Segmenter

    cfg = config_id()
    shots, _ = scene_kept(choose_shots(args.n, args.seed), args.scene)
    done = read_frames(cfg)
    todo = [s for s in shots if frame_paths(s)
            and any((s["id"], j) not in done for j in range(len(frame_paths(s))))
            and all((PROJECT / p).exists() for p in frame_paths(s))]
    if args.limit:
        todo = todo[:args.limit]
    print(f"geometry_depth {cfg}: {len(todo)} of {len(shots)} shots to do", flush=True)
    if not todo:
        return
    device = args.device
    if device == "free":
        gpu = pick_free_gpu(30)
        if gpu is None:
            raise SystemExit("no GPU with 30 GiB free")
        device = f"cuda:{gpu}"
    print(f"device {device}", flush=True)
    t0 = time.time()
    moge = MoGeModel.from_pretrained(MOGE_ID, revision=MOGE_REVISION).to(device).eval()
    seg = Segmenter(device)
    pose = Pose(device)
    from calibrate_dry import load_depth            # rgb -> (points, normals, valid, fx, fy)
    depth2 = load_depth("unidepth", device)
    print(f"models loaded in {time.time() - t0:.0f} s", flush=True)

    import shutil
    for sub in ("overlays", "frames"):
        (OUT_DIR / img_dir(sub)).mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(0)
    with (OUT_DIR / "frames.jsonl").open("a", encoding="utf-8") as fh:
        for i, shot in enumerate(todo, 1):
            vid, num = shot["id"].split(":")
            for j, rel in enumerate(frame_paths(shot)):
                stem = f"{vid}_{num}_{j}.jpg"
                if rel.endswith(".png"):                  # lossless 'slices' frame: a JPEG copy for the report
                    Image.open(PROJECT / rel).convert("RGB").save(OUT_DIR / img_dir("frames") / stem, quality=92)
                else:
                    shutil.copyfile(PROJECT / rel, OUT_DIR / img_dir("frames") / stem)   # unmasked, for the report
                t = time.time()
                rgb = np.asarray(Image.open(PROJECT / rel).convert("RGB"))
                row = {"id": shot["id"], "frame": j, "config": cfg, "size": [rgb.shape[1], rgb.shape[0]]}
                try:
                    with torch.inference_mode():
                        out = moge.infer(torch.tensor(rgb / 255.0, dtype=torch.float32, device=device)
                                         .permute(2, 0, 1))
                    points = out["points"].float().cpu().numpy()
                    normals = out["normal"].float().cpu().numpy()
                    valid = out["mask"].cpu().numpy().astype(bool) & np.isfinite(points).all(-1)
                    points = np.nan_to_num(points)
                    normals = np.nan_to_num(normals)
                    masks = seg(Image.fromarray(rgb))
                    fy = float(out["intrinsics"][1, 1]) * rgb.shape[0]   # normalised -> pixels
                    p2, _, v2, _, fy2 = depth2(rgb)
                    v2 = v2 & (np.linalg.norm(p2, axis=-1) < MAX_RANGE_M)
                    stats, draw = measure(points, normals, valid, masks, rng, fy, (p2, v2, fy2), rgb)
                    stats["fy_px"] = round(fy, 1)
                    stats["fy_px_u"] = round(fy2, 1)
                    stats["labels"] = masks.labels
                    stats["water_fallback"] = masks.water_fallback
                    people = [o for o in stats["objects_b"] if o["phrase"] == "person"]
                    for o, kp in zip(people, pose(Image.fromarray(rgb), [o["box"] for o in people])):
                        o["pose"] = kp
                    cv2.imwrite(str(OUT_DIR / img_dir("overlays") / stem),
                                overlay(rgb, masks, draw, stats, scale=2 if rgb.shape[1] < 640 else 1))
                except Exception as e:  # noqa: BLE001 -- one bad frame must not stop the pilot
                    stats = {"error": f"{type(e).__name__}: {e}"}
                stats["abstain"] = abstain_reason(stats, "A")   # B/V need object_sizes.py's labels first
                stats["seconds"] = round(time.time() - t, 2)
                row.update(stats)
                row["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                fh.write(json.dumps(row) + "\n")
                fh.flush()
            rows = read_frames_for(fh.name, shot["id"], cfg)
            print(f"[{i}/{len(todo)}] {shot['id']}: A "
                  + ", ".join(str(depth_answer(r, "A") if depth_answer(r, "A") is not None
                                  else abstain_reason(r, "A")) for r in rows)
                  + " | objects in water " + ", ".join(str(len(r.get("objects_b", []))) for r in rows),
                  flush=True)


def read_frames_for(path: str, item: str, cfg: str) -> list[dict]:
    rows = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    latest = {r["frame"]: r for r in rows if r["id"] == item and r.get("config") == cfg}
    return [latest[j] for j in sorted(latest)]


def read_vlm() -> dict[str, dict]:
    out = {}
    for path in sorted(VLM_DIR.glob("answers_*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            out[row["id"]] = row
    return out


FRAME_AGREE_CM = MAX_REF_SPREAD_CM / 2   # a shot's frames agree when more than half of the answered
FRAME_AGREE_REL = 0.2                 # frames lie within max(12.5 cm, 20% of it) of the shot's median
                                      # (the objects' rule, widened for deep water). A LABEL (owner,
                                      # 2026-12-16), nothing is dropped: readers decide what to skip.


def frames_agreement(answers: list[float]) -> tuple[str | None, int]:
    """(label, frames within) for one route's frame answers in one shot: 'agree' / 'disagree' /
    'one_frame' / None (no answer)."""
    if not answers:
        return None, 0
    if len(answers) == 1:
        return "one_frame", 1
    m = statistics.median(answers)
    tol = max(FRAME_AGREE_CM, FRAME_AGREE_REL * m)
    within = sum(abs(a - m) <= tol for a in answers)
    return ("agree" if 2 * within > len(answers) else "disagree"), within


def summary(scene: str = "real") -> dict:
    from collections import Counter
    cfg = config_id()
    shots = choose_shots(0, 0) if (OUT_DIR / "shots.jsonl").exists() else []
    shots, scene_skipped = scene_kept(shots, scene)
    frames = read_frames(cfg)
    vlm = read_vlm()

    def med(x):
        return round(statistics.median(x), 1) if x else None

    per_shot, secs, gaps = [], [], []
    pairs = {("A", "B"): [], ("A", "V"): [], ("B", "V"): [], ("B", "BU"): [], ("V", "VU"): [],
             ("BU", "VU"): [], ("B", "R"): [], ("V", "R"): [], ("B", "BS"): [], ("R", "BS"): []}
    routes = {r: {"reasons": Counter(), "spread": [], "c1_same": [], "vs_c4": [], "vs_c5": [], "shots": 0,
                  "two_plus": 0, "iqr": [], "agreement": Counter()}
              for r in ROUTES}
    c1_spread_all, n_frames = [], 0
    for shot in shots:
        n = len(frame_paths(shot))                       # 3, or 3-8 for 'slices'
        rows = [frames.get((shot["id"], j)) for j in range(n)]
        rows = [r for r in rows if r]
        if not n or len(rows) < n:
            continue
        n_frames += n
        v = vlm.get(shot["id"], {})
        c1 = [midpoint_cm(x) for x in (v.get("C1") or [])]
        c1 = [x for x in c1 if x is not None]
        if len(c1) == FRAMES_PER_SHOT:
            c1_spread_all.append(max(c1) - min(c1))
        line = {"id": shot["id"], "C1": v.get("C1"), "C4": v.get("C4"), "C5": v.get("C5")}
        for r in rows:
            secs.append(r.get("seconds", 0))
            if r.get("level_gap_cm") is not None:
                gaps.append(r["level_gap_cm"])
            ans = {route: depth_answer(r, route) for route in ROUTES}
            for (x, y), lst in pairs.items():
                if ans[x] is not None and ans[y] is not None:
                    lst.append(ans[x] - ans[y])
        for route, acc in routes.items():
            answers = []
            for r in rows:
                acc["reasons"][abstain_reason(r, route) or "answered"] += 1
                d = depth_answer(r, route)
                if d is not None:
                    answers.append(d)
            geo = round(statistics.median(answers), 1) if answers else None
            acc["shots"] += geo is not None
            if len(answers) >= 2:
                acc["two_plus"] += 1
                q1, _, q3 = statistics.quantiles(answers, n=4, method="inclusive")
                acc["iqr"].append(q3 - q1)
            if len(answers) == n:
                acc["spread"].append(max(answers) - min(answers))
                if len(c1) == FRAMES_PER_SHOT:
                    acc["c1_same"].append(max(c1) - min(c1))
            for key, lst in (("C4", acc["vs_c4"]), ("C5", acc["vs_c5"])):
                m = midpoint_cm(v.get(key))
                if geo is not None and m is not None:
                    lst.append(geo - m)
            line[f"route_{route}_frames"] = [depth_answer(r, route) if depth_answer(r, route) is not None
                                             else abstain_reason(r, route) for r in rows]
            line[f"route_{route}_cm"] = geo
            label, within = frames_agreement(answers)
            line[f"route_{route}_frames_label"] = label
            line[f"route_{route}_frames_within"] = f"{within}/{len(answers)}" if answers else None
            if label:
                acc["agreement"][label] += 1
        per_shot.append(line)

    res = {
        "config": cfg, "frames_source": FRAME_SOURCE, "segmenter": segmenter_id(), "moge": MOGE_ID,
        "depth2": DEPTH2_ID,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scene_filter": scene, "shots_skipped_by_scene": scene_skipped,
        "shots": len(per_shot), "frames": n_frames,
        "routes": {route: {
            "frames_answered": acc["reasons"].get("answered", 0),
            "shots_with_answer": acc["shots"],
            "shots_all_3_answered": len(acc["spread"]),     # = every frame of the shot (3-8 for 'slices')
            "shots_2plus_frames_answered": acc["two_plus"],
            "shots_by_frame_agreement": dict(acc["agreement"].most_common()),   # frames_agreement()
            "frames_answered_share": round(acc["reasons"].get("answered", 0) / n_frames, 3) if n_frames else None,
            "abstain_reasons": dict(acc["reasons"].most_common()),
            "within_shot_spread_cm": {"geometry_median": med(acc["spread"]),
                                      "geometry_iqr_median": med(acc["iqr"]),     # shots with >= 2 answers
                                      "vlm_C1_same_shots_median": med(acc["c1_same"])},
            "geometry_minus_vlm_cm": {"C4_median": med(acc["vs_c4"]),
                                      "C4_abs_median": med([abs(x) for x in acc["vs_c4"]]),
                                      "C5_median": med(acc["vs_c5"]),
                                      "C5_abs_median": med([abs(x) for x in acc["vs_c5"]]),
                                      "n": len(acc["vs_c4"])},
        } for route, acc in routes.items()},
        "vlm_C1_within_shot_spread_all_shots_median_cm": med(c1_spread_all),
        "route_differences_cm": {f"{x}_minus_{y}": {"n_frames": len(l), "median": med(l),
                                                     "abs_median": med([abs(v) for v in l])}
                                 for (x, y), l in pairs.items()},
        "vlm_size_check": vlm_size_check(),
        "ruler_check": ruler_check(shots, frames),
        "scale_check": scale_check(shots, frames),
        "waterline_check": waterline_check(shots, frames),
        "combine_check": combine_check(shots, frames),
        "vehicle_type_check": vehicle_type_check(shots, frames),
        "contact_minus_shore_level_cm_median": med(gaps),
        "seconds_per_frame_median": med(secs),
        "per_shot": per_shot,
    }
    name = out_name("summary", "json")
    tmp = OUT_DIR / (name + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(res, fh, indent=1)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, OUT_DIR / name)
    return res


def vehicle_type_check(shots: list[dict], frames: dict) -> dict:
    """Vehicles in route B: how the vehicle-type question (best + second choice) compares with the
    table pick, and how much it widens the objects' +-."""
    from collections import Counter
    n = same = second = unsure = 0
    widened, err_table, err_now = [], [], []
    for shot in shots:
        for j in range(len(frame_paths(shot))):
            r = frames.get((shot["id"], j))
            if not r or "objects_b" not in r:
                continue
            objs = {o["k"]: o for o in r["objects_b"]}
            for x in ref_objects(r, "B"):
                e = REF_ENTRIES.get(x.get("entry") or "")
                if not e or e["id"] not in VEHICLE_IDS:
                    continue
                a = vehicle_alt(r, objs[x["k"]])
                if not a:
                    continue
                n += 1
                same += a.get("type_first") == e["id"]
                second += a.get("type_second") is not None
                unsure += bool(a.get("type_unsure"))
                h = size_half_range(e, r, objs[x["k"]])
                widened.append(h > (e["max_cm"] - e["min_cm"]) / 2)
                if x.get("err_cm") is not None:
                    err_now.append(x["err_cm"])
                    err_table.append(x["err_cm"] - h + (e["max_cm"] - e["min_cm"]) / 2)
    med = lambda v: round(float(np.median(v)), 1) if v else None  # noqa: E731
    return {"vehicles_with_answer": n, "first_is_table_pick": same, "gave_second": second, "cannot_tell": unsure,
            "range_widened": int(sum(widened)), "err_cm_median_table_range": med(err_table),
            "err_cm_median_with_types": med(err_now)}


def combine_check(shots: list[dict], frames: dict) -> dict:
    """Weighted frame answers (objects weighed by their size range) next to the plain median, per
    route with ranges: frames answered by each, how far the answers move, and the +- ranges."""
    out = {}
    for route in ("B", "BU", "R", "BS"):
        n_w = n_m = 0
        moved, errs, both_multi = [], [], 0
        for shot in shots:
            for j in range(len(frame_paths(shot))):
                r = frames.get((shot["id"], j))
                if not r or "objects_b" not in r or abstain_reason(r, route) in ("error", "no_water"):
                    continue
                w, m = bv_frame(r, route, "weighted"), bv_frame(r, route, "median")
                n_w += w["depth"] is not None
                n_m += m["depth"] is not None
                if w["err_cm"] is not None:
                    errs.append(w["err_cm"])
                if w["depth"] is not None and m["depth"] is not None:
                    moved.append(abs(w["depth"] - m["depth"]))
                    both_multi += len(w["used"]) + len(w["dropped"]) > 1
        out[route] = {"frames_weighted": n_w, "frames_median": n_m, "frames_both": len(moved),
                      "of_which_multi_object": both_multi,
                      "moved_cm_median": round(float(np.median(moved)), 1) if moved else None,
                      "moved_5cm_or_more": int(sum(x >= 5 for x in moved)),
                      "err_cm_q25_50_75": np.percentile(errs, [25, 50, 75]).round(1).tolist() if errs else None}
    return out


def waterline_check(shots: list[dict], frames: dict) -> dict:
    """The two waterlines side by side (stored per object, whatever WATERLINE is): how far the
    image edge sits from the mid-seam line, how often it stays inside the seam, and, for the
    waterline the routes read now, how much objects in one frame disagree (range of their depths,
    frames with >= 2 answered objects; the same water, so smaller = more consistent)."""
    shift, inside, ok, n = [], 0, 0, 0
    rng = {r: [] for r in ("B", "V", "BU", "VU")}
    for shot in shots:
        for j in range(len(frame_paths(shot))):
            r = frames.get((shot["id"], j))
            if not r or "objects_b" not in r:
                continue
            for o in r["objects_b"]:
                if "line_edge_px" not in o:
                    continue
                n += 1
                if o.get("edge_ok"):
                    ok += 1
                    d = o["line_edge_px"] - o["line_px"]
                    shift.append(d)
                    inside += abs(d) <= o["seam_px"] / 2 + 0.5
            for route in rng:
                dd = [x["depth_cm"] for x in ref_objects(r, route) if x["depth_cm"] is not None]
                if len(dd) >= 2:
                    rng[route].append(max(dd) - min(dd))
    q = lambda x: np.percentile(x, [10, 25, 50, 75, 90]).round(1).tolist() if x else None  # noqa: E731
    return {"waterline_read": WATERLINE, "objects": n, "edge_found": ok,
            "edge_minus_mid_px_q10_25_50_75_90": q(shift),
            "edge_inside_seam": int(inside),
            "object_depth_range_cm": {r: {"frames": len(v), "median": round(float(np.median(v)), 1) if v else None}
                                      for r, v in rng.items()}}


def scale_check(shots: list[dict], frames: dict) -> dict:
    """Route BS: how often a frame has a ruler, the corrections it gives, and the TWO-RULER TEST:
    in frames with two rulers, the correction from ruler a applied to ruler b predicts b's size;
    predicted / true = fix_a / fix_b (1 = MoGe's error is the same at both, the fix carries over)."""
    fixes, kinds, pairs, n_frames, n_two = [], {}, [], 0, 0
    for shot in shots:
        for j in range(len(frame_paths(shot))):
            r = frames.get((shot["id"], j))
            if not r or "rulers" not in r:
                continue
            rs = scale_rulers(r)
            if not rs:
                continue
            n_frames += 1
            fixes.append(float(np.median([x["fix"] for x in rs])))
            for x in rs:
                kinds[x["kind"]] = kinds.get(x["kind"], 0) + 1
            if len(rs) >= 2:
                n_two += 1
            for a in rs:
                for b in rs:
                    if a is not b:
                        pairs.append({"id": shot["id"], "frame": j, "ruler": a["kind"], "target": b["kind"],
                                      "ruler_dist_m": a["dist_m"], "target_dist_m": b["dist_m"],
                                      "predicted_over_true": round(a["fix"] / b["fix"], 3)})
    q = lambda x: np.percentile(x, [10, 25, 50, 75, 90]).round(2).tolist() if x else None  # noqa: E731
    off = [abs(np.log(p["predicted_over_true"])) for p in pairs]
    return {"frames_with_ruler": n_frames, "rulers": kinds,
            "frame_fix_q10_25_50_75_90": q(fixes),
            "frames_fix_outside_0.8_1.25": int(sum(not 0.8 <= f <= 1.25 for f in fixes)),
            "frames_with_two_rulers": n_two, "ordered_pairs": len(pairs),
            "pair_predicted_over_true_q10_25_50_75_90": q([p["predicted_over_true"] for p in pairs]),
            "pairs_within_10pct": int(sum(o <= np.log(1.1) for o in off)),
            "pairs_within_25pct": int(sum(o <= np.log(1.25) for o in off)),
            "pairs": pairs}


def ruler_check(shots: list[dict], frames: dict) -> dict:
    """Route R's objects: how MoGe's cm per px compares with the ruler's (MoGe / ruler; 1 = same
    scale, < 1 = MoGe reads things smaller), and why objects got no R depth."""
    from collections import Counter
    ratio, kinds, whys = [], Counter(), Counter()
    for shot in shots:
        for j in range(len(frame_paths(shot))):
            r = frames.get((shot["id"], j))
            if not r or "objects_b" not in r:
                continue
            for o in ref_objects(r, "R"):
                if o.get("cm_per_px"):
                    if o.get("moge_cm_per_px"):
                        ratio.append(o["moge_cm_per_px"] / o["cm_per_px"])
                    kinds[o["ruler"]] += 1
                else:
                    whys[o["why"]] += 1
    q = np.percentile(ratio, [25, 50, 75]).round(2).tolist() if ratio else None
    return {"objects_with_ruler": sum(kinds.values()), "rulers": dict(kinds.most_common()),
            "moge_over_ruler_scale_q25_50_75": q, "no_ruler_depth": dict(whys.most_common())}


def vlm_size_check() -> dict:
    """How the VLM's free size answer (route V, asked without the table) compares
    with the table's size for the entry the VLM picked (route B), per entry."""
    by = {}
    for lab in object_labels().values():
        e = REF_ENTRIES.get(lab.get("entry") or "")
        if e is None or vlm_size(lab) is None:
            continue
        by.setdefault(e["id"], []).append((vlm_size(lab), e))
    out, allerr, inside = {}, [], 0
    for eid, xs in sorted(by.items(), key=lambda kv: -len(kv[1])):
        e = xs[0][1]
        err = [v - e["top_cm"] for v, _ in xs]
        ins = sum(e["min_cm"] <= v <= e["max_cm"] for v, _ in xs)
        allerr += err
        inside += ins
        out[eid] = {"n": len(xs), "table_cm": e["top_cm"], "range_cm": [e["min_cm"], e["max_cm"]],
                    "vlm_median_cm": round(statistics.median(v for v, _ in xs), 1),
                    "vlm_minus_table_median_cm": round(statistics.median(err), 1),
                    "abs_error_median_cm": round(statistics.median(abs(x) for x in err), 1),
                    "vlm_inside_table_range": ins}
    return {"objects": len(allerr), "abs_error_median_cm": round(statistics.median(abs(x) for x in allerr), 1)
            if allerr else None, "share_inside_table_range": round(inside / len(allerr), 3) if allerr else None,
            "by_entry": out}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--n", type=int, default=50, help="shots in the pilot (only used when shots.jsonl is new)")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--device", default="free", help="'free' = GPU with the most free memory, or cuda:N")
    ap.add_argument("--limit", type=int, default=None, help="only this many shots (smoke test)")
    ap.add_argument("--summary", action="store_true", help="only re-score stored frames, no GPU")
    ap.add_argument("--scene", default="real", choices=["real", "all"],
                    help="real = leave out shots the scene filter flags (default); all = every shot")
    args = ap.parse_args()
    if not args.summary:
        run(args)
    res = summary(args.scene)
    print(json.dumps({k: v for k, v in res.items() if k != "per_shot"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
