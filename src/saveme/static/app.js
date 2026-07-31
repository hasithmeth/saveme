// saveme frontend. No build step, no dependencies.
//
// One rule matters more than any other here: every value that came from a
// remote site (titles, uploader names, filenames, error text) is written with
// .textContent, never innerHTML. This page can drive a local API that writes
// files to disk, so an injected script would be a genuine problem.

const POLL_ACTIVE_MS = 750;
const POLL_IDLE_MS = 5000;
const CONFIRM_ABOVE = 25;
// Browsers cap ~6 connections per origin and the poll loop needs one of them,
// so fan out conservatively when several links are pasted at once.
const EXTRACT_CONCURRENCY = 3;

const state = {
  config: null,
  health: null,
  extractions: [], // [{ id, url, status, response, error }] — newest first
  jobs: new Map(), // id -> job
  jobsByKey: new Map(), // `${url}\n${playlist_index}` -> job
  maxVersion: 0,
  activeCount: 0,
  pollTimer: null,
  // Which job (if any) has its rename box open. The poll loop redraws every
  // 750ms and would otherwise wipe what is being typed.
  editingJob: null,
  socket: null,
  reconnects: 0,
  // Set once the server is deliberately stopping, so the socket does not try
  // to reconnect to it and the poll loop does not flash "offline".
  quitting: false,
};

let nextExtractionId = 1;

const $ = (id) => document.getElementById(id);

const el = {
  healthPill: $("health-pill"),
  banner: $("ffmpeg-banner"),
  hint: $("ffmpeg-hint"),
  settingsPanel: $("settings-panel"),
  settingsToggle: $("settings-toggle"),
  downloadDir: $("download-dir"),
  dirSource: $("dir-source"),
  dirFeedback: $("dir-feedback"),
  form: $("extract-form"),
  url: $("url-input"),
  preset: $("preset-select"),
  extractButton: $("extract-button"),
  extractError: $("extract-error"),
  pasteButton: $("paste-button"),
  results: $("results"),
  resultsEmpty: $("results-empty"),
  downloads: $("downloads"),
  downloadsTitle: $("downloads-title"),
  jobList: $("job-list"),
  quitButton: $("quit-button"),
  stoppedOverlay: $("stopped-overlay"),
};

// -- API -------------------------------------------------------------------

