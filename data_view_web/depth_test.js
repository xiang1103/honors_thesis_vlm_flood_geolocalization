"use strict";
// /depth_test.html: geometry depth routes on the test set. Reads /api/depth_test.json
// (flood_depth_experiments/depth_detection/site_view.py). Local only: not exported.

const PAGE_SIZE = 12;
const OBJECT_ROUTES = ["B", "V", "BU", "VU", "R", "BS"];
const VLM_CONDS = ["C1", "C2", "C3", "C4", "C5"];
const state = { data: null, page: 0, list: [] };
const $ = (id) => document.getElementById(id);
// Header names: which depth model a route reads its distances from.
const ROUTE_NAMES = { B: "B (MoGe)", V: "V (MoGe)", BU: "BU (UniDepth)", VU: "VU (UniDepth)" };
const rname = (r) => ROUTE_NAMES[r] || r;

function node(tag, cls, text) {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}
const fmt = (v) => (v === null || v === undefined ? "–" : (typeof v === "number" ? +v.toFixed(1) : v));
const reason = (code) => (code && state.data.reasons[code]) || code || "";
const wl = () => $("waterline").value;
const showVlm = () => $("showVlm").checked;

function settings() {
  const read = (k) => { try { return localStorage.getItem("depth_test." + k); } catch { return null; } };
  for (const id of ["waterline", "band", "routeFilter", "sortOrder"]) {
    const v = read(id);
    if (v && [...$(id).options].some((o) => o.value === v)) $(id).value = v;
  }
  $("showVlm").checked = read("showVlm") === "1";
}
function save() {
  try {
    for (const id of ["waterline", "band", "routeFilter", "sortOrder"]) localStorage.setItem("depth_test." + id, $(id).value);
    localStorage.setItem("depth_test.showVlm", showVlm() ? "1" : "0");
  } catch { /* storage blocked: settings just aren't remembered */ }
}

// ---------- header + summary ----------

function renderLegend() {
  const dl = $("routeLegend");
  dl.replaceChildren();
  for (const r of state.data.routes) {
    dl.append(node("dt", "", rname(r)), node("dd", "", state.data.route_labels[r] || ""));
  }
}

