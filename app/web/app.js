// Job Hunter dashboard. No build step: plain ES modules, hash routing.
// Every value that came from the outside world goes through esc() before it is
// placed in HTML, and links are only emitted after safeUrl() confirms http(s).

const $ = (sel, el = document) => el.querySelector(sel);
const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const safeUrl = (u) => {
  try {
    const x = new URL(u);
    return x.protocol === "http:" || x.protocol === "https:" ? x.href : null;
  } catch {
    return null;
  }
};

/* ---------------------------------------------------------------- constants */

const STATUS = {
  matched: { label: "Matched", cls: "idle" },
  tailored: { label: "Resume ready", cls: "ready" },
  awaiting_user_review: { label: "Waiting for your click", cls: "need" },
  manual_needed: { label: "Apply manually", cls: "need" },
  auto_applied: { label: "Applied automatically", cls: "done" },
  applied_confirmed: { label: "Applied", cls: "done" },
  rejected: { label: "Rejected", cls: "bad" },
  skipped: { label: "Skipped", cls: "idle" },
};
const ACTION_STATES = ["awaiting_user_review", "manual_needed"];
const APPLIED_STATES = ["auto_applied", "applied_confirmed"];

const TABS = [
  { id: "overview", label: "Overview" },
  { id: "pulls", label: "Pulls" },
  { id: "action", label: "Needs action", view: "needs_action" },
  { id: "applied", label: "Applied", view: "applied" },
  { id: "jobs", label: "All jobs", view: "all" },
  { id: "resumes", label: "Resumes" },
];

const COLS = {
  jobs: ["job", "score", "status", "resume", "fetched"],
  action: ["job", "score", "status", "resume", "quick"],
  applied: ["job", "applied", "status", "resume", "score"],
};
const COL_DEF = {
  job: { label: "Job", sort: "company", first: "asc" },
  score: { label: "Match", sort: "score", first: "desc" },
  status: { label: "Status", sort: "status", first: "asc" },
  resume: { label: "Resume", cls: "hide-sm" },
  fetched: { label: "Found", sort: "fetched", first: "desc", cls: "hide-sm" },
  applied: { label: "Applied on", sort: "applied", first: "desc" },
  quick: { label: "" },
};
const DEFAULT_SORT = {
  jobs: ["fetched", "desc"],
  action: ["score", "desc"],
  applied: ["applied", "desc"],
};
const SOURCE_LABEL = {
  adzuna: "Adzuna", jooble: "Jooble", remoteok: "RemoteOK", greenhouse: "Greenhouse", lever: "Lever", ashby: "Ashby",
  smartrecruiters: "SmartRecruiters",
  remotive: "Remotive", himalayas: "Himalayas", jobicy: "Jobicy", weworkremotely: "We Work Remotely",
};
const SOURCES = Object.keys(SOURCE_LABEL);
const srcName = (s) => SOURCE_LABEL[s] || s;
const PAGE_SIZE = 25;

const state = {
  stats: null,
  listKey: null,
  drawer: null, // {kind: "job"|"resume", id, data}
  preview: false,
  seq: 0,
  lastFocus: null,
};

/* ---------------------------------------------------------------- api */

async function api(path, { method = "GET", json, form } = {}) {
  const opts = { method, headers: {} };
  if (method !== "GET") opts.headers["X-Requested-With"] = "job-hunter";
  if (json !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(json);
  }
  if (form) opts.body = form;
  const res = await fetch("/api" + path, opts);
  if (!res.ok) {
    let msg = `Request failed (${res.status})`;
    try {
      const d = await res.json();
      if (typeof d.detail === "string") msg = d.detail;
      else if (d.detail?.[0]?.msg) msg = d.detail[0].msg;
    } catch {}
    throw new Error(msg);
  }
  return res.json();
}

/* ---------------------------------------------------------------- formatting */

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
function fmtDay(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const y = d.getFullYear() === new Date().getFullYear() ? "" : ` ${d.getFullYear()}`;
  return `${d.getDate()} ${MONTHS[d.getMonth()]}${y}`;
}
function fmtFull(iso) {
  return iso ? new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
}
function rel(iso) {
  if (!iso) return "";
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (mins < 1) return "just now";
  if (mins < 60) return `${mins}m ago`;
  if (mins < 60 * 24) return `${Math.floor(mins / 60)}h ago`;
  if (mins < 60 * 24 * 7) return `${Math.floor(mins / 1440)}d ago`;
  return fmtDay(iso);
}
const timeTag = (iso, text) => (iso ? `<time datetime="${esc(iso)}" title="${esc(fmtFull(iso))}">${esc(text)}</time>` : "");
const pct = (n) => `${Math.round((n ?? 0) * 100)}%`;
const localDateValue = (iso) => (iso ? new Date(iso).toLocaleDateString("en-CA") : "");

/* ---------------------------------------------------------------- small components */

const chip = (status) => {
  const s = STATUS[status] || { label: status, cls: "idle" };
  return `<span class="chip chip-${s.cls}">${esc(s.label)}</span>`;
};

// The bar carries the pipeline's two gates as ticks (tailor and apply thresholds),
// so you can see how close a job came to each one.
function meter(score, { w = 96, large = false } = {}) {
  const th = state.stats?.thresholds || { tailor: 0.5, apply: 0.7 };
  const s = Math.max(0, Math.min(1, score ?? 0));
  const level = s >= th.apply ? "hi" : s >= th.tailor ? "mid" : "lo";
  const h = large ? 14 : 12;
  const ty = large ? 1 : 1;
  return `<span class="meter ${large ? "meter-lg" : ""}" role="img" aria-label="Match ${pct(s)}">
    <svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true">
      <rect class="track" x="0" y="${h / 2 - 2}" width="${w}" height="4" rx="2"/>
      <rect class="fill-${level}" x="0" y="${h / 2 - 2}" width="${(s * w).toFixed(1)}" height="4" rx="2"/>
      <line class="tick" x1="${(th.tailor * w).toFixed(1)}" x2="${(th.tailor * w).toFixed(1)}" y1="${ty}" y2="${h - ty}"/>
      <line class="tick" x1="${(th.apply * w).toFixed(1)}" x2="${(th.apply * w).toFixed(1)}" y1="${ty}" y2="${h - ty}"/>
    </svg><span class="meter-num">${pct(s)}</span></span>`;
}

function resumeCell(r) {
  if (!r) return `<span class="none">None yet</span>`;
  const meta = `${r.origin === "uploaded" ? "Uploaded" : "Tailored"}, ${fmtDay(r.created_at)}`;
  return `<button class="resume-btn" data-action="open-resume" data-id="${esc(r.id)}" title="See what this resume says">
    <span class="resume-name">${esc(r.name)}</span><span class="resume-meta">${esc(meta)}</span></button>`;
}