async function api(path, { method = "GET", body } = {}) {
  const response = await fetch(`/api${path}`, {
    method,
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  if (response.status === 204) return null;
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    const error = new Error(payload?.message || `Request failed (${response.status})`);
    error.code = payload?.code;
    error.detail = payload?.detail;
    error.status = response.status;
    throw error;
  }
  return payload;
}

// -- formatting ------------------------------------------------------------

function humanBytes(bytes) {
  if (!bytes && bytes !== 0) return null;
  const units = ["B", "KB", "MB", "GB", "TB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(value < 10 && unit > 0 ? 1 : 0)} ${units[unit]}`;
}

function humanEta(seconds) {
  if (seconds === null || seconds === undefined) return null;
  const total = Math.max(0, Math.round(seconds));
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

// speed and eta are null at the start of every stream and during stalls, so
// every one of these has to degrade to a dash rather than render NaN.
function jobStats(job) {
  if (job.status === "postprocessing") {
    return job.postprocessor === "FFmpegExtractAudio" ? "Converting audio…" : "Merging…";
  }
  if (job.status === "completed") return job.filename || "Done";
  if (job.status === "pending") return "Queued";
  if (job.status === "extracting") return "Resolving…";
  if (job.status === "cancelled") return "Cancelled";
  if (job.status === "failed") return "Failed";

  const parts = [];
  const approx = job.total_is_estimate ? "~" : "";
  parts.push(`${approx}${job.percent.toFixed(1)}%`);
  if (job.total_bytes) {
    parts.push(`${humanBytes(job.downloaded_bytes)} / ${approx}${humanBytes(job.total_bytes)}`);
  } else if (job.downloaded_bytes) {
    parts.push(humanBytes(job.downloaded_bytes));
  }
  parts.push(job.speed ? `${humanBytes(job.speed)}/s` : "—");
  parts.push(job.eta !== null && job.eta !== undefined ? `ETA ${humanEta(job.eta)}` : "—");
  if (job.phase) parts.push(job.phase);
  return parts.join(" · ");
}

const TERMINAL = new Set(["completed", "failed", "cancelled"]);

// -- health and config -----------------------------------------------------

async function loadHealth(refresh = false) {
  try {
    state.health = await api(`/health${refresh ? "?refresh=true" : ""}`);
  } catch {
    el.healthPill.textContent = "offline";
    el.healthPill.className = "pill pill-down";
    return;
  }
  const h = state.health;
  el.healthPill.textContent = h.status === "ok" ? "ready" : "degraded";
  el.healthPill.className = `pill pill-${h.status === "ok" ? "ok" : "degraded"}`;
  el.healthPill.title = `yt-dlp ${h.ytdlp_version} · ${h.download_dir}`;

  el.banner.classList.toggle("hidden", h.ffmpeg.available);
  el.hint.textContent = h.ffmpeg.install_hint;
  el.quitButton.classList.toggle("hidden", !h.can_quit);
  $("ro-ytdlp").textContent = h.ytdlp_version;

  renderPresets();
}

async function loadConfig() {
  state.config = await api("/config");
  const c = state.config;
  el.downloadDir.value = c.download_dir.value;
  el.downloadDir.disabled = !c.allow_runtime_config;
  el.dirSource.textContent = c.download_dir.source;
  $("ro-root").textContent = c.download_root;
  $("ro-concurrency").textContent = c.max_concurrent_downloads.value;
  $("save-settings").disabled = !c.allow_runtime_config;
  $("reset-settings").disabled = !c.allow_runtime_config;
  renderPresets();
}

function renderPresets() {
  if (!state.config) return;
  const ffmpegOk = state.health ? state.health.ffmpeg.available : true;
  const current = el.preset.value || state.config.default_preset.value;
  el.preset.replaceChildren();
  for (const preset of state.config.presets) {
    const option = document.createElement("option");
    option.value = preset.value;
    option.textContent = preset.label;
    if (preset.requires_ffmpeg && !ffmpegOk) {
      option.disabled = true;
      option.textContent = `${preset.label} (needs ffmpeg)`;
    }
    el.preset.append(option);
  }
  const wanted = [...el.preset.options].find((o) => o.value === current && !o.disabled);
  el.preset.value = wanted ? current : state.config.default_preset.value;
}

// -- extraction ------------------------------------------------------------

function showExtractError(message) {
  el.extractError.textContent = message;
  el.extractError.classList.toggle("hidden", !message);
}

// The input is a textarea so a multi-line paste of several links just works.
// Accept newlines, spaces, or both, and drop duplicates.
function parseUrls(raw) {
  const seen = new Set();
  const urls = [];
  for (const token of raw.split(/\s+/)) {
    const url = token.trim();
    if (!url || seen.has(url)) continue;
    seen.add(url);
    urls.push(url);
  }
  return urls;
}

function looksLikeUrl(text) {
  try {
    return ["http:", "https:"].includes(new URL(text).protocol);
  } catch {
    return false;
  }
}

/** Run tasks with a bounded number in flight, preserving per-task failures. */
async function pooled(items, limit, worker) {
  let cursor = 0;
  const runners = Array.from({ length: Math.min(limit, items.length) }, async () => {
    while (cursor < items.length) {
      const index = cursor++;
      await worker(items[index], index);
    }
  });
  await Promise.all(runners);
}

async function extract(event) {
  event?.preventDefault();
  const urls = parseUrls(el.url.value);
  if (!urls.length) return;

  showExtractError("");
  el.url.value = "";
  autoGrow();

  // Newest first: with several extractions on screen the one just added should
  // not be somewhere below the fold.
  const pending = urls.map((url) => ({
    id: `x${nextExtractionId++}`,
    url,
    status: "pending",
    response: null,
    error: null,
  }));
  state.extractions.unshift(...pending);
  renderResults();

  el.extractButton.disabled = true;
  el.extractButton.textContent = urls.length > 1 ? `Extracting ${urls.length}…` : "Extracting…";

  await pooled(pending, EXTRACT_CONCURRENCY, async (entry) => {
    try {
      entry.response = await api("/extract", { method: "POST", body: { url: entry.url } });
      entry.status = "ok";
    } catch (error) {
      // One bad link must not discard the others' results.
      entry.status = "error";
      entry.error = error.detail ? `${error.message} (${error.detail})` : error.message;
    }
    renderResults();
  });

  el.extractButton.disabled = false;
  el.extractButton.textContent = "Extract";
}

function dismissExtraction(id) {
  state.extractions = state.extractions.filter((e) => e.id !== id);
  renderResults();
}

function videoCard(video) {
  const node = $("tpl-video").content.cloneNode(true);
  const card = node.querySelector(".video-card");
  card.dataset.url = video.url || "";
  card.dataset.key = `${video.url || ""}\n${video.playlist_index ?? ""}`;

  const img = node.querySelector("img");
  if (video.thumbnail) {
    img.src = video.thumbnail;
    img.hidden = false;
    img.addEventListener("error", () => { img.hidden = true; }, { once: true });
  }

  node.querySelector(".video-title").textContent = video.title;

  const meta = [video.uploader, video.duration_string, video.extractor].filter(Boolean);
  node.querySelector(".video-meta").textContent = meta.join(" · ") || "—";

  const button = node.querySelector(".download-one");
  button.disabled = !video.url;
  button.addEventListener("click", () => enqueue([video]));
  return node;
}

function renderResults() {
  el.results.replaceChildren();
  el.resultsEmpty.classList.toggle("hidden", state.extractions.length > 0);

  for (const entry of state.extractions) {
    el.results.append(extractionCard(entry));
  }
  syncResultButtons();
}

function extractionCard(entry) {
  const node = $("tpl-extraction").content.cloneNode(true);
  const section = node.querySelector(".extraction");
  section.dataset.extraction = entry.id;

  const spinner = node.querySelector(".extraction-spinner");
  spinner.classList.toggle("hidden", entry.status !== "pending");

  const title = node.querySelector(".extraction-title");
  const urlLine = node.querySelector(".extraction-url");
  urlLine.textContent = entry.url;
  urlLine.title = entry.url;

  node
    .querySelector(".extraction-dismiss")
    .addEventListener("click", () => dismissExtraction(entry.id));

  const errorSlot = node.querySelector(".extraction-error");
  const body = node.querySelector(".extraction-body");

  if (entry.status === "pending") {
    title.textContent = "Extracting…";
    return node;
  }

  if (entry.status === "error") {
    section.classList.add("is-error");
    title.textContent = "Could not extract";
    errorSlot.textContent = entry.error;
    errorSlot.classList.remove("hidden");
    return node;
  }

  const data = entry.response;
  if (data.kind === "video") {
    title.textContent = data.video.title;
    body.append(videoCard(data.video));
    return node;
  }

  const playlist = data.playlist;
  title.textContent = playlist.title;
  // Playlists span the full row; single videos are free to share columns.
  section.classList.add("is-playlist");

  const head = $("tpl-playlist-head").content.cloneNode(true);
  head.querySelector(".playlist-title").textContent = playlist.title;
  const bits = [`${playlist.entry_count} videos`];
  if (playlist.uploader) bits.unshift(playlist.uploader);
  if (playlist.truncated) bits.push(`truncated to ${playlist.entry_count}`);
  head.querySelector(".playlist-meta").textContent = bits.join(" · ");

  head.querySelector(".download-all").addEventListener("click", () => {
    const entries = playlist.entries.filter((e) => e.url);
    if (
      entries.length > CONFIRM_ABOVE &&
      !confirm(`This will queue ${entries.length} downloads. Continue?`)
    ) {
      return;
    }
    enqueue(entries, playlist.title);
  });

  body.append(head);
  for (const video of playlist.entries) body.append(videoCard(video));
  return node;
}

// Entries of a generic-extractor playlist all share the containing page URL,
// so the index has to be part of the key or one download would light up every
// row at once.
const jobKey = (o) => `${o.url}\n${o.playlist_index ?? ""}`;

// A row that already has a job shows that job's state instead of a button, so
// clicking twice is visibly a no-op rather than silently queueing a duplicate.
function syncResultButtons() {
  for (const card of el.results.querySelectorAll(".video-card")) {
    const job = state.jobsByKey.get(card.dataset.key);
    const button = card.querySelector(".download-one");
    const status = card.querySelector(".inline-status");
    if (job && !TERMINAL.has(job.status)) {
      button.classList.add("hidden");
      status.classList.remove("hidden");
      status.textContent = job.status === "downloading"
        ? `${job.percent.toFixed(0)}%`
        : job.status;
    } else if (job && job.status === "completed") {
      button.classList.add("hidden");
      status.classList.remove("hidden");
      status.textContent = "Saved";
    } else {
      button.classList.remove("hidden");
      status.classList.add("hidden");
    }
  }
}

// -- downloads -------------------------------------------------------------

async function enqueue(videos, playlistTitle) {
  // Send playlist_index, not just the URL: many extractors report the
  // containing page as the URL of every entry, so the index is the only thing
  // that identifies which one to fetch.
  const items = videos
    .filter((v) => v.url)
    .map((v) => ({ url: v.url, title: v.title, playlist_index: v.playlist_index ?? null }));
  if (!items.length) return;
  try {
    const body = { items, preset: el.preset.value };
    if (playlistTitle) body.playlist_title = playlistTitle;
    const result = await api("/download", { method: "POST", body });
    for (const job of result.jobs) trackJob(job);
    renderJobs();
    schedulePoll(0);
  } catch (error) {
    showExtractError(error.message);
  }
}

function trackJob(job) {
  state.jobs.set(job.id, job);
  state.jobsByKey.set(jobKey(job), job);
  if (job.version > state.maxVersion) state.maxVersion = job.version;
}

async function refreshJobs() {
  const params = new URLSearchParams();
  if (state.maxVersion) params.set("since_version", String(state.maxVersion));
  const data = await api(`/jobs?${params}`);

  // A server restart resets the counter; re-sync from scratch rather than
  // sitting on a cursor that will never be reached again.
  if (data.max_version < state.maxVersion) {
    state.jobs.clear();
    state.jobsByKey.clear();
    state.maxVersion = 0;
    const all = await api("/jobs");
    for (const job of all.jobs) trackJob(job);
    state.maxVersion = all.max_version;
    state.activeCount = all.active_count;
  } else {
    for (const job of data.jobs) trackJob(job);
    state.maxVersion = data.max_version;
    state.activeCount = data.active_count;
    if (data.total_count !== state.jobs.size) {
      // Jobs were removed elsewhere (clear-completed, retention pruning).
      const all = await api("/jobs");
      state.jobs.clear();
      state.jobsByKey.clear();
      for (const job of all.jobs) trackJob(job);
    }
  }
  renderJobs();
  syncResultButtons();
}

function renderJob(job) {
  let node = el.jobList.querySelector(`[data-job="${job.id}"]`);
  if (!node) {
    node = $("tpl-job").content.cloneNode(true).querySelector(".job");
    node.dataset.job = job.id;
    node.querySelector(".job-cancel").addEventListener("click", async () => {
      try {
        await api(`/jobs/${job.id}/cancel`, { method: "POST" });
      } catch (error) {
        alert(error.message);
      }
      schedulePoll(0);
    });
    node.querySelector(".job-remove").addEventListener("click", async () => {
      await api(`/jobs/${job.id}`, { method: "DELETE" }).catch(() => {});
      state.jobs.delete(job.id);
      node.remove();
      renderJobs();
    });
    node.querySelector(".job-retry").addEventListener("click", () => {
      const current = state.jobs.get(job.id);
      enqueue([{ url: current.url, title: current.title }]);
    });
    // Browsers block file:// links and cannot open a file manager, so
    // "Show in folder" is not buildable — copying the path is.
    node.querySelector(".job-copy").addEventListener("click", () => {
      const current = state.jobs.get(job.id);
      navigator.clipboard?.writeText(current.output_path || "");
    });
    wireRename(node, job.id);
    el.jobList.append(node);
  }

  // Skip the whole title row while this job's rename box is open, or the
  // 750ms poll would wipe what is being typed mid-keystroke.
  const editing = state.editingJob === job.id;
  if (!editing) {
    const label = job.desired_filename || job.title || job.filename || job.url;
    const title = node.querySelector(".job-title");
    title.textContent = label;
    title.title = label;
  }
  node.querySelector(".job-head").classList.toggle("hidden", editing);
  node.querySelector(".job-rename").classList.toggle("hidden", !editing);

  const chip = node.querySelector(".job-chip");
  chip.textContent = job.cancelling && !TERMINAL.has(job.status) ? "cancelling…" : job.status;
  chip.className = `job-chip ${job.status}`;

  node.classList.toggle("done", job.status === "completed");
  node.classList.toggle("bad", job.status === "failed");
  node.classList.toggle("busy", job.status === "postprocessing");
  node.querySelector(".progress-fill").style.width =
    `${job.status === "completed" ? 100 : job.percent}%`;

  node.querySelector(".job-stats").textContent = jobStats(job);

  const terminal = TERMINAL.has(job.status);
  node.querySelector(".job-cancel").classList.toggle("hidden", terminal);
  node.querySelector(".job-remove").classList.toggle("hidden", !terminal);
  node.querySelector(".job-retry").classList.toggle("hidden", job.status !== "failed");
  node.querySelector(".job-copy").classList.toggle("hidden", !job.output_path);
  // Nothing to name on a failed or cancelled job — there is no file.
  const renameable = job.status === "completed" || !terminal;
  node.querySelector(".job-rename-open").classList.toggle("hidden", editing || !renameable);

  const error = node.querySelector(".job-error");
  const text = job.error || job.warnings.join(" ");
  error.textContent = text;
  error.classList.toggle("hidden", !text);
}

// -- rename ----------------------------------------------------------------
//
// The name is applied when the download finishes. While a job is running there
// is no stable file to move yet — yt-dlp is still writing per-stream .part
// files — so the server records the wish and renames on completion.

function wireRename(node, jobId) {
  const form = node.querySelector(".job-rename");
  const input = node.querySelector(".job-rename-input");
  const errorSlot = node.querySelector(".job-rename-error");

  const close = () => {
    if (state.editingJob === jobId) state.editingJob = null;
    errorSlot.classList.add("hidden");
    renderJobs();
    schedulePoll(0);
  };

  node.querySelector(".job-rename-open").addEventListener("click", () => {
    const current = state.jobs.get(jobId);
    if (!current) return;
    // Seed with the current name minus its extension: the extension always
    // comes from the file, so offering it up for editing would be a lie.
    const base = current.desired_filename || stripExtension(current.filename) || current.title || "";
    state.editingJob = jobId;
    renderJobs();
    // renderJobs re-runs render, so re-query rather than reusing `input`.
    const live = el.jobList.querySelector(`[data-job="${jobId}"] .job-rename-input`);
    if (live) {
      live.value = base;
      live.focus();
      live.select();
    }
  });

  node.querySelector(".job-rename-cancel").addEventListener("click", close);

  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
    }
  });

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const live = el.jobList.querySelector(`[data-job="${jobId}"] .job-rename-input`);
    const value = (live?.value || "").trim();
    if (!value) return;
    try {
      const updated = await api(`/jobs/${jobId}/rename`, {
        method: "POST",
        body: { filename: value },
      });
      trackJob(updated);
      close();
    } catch (error) {
      const slot = el.jobList.querySelector(`[data-job="${jobId}"] .job-rename-error`);
      if (slot) {
        slot.textContent = error.message;
        slot.classList.remove("hidden");
      }
    }
  });
}

