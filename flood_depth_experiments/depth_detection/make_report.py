#!/usr/bin/env python3
"""One HTML page for the geometry pilot: routes A, B and V next to the VLM, per shot.

Reads geometry_depth.py's stored output for the current config and
object_sizes.py's labels (no GPU) and writes scrape_data/experiments/flood_depth/geometry/report.html,
next to the overlays it links (relative paths, so the folder can be copied
or served as is). No answer is marked right or wrong: the page puts every
method's number and the overlay side by side so people who know flooding
can judge. Local only: the frames are YouTube stills and are never published.

    python3 flood_depth_experiments/depth_detection/make_report.py
    cd scrape_data/experiments/flood_depth/geometry && python3 -m http.server 8770   # then open /report.html
"""
from __future__ import annotations

import html
import json
import os
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from geometry_depth import (SHOT_SET, WATERLINE, FRAME_SOURCE, img_dir, out_name, MAX_REF_SPREAD_CM, frame_paths, OUT_DIR, REF_ENTRIES, REF_TABLE,  # noqa: E402
                            abstain_reason, choose_shots, FRAME_AGREE_CM, FRAME_AGREE_REL, frames_agreement, config_id, depth_answer, object_labels,
                            read_frames, read_vlm, ref_objects, ref_usable, vlm_size, bv_frame, scale_fix, scale_rulers)
from scene_filter import SKIP, read_scenes  # noqa: E402

ROUTES = [("A", "water level − dry-ground plane"),
          ("B", "table size − visible height"),
          ("V", "VLM's size − visible height"),
          ("BU", "route B, UniDepth v2 distances"),
          ("VU", "route V, UniDepth v2 distances"),
          ("R", "scale from a licence plate on the vehicle, or a stop sign on its post"),
          ("BS", "route B, MoGe's scale fixed by a plate / stop sign anywhere in the frame")]
#: full_5cm's shot-level conditions (C1 is per frame, shown in the frame columns)
VLM_SHOT_CONDITIONS = [("C2", "3 frames together"), ("C3", "+ uploader text"),
                       ("C4", "+ typical object heights"), ("C5", "+ detector boxes"),
                       ("C2n", "3 frames, native resolution"), ("C6", "the whole shot as video")]
#: The VLM's direct depth answers (C1-C6, C2n) are hidden from the page (owner, 2026-11-19:
#: the focus is the route methods); True shows them again. Route V's VLM object sizes stay.
SHOW_VLM_DEPTH = False
TITLE = {"pilot": "Geometry depth pilot", "testset": "Geometry depth, test-set shortlist"}[SHOT_SET]
WHICH_SHOTS = {"pilot": "50 random flood shots",
               "testset": "The 400-shot depth test-set shortlist (flood_depth/depth_test_shortlist.py: readable, "
                          "HD, sharp, one per video, spread over depths)"}[SHOT_SET]
#: C6 / C2n (flood_depth/run_video.py): answers per shot + the comparison
VIDEO_DIR = OUT_DIR.parent / "video_c6"


def read_video_c6() -> tuple[dict, dict]:
    p, c = VIDEO_DIR / "answers.jsonl", VIDEO_DIR / "compare.json"
    rows = {}
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                rows[r["id"]] = r
    return rows, (json.loads(c.read_text(encoding="utf-8")) if c.exists() else {})