const jobSub = (j) =>
  `<span class="co">${esc(j.company)}</span>${j.location ? `<span>${esc(j.location)}</span>` : ""}` +
  `${j.remote && !/remote/i.test(j.location || "") ? `<span class="tag">Remote</span>` : ""}<span>via ${esc(srcName(j.source))}</span>`;

function toast(message, isError = false) {
  const el = document.createElement("div");
  el.className = "toast" + (isError ? " err" : "");
  el.textContent = message;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), isError ? 6500 : 3200);
}

async function guarded(fn) {
  try {
    return await fn();
  } catch (e) {
    toast(e.message || "Something went wrong", true);
  }
}

/* ---------------------------------------------------------------- routing */

function readHash() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [path, qs = ""] = raw.split("?");
  return { tab: TABS.some((t) => t.id === path) ? path : "overview", params: new URLSearchParams(qs) };
}
function writeHash(tab, params, { replace = false } = {}) {
  const qs = params.toString();
  const h = `#/${tab}${qs ? "?" + qs : ""}`;
  if (replace) history.replaceState(null, "", h);
  else location.hash = h;
}
function listKeyOf(tab, params) {
  const p = new URLSearchParams(params);
  p.delete("job");
  p.delete("resume");
  return `${tab}?${p}`;
}

async function route() {
  const { tab, params } = readHash();
  const key = listKeyOf(tab, params);
  if (key !== state.listKey) {
    state.listKey = key;
    markTab(tab);
    await guarded(() => renderTab(tab, params));
  }
  await guarded(() => syncDrawer(params));
}

async function renderTab(tab, params) {
  document.title = `${TABS.find((t) => t.id === tab).label} - Job Hunter`;
  if (tab === "overview") return renderOverview();
  if (tab === "resumes") return renderResumes(params);
  if (tab === "pulls") return renderPulls();
  return renderJobs(tab, params);
}