function stripExtension(name) {
  if (!name) return "";
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(0, dot) : name;
}

function renderJobs() {
  const jobs = [...state.jobs.values()].sort((a, b) =>
    a.created_at < b.created_at ? -1 : a.created_at > b.created_at ? 1 : 0,
  );
  el.downloads.classList.toggle("hidden", jobs.length === 0);
  document.body.classList.toggle("has-downloads", jobs.length > 0);

  const present = new Set(jobs.map((j) => j.id));
  for (const node of [...el.jobList.children]) {
    if (!present.has(node.dataset.job)) node.remove();
  }
  for (const job of jobs) renderJob(job);

  const active = jobs.filter((j) => !TERMINAL.has(j.status)).length;
  el.downloadsTitle.textContent = active
    ? `Downloads — ${active} active`
    : `Downloads — ${jobs.length}`;
}

// -- polling ---------------------------------------------------------------

// setTimeout chain, not setInterval: a slow response must not let requests
// stack up on top of each other.
function schedulePoll(delay) {
  clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(poll, delay);
}

async function poll() {
  if (document.hidden) {
    schedulePoll(POLL_IDLE_MS);
    return;
  }
  try {
    await refreshJobs();
  } catch {
    // A poll failure is transient (server restarting); just try again.
  }
  schedulePoll(state.activeCount > 0 ? POLL_ACTIVE_MS : POLL_IDLE_MS);
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) schedulePoll(0);
});