CSS = """
:root { --bg:#fff; --fg:#1a1a1a; --muted:#666; --line:#ddd; --card:#f6f6f4; --ok:#1d7a3a; --skip:#a33; }
@media (prefers-color-scheme: dark) { :root { --bg:#161616; --fg:#eee; --muted:#999; --line:#333; --card:#202020;
  --ok:#5fc37f; --skip:#e07a7a; } }
body { background:var(--bg); color:var(--fg); font:14px/1.45 system-ui, sans-serif; margin:0 auto;
  max-width:1500px; padding:16px; }
h1 { font-size:22px; margin:0 0 4px; } h2 { font-size:17px; margin:28px 0 8px; }
.muted { color:var(--muted); } table { border-collapse:collapse; margin:8px 0; }
td, th { border-bottom:1px solid var(--line); padding:4px 10px; text-align:left; vertical-align:top; }
th { font-weight:600; } .num { text-align:right; font-variant-numeric:tabular-nums; }
.shot { background:var(--card); border-radius:8px; padding:10px 12px; margin:14px 0; overflow-x:auto; }
.shot h3 { font-size:15px; margin:0 0 6px; } .skip { color:var(--skip); font-weight:600; }
.ans { color:var(--ok); font-weight:600; } img { max-width:100%; display:block; margin:4px 0; border-radius:4px; }
.frames td { width:33%; } .frames img { width:100%; max-width:480px; }
.obj td, .obj th { font-size:12.5px; padding:3px 8px; } .obj img { height:64px; width:auto; margin:0; }
details { margin:8px 0; } summary { cursor:pointer; } ul.muted { margin:4px 0 8px; padding-left:20px; }
.legend span { display:inline-block; padding:1px 8px; border-radius:3px; margin-right:6px; color:#000; }
nav label { margin-right:14px; cursor:pointer; }
"""
JS = """
const boxes = document.querySelectorAll('nav input');
for (const box of boxes) box.addEventListener('change', () => {
  const on = {}; boxes.forEach(b => on[b.value] = b.checked);
  document.querySelectorAll('.shot').forEach(s => {
    const hide = (on.A && !s.dataset.a) || (on.B && !s.dataset.b) || (on.V && !s.dataset.v) || (on.BU && !s.dataset.bu) || (on.VU && !s.dataset.vu) || (on.R && !s.dataset.r) || (on.BS && !s.dataset.bs)
      || (on.real && s.dataset.skip);
    s.style.display = hide ? 'none' : '';
  });
});
"""


#: abstain codes -> plain words (frame level and object level)
REASONS = {
    "no_second_depth": "no UniDepth depth on this object",
    "rulers_disagree": "two plates / stop signs in the frame give scale fixes more than 1.5x apart",
    "no_scale_ruler": "no usable licence plate / stop sign in the frame to fix MoGe's scale",
    "person_no_ruler": "person: route R does not measure people (pose in B needs no scale)",
    "no_ruler": "no licence plate found on it",
    "tyre_not_ruler": "tyre: route R uses licence plates only",
    "stop_low_score": "stop sign: SAM 3 score under 0.8",
    "no_post": "stop sign: no post found under it",
    "post_not_in_water": "stop sign: its post does not reach the water",
    "ruler_not_inside": "plate / tyre not inside the object's mask",
    "ruler_cut_off": "plate / tyre cut off by the frame",
    "ruler_under_water": "plate under the waterline",
    "ruler_wrong_shape": "plate: wrong width / height ratio",
    "ruler_too_small": "plate / tyre under 8 px",
    "no_tyre_size": "no tyre size for this vehicle type",
    "no_hub": "tyre: hub row not visible",
    "wheel_oblique": "tyre seen at an angle (oval)",
    "no_water": "no flood water found",
    "error": "processing error",
    "not_measured": "not measured (older run)",
    "no_dry_ground": "no dry ground to fit",
    "plane_fit_poor": "dry ground is not flat",
    "shore_only": "water touches only ground, no object",
    "no_waterline": "no waterline found",
    "level_not_flat": "waterline heights disagree",
    "contact_below_ground": "waterline below the ground",
    "implausible": "implausible result",
    "no_object_in_water": "no reference object in water",
    "not_labelled": "VLM not asked yet",
    "top_cut_off": "object's top is cut off by the frame",
    "top_hidden": "VLM: object's top is hidden",
    "not_in_table": "VLM: not a table object",
    "size_varies": "table: size varies too much",
    "no_vlm_size": "VLM gave no usable height",
    "visible_taller_than_size": "visible part taller than the object's height",
    "no_pose": "person: no keypoints",
    "person_too_small": "person too small for keypoints",
    "legs_below_waterline": "person: legs seen below the waterline",
    "torso_not_seen": "person: shoulders and hips not both seen above water",
    "not_upright": "person not standing upright",
    "objects_disagree": f"objects disagree (no majority within ±{MAX_REF_SPREAD_CM / 2:g} cm)",
}


#: how an object's depth was found (route B/V cells)
METHOD = {
    "top": "",
    "pose": "<br><span class='muted'>keypoints: {fraction:.0%} of {size_cm:g} cm under water</span>",
    "hub": "<br><span class='muted'>top hidden; hub: {size_cm:g}/2 − {visible_cm:g} cm</span>",
    "ruler": "<br><span class='muted'>{ruler}: {cm_per_px:.2f} cm/px (MoGe {moge_cm_per_px:.2f}); "
             "{size_cm:g} − {visible_cm:g}</span>",
    "stop_sign": "<br><span class='muted'>stop sign face: {cm_per_px:.2f} cm/px; "
                 "mount {size_cm:g} − {visible_cm:g}</span>",
    "tyre_self": "<br><span class='muted'>own width: {cm_per_px:.2f} cm/px (MoGe {moge_cm_per_px:.2f}); "
                 "{size_cm:g}/2 − {visible_cm:g}</span>",
}