function renderSummary() {
  const s = state.data.summary[wl()];
  $("summary").textContent = `${s.shots} shots, ${s.frames} frames (${s.shots_skipped_by_scene || 0} left out by the `
    + `scene filter) · config ${state.data.config} · built ${state.data.generated_at.slice(0, 16).replace("T", " ")} UTC`;

  const t = $("routeTable");
  t.replaceChildren();
  const head = ["route", "frames answered", "shots answered", "all frames answered", "within-shot spread, median cm",
    ...(showVlm() ? ["route − VLM C4, median cm"] : []), "most common reasons for no answer"];
  const tr = node("tr");
  head.forEach((h, i) => tr.append(node("th", i && i < head.length - 1 ? "num" : "", h)));
  t.append(tr);
  for (const r of state.data.routes) {
    const v = s.routes[r] || {};
    const reasons = Object.entries(v.abstain_reasons || {}).filter(([k]) => k !== "answered")
      .sort((a, b) => b[1] - a[1]).slice(0, 3).map(([k, n]) => `${reason(k)} (${n})`).join("; ");
    const row = node("tr");
    row.append(node("td", "", rname(r)), node("td", "num", `${v.frames_answered} (${Math.round(100 * v.frames_answered_share)}%)`),
      node("td", "num", v.shots_with_answer), node("td", "num", v.shots_all_3_answered),
      node("td", "num", fmt(v.within_shot_spread_cm && v.within_shot_spread_cm.geometry_median)));
    if (showVlm()) row.append(node("td", "num", fmt(v.geometry_minus_vlm_cm && v.geometry_minus_vlm_cm.C4_median)));
    row.append(node("td", "why", reasons));
    t.append(row);
  }

  const p = $("pairTable");
  p.replaceChildren();
  const ph = node("tr");
  ["routes", "frames", "median difference cm", "median |difference| cm"].forEach((h, i) => ph.append(node("th", i ? "num" : "", h)));
  p.append(ph);
  for (const [k, d] of Object.entries(s.route_differences_cm || {})) {
    const row = node("tr");
    row.append(node("td", "", k.split("_minus_").map(rname).join(" − ")), node("td", "num", d.n_frames),
      node("td", "num", fmt(d.median)), node("td", "num", fmt(d.abs_median)));
    p.append(row);
  }

  const ul = $("checks");
  ul.replaceChildren();
  const li = (title, text) => { const el = node("li"); el.append(node("b", "", title + ": "), text); ul.append(el); };
  const sc = s.scale_check;
  if (sc) {
    li("MoGe's scale, per frame (route BS)", `${sc.frames_with_ruler} frames hold a licence plate or stop sign (`
      + Object.entries(sc.rulers).map(([k, n]) => `${k} ${n}`).join(", ") + `). Correction true / MoGe, 10/25/50/75/90th `
      + `percentiles ${sc.frame_fix_q10_25_50_75_90.join(", ")} (1 = MoGe's scale as is); ${sc["frames_fix_outside_0.8_1.25"]} `
      + "frames outside ×0.8–1.25.");
    li("Two-ruler test", `${sc.frames_with_two_rulers} frames with two or more rulers, ${sc.ordered_pairs} pairs. One ruler's `
      + `correction predicts the other's size at ${sc.pair_predicted_over_true_q10_25_50_75_90.join(", ")} × its true size `
      + `(10/25/50/75/90th); within 10%: ${sc.pairs_within_10pct}, within 25%: ${sc.pairs_within_25pct}.`);
  }
  const rc = s.ruler_check;
  if (rc) {
    li("Route R", `${rc.objects_with_ruler} objects measured with a plate / stop sign; MoGe's cm per pixel ÷ the ruler's, `
      + `quartiles ${rc.moge_over_ruler_scale_q25_50_75.join(", ")}.`);
  }
  const wc = s.waterline_check;
  if (wc) {
    li("Waterline", `a clear image edge on ${wc.edge_found} of ${wc.objects} objects; edge − mid-seam, px, 10/25/50/75/90th `
      + `${wc.edge_minus_mid_px_q10_25_50_75_90.join(", ")} (negative = higher); ${wc.edge_inside_seam} inside the seam.`);
  }
  const cc = s.combine_check;
  if (cc) {
    li("Objects weighed by their size range", Object.entries(cc).map(([k, v]) => `${k}: ${v.frames_weighted} frames `
      + `(plain median ${v.frames_median}), ± quartiles ${(v.err_cm_q25_50_75 || []).join(" / ")} cm`).join("; ") + ".");
  }
  const vt = s.vehicle_type_check;
  if (vt && vt.vehicles_with_answer) {
    li("Vehicle type, asked again", `${vt.vehicles_with_answer} vehicles; best type = the table pick on `
      + `${vt.first_is_table_pick}; a second type on ${vt.gave_second}; cannot tell ${vt.cannot_tell}; ± widened on `
      + `${vt.range_widened} (median ± ${vt.err_cm_median_table_range} → ${vt.err_cm_median_with_types} cm).`);
  }
}

// ---------- filters ----------

function fillOptions() {
  const bands = [...new Set(state.data.shots.map((s) => s.band).filter(Boolean))].sort();
  for (const b of bands) $("band").append(new Option(b, b));
  for (const r of state.data.routes) {
    $("routeFilter").append(new Option(`route ${rname(r)} answers`, "y:" + r), new Option(`route ${rname(r)} gives no answer`, "n:" + r));
  }
  $("routeFilter").append(new Option("B and R both answer", "both:B:R"), new Option("B and BS both answer", "both:B:BS"));
}

function shotAns(s, r) { return s.shot[wl()][r]; }
function gap(s, a, b) {
  const x = shotAns(s, a), y = shotAns(s, b);
  return x === null || y === null ? -1 : Math.abs(x - y);
}