// -- liveness --------------------------------------------------------------

// A socket, not a heartbeat request. The poll loop above deliberately goes
// quiet while the tab is hidden, so the server cannot use request timing to
// tell "backgrounded" from "closed" — but a socket closes exactly when the
// window does, and survives being hidden or the machine sleeping.
//
// Closing this is what stops the app, so nothing here may hold it open past
// the life of the page.
function connectLiveness() {
  if (state.quitting) return;
  let socket;
  try {
    socket = new WebSocket(`ws://${location.host}/api/ws`);
  } catch {
    return; // no socket, no auto-exit; the app still works
  }
  state.socket = socket;

  socket.addEventListener("close", () => {
    state.socket = null;
    if (state.quitting) return;
    // The server going away is the expected end state, so reconnect slowly and
    // give up rather than hammering a port that will not answer again. A live
    // server that dropped one socket is back well inside the grace period.
    if (state.reconnects >= 3) return;
    state.reconnects += 1;
    setTimeout(connectLiveness, 1000 * state.reconnects);
  });
  socket.addEventListener("open", () => {
    state.reconnects = 0;
  });
}

function showStopped() {
  state.quitting = true;
  clearTimeout(state.pollTimer);
  if (state.socket) state.socket.close();
  el.stoppedOverlay.classList.remove("hidden");
}