function markTab(tab) {
  document.querySelectorAll("#tabs a").forEach((a) => {
    if (a.dataset.tab === tab) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
}

/* ---------------------------------------------------------------- header + tabs */

function renderTabs() {
  const s = state.stats;
  const counts = s
    ? {
        action: s.needs_action,
        applied: s.by_status.auto_applied + s.by_status.applied_confirmed + s.by_status.rejected,
        jobs: s.funnel.seen,
        resumes: s.resumes,
      }
    : {};
  const { tab } = readHash();
  $("#tabs").innerHTML = TABS.map((t) => {
    const n = counts[t.id];
    const badge = n === undefined ? "" : `<span class="count ${t.id === "action" && n > 0 ? "attn" : ""}">${n}</span>`;
    return `<a class="tab" href="#/${t.id}" data-tab="${t.id}" ${t.id === tab ? 'aria-current="page"' : ""}>${esc(t.label)}${badge}</a>`;
  }).join("");

  const el = $("#pull-status");
  if (!s || !s.last_pull_at) {
    el.className = "pull";
    el.textContent = s ? "No jobs pulled yet" : "";
    return;
  }
  const hours = (Date.now() - new Date(s.last_pull_at).getTime()) / 3600000;
  const stale = hours > 3;
  el.className = "pull" + (stale ? " stale" : "");
  el.textContent = stale
    ? `Last job found ${rel(s.last_pull_at)}. Longer than expected? Check that the Celery worker is running.`
    : `Last job found ${rel(s.last_pull_at)}`;
}

async function loadStats() {
  state.stats = await api("/stats");
  renderTabs();
}

/* ---------------------------------------------------------------- overview */

function barRows(rows, total) {
  return rows
    .map(
      ([label, value, cls]) => `
      <span class="lbl">${esc(label)}</span>
      <svg viewBox="0 0 100 12" preserveAspectRatio="none" role="img" aria-label="${esc(label)}: ${value}">
        <rect class="bar-bg" width="100" height="12" rx="2"/>
        <rect class="bar-fg ${cls || ""}" width="${total ? ((value / total) * 100).toFixed(2) : 0}" height="12" rx="2"/>
      </svg>
      <span class="val">${value}</span>`
    )
    .join("");
}

function sparkline(perDay) {
  const days = [];
  for (let i = 29; i >= 0; i--) days.push(new Date(Date.now() - i * 86400000).toISOString().slice(0, 10));
  const counts = days.map((d) => perDay[d] || 0);
  const max = Math.max(1, ...counts);
  const total = counts.reduce((a, b) => a + b, 0);
  const bw = 300 / 30;
  const rects = counts
    .map((n, i) => {
      const h = n ? Math.max(5, (n / max) * 44) : 3;
      return `<rect class="day ${n ? "" : "zero"}" x="${(i * bw + 1).toFixed(1)}" y="${(44 - h).toFixed(1)}" width="${(bw - 2).toFixed(1)}" height="${h.toFixed(1)}" rx="1"/>`;
    })
    .join("");
  return `<svg class="spark" viewBox="0 0 300 44" preserveAspectRatio="none" role="img" aria-label="${total} applications in the last 30 days">${rects}</svg>
    <p class="spark-cap">${total} ${total === 1 ? "application" : "applications"} in the last 30 days</p>`;
}

function miniRows(items, kind) {
  if (!items.length)
    return `<p class="mini-empty">${
      kind === "need" ? "Nothing is waiting on you. Jobs that need your click will appear here." : "No applications yet."
    }</p>`;
  return items
    .map(
      (j) => `<div class="mini-row" data-action="open-job" data-id="${esc(j.id)}" tabindex="0" role="button">
        <div class="grow"><div class="job-title">${esc(j.title)}</div><div class="job-sub">${jobSub(j)}</div></div>
        ${kind === "need" ? meter(j.score, { w: 64 }) : `<span class="date">${timeTag(j.applied_at, fmtDay(j.applied_at))}</span>`}
      </div>`
    )
    .join("");
}

async function renderOverview() {
  const [s, need, applied] = await Promise.all([
    api("/stats"),
    api("/jobs?view=needs_action&sort=score&order=desc&page_size=5"),
    api("/jobs?view=applied&sort=applied&order=desc&page_size=5"),
  ]);
  state.stats = s;
  renderTabs();
  const f = s.funnel;
  const sources = Object.entries(s.by_source).sort((a, b) => b[1] - a[1]);

  if (f.seen === 0) {
    $("#view").innerHTML = `<div class="table-wrap"><div class="empty"><strong>No jobs yet</strong>
      <p>Run <code>python bootstrap_db.py</code>, then start the Celery worker and beat scheduler. Jobs appear here after the first pull.</p></div></div>`;
    return;
  }

  $("#view").innerHTML = `
    <div class="view-head"><div><h2 class="view-title">Overview</h2>
      <p class="view-lede">Where every pulled job ended up, and what is waiting for you.</p></div></div>
    <div class="ov-grid">
      <div>
        <section class="section"><h3 class="block-title">From pulled to applied</h3>
          <div class="bars">${barRows(
            [
              ["Pulled", f.seen],
              ["Passed your filters", f.passed],
              ["Resume ready", f.tailored],
              ["Needs your click", s.needs_action, "attn"],
              ["Applied", f.applied, "good"],
            ],
            f.seen
          )}</div></section>
        <section class="section"><h3 class="block-title">By source</h3>
          <div class="bars">${barRows(sources.map(([k, v]) => [srcName(k), v]), f.seen)}</div></section>
        <section class="section"><h3 class="block-title">Applications, last 30 days</h3>${sparkline(s.applied_per_day)}</section>
      </div>
      <div>
        <section class="section"><h3 class="block-title">Waiting for you</h3>
          <div class="mini-list">${miniRows(need.items, "need")}</div>
          ${need.total > 5 ? `<p class="muted mt-8"><a href="#/action">See all ${need.total}</a></p>` : ""}</section>
        <section class="section"><h3 class="block-title">Recently applied</h3>
          <div class="mini-list">${miniRows(applied.items, "applied")}</div>
          ${applied.total > 5 ? `<p class="muted mt-8"><a href="#/applied">See all ${applied.total}</a></p>` : ""}</section>
      </div>
    </div>`;
}

/* ---------------------------------------------------------------- job tables */

function viewCopy(tab) {
  return {
    jobs: ["All jobs", "Every job pulled, including the ones skipped by your filters."],
    action: ["Needs action", "Jobs where the pipeline could not submit for you. Open the posting, apply, then mark it applied here."],
    applied: ["Applied", "Every application and the exact resume it used. Click a resume to see its wording."],
  }[tab];
}

function filterBar(tab, p) {
  const sel = (name, label, options, cur) =>
    `<label class="field"><span>${label}</span><select data-filter="${name}">${options
      .map(([v, t]) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(t)}</option>`)
      .join("")}</select></label>`;
  const statusOptions =
    tab === "applied"
      ? [["", "All outcomes"], ["auto_applied", "Applied automatically"], ["applied_confirmed", "Applied"], ["rejected", "Rejected"]]
      : [["", "Any status"], ...Object.entries(STATUS).map(([k, v]) => [k, v.label])];
  return `<div class="filters">
    <label class="field search"><span>Search</span><input type="search" data-filter="q" value="${esc(p.get("q") || "")}" placeholder="Title or company"></label>
    ${tab !== "action" ? sel("status", "Status", statusOptions, p.get("status") || "") : ""}
    ${sel("source", "Source", [["", "Any source"], ...SOURCES.map((s) => [s, srcName(s)])], p.get("source") || "")}
    ${sel("min_score", "Match", [["", "Any match"], ["0.5", "50% or more"], ["0.7", "70% or more"]], p.get("min_score") || "")}
    <label class="check"><input type="checkbox" data-filter="remote" ${p.get("remote") === "true" ? "checked" : ""}>Remote only</label>
    <span class="spacer"></span>
    ${tab === "applied" ? `<a class="btn" href="/api/applications/export.csv" download>Export CSV</a>` : ""}
  </div>`;
}

function renderJobs(tab, params) {
  const [title, lede] = viewCopy(tab);
  $("#view").innerHTML = `<div class="view-head"><div><h2 class="view-title">${esc(title)}</h2><p class="view-lede">${esc(lede)}</p></div></div>
    ${filterBar(tab, params)}<div id="list" aria-live="polite"></div>`;
  return loadList();
}

function sortState(tab, p) {
  const [ds, dord] = DEFAULT_SORT[tab];
  return { sort: p.get("sort") || ds, order: p.get("order") || dord, page: Math.max(1, parseInt(p.get("page") || "1", 10) || 1) };
}

async function loadList() {
  const { tab, params: p } = readHash();
  if (!COLS[tab]) return;
  const mine = ++state.seq;
  const { sort, order, page } = sortState(tab, p);
  const q = new URLSearchParams({ view: TABS.find((t) => t.id === tab).view, sort, order, page, page_size: PAGE_SIZE });
  for (const k of ["q", "status", "source", "min_score", "remote"]) if (p.get(k)) q.set(k, p.get(k));
  const data = await api("/jobs?" + q);
  if (mine !== state.seq) return; // a newer request superseded this one

  const list = $("#list");
  if (!list) return;
  if (!data.items.length) {
    const filtered = ["q", "status", "source", "min_score", "remote"].some((k) => p.get(k));
    list.innerHTML = `<div class="table-wrap"><div class="empty"><strong>${filtered ? "No jobs match these filters" : emptyTitle(tab)}</strong>
      <p>${filtered ? "Clear a filter or search for something broader." : emptyBody(tab)}</p></div></div>`;
    return;
  }

  const open = readHash().params.get("job");
  const head = COLS[tab]
    .map((c) => {
      const d = COL_DEF[c];
      if (!d.sort) return `<th scope="col" class="${d.cls || ""}">${esc(d.label)}</th>`;
      const active = d.sort === sort;
      const next = active ? (order === "asc" ? "desc" : "asc") : d.first;
      return `<th scope="col" class="${d.cls || ""}" aria-sort="${active ? (order === "asc" ? "ascending" : "descending") : "none"}">
        <button data-action="sort" data-sort="${d.sort}" data-order="${next}">${esc(d.label)}<span class="sort-ind" aria-hidden="true">${active ? (order === "asc" ? "▲" : "▼") : ""}</span></button></th>`;
    })
    .join("");

  const cell = {
    job: (j) => `<td><div class="job-title">${esc(j.title)}</div><div class="job-sub">${jobSub(j)}</div></td>`,
    score: (j) => `<td>${meter(j.score)}</td>`,
    status: (j) => `<td>${chip(j.status)}</td>`,
    resume: (j) => `<td class="hide-sm">${resumeCell(j.resume)}</td>`,
    fetched: (j) => `<td class="hide-sm date">${timeTag(j.fetched_at, rel(j.fetched_at))}</td>`,
    applied: (j) => `<td class="date">${j.applied_at ? timeTag(j.applied_at, fmtDay(j.applied_at)) : '<span class="none">Not set</span>'}</td>`,
    quick: (j) => `<td><button class="btn btn-sm btn-primary" data-action="apply-flow" data-id="${esc(j.id)}">Mark applied</button></td>`,
  };
  const rows = data.items
    .map(
      (j) => `<tr data-action="open-job" data-id="${esc(j.id)}" tabindex="0" ${j.id === open ? 'class="is-open"' : ""}>${COLS[tab]
        .map((c) => cell[c](j))
        .join("")}</tr>`
    )
    .join("");

  const first = (page - 1) * PAGE_SIZE + 1;
  const last = first + data.items.length - 1;
  list.innerHTML = `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${rows}</tbody></table></div>
    <div class="pager"><span>Showing ${first} to ${last} of ${data.total}</span><span class="btns">
      <button class="btn btn-sm" data-action="page" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>Previous</button>
      <button class="btn btn-sm" data-action="page" data-page="${page + 1}" ${last >= data.total ? "disabled" : ""}>Next</button></span></div>`;
}

const emptyTitle = (tab) =>
  ({ action: "Nothing needs your click", applied: "No applications yet", jobs: "No jobs yet" }[tab]);
const emptyBody = (tab) =>
  ({
    action: "When the pipeline can't submit an application itself, the job lands here with your resume ready.",
    applied: "Applications show up here once the pipeline submits one or you mark a job as applied.",
    jobs: "Jobs appear after the first pull. Check that the Celery worker and beat scheduler are running.",
  }[tab]);

function setFilter(name, value) {
  const { tab, params } = readHash();
  if (value) params.set(name, value);
  else params.delete(name);
  params.delete("page");
  commitListParams(tab, params);
}
function commitListParams(tab, params) {
  writeHash(tab, params, { replace: true });
  state.listKey = listKeyOf(tab, params);
  return guarded(loadList);
}

/* ---------------------------------------------------------------- resumes tab */

async function renderResumes(params) {
  $("#view").innerHTML = `<div class="view-head"><div><h2 class="view-title">Resumes</h2>
    <p class="view-lede">Every resume version, tailored by the pipeline or uploaded by you, and how many applications used it.</p></div></div>
    <div id="list" aria-live="polite"></div>`;
  return loadResumes();
}

async function loadResumes() {
  const { params } = readHash();
  const page = Math.max(1, parseInt(params.get("page") || "1", 10) || 1);
  const mine = ++state.seq;
  const data = await api(`/resumes?page=${page}&page_size=${PAGE_SIZE}`);
  if (mine !== state.seq) return;
  const list = $("#list");
  if (!list) return;
  if (!data.items.length) {
    list.innerHTML = `<div class="table-wrap"><div class="empty"><strong>No resumes yet</strong>
      <p>A tailored resume is created for each job that passes your filters, or you can upload one from a job's details.</p></div></div>`;
    return;
  }
  const open = params.get("resume");
  const rows = data.items
    .map(
      (r) => `<tr data-action="open-resume" data-id="${esc(r.id)}" tabindex="0" ${r.id === open ? 'class="is-open"' : ""}>
        <td><div class="job-title">${esc(r.name)}</div><div class="job-sub"><span class="co">${esc(r.job_company || "")}</span><span>${esc(r.job_title || "")}</span></div></td>
        <td><span class="tag">${r.origin === "uploaded" ? "Uploaded" : "Tailored"}</span></td>
        <td class="date">${timeTag(r.created_at, fmtDay(r.created_at))}</td>
        <td>${r.used_by_count ? `Used in ${r.used_by_count} ${r.used_by_count === 1 ? "application" : "applications"}` : '<span class="none">Not used</span>'}</td>
      </tr>`
    )
    .join("");
  const first = (page - 1) * PAGE_SIZE + 1;
  const last = first + data.items.length - 1;
  list.innerHTML = `<div class="table-wrap"><table><thead><tr><th scope="col">Resume</th><th scope="col">Type</th><th scope="col">Created</th><th scope="col">Use</th></tr></thead><tbody>${rows}</tbody></table></div>
    <div class="pager"><span>Showing ${first} to ${last} of ${data.total}</span><span class="btns">
      <button class="btn btn-sm" data-action="page" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>Previous</button>
      <button class="btn btn-sm" data-action="page" data-page="${page + 1}" ${last >= data.total ? "disabled" : ""}>Next</button></span></div>`;
}

