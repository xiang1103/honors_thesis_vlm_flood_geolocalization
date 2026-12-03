"use strict";

// The depth annotation page: the social-media-view flood shots
// (/api/annotate_shots.json) for people to label with a water depth in cm.
// Labels are SHARED through /api/labels (GET all, POST one): on the published
// site a Vercel Function over Upstash Redis (functions/labels.js), locally
// data_view_server.py's LabelStore. Everyone sees every label and can change
// it; the latest save wins and every change is logged server-side. Anonymous:
// no name, no passcode (owner, 2026-12-03).

const PAGE_SIZE = 30;
const POLL_MS = 20000;
//: A random seed per browser, so different people start on different shots.
const SEED_KEY = "flood-depth-annotate-seed-v1";
const EMBED_ORIGIN = "https://www.youtube-nocookie.com";
const EMBED = `${EMBED_ORIGIN}/embed/`;
const KIND_TEXT = { cant_tell: "can't tell", no_water: "no water" };

const state = {
  shots: [],
  byId: new Map(),
  labels: {},
  filtered: [],
  page: 1,
  queue: [],          // the filtered ids when the viewer opened: next / previous walk this
  queueIndex: -1,
  framesBase: "/frames",
  seed: "",
};

const $ = (selector) => document.querySelector(selector);
const ui = {
  summary: $("#summary"),
  statusFilter: $("#statusFilter"),
  location: $("#location"),
  orientation: $("#orientation"),
  order: $("#order"),
  search: $("#search"),
  exportCsv: $("#exportCsv"),
  exportJson: $("#exportJson"),
  resultCount: $("#resultCount"),
  pageStatus: $("#pageStatus"),
  grid: $("#shotGrid"),
  empty: $("#emptyState"),
  previousPage: $("#previousPage"),
  nextPage: $("#nextPage"),
  paginationStatus: $("#paginationStatus"),
  viewer: $("#viewer"),
  closeViewer: $("#closeViewer"),
  player: $("#player"),
  viewerFrames: $("#viewerFrames"),
  viewerBadges: $("#viewerBadges"),
  viewerTitle: $("#viewerTitle"),
  viewerCurrent: $("#viewerCurrent"),
  labelForm: $("#labelForm"),
  depthInput: $("#depthInput"),
  noteInput: $("#noteInput"),
  saveCantTell: $("#saveCantTell"),
  saveNoWater: $("#saveNoWater"),
  clearLabel: $("#clearLabel"),
  formStatus: $("#formStatus"),
  viewerSourceLink: $("#viewerSourceLink"),
  playWhole: $("#playWhole"),
  previousShot: $("#previousShot"),
  nextShot: $("#nextShot"),
  viewerPosition: $("#viewerPosition"),
};

function node(tag, className = "", text = "") {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text) element.textContent = text;
  return element;
}

function clock(seconds) {
  const m = Math.floor(seconds / 60);
  return `${m}:${(seconds - 60 * m).toFixed(1).padStart(4, "0")}`;
}

function frameUrl(shot, j) {
  // scan_shots.frame_path(): shot numbers from 1, three digits; frames from 0.
  return `${state.framesBase}/${shot.video_id}/shot${String(shot.shot).padStart(3, "0")}_${j}.jpg`;
}

/** FNV-1a: a stable per-browser shuffle, so people start on different shots. */
function hash(text) {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h;
}

function labelText(label) {
  if (!label) return "not labelled";
  if (label.kind !== "depth") return KIND_TEXT[label.kind] || label.kind;
  return label.low_cm === label.high_cm ? `${label.low_cm} cm` : `${label.low_cm}–${label.high_cm} cm`;
}