function applyFilters() {
  const band = $("band").value, rf = $("routeFilter").value, q = $("search").value.trim().toLowerCase();
  let list = state.data.shots.filter((s) => {
    if (band !== "all" && s.band !== band) return false;
    if (q && !s.id.toLowerCase().includes(q)) return false;
    if (rf !== "all") {
      const [kind, ...rs] = rf.split(":");
      const has = (r) => shotAns(s, r) !== null && shotAns(s, r) !== undefined;
      if (kind === "y" && !has(rs[0])) return false;
      if (kind === "n" && has(rs[0])) return false;
      if (kind === "both" && !rs.every(has)) return false;
    }
    return true;
  });
  const sort = $("sortOrder").value;
  const b = (s) => shotAns(s, "B");
  const by = {
    id: (x, y) => x.id.localeCompare(y.id),
    b_desc: (x, y) => (b(y) ?? -1e9) - (b(x) ?? -1e9),
    b_asc: (x, y) => (b(x) ?? 1e9) - (b(y) ?? 1e9),
    br: (x, y) => gap(y, "B", "R") - gap(x, "B", "R"),
    bv: (x, y) => gap(y, "B", "V") - gap(x, "B", "V"),
    bbs: (x, y) => gap(y, "B", "BS") - gap(x, "B", "BS"),
    routes: (x, y) => count(y) - count(x),
  };
  list = list.slice().sort(by[sort] || by.id);
  state.list = list;
  state.page = Math.min(state.page, Math.max(0, Math.ceil(list.length / PAGE_SIZE) - 1));
  renderShots();
}
function count(s) { return state.data.routes.filter((r) => shotAns(s, r) !== null).length; }

// ---------- shot cards ----------

function answerCell(a, withPm = true) {
  // a = [depth, err, why]; why "dropped" marks an object left out of the frame's answer.
  const td = node("td", "num");
  if (!a) { td.append(node("span", "why", "–")); return td; }
  const [d, err, why] = a;
  if (d === null) {
    const w = node("span", "why", reason(why));
    td.className = "";
    td.append(w);
    return td;
  }
  const v = node("span", why === "dropped" ? "dropped" : "ans", fmt(d));
  td.append(v);
  if (withPm && err !== null && err !== undefined) td.append(node("span", "pm", ` ±${fmt(err)}`));
  if (why === "dropped") td.append(node("span", "why", " outlier"));
  return td;
}

function frameBlock(s, f) {
  const box = node("div", "dt-frame");
  const src = `/geo/overlays/${f.overlay}`;
  const a = node("a");
  a.href = src; a.target = "_blank"; a.rel = "noopener";
  const img = node("img");
  img.loading = "lazy"; img.src = src; img.alt = `${s.id} frame ${f.j + 1}, overlay`;
  a.append(img);
  box.append(a);
  let head = `frame ${f.j + 1}`;
  if (f.fix !== null) head += ` · MoGe scale ×${f.fix} from ` + f.rulers.map((r) => `${r.kind} ${r.px} px at ${fmt(r.dist_m)} m`).join(", ");
  box.append(node("p", "dt-frame-head", head));
  const t = node("table", "dt-table");
  const routes = f[wl()].routes;
  for (const r of state.data.routes) {
    const row = node("tr");
    row.append(node("td", "", rname(r)), answerCell(routes[r]));
    t.append(row);
  }
  if (showVlm() && s.vlm.C1) {
    const row = node("tr");
    row.append(node("td", "", "VLM C1"), node("td", "num", s.vlm.C1[f.j] || "–"));
    t.append(row);
  }
  box.append(t);
  return box;
}

function objectsTable(s) {
  const rows = [];
  for (const f of s.frames) for (const o of f[wl()].objects) rows.push([f, o]);
  const det = node("details");
  det.append(node("summary", "", `Objects in water (${rows.length}): what they are, their size, each route's depth`));
  if (!rows.length) { det.append(node("p", "why", "No object standing in water in any frame.")); return det; }
  const wrap = node("div", "table-wrap");
  const t = node("table", "dt-table");
  const hr = node("tr");
  ["frame", "#", "", "SAM 3 phrase", "VLM: what it is", "table entry → top cm", "visible cm (MoGe)", ...OBJECT_ROUTES.map(rname)]
    .forEach((h, i) => hr.append(node("th", i >= 6 ? "num" : "", h)));
  t.append(hr);
  const [vid, num] = s.id.split(":");
  for (const [f, o] of rows) {
    const tr = node("tr");
    tr.append(node("td", "", f.j + 1), node("td", "", o.k));
    const ci = node("td");
    if (typeof o.k === "number") {
      const img = node("img");
      img.loading = "lazy"; img.alt = ""; img.src = `/geo/crops/${vid}_${num}_${f.j}_${o.k}.jpg`;
      img.addEventListener("error", () => img.remove());
      ci.append(img);
    }
    tr.append(ci, node("td", "", o.phrase), node("td", "", o.vlm || "–"));
    const ent = node("td", "", o.entry ? `${o.entry} → ${o.size}` : "–");
    if (o.also && o.also.length) ent.append(node("div", "why", `could also be: ${o.also.join(", ")} (wider ±)`));
    if (o.method && o.method !== "top") ent.append(node("div", "why", { pose: "person: keypoints", hub: "tyre: hub row" }[o.method] || o.method));
    tr.append(ent, node("td", "num", fmt(o.visible)));
    for (const r of OBJECT_ROUTES) tr.append(answerCell(o[r]));
    t.append(tr);
  }
  wrap.append(t);
  det.append(wrap);
  return det;
}