/* ---------------------------------------------------------------- pulls tab */

// Every job a run found in your field, so you can check and apply by hand;
// only the "picked" ones get a tailored resume.
const BUCKET = {
  selected: { label: "Picked for tailoring", cls: "ready" },
  over_cap: { label: "Passed, over the cap", cls: "idle" },
  below: { label: "Under match threshold", cls: "idle" },
};

function renderPulls() {
  const { params } = readHash();
  return params.get("run") ? loadPullDetail(params.get("run")) : loadPullList();
}

async function loadPullList() {
  const mine = ++state.seq;
  $("#view").innerHTML = `<div class="view-head"><div><h2 class="view-title">Pulls</h2>
    <p class="view-lede">Each pull of new jobs, with every job it found in your field. Open one to read the list and apply by hand.</p></div></div>
    <div id="list" aria-live="polite"></div>`;
  const data = await api("/pulls?page_size=50");
  if (mine !== state.seq) return;
  const list = $("#list");
  if (!list) return;
  if (!data.items.length) {
    list.innerHTML = `<div class="table-wrap"><div class="empty"><strong>No pulls recorded yet</strong>
      <p>Run <code>python -m scripts.pull_jobs</code> or wait for the scheduled pull. Each run shows up here.</p></div></div>`;
    return;
  }
  const rows = data.items
    .map(
      (r) => `<tr data-action="open-pull" data-id="${esc(r.id)}" tabindex="0">
        <td><div class="job-title">${esc(fmtFull(r.started_at))}</div><div class="job-sub"><span>${esc(rel(r.started_at))}</span></div></td>
        <td>${r.total}</td>
        <td>${r.counts.selected}</td>
        <td class="hide-sm">${r.counts.over_cap}</td>
        <td class="hide-sm">${r.counts.below}</td>
        <td class="hide-sm">${r.pulled ?? ""}</td>
      </tr>`
    )
    .join("");
  list.innerHTML = `<div class="table-wrap"><table><thead><tr>
    <th scope="col">Pulled at</th><th scope="col">In your field</th><th scope="col">Picked for tailoring</th>
    <th scope="col" class="hide-sm">Passed, over the cap</th><th scope="col" class="hide-sm">Under threshold</th><th scope="col" class="hide-sm">Fetched in all</th>
    </tr></thead><tbody>${rows}</tbody></table></div>`;
}