function when(iso) {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** "40", "40cm", "30-45", "30 to 45 cm" -> [low, high]; null if not a depth. */
function parseDepth(text) {
  const m = /^\s*(\d+(?:\.\d+)?)\s*(?:cm)?\s*(?:(?:-|–|—|to)\s*(\d+(?:\.\d+)?)\s*(?:cm)?)?\s*$/i.exec(text);
  if (!m) return null;
  const a = Number(m[1]);
  const b = m[2] === undefined ? a : Number(m[2]);
  return [Math.min(a, b), Math.max(a, b)];
}

function loadSeed() {
  try {
    state.seed = localStorage.getItem(SEED_KEY) || "";
    if (!state.seed) {
      state.seed = Math.random().toString(36).slice(2);
      localStorage.setItem(SEED_KEY, state.seed);
    }
  } catch {
    state.seed = Math.random().toString(36).slice(2);   // storage blocked: a new order per visit
  }
}

// -- list -----------------------------------------------------------------------

function matches(shot) {
  const label = state.labels[shot.shot_id];
  const status = ui.statusFilter.value;
  if (status === "unlabelled" && label) return false;
  if (status === "labelled" && !label) return false;
  if (["depth", "cant_tell", "no_water"].includes(status) && (!label || label.kind !== status)) return false;
  if (ui.location.value === "nyc" && shot.in_nyc !== true) return false;
  if (ui.location.value === "ny" && shot.in_ny !== true) return false;
  if (ui.orientation.value !== "all" && shot.orientation !== ui.orientation.value) return false;
  const query = ui.search.value.trim().toLowerCase();
  if (query && !shot.shot_id.toLowerCase().includes(query)) return false;
  return true;
}

function sortShots(shots) {
  const order = ui.order.value;
  if (order === "newest") return shots.sort((a, b) => (b.published_utc || "").localeCompare(a.published_utc || "") || a.shot - b.shot);
  if (order === "recent") {
    const at = (s) => (state.labels[s.shot_id] || {}).at || "";
    return shots.sort((a, b) => at(b).localeCompare(at(a)));
  }
  const key = new Map(shots.map((s) => [s.shot_id, hash(`${state.seed}\n${s.shot_id}`)]));
  return shots.sort((a, b) => key.get(a.shot_id) - key.get(b.shot_id));
}

function renderSummary() {
  const total = state.shots.length;
  const done = state.shots.filter((s) => state.labels[s.shot_id]).length;
  ui.summary.textContent = `${done.toLocaleString()} of ${total.toLocaleString()} shots labelled`
    + ` (${total ? Math.round((100 * done) / total) : 0}%).`;
}

function shotCard(shot, index) {
  const label = state.labels[shot.shot_id];
  const card = node("article", `image-card annotate-card ${label ? `labelled kind-${label.kind}` : "unlabelled"}`);
  const button = node("button", "image-button annotate-thumb");
  button.type = "button";
  button.setAttribute("aria-label", `Open shot ${shot.shot_id}`);
  const image = node("img");
  image.alt = `Shot ${shot.shot} of video ${shot.video_id}`;
  image.loading = "lazy";
  const candidates = [shot.has_frames ? frameUrl(shot, 1) : "", `https://i.ytimg.com/vi/${shot.video_id}/hqdefault.jpg`].filter(Boolean);
  let attempt = 0;
  image.onerror = () => {
    attempt += 1;
    if (attempt < candidates.length) image.src = candidates[attempt];
  };
  image.src = candidates[0];
  button.append(image, node("span", "duration", `${(shot.end_s - shot.start_s).toFixed(1)} s`));
  button.addEventListener("click", () => openViewer(index));
  card.append(button);
  // The whole card opens the shot; the image button stays the keyboard target.
  card.addEventListener("click", (event) => {
    if (!button.contains(event.target)) openViewer(index);
  });

  const body = node("div", "card-body");
  const badges = node("div", "badges");
  badges.append(node("span", `badge label-badge ${label ? `kind-${label.kind}` : ""}`, labelText(label).toUpperCase()));
  if (shot.in_nyc) badges.append(node("span", "badge nyc", "NYC"));
  else if (shot.in_ny) badges.append(node("span", "badge ny", "NY"));
  badges.append(node("span", "badge", shot.orientation === "vertical" ? "VERTICAL" : "LANDSCAPE"));
  body.append(badges, node("p", "card-meta", `${shot.video_id} · shot ${shot.shot} · ${clock(shot.start_s)}–${clock(shot.end_s)}`));
  if (label) body.append(node("p", "card-meta", `${when(label.at)}${label.note ? ` — ${label.note}` : ""}`));
  card.append(body);
  return card;
}

function renderGrid() {
  state.filtered = sortShots(state.shots.filter(matches));
  const pageCount = Math.max(1, Math.ceil(state.filtered.length / PAGE_SIZE));
  state.page = Math.min(state.page, pageCount);
  const start = (state.page - 1) * PAGE_SIZE;
  const pageItems = state.filtered.slice(start, start + PAGE_SIZE);
  ui.grid.replaceChildren(...pageItems.map((shot, offset) => shotCard(shot, start + offset)));
  ui.empty.hidden = pageItems.length > 0;
  const first = pageItems.length ? start + 1 : 0;
  ui.resultCount.textContent = `${state.filtered.length.toLocaleString()} matching shots · showing ${first}–${start + pageItems.length}`;
  ui.pageStatus.textContent = `Page ${state.page} of ${pageCount}`;
  ui.paginationStatus.textContent = `${state.page} / ${pageCount}`;
  ui.previousPage.disabled = state.page <= 1;
  ui.nextPage.disabled = state.page >= pageCount;
  renderSummary();
}

// -- viewer -----------------------------------------------------------------------

function currentShot() {
  return state.byId.get(state.queue[state.queueIndex]);
}

function openViewer(index) {
  state.queue = state.filtered.map((s) => s.shot_id);
  state.queueIndex = index;
  renderViewer();
  if (!ui.viewer.open) ui.viewer.showModal();
}

/** The shot cut into equal parts, one per still. The stills sit at 10%, 50%
 *  and 90% of the shot, so each falls inside its own third. */
function shotParts(shot) {
  const n = Math.max(1, (shot.frame_times_s || []).length);
  const step = (shot.end_s - shot.start_s) / n;
  return Array.from({ length: n }, (_, k) => [shot.start_s + k * step, shot.start_s + (k + 1) * step]);
}

// -- player ------------------------------------------------------------------
// The embed's start=/end= take whole seconds only, so a shot starting at 3.6 s
// played from 3.0 s. Instead the page drives the player over YouTube's
// postMessage protocol (what its iframe API script does; loading that script
// is blocked by the site's script-src 'self'): seek to the exact start, play,
// and pause at the exact end. If the player never answers, it falls back to
// whole-second start=/end=.

const player = {
  videoId: "",
  ready: false,
  pending: null,      // [from, to] to play once the player is ready
  stopAt: null,       // seconds: pause here
  stopTimer: 0,
  pollTimer: 0,
  fallbackTimer: 0,
};

function command(func, args = []) {
  if (ui.player.contentWindow) {
    ui.player.contentWindow.postMessage(JSON.stringify({ event: "command", func, args }), EMBED_ORIGIN);
  }
}

function startRange(from, to) {
  clearTimeout(player.stopTimer);
  player.stopAt = to;
  command("mute");
  command("seekTo", [from, true]);
  command("playVideo");
}

/** Load the video (if not loaded) and play [from, to], stopping at `to`. */
function playRange(shot, from, to, active) {
  for (const el of ui.viewer.querySelectorAll(".is-playing")) el.classList.remove("is-playing");
  if (active) active.classList.add("is-playing");
  if (player.videoId === shot.video_id && player.ready) {
    startRange(from, to);
    return;
  }
  resetPlayer();
  player.videoId = shot.video_id;
  player.pending = [from, to];
  ui.player.src = `${EMBED}${shot.video_id}?enablejsapi=1&origin=${encodeURIComponent(location.origin)}`
    + `&start=${Math.floor(from)}&mute=1&rel=0&modestbranding=1&playsinline=1`;
  // Ask the player to report its state; repeat until it answers.
  player.pollTimer = setInterval(() => {
    if (ui.player.contentWindow) {
      ui.player.contentWindow.postMessage(JSON.stringify({ event: "listening", id: "annotate", channel: "widget" }),
        EMBED_ORIGIN);
    }
  }, 250);
  player.fallbackTimer = setTimeout(() => {
    if (player.ready) return;
    resetPlayer();
    ui.player.src = `${EMBED}${shot.video_id}?start=${Math.floor(from)}&end=${Math.ceil(to)}`
      + "&autoplay=1&mute=1&rel=0&modestbranding=1";
  }, 8000);
}

function resetPlayer() {
  clearInterval(player.pollTimer);
  clearTimeout(player.fallbackTimer);
  clearTimeout(player.stopTimer);
  Object.assign(player, { videoId: "", ready: false, pending: null, stopAt: null });
}

window.addEventListener("message", (event) => {
  if (event.origin !== EMBED_ORIGIN || event.source !== ui.player.contentWindow) return;
  let data;
  try {
    data = typeof event.data === "string" ? JSON.parse(event.data) : event.data;
  } catch {
    return;
  }
  if (!data || typeof data !== "object") return;
  if (!player.ready && (data.event === "onReady" || data.event === "initialDelivery" || data.event === "infoDelivery")) {
    player.ready = true;
    clearInterval(player.pollTimer);
    clearTimeout(player.fallbackTimer);
    if (player.pending) startRange(...player.pending);
    player.pending = null;
  }
  const info = data.info || {};
  if (player.stopAt === null || typeof info.currentTime !== "number") return;
  player.lastTime = info.currentTime;
  // Reports come about every 0.25 s. The timer is armed only in the last
  // 0.4 s, so a player running slower than the wall clock (a busy machine)
  // cannot make it stop early.
  clearTimeout(player.stopTimer);
  const left = player.stopAt - info.currentTime;
  if (left <= 0.05) {
    command("pauseVideo");
    player.stopAt = null;
  } else if (left < 0.4 && (info.playerState === undefined || info.playerState === 1)) {
    player.stopTimer = setTimeout(() => {
      command("pauseVideo");
      player.stopAt = null;
    }, left * 1000);
  }
});

function playShot(shot) {
  playRange(shot, shot.start_s, shot.end_s, ui.playWhole);
}

function renderCurrentLabel(shot) {
  const label = state.labels[shot.shot_id];
  ui.viewerCurrent.textContent = label
    ? `Current label: ${labelText(label)} — ${when(label.at)}${label.note ? `. Note: ${label.note}` : ""}`
    : "Not labelled yet.";
  ui.viewerCurrent.className = `current-label ${label ? `kind-${label.kind}` : ""}`;
}

function renderViewer() {
  const shot = currentShot();
  if (!shot) return;
  playShot(shot);
  ui.viewerBadges.replaceChildren(
    ...[shot.in_nyc ? "NYC" : shot.in_ny ? "NY" : "", shot.orientation === "vertical" ? "VERTICAL" : "LANDSCAPE"]
      .filter(Boolean).map((t) => node("span", "badge", t)));
  ui.viewerTitle.textContent = `${shot.video_id} · shot ${shot.shot} (${clock(shot.start_s)}–${clock(shot.end_s)})`;
  ui.playWhole.textContent = `▶ Whole shot ${clock(shot.start_s)}–${clock(shot.end_s)}`;
  const parts = shotParts(shot);
  ui.viewerFrames.replaceChildren(...parts.map(([from, to], j) => {
    const part = node("button", "annotate-frame");
    part.type = "button";
    part.setAttribute("aria-label", `Play part ${j + 1}, ${clock(from)} to ${clock(to)}`);
    const picture = node("span", "part-picture");
    if (shot.has_frames) {
      const image = node("img");
      image.alt = "";
      image.src = frameUrl(shot, j);
      image.onerror = () => image.replaceWith(node("span", "no-frame", "no still"));
      picture.append(image);
    } else {
      picture.append(node("span", "no-frame", "no still"));
    }
    picture.append(node("span", "play-mark", "▶"));
    part.append(picture, node("span", "part-time", `Part ${j + 1} of ${parts.length} · ${clock(from)}–${clock(to)}`));
    part.addEventListener("click", () => playRange(shot, from, to, part));
    return part;
  }));
  ui.playWhole.classList.add("is-playing");
  renderCurrentLabel(shot);
  const label = state.labels[shot.shot_id];
  ui.depthInput.value = label && label.kind === "depth"
    ? (label.low_cm === label.high_cm ? `${label.low_cm}` : `${label.low_cm}-${label.high_cm}`) : "";
  ui.noteInput.value = label ? label.note || "" : "";
  ui.formStatus.textContent = "";
  ui.viewerSourceLink.href = `https://www.youtube.com/watch?v=${shot.video_id}&t=${Math.floor(shot.start_s)}s`;
  ui.viewerPosition.textContent = `${state.queueIndex + 1} / ${state.queue.length}`;
  ui.previousShot.disabled = state.queueIndex <= 0;
  ui.nextShot.disabled = state.queueIndex >= state.queue.length - 1;
  ui.depthInput.focus();
}

/** Next shot in the queue; when working through unlabelled shots, skip the
 *  ones someone else labelled since the queue was taken. */
function move(step) {
  let i = state.queueIndex + step;
  if (ui.statusFilter.value === "unlabelled") {
    while (i >= 0 && i < state.queue.length && state.labels[state.queue[i]]) i += step;
  }
  if (i < 0 || i >= state.queue.length) {
    ui.formStatus.textContent = step > 0 ? "That was the last shot in this list." : "This is the first shot.";
    return;
  }
  state.queueIndex = i;
  renderViewer();
}

async function save(label) {
  const shot = currentShot();
  if (!shot) return;
  ui.formStatus.textContent = "Saving…";
  let response;
  try {
    response = await fetch("/api/labels", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ shot_id: shot.shot_id, label }),
    });
  } catch (error) {
    ui.formStatus.textContent = `Not saved: ${error.message}`;
    return;
  }
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) {
    ui.formStatus.textContent = `Not saved: ${answer.error || response.status}`;
    return;
  }
  if (answer.label) state.labels[shot.shot_id] = answer.label;
  else delete state.labels[shot.shot_id];
  renderSummary();
  if (label) move(1);
  else renderViewer();
}

