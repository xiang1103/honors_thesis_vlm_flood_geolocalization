#!/usr/bin/env python3
"""Gather the test set's geometry results into one file for the local data_view page
(/depth_test.html, data_view_server.py). No GPU; run after `geometry_depth.py --summary`.

    python3 flood_depth_experiments/depth_detection/site_view.py
    -> scrape_data/experiments/flood_depth/geometry_testset/site_view.json

Per shot: the VLM's C1-C5 answers, every route's shot answer, and per frame every route's
answer (+- or the reason for none) and every object in water, each under both waterlines
(mid-seam and image edge). Plus the summaries' checks. Local only: export_site.py does not
copy the page, and the overlays are served from this folder, not published.
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

os.environ["GEO_SET"] = "testset"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import geometry_depth as g  # noqa: E402
import make_report as mr  # noqa: E402

ROUTES = ["A", "B", "V", "BU", "VU", "R", "BS"]
WATERLINES = ["mid", "edge"]
SUMMARY_KEYS = ["shots", "frames", "shots_skipped_by_scene", "routes", "route_differences_cm", "ruler_check",
                "scale_check", "waterline_check", "combine_check", "vehicle_type_check"]
OUT = g.OUT_DIR / "site_view.json"


def frame_view(s: dict, labels: dict, sid: str, j: int) -> tuple[dict, list]:
    """{route: [depth, err, why]} and the objects, under the current g.WATERLINE."""
    routes, objs = {}, {}
    for r in ROUTES:
        why = g.abstain_reason(s, r)
        if r == "A":
            routes[r] = [g.depth_answer(s, r), None, why]
            continue
        f = g.bv_frame(s, r)
        routes[r] = [f["depth"], f["err_cm"], why]
        dropped = set(f["dropped"])
        for o in g.ref_objects(s, r):
            row = objs.setdefault(o["k"], {"k": o["k"], "phrase": o["phrase"]})
            if r == "B":
                lab = labels.get((sid, j, o["k"]), {})
                e = g.REF_ENTRIES.get(lab.get("entry") or lab.get("entry_vehicle") or "")
                row.update(vlm=lab.get("vlm_object"), entry=e["label"] if e else None,
                           size=e["top_cm"] if e else None, visible=o.get("visible_cm"),
                           method=o.get("method"),
                           also=[g.REF_ENTRIES[t]["label"] for t in (o.get("types") or [])[1:]])
            row[r] = ([o["depth_cm"], o.get("err_cm"), "dropped" if o["k"] in dropped else None]
                      if o["depth_cm"] is not None else [None, None, o["why"]])
    return routes, sorted(objs.values(), key=lambda o: (isinstance(o["k"], str), str(o["k"]).zfill(4)))


def main() -> int:
    frames = g.read_frames(g.config_id())
    labels = g.object_labels()
    vlm = g.read_vlm()
    short = {r["shot_id"]: r for r in json.loads(g.TESTSET_SHORTLIST.read_text(encoding="utf-8"))["shots"]}
    summ = {w: json.loads((g.OUT_DIR / f"summary{'' if w == 'mid' else '_edge'}.json").read_text(encoding="utf-8"))
            for w in WATERLINES}
    shot_ans = {w: {p["id"]: p for p in summ[w]["per_shot"]} for w in WATERLINES}

    shots = []
    for sid, base in shot_ans["mid"].items():
        sh = short.get(sid, {})
        vid, num = sid.split(":")
        v = vlm.get(sid, {})
        c1 = v.get("C1")
        row = {"id": sid, "video_id": vid, "start_s": sh.get("start_s"), "end_s": sh.get("end_s"),
               "source_url": sh.get("source_url"), "embed_url": sh.get("embed_url"),
               "band": sh.get("depth_band"), "orientation": sh.get("orientation"),
               "in_ny": sh.get("in_ny"), "in_nyc": sh.get("in_nyc"),
               "vlm": {"C1": c1 if isinstance(c1, list) else None,
                       **{c: v.get(c) for c in ("C2", "C3", "C4", "C5")}},
               "shot": {w: {r: shot_ans[w].get(sid, {}).get(f"route_{r}_cm") for r in ROUTES} for w in WATERLINES},
               "frames": []}
        j = 0
        while (sid, j) in frames:
            s = frames[(sid, j)]
            fr = {"j": j, "overlay": f"{vid}_{num}_{j}.jpg", "rulers": [], "fix": None}
            for w in WATERLINES:
                g.WATERLINE = w
                fr[w] = dict(zip(("routes", "objects"), frame_view(s, labels, sid, j)))
            g.WATERLINE = "mid"
            fix, _ = g.scale_fix(s)
            fr["fix"] = round(fix, 2) if fix is not None else None
            fr["rulers"] = [{"kind": x["kind"], "px": x["px"], "dist_m": x["dist_m"], "fix": round(x["fix"], 2)}
                            for x in g.scale_rulers(s)]
            row["frames"].append(fr)
            j += 1
        shots.append(row)

    out = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "config": g.config_id(),
           "routes": ROUTES, "route_labels": dict(mr.ROUTES), "reasons": mr.REASONS,
           "summary": {w: {k: summ[w].get(k) for k in SUMMARY_KEYS} for w in WATERLINES},
           "shots": shots}
    tmp = OUT.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, OUT)
    print(f"{len(shots)} shots, {sum(len(s['frames']) for s in shots)} frames -> {OUT} "
          f"({OUT.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