async function loadPullDetail(runId) {
  const mine = ++state.seq;
  const run = await api(`/pulls/${encodeURIComponent(runId)}`);
  if (mine !== state.seq) return;
  state.pull = run;
  renderPullDetail();
}

// How many jobs each source returned in a run; a failed source shows its error instead of a silent 0.
function sourceSummary(perSource) {
  const entries = Object.entries(perSource || {});
  if (!entries.length) return "";
  const items = entries
    .map(([name, v]) => {
      const failed = typeof v === "string";
      return `<li class="${failed ? "src-bad" : ""}"${failed ? ` title="${esc(v)}"` : ""}><span class="src-name">${esc(name)}</span> ${
        failed ? "failed" : esc(v)
      }</li>`;
    })
    .join("");
  return `<ul class="sources" aria-label="Jobs fetched per source">${items}</ul>`;
}

function renderPullDetail() {
  const run = state.pull;
  if (!run || !$("#view")) return;
  const { params } = readHash();
  const group = BUCKET[params.get("group")] ? params.get("group") : "";
  const jobs = run.jobs.filter((j) => !group || j.bucket === group);
  const pill = (value, label, n) =>
    `<button class="btn btn-sm ${group === value ? "btn-primary" : ""}" data-action="pull-group" data-group="${value}" aria-pressed="${group === value}">${esc(label)} ${n}</button>`;

  const rows = jobs
    .map((j) => {
      const link = safeUrl(j.apply_url);
      const open = j.job_id ? `data-action="open-job" data-id="${esc(j.job_id)}" tabindex="0"` : "";
      return `<tr ${open}>
        <td><div class="job-title">${esc(j.title)}</div><div class="job-sub">${jobSub(j)}</div>${
          j.note ? `<div class="job-sub"><span>${esc(j.note)}</span></div>` : ""
        }</td>
        <td class="date">${j.posted_at ? timeTag(j.posted_at, fmtDay(j.posted_at)) : '<span class="none">Unknown</span>'}</td>
        <td>${meter(j.score)}</td>
        <td><span class="chip chip-${BUCKET[j.bucket].cls}">${esc(BUCKET[j.bucket].label)}</span>${
          j.status ? `<div class="job-sub">${chip(j.status)}</div>` : ""
        }</td>
        <td><div class="row-actions">${
          j.can_tailor ? `<button class="btn btn-sm" data-action="tailor-pull" data-id="${esc(j.id)}">Tailor resume</button>` : ""
        }${link ? `<a class="btn btn-sm btn-primary" data-action="none" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Open posting</a>` : ""}</div></td>
      </tr>`;
    })
    .join("");

  $("#view").innerHTML = `<div class="view-head"><div>
      <p class="muted"><a href="#/pulls">All pulls</a></p>
      <h2 class="view-title">Pull of ${esc(fmtFull(run.started_at))}</h2>
      <p class="view-lede">${run.total} jobs in your field out of ${run.pulled ?? "?"} fetched. The picked ones get a tailored resume on their own; press Tailor resume on any other job that passed, or apply from its posting.</p>
      ${sourceSummary(run.per_source)}</div></div>
    <div class="filters">${pill("", "All", run.total)}${pill("selected", "Picked for tailoring", run.counts.selected)}${pill(
      "over_cap", "Passed, over the cap", run.counts.over_cap)}${pill("below", "Under threshold", run.counts.below)}</div>
    ${
      jobs.length
        ? `<div class="table-wrap"><table><thead><tr><th scope="col">Job</th><th scope="col">Posted</th><th scope="col">Match</th><th scope="col">Group</th><th scope="col"></th></tr></thead><tbody>${rows}</tbody></table></div>`
        : `<div class="table-wrap"><div class="empty"><strong>No jobs in this group</strong></div></div>`
    }`;
}

/* ---------------------------------------------------------------- drawer */

async function syncDrawer(params) {
  const job = params.get("job");
  const resume = params.get("resume");
  const want = job ? { kind: "job", id: job } : resume ? { kind: "resume", id: resume } : null;
  if (!want) return closeDrawer();
  if (state.drawer && state.drawer.kind === want.kind && state.drawer.id === want.id) return;
  state.preview = false;
  await loadDrawer(want);
}

async function loadDrawer(want) {
  const el = $("#drawer");
  if (!el.classList.contains("on")) state.lastFocus = document.activeElement;
  openShell();
  try {
    const data = await api(want.kind === "job" ? `/jobs/${encodeURIComponent(want.id)}` : `/resumes/${encodeURIComponent(want.id)}`);
    state.drawer = { ...want, data };
  } catch (e) {
    state.drawer = null;
    el.innerHTML = `<div class="d-head"><div class="d-top"><h2 class="d-title">Not found</h2>
      <button class="btn btn-quiet btn-sm" data-action="close-drawer">Close</button></div></div>
      <div class="d-body"><p class="note-line">${esc(e.message)}</p></div>`;
    return;
  }
  renderDrawer();
  highlightRow();
}

async function refreshDrawer() {
  if (!state.drawer) return;
  const { kind, id } = state.drawer;
  const data = await api(kind === "job" ? `/jobs/${encodeURIComponent(id)}` : `/resumes/${encodeURIComponent(id)}`);
  state.drawer = { kind, id, data };
  renderDrawer();
}

function openShell() {
  const el = $("#drawer");
  const scrim = $("#scrim");
  scrim.hidden = false;
  requestAnimationFrame(() => scrim.classList.add("on"));
  el.classList.add("on");
  el.setAttribute("aria-hidden", "false");
  if (!state.drawer) el.innerHTML = `<div class="d-body"><p class="note-line">Loading...</p></div>`;
  el.focus({ preventScroll: true });
}

function closeDrawer() {
  const el = $("#drawer");
  if (!el.classList.contains("on")) return;
  el.classList.remove("on");
  el.setAttribute("aria-hidden", "true");
  const scrim = $("#scrim");
  scrim.classList.remove("on");
  setTimeout(() => (scrim.hidden = !scrim.classList.contains("on")), 200);
  state.drawer = null;
  highlightRow();
  state.lastFocus?.focus?.({ preventScroll: true });
}

function highlightRow() {
  const open = state.drawer?.id;
  document.querySelectorAll("tbody tr").forEach((tr) => tr.classList.toggle("is-open", tr.dataset.id === open));
}

function navigateDrawer(kind, id) {
  const { tab, params } = readHash();
  params.delete("job");
  params.delete("resume");
  if (id) params.set(kind, id);
  writeHash(tab, params);
}

function renderDrawer() {
  const { kind, data } = state.drawer;
  const html = kind === "job" ? jobDrawer(data) : resumeDrawer(data);
  const el = $("#drawer");
  const top = el.scrollTop;
  el.innerHTML = html;
  el.scrollTop = top;
}