def reason(code: str | None) -> str:
    return html.escape(REASONS.get(code or "", code or "?"))


def fmt(v) -> str:
    return "--" if v is None else (f"{v:g}" if isinstance(v, (int, float)) else html.escape(str(v)))


_SELECTION: dict | None = None


def slice_note(sid: str, j: int) -> str:
    """'slices' frames: the frame's time and whether it was picked or the slice's centre fallback."""
    global _SELECTION
    if FRAME_SOURCE != "slices":
        return ""
    if _SELECTION is None:
        path = OUT_DIR / "slices" / "selection.jsonl"
        _SELECTION = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    row = json.loads(line)
                    _SELECTION[row["id"]] = row.get("frames") or []
    fr = _SELECTION.get(sid, [])
    if j >= len(fr):
        return ""
    f = fr[j]
    return (f"<br><span class='muted'>{f['t']:.1f} s, " + ("picked" if f["picked"] else "fallback")
            + f", {f['n_in_water']} in water</span>")


def frame_cell(r: dict | None, route: str) -> str:
    if r is None:
        return '<span class="muted">not run</span>'
    d = depth_answer(r, route)
    why = abstain_reason(r, route)
    ds = sorted(o["depth_cm"] for o in ref_objects(r, route) if o["depth_cm"] is not None) if route != "A" else []
    span = (f"{len(ds)} object{'s' * (len(ds) > 1)}" + (f", {ds[0]:g}–{ds[-1]:g} cm" if len(ds) > 1 else "")) \
        if ds else ""
    if d is None:
        extra = f"<br><span class='muted'>{span}</span>" if why == "objects_disagree" else ""
        return f"<span class='muted'>{reason(why)}</span>{extra}"
    err = bv_frame(r, route)["err_cm"] if route != "A" else None
    pm = f" ± {err:g}" if err is not None else ""
    return f"<span class='ans'>{d:g}{pm} cm</span>" + (f"<br><span class='muted'>{span}</span>" if span else "")