el.quitButton.addEventListener("click", async () => {
  if (state.activeCount > 0) {
    const word = state.activeCount === 1 ? "download is" : "downloads are";
    if (!confirm(`${state.activeCount} ${word} still running. Stop saveme anyway?`)) return;
  }
  el.quitButton.disabled = true;
  try {
    await api("/quit", { method: "POST" });
    showStopped();
  } catch (error) {
    el.quitButton.disabled = false;
    alert(error.message);
  }
});

// -- settings --------------------------------------------------------------

let validateTimer = null;

el.downloadDir.addEventListener("input", () => {
  clearTimeout(validateTimer);
  validateTimer = setTimeout(async () => {
    const path = el.downloadDir.value.trim();
    if (!path) return;
    try {
      const result = await api("/config/validate-path", { method: "POST", body: { path } });
      el.dirFeedback.textContent = result.valid
        ? result.will_create
          ? `Will create ${result.resolved}`
          : result.resolved
        : result.error;
      el.dirFeedback.className = `feedback ${result.valid ? "ok" : "bad"}`;
    } catch (error) {
      el.dirFeedback.textContent = error.message;
      el.dirFeedback.className = "feedback bad";
    }
  }, 300);
});

$("save-settings").addEventListener("click", async () => {
  try {
    state.config = await api("/config", {
      method: "PUT",
      body: { download_dir: el.downloadDir.value.trim(), default_preset: el.preset.value },
    });
    await loadConfig();
    await loadHealth();
    el.dirFeedback.textContent = "Saved.";
    el.dirFeedback.className = "feedback ok";
  } catch (error) {
    el.dirFeedback.textContent = error.message;
    el.dirFeedback.className = "feedback bad";
  }
});