const closeBtn = `<button class="btn btn-quiet btn-sm" data-action="close-drawer" aria-label="Close details">Close</button>`;

function previewBlock(r) {
  if (!r) return "";
  if (!r.has_pdf) return `<p class="note-line">The PDF file for this resume is missing on disk.</p>`;
  return state.preview
    ? `<iframe class="preview" title="Resume preview" src="/api/resumes/${encodeURIComponent(r.id)}/pdf"></iframe>`
    : "";
}

function jobActions(d) {
  const url = safeUrl(d.apply_url);
  const s = d.status;
  const out = [];
  if (url) out.push(`<a class="btn" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Open job posting</a>`);
  const canApply = !APPLIED_STATES.includes(s) && s !== "rejected";
  if (canApply)
    out.push(`<button class="btn ${ACTION_STATES.includes(s) ? "btn-primary" : ""}" data-action="apply-flow" data-id="${esc(d.id)}">Mark as applied</button>`);
  if (s === "skipped") out.push(`<button class="btn btn-quiet" data-action="status" data-app="${esc(d.application_id)}" data-to="matched">Move back to matched</button>`);
  if (["matched", "tailored", ...ACTION_STATES].includes(s))
    out.push(`<button class="btn btn-quiet" data-action="status" data-app="${esc(d.application_id)}" data-to="skipped">Skip this job</button>`);
  if (APPLIED_STATES.includes(s)) out.push(`<button class="btn btn-quiet btn-danger" data-action="status" data-app="${esc(d.application_id)}" data-to="rejected">Mark rejected</button>`);
  if (s === "applied_confirmed")
    out.push(`<button class="btn btn-quiet" data-action="undo-applied" data-app="${esc(d.application_id)}">Undo applied</button>`);
  if (s === "rejected")
    out.push(`<button class="btn btn-quiet" data-action="unreject" data-id="${esc(d.id)}">Back to applied</button>`);
  return `<div class="actions">${out.join("")}</div>`;
}

function timeline(events) {
  if (!events?.length) return "";
  const items = events
    .slice()
    .reverse() // newest first, so the current state is on top
    .map((e) => `<li><div class="tl-label">${esc(e.label)}<span class="tl-when" title="${esc(fmtFull(e.at))}">${esc(rel(e.at))}</span></div>${e.detail ? `<div class="tl-detail">${esc(e.detail)}</div>` : ""}</li>`)
    .join("");
  return `<section class="d-sec"><h3>History</h3><ol class="timeline">${items}</ol></section>`;
}

function jobDrawer(d) {
  const r = d.resume;
  const applied = APPLIED_STATES.includes(d.status) || d.status === "rejected";
  return `
  <div class="d-head">
    <div class="d-top"><h2 class="d-title">${esc(d.title)}</h2>${closeBtn}</div>
    <div class="d-sub"><span>${esc(d.company)}</span>${d.location ? `<span>${esc(d.location)}</span>` : ""}${d.remote ? `<span class="tag">Remote</span>` : ""}<span>via ${esc(srcName(d.source))}</span></div>
    <div class="mt-10">${chip(d.status)}</div>
    ${d.status_detail ? `<p class="note-line">${esc(d.status_detail)}</p>` : ""}
    ${jobActions(d)}
  </div>
  <div class="d-body">
    <section class="d-sec"><h3>Match</h3>
      ${meter(d.score, { w: 200, large: true })}
      <p class="meter-key">The two ticks mark ${pct(d.thresholds.tailor)} (gets a tailored resume) and ${pct(d.thresholds.apply)} (eligible to auto-apply).</p>
      ${d.matched_skills?.length ? `<div class="skills">${d.matched_skills.map((s) => `<span class="skill">${esc(s)}</span>`).join("")}</div>` : `<p class="note-line">No skills from your resume were found in this description.</p>`}
      <dl class="kv"><dt>Skill match</dt><dd>${d.skill_match_ratio != null ? pct(d.skill_match_ratio) : "n/a"}</dd>
        <dt>Experience fit</dt><dd>${d.experience_score != null ? `${pct(d.experience_score)} (asks ${d.experience_required_years}+ yrs)` : "not stated"}</dd>
        ${d.missing_skills?.length ? `<dt>Missing</dt><dd>${d.missing_skills.map(esc).join(", ")}</dd>` : ""}
        <dt>Found</dt><dd>${esc(fmtFull(d.fetched_at))}</dd>
        ${d.posted_at ? `<dt>Posted</dt><dd>${esc(fmtFull(d.posted_at))}</dd>` : ""}
        ${d.notified_at ? `<dt>You were emailed</dt><dd>${esc(fmtFull(d.notified_at))}</dd>` : ""}</dl>
    </section>
    <section class="d-sec"><h3>Resume used</h3>
      ${
        r
          ? `<div class="resume-card"><div class="rn">${esc(r.name)}</div>
              <div class="muted">${r.origin === "uploaded" ? "Uploaded by you" : "Tailored by the pipeline"}, ${esc(fmtFull(r.created_at))}</div>
              <div class="actions">
                ${r.has_pdf ? `<button class="btn btn-sm" data-action="toggle-preview">${state.preview ? "Hide preview" : "Preview PDF"}</button>
                <a class="btn btn-sm" href="/api/resumes/${encodeURIComponent(r.id)}/pdf" target="_blank" rel="noopener">Open PDF</a>` : ""}
                <button class="btn btn-sm" data-action="open-resume" data-id="${esc(r.id)}">See bullets</button>
                <button class="btn btn-sm" data-action="change-flow" data-id="${esc(d.id)}">Change resume</button>
              </div></div>${previewBlock(r)}`
          : `<p class="note-line">No resume is attached yet. The next tailoring run creates one, or you can add your own now.</p>
             <div class="actions"><button class="btn btn-sm" data-action="change-flow" data-id="${esc(d.id)}">Upload or choose a resume</button></div>`
      }
    </section>
    ${
      applied
        ? `<section class="d-sec"><h3>Application</h3>
            <label class="field narrow"><span>Applied on</span>
            <input type="date" data-change="applied-date" value="${esc(localDateValue(d.applied_at))}"></label></section>`
        : ""
    }
    ${timeline(d.events)}
    <section class="d-sec"><h3>Notes</h3>
      <label class="field"><span class="muted">Only you see these</span><textarea id="notes" maxlength="5000" placeholder="Referral, recruiter name, interview dates">${esc(d.notes || "")}</textarea></label>
      <div class="actions"><button class="btn btn-sm" data-action="save-notes" data-app="${esc(d.application_id)}">Save notes</button></div></section>
    <section class="d-sec"><h3>Job description</h3><div class="jd">${esc(d.jd_text) || '<span class="muted">No description was captured.</span>'}</div></section>
  </div>`;
}

