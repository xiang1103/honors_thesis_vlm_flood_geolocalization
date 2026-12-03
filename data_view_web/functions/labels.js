"use strict";
// /api/labels on the PUBLISHED site: the shared depth annotations of
// /annotate.html, kept in Upstash Redis. export_site.py copies this file to
// site_build/api/labels.js, where Vercel runs it as a Node function.
// Locally, data_view_server.py answers the same API from a file (LabelStore);
// the validation rules are mirrored from its clean_label(): change both together.
//
//   GET  -> {labels: {shot_id: {kind, low_cm, high_cm, note, at}}}
//   POST {shot_id, label}   label null = clear it  -> {ok: true, label}, 400 bad input
//
// Anonymous and open: no annotator name, no passcode (owner, 2026-12-03).
//
// Redis: hash `depth_labels` (shot_id -> label JSON, last write wins) and list
// `depth_labels_log` (every change, newest first).
//
// Vercel environment variables: the Upstash pair the Marketplace integration adds:
// KV_REST_API_URL + KV_REST_API_TOKEN, or UPSTASH_REDIS_REST_URL + _TOKEN.

const SHOT_ID_RE = /^[A-Za-z0-9_-]{11}:shot\d{3}$/;
const LABEL_KINDS = new Set(["depth", "cant_tell", "no_water"]);
const MAX_DEPTH_CM = 500;
const MAX_NOTE = 500;
const HASH = "depth_labels";
const LOG = "depth_labels_log";

function cleanLabel(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) throw new Error("body must be a JSON object");
  const shotId = body.shot_id;
  if (typeof shotId !== "string" || !SHOT_ID_RE.test(shotId)) throw new Error("bad shot_id");
  const raw = body.label;
  if (raw === null || raw === undefined) return [shotId, null];
  if (typeof raw !== "object" || !LABEL_KINDS.has(raw.kind)) {
    throw new Error(`label.kind must be one of ${[...LABEL_KINDS].sort().join(", ")}`);
  }
  const note = raw.note || "";
  if (typeof note !== "string" || note.length > MAX_NOTE) throw new Error(`note must be text, at most ${MAX_NOTE} characters`);
  const label = { kind: raw.kind, low_cm: null, high_cm: null, note: note.trim() };
  if (raw.kind === "depth") {
    const { low_cm: low, high_cm: high } = raw;
    if (![low, high].every((v) => typeof v === "number" && Number.isFinite(v)) || !(0 <= low && low <= high && high <= MAX_DEPTH_CM)) {
      throw new Error(`depth needs 0 <= low_cm <= high_cm <= ${MAX_DEPTH_CM}`);
    }
    label.low_cm = low;
    label.high_cm = high;
  }
  return [shotId, label];
}

async function redis(commands) {
  const url = process.env.KV_REST_API_URL || process.env.UPSTASH_REDIS_REST_URL;
  const token = process.env.KV_REST_API_TOKEN || process.env.UPSTASH_REDIS_REST_TOKEN;
  if (!url || !token) throw Object.assign(new Error("label store not configured"), { status: 503 });
  const response = await fetch(`${url.replace(/\/$/, "")}/pipeline`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify(commands),
  });
  if (!response.ok) throw Object.assign(new Error(`label store answered ${response.status}`), { status: 502 });
  const results = await response.json();
  const failed = results.find((r) => r.error);
  if (failed) throw Object.assign(new Error(`label store: ${failed.error}`), { status: 502 });
  return results.map((r) => r.result);
}

function send(res, status, value) {
  res.statusCode = status;
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.setHeader("Cache-Control", "no-store");
  res.end(JSON.stringify(value));
}

async function handler(req, res) {
  try {
    if (req.method === "GET") {
      const [flat] = await redis([["HGETALL", HASH]]);
      const labels = {};
      for (let i = 0; i + 1 < (flat || []).length; i += 2) labels[flat[i]] = JSON.parse(flat[i + 1]);
      return send(res, 200, { labels });
    }
    if (req.method !== "POST") return send(res, 405, { error: "GET or POST" });
    let body = req.body;
    if (typeof body === "string") body = JSON.parse(body);
    let shotId, label;
    try {
      [shotId, label] = cleanLabel(body);
    } catch (error) {
      return send(res, 400, { error: error.message });
    }
    const at = new Date().toISOString().replace(/\.\d+Z$/, "+00:00");
    const stored = label ? { ...label, at } : null;
    const change = JSON.stringify({ shot_id: shotId, label: stored, at });
    await redis([
      stored ? ["HSET", HASH, shotId, JSON.stringify(stored)] : ["HDEL", HASH, shotId],
      ["LPUSH", LOG, change],
    ]);
    return send(res, 200, { ok: true, label: stored });
  } catch (error) {
    return send(res, error.status || (error instanceof SyntaxError ? 400 : 500), { error: error.message });
  }
}

module.exports = handler;
module.exports.cleanLabel = cleanLabel;
