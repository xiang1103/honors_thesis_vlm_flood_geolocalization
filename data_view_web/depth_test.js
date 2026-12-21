"use strict";
// /depth_test.html: geometry depth routes on the test set. Reads /api/depth_test.json
// (flood_depth_experiments/depth_detection/site_view.py). Published by export_site.py: there the
// overlays and crops come from R2 (data.geo_base); the local server serves them under /geo.

const PAGE_SIZE = 12;
const OBJECT_ROUTES = ["B", "V", "BU", "VU", "R", "BS"];
// B, V, BU and VU are one measurement read four ways: show only those that
// answered, or all four when all four did (owner).
const OBJECT_GROUP = ["B", "V", "BU", "VU"];
function shownRoutes(routes, answered) {
  return routes.filter((r) => !OBJECT_GROUP.includes(r) || answered(r));
}
const has = (a) => Array.isArray(a) && a[0] !== null && a[0] !== undefined;
const VLM_CONDS = ["C1", "C2", "C3", "C4", "C5"];
const state = { data: null, page: 0, list: [] };
const geoBase = () => (state.data && state.data.geo_base) || "/geo";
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

function renderSummary() {
  const s = state.data.summary[wl()];
  $("summary").textContent = `${s.shots} shots, ${s.frames} frames (${s.shots_skipped_by_scene || 0} left out by the `
    + `scene filter) · built ${state.data.generated_at.slice(0, 10)}`;

  // One row per route: what it does and how often it answers.
  const t = $("routeTable");
  t.replaceChildren();
  const head = ["route", "how it measures depth", "frames answered"];
  const tr = node("tr");
  head.forEach((h, i) => tr.append(node("th", i === 2 ? "num" : "", h)));
  t.append(tr);
  for (const r of state.data.routes) {
    const v = s.routes[r] || {};
    const row = node("tr");
    row.append(node("td", "", rname(r)), node("td", "", state.data.route_labels[r] || ""),
      node("td", "num", `${v.frames_answered} of ${s.frames}`));
    t.append(row);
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
  const src = `${geoBase()}/overlays/${f.overlay}`;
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
  for (const r of shownRoutes(state.data.routes, (r) => has(routes[r]))) {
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
  const cols = shownRoutes(OBJECT_ROUTES, (r) => rows.some(([, o]) => has(o[r])));
  ["frame", "#", "", "SAM 3 phrase", "VLM: what it is", "table entry → top cm", "visible cm (MoGe)", ...cols.map(rname)]
    .forEach((h, i) => hr.append(node("th", i >= 6 ? "num" : "", h)));
  t.append(hr);
  const [vid, num] = s.id.split(":");
  for (const [f, o] of rows) {
    const tr = node("tr");
    tr.append(node("td", "", f.j + 1), node("td", "", o.k));
    const ci = node("td");
    if (typeof o.k === "number") {
      const img = node("img");
      img.loading = "lazy"; img.alt = ""; img.src = `${geoBase()}/crops/${vid}_${num}_${f.j}_${o.k}.jpg`;
      img.addEventListener("error", () => img.remove());
      ci.append(img);
    }
    tr.append(ci, node("td", "", o.phrase), node("td", "", o.vlm || "–"));
    const ent = node("td", "", o.entry ? `${o.entry} → ${o.size}` : "–");
    if (o.also && o.also.length) ent.append(node("div", "why", `could also be: ${o.also.join(", ")} (wider ±)`));
    if (o.method && o.method !== "top") ent.append(node("div", "why", { pose: "person: keypoints", hub: "tyre: hub row" }[o.method] || o.method));
    tr.append(ent, node("td", "num", fmt(o.visible)));
    for (const r of cols) tr.append(answerCell(o[r]));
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
  for (const r of shownRoutes(state.data.routes, (r) => shotAns(s, r) !== null)) {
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
  for (const id of ["waterline", "band", "routeFilter", "sortOrder", "showVlm"]) {
    $(id).addEventListener("change", () => { state.page = 0; rerender(); });
  }
  $("search").addEventListener("input", () => { state.page = 0; applyFilters(); });
  $("previousPage").addEventListener("click", () => { state.page -= 1; renderShots(); window.scrollTo(0, 0); });
  $("nextPage").addEventListener("click", () => { state.page += 1; renderShots(); window.scrollTo(0, 0); });
  rerender();
}

main();