function resumeDrawer(d) {
  return `
  <div class="d-head">
    <div class="d-top"><h2 class="d-title">${esc(d.name)}</h2>${closeBtn}</div>
    <div class="d-sub"><span>${d.origin === "uploaded" ? "Uploaded by you" : "Tailored by the pipeline"}</span><span>${esc(fmtFull(d.created_at))}</span></div>
    <div class="actions">
      ${d.has_pdf ? `<button class="btn" data-action="toggle-preview">${state.preview ? "Hide preview" : "Preview PDF"}</button>
      <a class="btn" href="/api/resumes/${encodeURIComponent(d.id)}/pdf" target="_blank" rel="noopener">Open PDF</a>` : `<span class="muted">The PDF file is missing on disk.</span>`}
    </div>
    ${previewBlock(d)}
  </div>
  <div class="d-body">
    <section class="d-sec"><h3>Used in</h3>
      ${
        d.used_by.length
          ? `<div class="mini-list">${d.used_by
              .map(
                (u) => `<div class="mini-row" data-action="open-job" data-id="${esc(u.job_id)}" tabindex="0" role="button">
                  <div class="grow"><div class="job-title">${esc(u.title)}</div><div class="job-sub"><span class="co">${esc(u.company)}</span></div></div>${chip(u.status)}</div>`
              )
              .join("")}</div>`
          : `<p class="note-line">No application uses this resume yet.</p>`
      }
    </section>
    <section class="d-sec"><h3>What it says</h3>
      ${
        d.bullets.length
          ? d.bullets
              .map(
                (b) => `<div class="bullet"><div class="entry">${esc(b.entry || "")}</div><div>${esc(b.text)}</div>
                  ${b.original ? `<details><summary>Original wording</summary><div class="orig">${esc(b.original)}</div></details>` : ""}</div>`
              )
              .join("")
          : `<p class="note-line">${d.origin === "uploaded" ? "This is your own PDF, so its content is only in the file." : "No bullet details were recorded."}</p>`
      }
    </section>
  </div>`;
}

/* ---------------------------------------------------------------- resume dialog */

function dateDefault() {
  return new Date().toLocaleDateString("en-CA");
}
function dateToIso(dateStr) {
  if (!dateStr) return null;
  const today = dateStr === dateDefault();
  return (today ? new Date() : new Date(`${dateStr}T12:00:00`)).toISOString();
}

async function openResumeDialog(mode, jobId) {
  const job = await api(`/jobs/${encodeURIComponent(jobId)}`);
  let others = [];
  try {
    others = (await api("/resumes?page_size=100")).items.filter((r) => r.job_posting_id !== job.id);
  } catch {}

  const own = job.resume_versions.slice();
  if (job.resume && !own.some((r) => r.id === job.resume.id)) own.unshift(job.resume);
  const current = job.resume?.id || own[0]?.id || "";
  const apply = mode === "apply";

  const option = (r) => `<label class="opt"><input type="radio" name="choice" value="${esc(r.id)}" ${r.id === current ? "checked" : ""}>
    <span class="body"><span class="on">${esc(r.name)}</span><span class="om">${r.origin === "uploaded" ? "Uploaded" : "Tailored"}, ${esc(fmtFull(r.created_at))}</span></span></label>`;

  const dlg = $("#dialog");
  dlg.dataset.job = job.id;
  dlg.dataset.app = job.application_id;
  dlg.dataset.mode = mode;
  dlg.innerHTML = `<form id="rd-form" novalidate>
    <div><h2 id="dialog-title">${apply ? "Which resume did you use?" : "Change resume"}</h2>
      <p class="sub">${esc(job.title)}, ${esc(job.company)}</p></div>
    <div class="opts" role="radiogroup" aria-label="Resume">
      ${own.map(option).join("")}
      ${others.length ? `<label class="opt"><input type="radio" name="choice" value="__other"><span class="body"><span class="on">A resume from another job</span>
        <select id="rd-other" aria-label="Resume from another job">${others
          .map((r) => `<option value="${esc(r.id)}">${esc(r.name)}${r.job_title ? `, ${esc(r.job_title)}` : ""}</option>`)
          .join("")}</select></span></label>` : ""}
      <label class="opt"><input type="radio" name="choice" value="__upload" ${current ? "" : "checked"}><span class="body"><span class="on">Upload a PDF</span>
        <input type="file" id="rd-file" accept="application/pdf" aria-label="PDF file">
        <input type="text" id="rd-label" maxlength="120" placeholder="Name it, for example General AI resume" aria-label="Resume name"></span></label>
    </div>
    ${apply ? `<label class="field"><span>Applied on</span><input type="date" id="rd-date" value="${dateDefault()}" max="${dateDefault()}"></label>
      <label class="field"><span>Notes (optional)</span><textarea id="rd-notes" maxlength="5000" placeholder="Referral, recruiter name">${esc(job.notes || "")}</textarea></label>` : ""}
    <p class="form-error" id="rd-error" role="alert" hidden></p>
    <div class="dialog-actions"><button type="button" class="btn btn-quiet" data-action="close-dialog">Cancel</button>
      <button type="submit" class="btn btn-primary" id="rd-submit">${apply ? "Mark as applied" : "Use this resume"}</button></div>
  </form>`;
  dlg.showModal();
}

async function submitResumeDialog() {
  const dlg = $("#dialog");
  const form = $("#rd-form");
  const err = $("#rd-error");
  const btn = $("#rd-submit");
  const mode = dlg.dataset.mode;
  const fail = (m) => {
    err.textContent = m;
    err.hidden = false;
  };
  err.hidden = true;

  const choice = form.querySelector('input[name="choice"]:checked')?.value;
  if (!choice) return fail("Choose a resume, or upload one.");

  btn.disabled = true;
  try {
    let resumeId = choice;
    if (choice === "__other") resumeId = $("#rd-other").value;
    if (choice === "__upload") {
      const file = $("#rd-file").files[0];
      if (!file) return fail("Pick a PDF file to upload.");
      const fd = new FormData();
      fd.append("file", file);
      fd.append("label", $("#rd-label").value.trim());
      fd.append("attach", "false");
      resumeId = (await api(`/jobs/${encodeURIComponent(dlg.dataset.job)}/resumes`, { method: "POST", form: fd })).id;
    }
    if (mode === "apply") {
      await api(`/applications/${encodeURIComponent(dlg.dataset.app)}/mark-applied`, {
        method: "POST",
        json: { resume_version_id: resumeId, applied_at: dateToIso($("#rd-date").value), notes: $("#rd-notes").value },
      });
      toast("Marked as applied");
    } else {
      await api(`/applications/${encodeURIComponent(dlg.dataset.app)}`, { method: "PATCH", json: { resume_version_id: resumeId } });
      toast("Resume updated");
    }
    dlg.close();
    await refresh();
  } catch (e) {
    fail(e.message);
  } finally {
    btn.disabled = false;
  }
}