$("reset-settings").addEventListener("click", async () => {
  try {
    await api("/config", { method: "PUT", body: { reset: ["download_dir", "default_preset"] } });
    await loadConfig();
    await loadHealth();
    el.dirFeedback.textContent = "Reset to the environment default.";
    el.dirFeedback.className = "feedback ok";
  } catch (error) {
    el.dirFeedback.textContent = error.message;
    el.dirFeedback.className = "feedback bad";
  }
});

el.settingsToggle.addEventListener("click", () => {
  const open = el.settingsPanel.classList.toggle("hidden");
  el.settingsToggle.setAttribute("aria-expanded", String(!open));
});

$("copy-hint").addEventListener("click", () => {
  navigator.clipboard?.writeText(el.hint.textContent || "");
});

$("recheck-ffmpeg").addEventListener("click", () => loadHealth(true));

$("clear-completed").addEventListener("click", async () => {
  await api("/jobs/clear-completed", { method: "POST" }).catch(() => {});
  await refreshJobs();
});

$("downloads-toggle").addEventListener("click", () => {
  const collapsed = el.downloads.classList.toggle("collapsed");
  $("downloads-toggle").setAttribute("aria-expanded", String(!collapsed));
});

// -- url input: growing textarea, Enter to submit --------------------------

function autoGrow() {
  el.url.style.height = "auto";
  // Cap it so a 200-line paste does not push the page off screen.
  el.url.style.height = `${Math.min(el.url.scrollHeight, 200)}px`;
  el.url.style.overflowY = el.url.scrollHeight > 200 ? "auto" : "hidden";
}