def objects_table(sid: str, frames: dict, n: int) -> str:
    """Every object routes B/V looked at in this shot (n frames), with both sizes and depths."""
    labels = object_labels()
    rows = []
    for j in range(n):
        r = frames.get((sid, j))
        if not r or "objects_b" not in r:
            continue
        b = {o["k"]: o for o in ref_objects(r, "B")}
        v = {o["k"]: o for o in ref_objects(r, "V")}
        bu = {o["k"]: o for o in ref_objects(r, "BU")}
        vu = {o["k"]: o for o in ref_objects(r, "VU")}
        rr = {o["k"]: o for o in ref_objects(r, "R")}
        bs = {o["k"]: o for o in ref_objects(r, "BS")}
        drop = {x: set(bv_frame(r, x)["dropped"]) for x in ("B", "V", "BU", "VU", "R", "BS")}
        fix, _ = scale_fix(r)
        if fix is not None:
            rows.append(f"<tr><td>{j + 1}</td><td colspan='15' class='muted'>route BS: MoGe's distances × {fix:.2f}, from "
                        + ", ".join(f"{x['kind']} {x['px']} px at {x['dist_m']:.1f} m (MoGe {x['moge_cm']:g} cm → ×{x['fix']:.2f})"
                                    for x in scale_rulers(r)) + "</td></tr>")
        vid, num = sid.split(":")

        def dcell(x, route, drop=drop):
            if x["depth_cm"] is None:
                return f"<span class='muted'>{reason(x['why'])}</span>"
            if x["k"] in drop[route]:
                return f"<s>{x['depth_cm']:g}</s> <span class='muted'>outlier, dropped</span>"
            pm = f" <span class='muted'>±{x['err_cm']:g}</span>" if x.get("err_cm") is not None else ""
            return f"<span class='ans'>{x['depth_cm']:g}</span>{pm}" + METHOD.get(x["method"], "").format(**x)
        for o in r["objects_b"]:
            k = o["k"]
            lab = labels.get((sid, j, k), {})
            e = REF_ENTRIES.get(lab.get("entry") or lab.get("entry_vehicle") or "")
            via = " <span class='muted'>(vehicle-type question)</span>" if not lab.get("entry") and e else ""
            crop = Path(img_dir("crops")) / f"{vid}_{num}_{j}_{k}.jpg"
            img = (f"<img loading='lazy' src='{crop.as_posix()}' alt=''>" if (OUT_DIR / crop).exists() else "")
            ent = (f"{html.escape(e['label'])}{via} <span class='muted'>{e['top_cm']} cm ({e['min_cm']}–{e['max_cm']})"
                   f"{'' if ref_usable(e) else ', not used: size varies'}</span>") if e else \
                ("<span class='muted'>none / can't tell</span>" if lab else "<span class='muted'>not asked</span>")

            more = [REF_ENTRIES[i]["label"] for i in (b[k].get("types") or [])[1:]]
            if more:
                ent += (f"<br><span class='muted'>could also be (vehicle-type question): "
                        f"{html.escape(', '.join(more))} → wider ±</span>")
            vsz = fmt(vlm_size(lab)) if vlm_size(lab) is not None or lab.get("vlm_top_cm") is None \
                else "<span class='muted'>implausible</span>"
            rows.append(
                f"<tr><td>{j + 1}</td><td>{k}</td><td>{img}</td><td>{html.escape(o['phrase'])}</td>"
                f"<td>{fmt(lab.get('vlm_object'))}</td><td>{fmt({True: 'yes', False: 'no'}.get(lab.get('top_visible')))}</td>"
                f"<td>{ent}</td><td class='num'>{vsz}</td>"
                f"<td class='num'>{o['visible_cm']:g} <span class='muted'>({o['visible_px']:g} px, {o['dist_m']:g} m"
                + (f", seam {o['seam_px']:g} px ≈ ±{o['seam_px'] * o['cm_per_px'] / 2:.0f} cm" if o.get("seam_px") else "")
                + f")</span></td><td class='num'>{dcell(b[k], 'B')}</td><td class='num'>{dcell(v[k], 'V')}</td>"
                + (f"<td class='num'>{o['visible_cm_u']:g} <span class='muted'>({o['dist_m_u']:g} m)</span></td>"
                   if "visible_cm_u" in o else "<td class='num muted'>–</td>")
                + f"<td class='num'>{dcell(bu[k], 'BU')}</td><td class='num'>{dcell(vu[k], 'VU')}</td>"
                + f"<td class='num'>{dcell(rr[k], 'R')}</td><td class='num'>{dcell(bs[k], 'BS')}</td></tr>")
        for x in (o for o in ref_objects(r, "R") if o["entry"] == "stop_sign"):
            rows.append(f"<tr><td>{j + 1}</td><td>{x['k']}</td><td></td><td>stop sign</td>"
                        "<td colspan='10' class='muted'>measures its own post (route R only)</td>"
                        f"<td class='num'>{dcell(x, 'R')}</td><td></td></tr>")
    if not rows:
        return "<p class='muted'>No reference object standing in water in any frame.</p>"
    return (f"<details><summary>Objects in water used by routes B / V / R / BS ({len(rows)})</summary><table class='obj'><tr><th>frame</th><th>#</th><th>object</th><th>SAM 3 phrase</th>"
            "<th>VLM: what it is</th><th>top visible</th><th>table entry (VLM's pick) → size</th>"
            "<th class='num'>VLM size cm</th><th class='num'>visible cm</th><th class='num'>B depth cm</th>"
            "<th class='num'>V depth cm</th><th class='num'>visible cm, UniDepth</th>"
            "<th class='num'>BU depth cm</th><th class='num'>VU depth cm</th><th class='num'>R depth cm</th>"
            "<th class='num'>BS depth cm</th></tr>" + "".join(rows) + "</table></details>")