/* ---------------------------------------------------------------- actions */

async function refresh() {
  await loadStats();
  const { tab } = readHash();
  if (tab === "overview") await renderOverview();
  else if (tab === "resumes") await loadResumes();
  else if (tab === "pulls") await renderPulls();
  else await loadList();
  await refreshDrawer();
}

async function changeStatus(appId, to, message) {
  await api(`/applications/${encodeURIComponent(appId)}/status`, { method: "POST", json: { status: to } });
  toast(message);
  await refresh();
}

const STATUS_TOAST = {
  skipped: "Skipped",
  matched: "Moved back to matched",
  rejected: "Marked rejected",
  manual_needed: "Moved back to needs action",
};

const handlers = {
  "open-job": (el) => navigateDrawer("job", el.dataset.id),
  "open-resume": (el) => {
    state.preview = false;
    navigateDrawer("resume", el.dataset.id);
  },
  "open-pull": (el) => {
    const params = new URLSearchParams({ run: el.dataset.id });
    writeHash("pulls", params);
  },
  "pull-group": (el) => {
    const { tab, params } = readHash();
    if (el.dataset.group) params.set("group", el.dataset.group);
    else params.delete("group");
    writeHash(tab, params, { replace: true });
    state.listKey = listKeyOf(tab, params);
    renderPullDetail();
  },
  "tailor-pull": async (el) => {
    // Saves an over-cap job if needed, then tailors it (one Groq call), so it can take a few seconds.
    const label = el.textContent;
    el.disabled = true;
    el.textContent = "Tailoring...";
    el.setAttribute("aria-busy", "true");
    try {
      const res = await api(`/pulls/jobs/${encodeURIComponent(el.dataset.id)}/tailor`, { method: "POST" });
      toast(res.created ? "Tailored resume ready" : "This job already had a tailored resume");
      await loadPullDetail(state.pull.id);
      navigateDrawer("job", res.job_id);
    } finally {
      if (el.isConnected) {
        el.disabled = false;
        el.textContent = label;
        el.removeAttribute("aria-busy");
      }
    }
  },
  none: () => {}, // links inside clickable rows: let the browser follow them, don't open the drawer
  "close-drawer": () => navigateDrawer(),
  "close-dialog": () => $("#dialog").close(),
  "toggle-preview": () => {
    state.preview = !state.preview;
    renderDrawer();
  },
  "apply-flow": (el) => openResumeDialog("apply", el.dataset.id),
  "change-flow": (el) => openResumeDialog("change", el.dataset.id),
  status: (el) => changeStatus(el.dataset.app, el.dataset.to, STATUS_TOAST[el.dataset.to] || "Updated"),
  "undo-applied": (el) => {
    if (confirm("Undo applied? This clears the applied date and moves the job back to needs action.")) {
      return changeStatus(el.dataset.app, "manual_needed", STATUS_TOAST.manual_needed);
    }
  },
  unreject: async (el) => {
    const d = state.drawer?.data;
    await api(`/applications/${encodeURIComponent(d.application_id)}/mark-applied`, {
      method: "POST",
      json: { resume_version_id: d.resume?.id ?? null, applied_at: d.applied_at },
    });
    toast("Moved back to applied");
    await refresh();
  },
  "save-notes": async (el) => {
    await api(`/applications/${encodeURIComponent(el.dataset.app)}`, { method: "PATCH", json: { notes: $("#notes").value } });
    toast("Notes saved");
    await refresh();
  },
  sort: (el) => {
    const { tab, params } = readHash();
    params.set("sort", el.dataset.sort);
    params.set("order", el.dataset.order);
    params.delete("page");
    return commitListParams(tab, params);
  },
  page: (el) => {
    const { tab, params } = readHash();
    params.set("page", el.dataset.page);
    const done = tab === "resumes" ? (writeHash(tab, params, { replace: true }), (state.listKey = listKeyOf(tab, params)), loadResumes()) : commitListParams(tab, params);
    return Promise.resolve(done).then(() => window.scrollTo({ top: 0 }));
  },
};

document.addEventListener("click", (e) => {
  const el = e.target.closest("[data-action]");
  if (!el || el.disabled) return;
  const fn = handlers[el.dataset.action];
  if (fn) guarded(() => fn(el));
});

document.addEventListener("keydown", (e) => {
  if ((e.key === "Enter" || e.key === " ") && e.target.matches("tr[data-action], .mini-row[data-action]")) {
    e.preventDefault();
    e.target.click();
  } else if (e.key === "Escape" && !$("#dialog").open && state.drawer) {
    navigateDrawer();
  }
});

document.addEventListener("submit", (e) => {
  if (e.target.id === "rd-form") {
    e.preventDefault();
    guarded(submitResumeDialog);
  }
});

// Picking a file, or the other-job select, selects its radio so the choice is obvious.
document.addEventListener("input", (e) => {
  if (e.target.id === "rd-file" || e.target.id === "rd-label") $('input[value="__upload"]')?.click();
  if (e.target.id === "rd-other") $('input[value="__other"]')?.click();
});

let searchTimer;
document.addEventListener("input", (e) => {
  if (e.target.matches('[data-filter="q"]')) {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => setFilter("q", e.target.value.trim()), 250);
  }
});
document.addEventListener("change", (e) => {
  const t = e.target;
  if (t.matches("select[data-filter]")) setFilter(t.dataset.filter, t.value);
  else if (t.matches('input[data-filter="remote"]')) setFilter("remote", t.checked ? "true" : "");
  else if (t.dataset.change === "applied-date" && t.value) {
    guarded(async () => {
      await api(`/applications/${encodeURIComponent(state.drawer.data.application_id)}`, {
        method: "PATCH",
        json: { applied_at: dateToIso(t.value) },
      });
      toast("Applied date updated");
      await refresh();
    });
  }
});

$("#scrim").addEventListener("click", () => navigateDrawer());
$("#dialog").addEventListener("click", (e) => {
  if (e.target === $("#dialog")) $("#dialog").close(); // click on the backdrop
});

window.addEventListener("hashchange", route);
renderTabs();
loadStats().catch(() => {});
route();