function shotCard(s) {
  const card = node("article", "dt-card");
  const head = node("div", "dt-head");
  head.append(node("h2", "", s.id));
  const meta = [s.band, s.orientation, s.in_nyc ? "NYC" : s.in_ny ? "New York" : null,
    s.start_s !== null ? `${fmt(s.start_s)}–${fmt(s.end_s)} s` : null].filter(Boolean).join(" · ");
  head.append(node("span", "why", meta));
  if (s.source_url) {
    const a = node("a", "", "Watch on YouTube ↗");
    a.href = s.source_url; a.target = "_blank"; a.rel = "noopener noreferrer";
    head.append(a);
  }
  card.append(head);

  card.append(node("p", "dt-row-label", "Shot answer per route, cm"));
  const chips = node("div", "dt-chips");
  for (const r of state.data.routes) {
    const v = shotAns(s, r);
    const c = node("span", "dt-chip" + (v === null ? " none" : ""));
    c.append(node("b", "", rname(r)), v === null ? "–" : `${fmt(v)}`);
    chips.append(c);
  }
  card.append(chips);
  if (showVlm()) {
    card.append(node("p", "dt-row-label", "VLM's direct answers (C1 per frame below)"));
    const vc = node("div", "dt-chips");
    for (const c of VLM_CONDS.slice(1)) {
      const chip = node("span", "dt-chip vlm");
      chip.append(node("b", "", c), s.vlm[c] || "–");
      vc.append(chip);
    }
    card.append(vc);
  }

  const frames = node("div", "dt-frames");
  for (const f of s.frames) frames.append(frameBlock(s, f));
  card.append(frames, objectsTable(s));
  return card;
}

function renderShots() {
  const list = state.list, pages = Math.max(1, Math.ceil(list.length / PAGE_SIZE));
  const part = list.slice(state.page * PAGE_SIZE, (state.page + 1) * PAGE_SIZE);
  $("shotList").replaceChildren(...part.map(shotCard));
  $("emptyState").hidden = list.length > 0;
  $("resultCount").textContent = `${list.length} of ${state.data.shots.length} shots · waterline: `
    + (wl() === "mid" ? "mid-seam" : "image edge");
  $("paginationStatus").textContent = `Page ${state.page + 1} of ${pages}`;
  $("previousPage").disabled = state.page === 0;
  $("nextPage").disabled = state.page >= pages - 1;
}

function rerender() { save(); renderSummary(); applyFilters(); }

async function main() {
  let res;
  try {
    res = await fetch("/api/depth_test.json");
  } catch (e) {
    $("summary").textContent = "Could not reach the server.";
    return;
  }
  if (!res.ok) {
    $("summary").textContent = "No test-set results yet: run flood_depth_experiments/depth_detection/site_view.py.";
    $("resultCount").textContent = "";
    return;
  }
  state.data = await res.json();
  fillOptions();
  settings();
  renderLegend();
  for (const id of ["waterline", "band", "routeFilter", "sortOrder", "showVlm"]) {
    $(id).addEventListener("change", () => { state.page = 0; rerender(); });
  }
  $("search").addEventListener("input", () => { state.page = 0; applyFilters(); });
  $("previousPage").addEventListener("click", () => { state.page -= 1; renderShots(); window.scrollTo(0, 0); });
  $("nextPage").addEventListener("click", () => { state.page += 1; renderShots(); window.scrollTo(0, 0); });
  rerender();
}

main();