ui.labelForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const depth = parseDepth(ui.depthInput.value);
  if (!depth) {
    ui.formStatus.textContent = "Enter a depth in cm: a number (40) or a range (30-45).";
    ui.depthInput.focus();
    return;
  }
  if (depth[1] > 500) {
    ui.formStatus.textContent = "Depths above 500 cm are not accepted.";
    return;
  }
  save({ kind: "depth", low_cm: depth[0], high_cm: depth[1], note: ui.noteInput.value });
});
ui.saveCantTell.addEventListener("click", () => save({ kind: "cant_tell", note: ui.noteInput.value }));
ui.saveNoWater.addEventListener("click", () => save({ kind: "no_water", note: ui.noteInput.value }));
ui.clearLabel.addEventListener("click", () => {
  if (state.labels[currentShot().shot_id] && confirm("Remove this shot's label for everyone?")) save(null);
});
for (const chip of document.querySelectorAll(".reference-chips button")) {
  chip.addEventListener("click", () => {
    ui.depthInput.value = chip.dataset.cm;
    ui.depthInput.focus();
  });
}
ui.playWhole.addEventListener("click", () => currentShot() && playShot(currentShot()));
ui.previousShot.addEventListener("click", () => move(-1));
ui.nextShot.addEventListener("click", () => move(1));
ui.closeViewer.addEventListener("click", () => ui.viewer.close());
ui.viewer.addEventListener("close", () => {
  resetPlayer();
  ui.player.src = "about:blank";
  renderGrid();
});
document.addEventListener("keydown", (event) => {
  if (!ui.viewer.open || ["INPUT", "TEXTAREA", "SELECT"].includes(event.target.tagName)) return;
  if (event.key === "ArrowLeft") move(-1);
  if (event.key === "ArrowRight") move(1);
});