el.url.addEventListener("input", autoGrow);

el.url.addEventListener("keydown", (event) => {
  // A textarea does not submit on Enter the way an input does, and losing that
  // would be a regression for the single-link case. Shift+Enter still adds a
  // line, for pasting several by hand.
  if (event.key === "Enter" && !event.shiftKey) {
    event.preventDefault();
    extract();
  }
});

el.form.addEventListener("submit", extract);

// -- clipboard -------------------------------------------------------------
//
// Reading the clipboard is far less uniform than writing it:
//   Chrome/Edge  a `clipboard-read` permission, promptable and queryable
//   Firefox      the browser shows its own paste confirmation each time
//   Safari       same, and the permission API does not know the name
//   plain HTTP   not a secure context, so readText does not exist at all
//     (which is exactly the case when a phone loads this over the LAN)
//
// So: an explicit Paste button everywhere it is possible, and a silent
// auto-fill only where we can tell the permission was already granted.
// Firing readText() on every click would mean a paste popup on every click in
// Firefox and Safari.

const canReadClipboard = () => typeof navigator.clipboard?.readText === "function";

async function readClipboardUrl() {
  try {
    const text = (await navigator.clipboard.readText()).trim();
    return looksLikeUrl(text.split(/\s+/)[0]) ? text : null;
  } catch {
    // Denied, dismissed, or unsupported — all equally "nothing to paste".
    return null;
  }
}

function fillFromClipboard(text) {
  if (!text) return false;
  el.url.value = text;
  autoGrow();
  // Selected, so one keystroke replaces it if it was not what they wanted.
  el.url.select();
  return true;
}

async function clipboardAlreadyGranted() {
  try {
    const status = await navigator.permissions.query({ name: "clipboard-read" });
    return status.state === "granted";
  } catch {
    // Firefox and Safari throw on the unknown permission name. That is the
    // signal to stay quiet rather than trigger their paste prompt unasked.
    return false;
  }
}

if (canReadClipboard()) {
  el.pasteButton.classList.remove("hidden");

  el.pasteButton.addEventListener("click", async () => {
    const text = await readClipboardUrl();
    if (!fillFromClipboard(text)) {
      showExtractError("The clipboard does not contain a link.");
      setTimeout(() => showExtractError(""), 2500);
    }
  });

  el.url.addEventListener("click", async () => {
    // Only ever fill an empty box, and only when this costs the user nothing:
    // no prompt, no popup, nothing typed to overwrite.
    if (el.url.value.trim()) return;
    if (!(await clipboardAlreadyGranted())) return;
    if (el.url.value.trim()) return; // may have been typed into while awaiting
    fillFromClipboard(await readClipboardUrl());
  });
}

// Paste needs no permission at all and is what actually works on a phone.
// Multi-line text lands in the textarea by itself; this only resizes it.
el.url.addEventListener("paste", () => setTimeout(autoGrow, 0));

el.preset.addEventListener("change", () => {
  if (state.config?.allow_runtime_config) {
    api("/config", { method: "PUT", body: { default_preset: el.preset.value } }).catch(() => {});
  }
});

// -- boot ------------------------------------------------------------------

(async function start() {
  autoGrow();
  renderResults();
  // Before the awaits: the server starts its exit clock with zero clients
  // connected, so the socket should land as early as possible.
  connectLiveness();
  await Promise.all([loadConfig(), loadHealth()]);
  await refreshJobs().catch(() => {});
  schedulePoll(POLL_IDLE_MS);
})();