def main() -> int:
    shots = choose_shots(0, 0)
    scenes = read_scenes()
    vlm = read_vlm()
    c6_rows, c6_cmp = read_video_c6()
    for sid, r in c6_rows.items():
        vlm.setdefault(sid, {}).update({k: r.get(k) for k in ("C6", "C2n")}, c6_frames=r.get("n_frames"))
    frames = read_frames(config_id())
    p = OUT_DIR / out_name("summary", "json")
    summ = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    sr = summ.get("routes", {})

    out = [f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' "
           f"content='width=device-width,initial-scale=1'><title>{TITLE}</title>"
           f"<style>{CSS}</style></head><body>",
           f"<h1>{TITLE}</h1>",
           ("<p><b>Frames: 320-px scan frames.</b> The same shots at native resolution (the default): "
            "<a href='report.html'>report.html</a></p>"
            if FRAME_SOURCE == "scan" else
            "<p><b>Frames: one per ~1 s slice of the shot (3-8 per shot), each the candidate where SAM 3 "
            "finds the most objects standing in water</b> (native resolution; slice_frames.py). The same shots "
            "at the scan's 3 fixed times: <a href='report.html'>report.html</a></p>"
            if FRAME_SOURCE == "slices" else
            "<p><b>Frames: native resolution</b> (re-extracted from the video, up to 720p). The 320-px scan "
            "frames: <a href='report_scan.html'>report_scan.html</a></p>"),
           ("<p><b>Waterline: mid-seam</b> (halfway between SAM 3's object mask and the water). The same with the "
            "waterline found in the image (sharpest colour change in the seam): <a href='report_edge.html'>report_edge.html</a></p>"
            if WATERLINE == "mid" else
            "<p><b>Waterline: image edge</b> (sharpest colour change in the seam; mid-seam where no clear edge). "
            "Mid-seam: <a href='report.html'>report.html</a></p>"),
           f"<p class='muted'>{WHICH_SHOTS}, 3 frames each; MoGe-2 for 3D, SAM 3 for masks. "
           "No answer is checked against ground truth -- they are shown side by side for people to judge. "
           "Design: docs/water_depth_segmentation.md.</p>"
           "<ul class='muted'><li><b>A</b> -- water level minus the dry-ground plane, where water touches objects.</li>"
           "<li><b>B</b> -- for each object standing in water: its height from the size table (the VLM says which "
           "entry it is) minus the part visible above the water.</li>"
           "<li><b>V</b> -- the same, but the height is the VLM's own estimate, asked without the table.</li>"
           "<li><b>R</b> -- like B, but centimetres per pixel come from a licence plate (US 30.5 cm / EU 52 cm "
           "wide) on the same vehicle, not from MoGe's distance. A plate is tied to its vehicle by position "
           "(inside its mask, above its waterline). A stop sign measures its own post: face 76.2 cm tall, "
           "bottom mounted 213 cm (7 ft, the MUTCD minimum in towns) above the road edge; depth = 213 − "
           "(sign bottom to the waterline at the post) × the face's cm per pixel.</li>"
           "<li>Objects whose top is hidden: <b>people</b> use pose keypoints (where on the body the water "
           "reaches × stature); <b>tyres</b> under a wheel arch use the hub row (half the diameter).</li>"
           "<li>B, BU, R and BS give a frame one answer: the objects' depths weighed by 1 / range² (each object's ± "
           "= half its table size range + half its waterline seam, + the ruler's error for R), after dropping objects "
           f"more than {MAX_REF_SPREAD_CM / 2:g} cm and more than their own ± from the weighted median -- only if the kept "
           "objects hold most of the weight. The ± on the answer combines the kept objects'. V and VU (no size "
           "ranges): the plain median, same drop rule.</li></ul>",
           "<p class='legend'><span style='background:#2870ff'>water</span><span style='background:#28c846'>dry "
           "ground</span><span style='background:#ff961e'>objects</span><span style='background:#ff0000'>A: "
           "contact</span><span style='background:#ffeb00'>A: shore</span><span style='background:#ff00ff'>B/V: "
           "object box, top to waterline, numbered</span><span style='background:#ffff00;color:#000'>"
           "keypoints / tyre hub</span></p>",
           f"<h2>Summary</h2><p class='muted'>{fmt(summ.get('shots'))} shots scored, "
           f"{fmt(summ.get('shots_skipped_by_scene'))} left out by the scene filter.</p>"
           "<table><tr><th></th>" + "".join(f"<th class='num'>route {r}</th>" for r, _ in ROUTES) + "</tr>"]
    out.append("<tr><td>shots with an answer</td>"
               + "".join(f"<td class='num'>{fmt(sr.get(r, {}).get('shots_with_answer'))}</td>" for r, _ in ROUTES)
               + "</tr></table>")
    rc = summ.get("ruler_check") or {}
    if rc:
        out.append(f"<p class='muted'>Route R: {rc.get('objects_with_ruler')} objects measured with a ruler "
                   f"({', '.join(f'{k} {v}' for k, v in (rc.get('rulers') or {}).items())}). MoGe's cm per pixel ÷ "
                   f"the ruler's, quartiles {rc.get('moge_over_ruler_scale_q25_50_75')} (1 = the same scale).</p>")
    cc = summ.get("combine_check") or {}
    if cc:
        out.append("<p class='muted'>Frame answers weigh objects by their size range (a cone counts more than a car): "
                   + "; ".join(f"{k}: {v['frames_weighted']} frames answered (plain median {v['frames_median']}), "
                               f"moved {v['moved_5cm_or_more']} of {v['frames_both']} by ≥ 5 cm, ± median {v['err_cm_q25_50_75'][1] if v['err_cm_q25_50_75'] else '–'} cm"
                               for k, v in cc.items()) + ". Route V's sizes are the VLM's own, with no range: plain median.</p>")
    vt = summ.get("vehicle_type_check") or {}
    if vt.get("vehicles_with_answer"):
        out.append(f"<p class='muted'>Vehicle type, asked again with a second choice: {vt['vehicles_with_answer']} vehicles; "
                   f"best answer = the table pick on {vt['first_is_table_pick']}, a second type on {vt['gave_second']}, "
                   f"cannot tell on {vt['cannot_tell']}; ± widened on {vt['range_widened']} (median ± "
                   f"{vt['err_cm_median_table_range']} → {vt['err_cm_median_with_types']} cm).</p>")
    wc = summ.get("waterline_check") or {}
    if wc:
        rg = wc.get("object_depth_range_cm") or {}
        out.append(f"<p class='muted'>Waterline: a clear image edge on {wc.get('edge_found')} of {wc.get('objects')} objects; "
                   f"edge − mid-seam, px, 10/25/50/75/90th {wc.get('edge_minus_mid_px_q10_25_50_75_90')} (negative = higher); "
                   f"{wc.get('edge_inside_seam')} inside the seam. Objects in one frame (same water), range of their depths, "
                   f"median: " + ", ".join(f"{k} {v['median']} cm ({v['frames']} frames)" for k, v in rg.items())
                   + f" -- with the {wc.get('waterline_read')} waterline.</p>")
    sc = summ.get("scale_check") or {}
    if sc:
        out.append(f"<p class='muted'>Route BS: {sc.get('frames_with_ruler')} frames have a usable ruler "
                   f"({', '.join(f'{k} {v}' for k, v in (sc.get('rulers') or {}).items())}); MoGe's correction per frame, "
                   f"10/25/50/75/90th percentiles {sc.get('frame_fix_q10_25_50_75_90')} (1 = MoGe's scale as is), "
                   f"{sc.get('frames_fix_outside_0.8_1.25')} frames outside ×0.8–1.25. Two-ruler test: "
                   f"{sc.get('frames_with_two_rulers')} frames with two rulers, {sc.get('ordered_pairs')} pairs; one ruler's "
                   f"correction predicts the other's size at {sc.get('pair_predicted_over_true_q10_25_50_75_90')} × its "
                   f"true size (10/25/50/75/90th); within 10%: {sc.get('pairs_within_10pct')}, within 25%: "
                   f"{sc.get('pairs_within_25pct')}.</p>")
    diffs = summ.get("route_differences_cm", {})
    if diffs:
        out.append("<p class='muted'>Same frame answered by two routes: " + "; ".join(
            f"{k.replace('_minus_', ' − ')}: {d['n_frames']} frames, median {fmt(d['median'])} cm, "
            f"median |diff| {fmt(d['abs_median'])} cm" for k, d in diffs.items()) + "</p>")

    chk = summ.get("vlm_size_check") or {}
    out.append("<details><summary><b>VLM heights vs the table</b></summary><p class='muted'>For every object where the VLM picked a table "
               "entry, its own size answer (asked separately, without the table) next to the table's size. "
               f"{fmt(chk.get('objects'))} objects; median |VLM − table| {fmt(chk.get('abs_error_median_cm'))} cm; "
               f"VLM inside the table's range: {fmt(chk.get('share_inside_table_range'))}.</p>"
               "<table><tr><th>entry</th><th class='num'>n</th><th class='num'>table cm (range)</th>"
               "<th class='num'>VLM median cm</th><th class='num'>median VLM − table</th>"
               "<th class='num'>median |VLM − table|</th><th class='num'>VLM inside range</th></tr>")
    for eid, d in chk.get("by_entry", {}).items():
        out.append(f"<tr><td>{html.escape(REF_ENTRIES[eid]['label'])}</td><td class='num'>{d['n']}</td>"
                   f"<td class='num'>{d['table_cm']} ({d['range_cm'][0]}–{d['range_cm'][1]})</td>"
                   f"<td class='num'>{d['vlm_median_cm']:g}</td><td class='num'>{d['vlm_minus_table_median_cm']:g}</td>"
                   f"<td class='num'>{d['abs_error_median_cm']:g}</td>"
                   f"<td class='num'>{d['vlm_inside_table_range']} / {d['n']}</td></tr>")
    out.append("</table></details>")

    out.append("<details><summary><b>The size table</b> (reference_sizes.json, "
               f"{len(REF_TABLE['entries'])} entries; used = fixed size, half-range ≤ "
               f"{REF_TABLE['max_half_range_cm']} cm, stands on the flooded ground)</summary>"
               "<table><tr><th>entry</th><th>SAM 3 phrases</th><th class='num'>top cm</th><th class='num'>range</th>"
               "<th>basis</th><th>used</th><th>source</th></tr>")
    for e in REF_TABLE["entries"]:
        out.append(f"<tr><td>{html.escape(e['label'])}</td><td>{html.escape(', '.join(e['phrases']))}</td>"
                   f"<td class='num'>{e['top_cm']}</td><td class='num'>{e['min_cm']}–{e['max_cm']}</td>"
                   f"<td>{e['basis']}</td><td>{'yes' if ref_usable(e) else 'no'}</td>"
                   f"<td class='muted'>{html.escape(e['source'])}</td></tr>")
    out.append("</table></details>")

    if c6_cmp and SHOW_VLM_DEPTH:
        out.append("<h2>Whole shot as video (C6)</h2><p class='muted'>The VLM is given the whole shot as a "
                   "video: native resolution, 2 frames per second (at most 64), with timestamps -- median "
                   f"{fmt(c6_cmp.get('frames_per_shot_median'))} frames per shot. C2n is C2 (the same 3 frames "
                   "together) grabbed from the native video, so C2n − C2 is resolution only and C6 − C2n is "
                   f"the rest of the shot. {c6_cmp.get('shots')} shots; midpoints of the intervals, cm.</p>")
        out.append("<table><tr><th>condition</th><th class='num'>interval</th><th class='num'>X</th>"
                   "<th class='num'>median cm</th></tr>")
        for c, a in c6_cmp["answers"].items():
            out.append(f"<tr><td>{c}</td><td class='num'>{a['interval']}</td><td class='num'>{a['X']}</td>"
                       f"<td class='num'>{fmt(a['median_cm'])}</td></tr>")
        out.append("</table><table><tr><th>pair (same shot)</th><th class='num'>n</th><th class='num'>median "
                   "diff</th><th class='num'>median abs diff</th><th class='num'>within 5 cm</th></tr>")
        for k, d in c6_cmp["differences_cm"].items():
            if d.get("n"):
                out.append(f"<tr><td>{html.escape(k.replace('geo_', 'route '))}</td><td class='num'>{d['n']}</td>"
                           f"<td class='num'>{d['median']}</td><td class='num'>{d['abs_median']}</td>"
                           f"<td class='num'>{round(100 * d['within_5cm'])}%</td></tr>")
        out.append("</table>")

    out.append("<h2>Shots</h2><nav><label><input type='checkbox' value='A'> only shots route A answers</label>"
               "<label><input type='checkbox' value='B'> only shots route B answers</label>"
               "<label><input type='checkbox' value='V'> only shots route V answers</label>"
               "<label><input type='checkbox' value='BU'> only shots route BU answers</label>"
               "<label><input type='checkbox' value='R'> only shots route R answers</label>"
               "<label><input type='checkbox' value='VU'> only shots route VU answers</label>"
               "<label><input type='checkbox' value='BS'> only shots route BS answers</label>"
               "<label><input type='checkbox' value='real'> hide scene-filtered shots</label></nav>")

    nfr = {s["id"]: len(frame_paths(s)) for s in shots}         # 3, or 3-8 for 'slices'

    def answered(sid: str, route: str) -> bool:
        return any(depth_answer(frames.get((sid, j)) or {}, route) is not None for j in range(nfr[sid]))

    order = sorted(shots, key=lambda s: (-sum(answered(s["id"], r) for r, _ in ROUTES), s["id"]))
    for shot in order:
        sid = shot["id"]
        vid, num = sid.split(":")
        n = nfr[sid]
        scene = scenes.get(sid)
        skip = scene in SKIP
        v = vlm.get(sid, {})
        flags = " ".join(f"data-{r.lower()}='{'1' if answered(sid, r) else ''}'" for r, _ in ROUTES)
        out.append(f"<div class='shot' {flags} data-skip='{'1' if skip else ''}'>"
                   f"<h3>{html.escape(sid)} "
                   f"<a href='https://www.youtube.com/watch?v={html.escape(vid)}' target='_blank'>video</a> "
                   + (f"<span class='skip'>scene: {html.escape(scene)} (left out of the summary)</span>" if skip
                      else f"<span class='muted'>scene: {html.escape(scene or 'unlabelled')}</span>")
                   + "</h3>")
        out.append("<table class='frames'><tr><th></th>"
                   + "".join(f"<th>frame {j + 1}{slice_note(sid, j)}</th>" for j in range(n)) + "</tr>")
        for kind, label in (("frames", "original"), ("overlays", "masks")):
            cells = []
            for j in range(n):
                img = Path(img_dir(kind)) / f"{vid}_{num}_{j}.jpg"
                cells.append(f"<td><a href='{img.as_posix()}' target='_blank'><img loading='lazy' "
                             f"src='{img.as_posix()}' alt='{label} {j + 1}'></a></td>"
                             if (OUT_DIR / img).exists() else "<td class='muted'>--</td>")
            out.append(f"<tr><td>{label}</td>{''.join(cells)}</tr>")
        for route, what in ROUTES:
            out.append(f"<tr><td>route {route} <span class='muted'>({what})</span></td>"
                       + "".join(f"<td>{frame_cell(frames.get((sid, j)), route)}</td>"
                                 for j in range(n)) + "</tr>")
        shot_cells = []
        for route, _what in ROUTES:
            ans = [d for d in (depth_answer(frames.get((sid, j)) or {}, route) for j in range(n)) if d is not None]
            if not ans:
                continue
            label, within = frames_agreement(ans)
            tip = {"agree": "most frames lie near the median", "disagree": "most frames lie far from the median",
                   "one_frame": "only one frame answered"}[label]
            shot_cells.append(f"{route} <b>{fmt(round(statistics.median(ans), 1))}</b> "
                              f"<span class='{'skip' if label == 'disagree' else 'muted'}' title='{tip}'>"
                              f"({label.replace('_', ' ')}, {within}/{len(ans)} frames near)</span>")
        if shot_cells:
            out.append(f"<tr><td>shot answer <span class='muted'>(median of frames; frames near = within "
                       f"max({FRAME_AGREE_CM:g} cm, {FRAME_AGREE_REL:.0%}) of it)</span></td><td colspan='{n}'>"
                       + " &nbsp;·&nbsp; ".join(shot_cells) + "</td></tr>")
        if SHOW_VLM_DEPTH:
            c1 = v.get("C1") or []
            out.append("<tr><td>VLM C1 <span class='muted'>(one frame)</span></td>"
                       + "".join(f"<td>{fmt(c1[j] if j < len(c1) and FRAME_SOURCE != 'slices' else None)}</td>"
                                 for j in range(n))
                       + "</tr>")
            out.append("<tr><td>VLM, whole shot</td><td colspan='" + str(n) + "'>" + " &nbsp;·&nbsp; ".join(
                f"<span title='{html.escape(what)}'>{cond} <b>{fmt(v.get(cond))}</b></span>"
                for cond, what in VLM_SHOT_CONDITIONS) + " <span class='muted'>(C2 3 frames, C3 + text, "
                "C4 + typical heights, C5 + boxes, C2n 3 native frames, C6 whole shot as video"
                + (f", {v['c6_frames']} frames" if v.get("c6_frames") else "") + ")</span></td></tr>")
        out.append("</table>")
        out.append(objects_table(sid, frames, n))
        out.append("</div>")
    out.append(f"<script>{JS}</script></body></html>")

    path = OUT_DIR / out_name("report", "html")
    tmp = path.with_suffix(".html.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        fh.write("\n".join(out))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    print(f"-> {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