// -- export -------------------------------------------------------------------------

const EXPORT_FIELDS = ["shot_id", "video_id", "shot", "start_s", "end_s", "kind", "low_cm", "high_cm",
  "note", "at", "orientation", "in_ny", "in_nyc", "source_url"];

function exportRows() {
  return Object.entries(state.labels).sort(([a], [b]) => a.localeCompare(b)).map(([id, label]) => {
    const shot = state.byId.get(id) || {};
    return {
      shot_id: id,
      video_id: shot.video_id ?? id.split(":")[0],
      shot: shot.shot ?? null,
      start_s: shot.start_s ?? null,
      end_s: shot.end_s ?? null,
      kind: label.kind,
      low_cm: label.low_cm,
      high_cm: label.high_cm,
      note: label.note || "",
      at: label.at,
      orientation: shot.orientation ?? null,
      in_ny: shot.in_ny ?? null,
      in_nyc: shot.in_nyc ?? null,
      source_url: shot.video_id
        ? `https://www.youtube.com/watch?v=${shot.video_id}&t=${Math.floor(shot.start_s)}s` : null,
    };
  });
}

function download(name, type, text) {
  const link = node("a");
  link.href = URL.createObjectURL(new Blob([text], { type }));
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function stamp() {
  return new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-");
}

ui.exportJson.addEventListener("click", () => {
  download(`depth_labels_${stamp()}.json`, "application/json", JSON.stringify(exportRows(), null, 1));
});
ui.exportCsv.addEventListener("click", () => {
  const cell = (v) => {
    const text = v === null || v === undefined ? "" : String(v);
    return /[",\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
  };
  const lines = [EXPORT_FIELDS.join(","), ...exportRows().map((r) => EXPORT_FIELDS.map((f) => cell(r[f])).join(","))];
  download(`depth_labels_${stamp()}.csv`, "text/csv", `${lines.join("\n")}\n`);
});

// -- loading --------------------------------------------------------------------------

async function fetchLabels() {
  const response = await fetch("/api/labels", { cache: "no-store" });
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(answer.error || `labels: HTTP ${response.status}`);
  state.labels = answer.labels || {};
}

/** Others' labels appear without a reload. The open viewer only updates its
 *  "current label" line, so a refresh never moves anyone off their shot. */
async function poll() {
  if (document.hidden) return;
  try {
    await fetchLabels();
  } catch {
    return;
  }
  if (ui.viewer.open) {
    renderSummary();
    if (currentShot()) renderCurrentLabel(currentShot());
  } else {
    renderGrid();
  }
}

for (const control of [ui.statusFilter, ui.location, ui.orientation, ui.order]) {
  control.addEventListener("change", () => { state.page = 1; renderGrid(); });
}
ui.search.addEventListener("input", () => { state.page = 1; renderGrid(); });
ui.previousPage.addEventListener("click", () => { state.page -= 1; renderGrid(); window.scrollTo(0, 0); });
ui.nextPage.addEventListener("click", () => { state.page += 1; renderGrid(); window.scrollTo(0, 0); });

loadSeed();
Promise.all([fetch("/api/annotate_shots.json").then((r) => {
  if (!r.ok) throw new Error(`shots: HTTP ${r.status}`);
  return r.json();
}), fetchLabels()])
  .then(([catalog]) => {
    state.shots = catalog.shots || [];
    state.byId = new Map(state.shots.map((s) => [s.shot_id, s]));
    if (catalog.frames_base) state.framesBase = catalog.frames_base;
    renderGrid();
    setInterval(poll, POLL_MS);
    document.addEventListener("visibilitychange", poll);
  })
  .catch((error) => {
    ui.summary.textContent = `Could not load: ${error.message}`;
    ui.resultCount.textContent = "";
  });
