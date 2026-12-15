"use strict";

/* ------------------------------------------------------------------ helpers */
const $ = (id) => document.getElementById(id);
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const DEFAULT_FEED = () => ({
  name: "",
  wiki_page: "",
  tables: "0",
  webhooks: [""],
  schedules: [{ days: [0, 1, 2, 3, 4, 5, 6], times: ["09:00"] }],
  color: "#3498db",
  title_column: "",
  columns: [],
  message_prefix: "",
});

/** Build an element. Text is always set with textContent, never as HTML. */
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else if (k in node && typeof v !== "string") node[k] = v;
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

async function api(method, path, body) {
  const res = await fetch(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
  });
  if (res.status === 401) {
    location.href = "/login";
    throw new Error("Logged out");
  }
  let data = {};
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) {
    const err = new Error(data.error || `Request failed (${res.status})`);
    err.data = data;
    err.status = res.status;
    throw err;
  }
  return data;
}

let toastTimer;
function toast(message, kind = "") {
  const t = $("toast");
  t.textContent = message;
  t.className = `toast ${kind}`;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, kind === "bad" ? 9000 : 5000);
}

function confirmBox(title, text, okLabel = "OK", danger = false) {
  const d = $("confirm");
  $("confirm-title").textContent = title;
  $("confirm-text").textContent = text;
  const yes = $("confirm-yes");
  yes.textContent = okLabel;
  yes.className = `btn ${danger ? "danger" : "primary"}`;
  return new Promise((resolve) => {
    const done = (v) => {
      yes.onclick = null;
      $("confirm-no").onclick = null;
      d.onclose = null;
      if (d.open) d.close();
      resolve(v);
    };
    yes.onclick = () => done(true);
    $("confirm-no").onclick = () => done(false);
    d.onclose = () => done(false);
    d.showModal();
    yes.focus();
  });
}

async function busy(button, fn) {
  const label = button.textContent;
  button.disabled = true;
  button.replaceChildren(el("span", { class: "spinner" }), " " + label);
  try {
    return await fn();
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

let timezone = "UTC";
function fmtDate(iso) {
  if (!iso) return "";
  return new Intl.DateTimeFormat(undefined, {
    timeZone: timezone, weekday: "short", month: "short", day: "numeric",
    hour: "numeric", minute: "2-digit",
  }).format(new Date(iso));
}

function relative(iso) {
  const diff = (new Date(iso) - Date.now()) / 60000;
  const abs = Math.abs(diff);
  let s;
  if (abs < 1) return "now";
  if (abs < 60) s = `${Math.round(abs)} min`;
  else if (abs < 60 * 36) s = `${Math.round(abs / 60)} h`;
  else s = `${Math.round(abs / 1440)} days`;
  return diff > 0 ? `in ${s}` : `${s} ago`;
}

function pageTitleFromUrl(url) {
  try {
    const u = new URL(url);
    const part = u.pathname.includes("/wiki/") ? u.pathname.split("/wiki/")[1]
      : (u.searchParams.get("title") || u.pathname.split("/").pop());
    return decodeURIComponent(part).replace(/_/g, " ") || url;
  } catch (_) {
    return url;
  }
}

/* ------------------------------------------------------------------ feed list */
let feeds = [];

async function refresh() {
  try {
    const data = await api("GET", "/api/feeds");
    timezone = data.timezone;
    feeds = data.feeds;
    $("tz").textContent = `Times in ${timezone}`;
    renderVersion(data.app);
    document.querySelectorAll(".tz-name").forEach((n) => { n.textContent = timezone; });
    renderFeeds();
  } catch (e) {
    if (e.message !== "Logged out") toast(`Couldn't load feeds: ${e.message}`, "bad");
  }
}

function renderVersion(app) {
  if (!app) return;
  const v = $("version");
  let text = `v${app.version}`;
  if (app.updated) {
    const day = new Intl.DateTimeFormat(undefined, { timeZone: timezone, year: "numeric", month: "short", day: "numeric" })
      .format(new Date(app.updated));
    text += ` · updated ${day}`;
  } else {
    text += " · local build";
  }
  v.textContent = text;
  v.title = app.commit ? `Commit ${app.commit}` : "Built locally, not by GitHub";
}

function renderFeeds() {
  const box = $("feeds");
  if (!feeds.length) {
    box.replaceChildren(el("div", { class: "empty" },
      el("h2", { text: "No feeds yet" }),
      el("p", { class: "muted", text: "Create a feed to start posting wiki entries to Discord." }),
      el("button", { class: "btn primary", type: "button", text: "+ New feed", onclick: () => openEditor(null) })));
    return;
  }
  box.replaceChildren(...feeds.map(feedCard));
}

function feedCard(f) {
  const s = f.status || {};
  const on = f.enabled !== false;
  const swatch = el("span", { class: "swatch" });
  swatch.style.background = f.color;

  const postBtn = el("button", { class: "btn small", type: "button", text: "Post now" });
  postBtn.addEventListener("click", () => postNow(f, postBtn));

  const head = el("div", { class: "feed-head" },
    swatch,
    el("h2", { text: f.name }),
    el("span", { class: `badge ${on ? "on" : "off"}`, text: on ? "Active" : "Paused" }),
    el("div", { class: "feed-actions" },
      postBtn,
      el("button", { class: "btn small", type: "button", text: on ? "Pause" : "Resume", onclick: (e) => toggleFeed(f, e.currentTarget) }),
      el("button", { class: "btn small", type: "button", text: "Edit", onclick: () => openEditor(f) }),
      el("button", { class: "btn small danger", type: "button", text: "Delete", onclick: () => deleteFeed(f) })));

  const facts = el("dl", { class: "facts" });
  const fact = (label, ...value) => facts.append(el("dt", { text: label }), el("dd", {}, ...value));

  fact("Page", el("a", { href: f.wiki_page, target: "_blank", rel: "noopener noreferrer", text: pageTitleFromUrl(f.wiki_page) }),
    el("span", { class: "muted", text: ` · tables ${f.tables}` }));
  fact("Channels", `${f.webhooks.length} webhook${f.webhooks.length === 1 ? "" : "s"}`);
  fact("Schedule", s.schedule_text || "—");
  if (!on) fact("Next post", el("span", { class: "muted", text: "Paused" }));
  else if (s.next_run) fact("Next post", `${fmtDate(s.next_run)} `, el("span", { class: "muted", text: `(${relative(s.next_run)})` }));
  if (s.last_post) {
    const lp = s.last_post;
    const title = lp.link ? el("a", { href: lp.link, target: "_blank", rel: "noopener noreferrer", text: lp.title }) : lp.title;
    const extra = [fmtDate(lp.at)];
    if (lp.channels > 1) extra.push(`sent to ${lp.sent} of ${lp.channels} channels`);
    if (lp.manual) extra.push("posted manually");
    fact("Last post", title, el("span", { class: "muted", text: ` · ${extra.join(" · ")}` }));
  } else {
    fact("Last post", el("span", { class: "muted", text: "Nothing posted yet" }));
  }
  if (s.total) fact("Progress", `Round ${s.cycle}: ${s.left} of ${s.total} entries left before repeating`);

  const card = el("article", { class: "card" }, head, facts);
  if (s.last_error) {
    const retry = s.retrying ? " It will retry automatically in a few minutes." : "";
    card.append(el("div", { class: "alert" }, `Problem on ${fmtDate(s.last_error.at)}: ${s.last_error.message}.${retry}`));
  }
  return card;
}

async function postNow(f, button) {
  const n = f.webhooks.length;
  const ok = await confirmBox(`Post now from “${f.name}”?`,
    `Picks a random entry and posts it to ${n} channel${n === 1 ? "" : "s"} right away. ` +
    "This is an extra post. It doesn't change the schedule.", "Post now");
  if (!ok) return;
  await busy(button, async () => {
    try {
      const { result } = await api("POST", `/api/feeds/${f.id}/post-now`);
      const where = result.channels > 1 ? ` to ${result.sent} of ${result.channels} channels` : "";
      toast(`Posted “${result.title}”${where}.`, result.failures.length ? "bad" : "good");
    } catch (e) {
      toast(`Post failed: ${e.message}`, "bad");
    }
  });
  refresh();
}

async function toggleFeed(f, button) {
  const resume = f.enabled === false;
  await busy(button, async () => {
    try {
      await api("POST", `/api/feeds/${f.id}/${resume ? "resume" : "pause"}`);
      toast(resume ? `“${f.name}” resumed. Times already passed today are skipped.` : `“${f.name}” paused.`, "good");
    } catch (e) {
      toast(e.message, "bad");
    }
  });
  refresh();
}

async function deleteFeed(f) {
  const ok = await confirmBox(`Delete “${f.name}”?`,
    "This removes the feed and its progress. Your Discord channels and webhooks aren't touched.", "Delete", true);
  if (!ok) return;
  try {
    await api("DELETE", `/api/feeds/${f.id}`);
    toast(`Deleted “${f.name}”.`, "good");
  } catch (e) {
    toast(e.message, "bad");
  }
  refresh();
}

/* ------------------------------------------------------------------ editor */
let form = DEFAULT_FEED();
let editingId = null;
let tablesInfo = null;   // result of /api/tables for the loaded page
let loadedPage = "";
let hookResults = {};    // url -> test result

function showView(name) {
  $("list-view").hidden = name !== "list";
  $("edit-view").hidden = name !== "edit";
  window.scrollTo(0, 0);
}

function openEditor(feed) {
  editingId = feed ? feed.id : null;
  form = feed ? JSON.parse(JSON.stringify({
    name: feed.name, wiki_page: feed.wiki_page, tables: feed.tables, webhooks: feed.webhooks.length ? feed.webhooks : [""],
    schedules: feed.schedules, color: feed.color, title_column: feed.title_column, columns: feed.columns,
    message_prefix: feed.message_prefix,
  })) : DEFAULT_FEED();
  tablesInfo = null;
  loadedPage = "";
  hookResults = {};
  $("edit-title").textContent = feed ? `Edit “${feed.name}”` : "New feed";
  $("save").textContent = feed ? "Save changes" : "Create feed";
  $("f-name").value = form.name;
  $("f-page").value = form.wiki_page;
  $("f-tables").value = form.tables;
  $("f-prefix").value = form.message_prefix;
  setColor(form.color);
  showErrors({});
  $("picker-status").hidden = true;
  renderPicker();
  renderHooks();
  renderSchedules();
  renderAppearance();
  showView("edit");
  if (feed) loadTables(true);
  else $("f-name").focus();
}

function showErrors(errors) {
  document.querySelectorAll("[data-error]").forEach((p) => {
    const msg = errors[p.dataset.error];
    p.textContent = msg || "";
    p.hidden = !msg;
  });
  const keys = Object.keys(errors);
  $("form-error").hidden = !keys.length;
  $("form-error").textContent = keys.length ? "Please fix the highlighted fields below." : "";
  ["name", "wiki_page", "tables", "color"].forEach((k) => {
    const id = { name: "f-name", wiki_page: "f-page", tables: "f-tables", color: "f-color-text" }[k];
    $(id).classList.toggle("invalid", !!errors[k]);
  });
}

/* ---------- tables */
function parseSpec(spec, count) {
  spec = String(spec || "").trim().toLowerCase();
  if (spec === "all") return [...Array(count).keys()];
  const out = new Set();
  for (const part of spec.split(",")) {
    const m = part.trim().match(/^(\d+)(?:\s*-\s*(\d+))?$/);
    if (!m) continue;
    let a = +m[1], b = m[2] === undefined ? a : +m[2];
    if (a > b) [a, b] = [b, a];
    for (let i = a; i <= b && i < count; i++) out.add(i);
  }
  return [...out].sort((x, y) => x - y);
}

function compress(indexes) {
  const out = [];
  let run = [];
  for (const i of [...new Set(indexes)].sort((x, y) => x - y)) {
    if (run.length && i === run[run.length - 1] + 1) { run.push(i); continue; }
    if (run.length) out.push(run.length === 1 ? `${run[0]}` : `${run[0]}-${run[run.length - 1]}`);
    run = [i];
  }
  if (run.length) out.push(run.length === 1 ? `${run[0]}` : `${run[0]}-${run[run.length - 1]}`);
  return out.join(",");
}

function selectedTables() {
  if (!tablesInfo) return [];
  const idx = parseSpec(form.tables, tablesInfo.tables.length);
  return tablesInfo.tables.filter((t) => idx.includes(t.index) && !t.error);
}

async function loadTables(auto = false) {
  const page = $("f-page").value.trim();
  const status = $("picker-status");
  if (!page) {
    if (!auto) showErrors({ wiki_page: "Paste a link to the wiki page first" });
    return;
  }
  status.hidden = false;
  status.className = "hint";
  status.replaceChildren(el("span", { class: "spinner" }), " Reading the page…");
  const btn = $("load-tables");
  btn.disabled = true;
  try {
    tablesInfo = await api("POST", "/api/tables", { wiki_page: page, title_column: form.title_column });
    loadedPage = page;
    const n = tablesInfo.tables.length;
    status.textContent = `Found ${n} table${n === 1 ? "" : "s"} on “${tablesInfo.title}”.` +
      (n ? " Tick the ones to draw entries from." : " This page has no tables the bot can read.");
    if (!form.name.trim() && !editingId) {
      form.name = tablesInfo.title.replace(/^List of /i, "").replace(/^./, (c) => c.toUpperCase());
      $("f-name").value = form.name;
    }
  } catch (e) {
    tablesInfo = null;
    status.className = "error-text";
    status.textContent = e.message;
  } finally {
    btn.disabled = false;
    renderPicker();
    renderAppearance();
  }
}

function setTables(spec) {
  form.tables = spec;
  $("f-tables").value = spec;
  renderPicker();
  renderAppearance();
}

function renderPicker() {
  const box = $("picker");
  if (!tablesInfo || !tablesInfo.tables.length) { box.hidden = true; box.replaceChildren(); return; }
  const oldList = box.querySelector(".table-list");
  const scroll = oldList ? oldList.scrollTop : 0;
  const all = form.tables.trim().toLowerCase() === "all";
  const chosen = selectedTables();
  const entries = chosen.reduce((n, t) => n + t.rows, 0);

  const allBox = el("input", { type: "checkbox", checked: all });
  allBox.addEventListener("change", () => {
    setTables(allBox.checked ? "all" : compress(tablesInfo.tables.filter((t) => !t.error).map((t) => t.index)));
  });

  const bar = el("div", { class: "picker-bar" },
    el("span", { class: "summary" }, el("strong", { text: `${chosen.length} of ${tablesInfo.tables.length} tables` }),
      ` selected · ${entries.toLocaleString()} entries`),
    el("label", { class: "check-line" }, allBox, "Every table, including ones added later"),
    el("button", { class: "btn small", type: "button", text: "Clear", disabled: all, onclick: () => setTables("") }));

  const parts = [bar];
  if (tablesInfo.groups.length) {
    parts.push(el("div", { class: "suggestions" },
      el("span", { class: "label", text: "Neighbouring tables with the same columns, e.g. a list split into A, B, C… sections:" }),
      tablesInfo.groups.map((g) => el("button", {
        class: "btn small", type: "button",
        text: `Use tables ${g.from}–${g.to} (${g.rows.toLocaleString()} entries)`,
        onclick: () => setTables(`${g.from}-${g.to}`),
      }))));
  }

  const chosenIdx = new Set(chosen.map((t) => t.index));
  const list = el("div", { class: "table-list" }, tablesInfo.tables.map((t) => {
    const cb = el("input", { type: "checkbox", checked: chosenIdx.has(t.index), disabled: !!t.error || all });
    cb.addEventListener("change", () => {
      const now = new Set(chosenIdx);
      if (cb.checked) now.add(t.index); else now.delete(t.index);
      setTables(compress([...now]));
    });
    return el("label", { class: `table-item${t.error ? " disabled" : ""}` }, cb,
      el("span", { class: "t-name", text: `Table ${t.index}${t.heading ? ` · ${t.heading}` : ""}` }),
      el("span", { class: "t-meta", text: t.error ? t.error : `${t.rows.toLocaleString()} entries · ${t.columns.join(", ")}` }),
      t.sample && t.sample.length ? el("span", { class: "t-sample", text: `e.g. ${t.sample.filter(Boolean).slice(0, 4).join(" · ")}` }) : null);
  }));
  parts.push(list);
  box.replaceChildren(...parts);
  box.hidden = false;
  list.scrollTop = scroll;
}

/* ---------- webhooks */
function renderHooks() {
  const box = $("hooks");
  box.replaceChildren(...form.webhooks.map((url, i) => {
    const input = el("input", {
      type: "url", value: url, placeholder: "https://discord.com/api/webhooks/…",
      "aria-label": `Webhook ${i + 1}`, autocomplete: "off", spellcheck: "false",
    });
    input.addEventListener("input", () => { form.webhooks[i] = input.value.trim(); });
    const remove = el("button", {
      class: "btn icon small", type: "button", text: "Remove", "aria-label": `Remove webhook ${i + 1}`,
      disabled: form.webhooks.length === 1 && !url,
      onclick: () => {
        form.webhooks.splice(i, 1);
        if (!form.webhooks.length) form.webhooks.push("");
        renderHooks();
      },
    });
    const r = hookResults[url];
    let result = null;
    if (r) {
      result = r.ok
        ? el("p", { class: "hook-result ok", text: `✓ Works: posts as “${r.name}” in channel ${r.channel_id}` })
        : el("p", { class: "hook-result bad", text: `✗ ${r.error}` });
    }
    return el("div", {}, el("div", { class: "row" }, input, remove), result);
  }));
}

async function testHooks(button) {
  const urls = form.webhooks.map((u) => u.trim()).filter(Boolean);
  if (!urls.length) { toast("Paste a webhook URL first.", "bad"); return; }
  await busy(button, async () => {
    try {
      const { results } = await api("POST", "/api/webhooks/test", { webhooks: urls });
      results.forEach((r) => { hookResults[r.url] = r; });
      const bad = results.filter((r) => !r.ok).length;
      toast(bad ? `${bad} of ${results.length} webhooks didn't work. See below.` : "All webhooks work.", bad ? "bad" : "good");
    } catch (e) {
      toast(e.message, "bad");
    }
  });
  renderHooks();
}

/* ---------- schedules */
function scheduleSummary(s) {
  const d = [...s.days].sort();
  let days;
  if (d.length === 7) days = "Every day";
  else if (d.join() === "0,1,2,3,4") days = "Weekdays";
  else if (d.join() === "5,6") days = "Weekends";
  else if (!d.length) days = "No days picked";
  else days = d.map((i) => DAYS[i]).join(", ");
  const times = s.times.filter(Boolean);
  return `${days} at ${times.length ? times.join(", ") : "—"}`;
}

function renderSchedules() {
  const box = $("schedules");
  box.replaceChildren(...form.schedules.map((s, i) => {
    const summary = el("span", { class: "muted small", text: scheduleSummary(s) });
    const update = () => { summary.textContent = scheduleSummary(s); };

    const dayChips = DAYS.map((name, d) => {
      const chip = el("button", { class: "chip", type: "button", text: name, "aria-pressed": String(s.days.includes(d)) });
      chip.addEventListener("click", () => {
        s.days = s.days.includes(d) ? s.days.filter((x) => x !== d) : [...s.days, d].sort();
        chip.setAttribute("aria-pressed", String(s.days.includes(d)));
        update();
      });
      return chip;
    });
    const preset = (label, days) => el("button", {
      class: "chip preset", type: "button", text: label,
      onclick: () => { s.days = days; renderSchedules(); },
    });

    const times = el("div", { class: "times" },
      s.times.map((t, j) => {
        const input = el("input", { type: "time", value: t, "aria-label": `Time ${j + 1}`, required: true });
        input.addEventListener("input", () => { s.times[j] = input.value; update(); });
        return el("span", { class: "time-item" }, input,
          s.times.length > 1 ? el("button", {
            class: "btn icon small ghost", type: "button", text: "✕", "aria-label": `Remove time ${j + 1}`,
            onclick: () => { s.times.splice(j, 1); renderSchedules(); },
          }) : null);
      }),
      el("button", {
        class: "btn small", type: "button", text: "+ Add time",
        onclick: () => { s.times.push("18:00"); renderSchedules(); },
      }));

    return el("div", { class: "schedule" },
      el("div", { class: "schedule-head" },
        el("h3", {}, `Schedule ${i + 1} `, summary),
        form.schedules.length > 1 ? el("button", {
          class: "btn small ghost danger", type: "button", text: "Remove",
          onclick: () => { form.schedules.splice(i, 1); renderSchedules(); },
        }) : null),
      el("div", { class: "chips" }, dayChips, preset("Every day", [0, 1, 2, 3, 4, 5, 6]),
        preset("Weekdays", [0, 1, 2, 3, 4]), preset("Weekends", [5, 6])),
      times);
  }));
}

/* ---------- appearance */
function setColor(c) {
  form.color = c;
  $("f-color").value = /^#[0-9a-f]{6}$/i.test(c) ? c : "#3498db";
  $("f-color-text").value = c;
  renderPreview();
}

function availableColumns() {
  const cols = [];
  for (const t of selectedTables()) for (const c of t.columns) if (!cols.includes(c)) cols.push(c);
  return cols;
}

function renderAppearance() {
  const cols = availableColumns();

  const sel = $("f-title-col");
  const opts = [el("option", { value: "", text: cols.length ? `First column (${cols[0]})` : "First column" })];
  const names = [...cols];
  if (form.title_column && !names.includes(form.title_column)) names.push(form.title_column);
  names.forEach((c) => opts.push(el("option", { value: c, text: c })));
  sel.replaceChildren(...opts);
  sel.value = form.title_column || "";
  $("title-hint").textContent = cols.length ? "The column used as each post's headline."
    : "The column used as each post's headline. Load the page's tables above to pick from its columns.";

  const chips = $("columns");
  const known = [...cols];
  form.columns.forEach((c) => { if (!known.includes(c)) known.push(c); });
  chips.replaceChildren(...known.map((c) => {
    const chip = el("button", { class: "chip", type: "button", text: c, "aria-pressed": String(form.columns.includes(c)) });
    chip.addEventListener("click", () => {
      form.columns = form.columns.includes(c) ? form.columns.filter((x) => x !== c) : known.filter((x) => x === c || form.columns.includes(x));
      renderAppearance();
    });
    return chip;
  }));
  const hint = $("columns-hint");
  if (!known.length) hint.textContent = "Load the page's tables above to choose columns. Until then, every column is shown.";
  else if (!form.columns.length) hint.textContent = "Every column is shown. Click columns to show only those.";
  else {
    hint.replaceChildren(`Only the highlighted columns are shown. `,
      el("button", { class: "btn small ghost", type: "button", text: "Show every column", onclick: () => { form.columns = []; renderAppearance(); } }));
  }
  renderPreview();
}

function renderPreview() {
  const p = $("preview");
  p.querySelector(".bar").style.background = form.color;
  p.querySelector(".p-prefix").textContent = form.message_prefix;
  p.querySelector(".p-prefix").hidden = !form.message_prefix;
  const t = selectedTables()[0];
  let title = "Example entry";
  const fields = [];
  if (t && t.sample.length) {
    const cols = t.columns.slice(0, t.sample.length);
    const titleCol = form.title_column && cols.includes(form.title_column) ? form.title_column : cols[0];
    title = t.sample[cols.indexOf(titleCol)] || title;
    const shown = form.columns.length ? cols.filter((c) => form.columns.includes(c)) : cols;
    shown.filter((c) => c !== titleCol).slice(0, 4).forEach((c) => {
      const v = t.sample[cols.indexOf(c)];
      if (v) fields.push(el("div", { class: "p-field" }, el("b", { text: c }), v));
    });
  }
  p.querySelector(".p-title").textContent = title;
  p.querySelector(".p-fields").replaceChildren(...fields);
  p.querySelector(".p-foot").textContent = `From Wikipedia: ${tablesInfo ? tablesInfo.title : "…"}`;
}

/* ---------- save */
async function save(e) {
  e.preventDefault();
  form.name = $("f-name").value.trim();
  form.wiki_page = $("f-page").value.trim();
  form.tables = $("f-tables").value.trim();
  form.message_prefix = $("f-prefix").value.trim();
  const body = { ...form, webhooks: form.webhooks.map((u) => u.trim()).filter(Boolean) };
  const button = $("save");
  await busy(button, async () => {
    try {
      if (editingId) await api("PUT", `/api/feeds/${editingId}`, body);
      else await api("POST", "/api/feeds", body);
      toast(editingId ? "Changes saved." : `Created “${form.name}”.`, "good");
      showView("list");
      refresh();
    } catch (err) {
      if (err.data && err.data.errors) {
        showErrors(err.data.errors);
        $("form-error").scrollIntoView({ behavior: "smooth", block: "center" });
      } else {
        toast(err.message, "bad");
      }
    }
  });
}

/* ------------------------------------------------------------------ wiring */
$("new-feed").addEventListener("click", () => openEditor(null));
document.querySelectorAll('[data-action="cancel"]').forEach((b) => b.addEventListener("click", () => { showView("list"); refresh(); }));
$("editor").addEventListener("submit", save);
$("load-tables").addEventListener("click", () => loadTables(false));
$("f-page").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); loadTables(false); } });
$("f-page").addEventListener("input", () => {
  form.wiki_page = $("f-page").value.trim();
  if (tablesInfo && form.wiki_page !== loadedPage) {
    const s = $("picker-status");
    s.hidden = false;
    s.className = "hint";
    s.textContent = "The link changed. Click Load tables to read the new page.";
  }
});
$("f-name").addEventListener("input", () => { form.name = $("f-name").value; });
$("f-tables").addEventListener("input", () => { form.tables = $("f-tables").value.trim(); renderPicker(); renderAppearance(); });
$("f-prefix").addEventListener("input", () => { form.message_prefix = $("f-prefix").value; renderPreview(); });
$("f-title-col").addEventListener("change", () => { form.title_column = $("f-title-col").value; renderPreview(); });
$("f-color").addEventListener("input", () => setColor($("f-color").value));
$("f-color-text").addEventListener("input", () => {
  let v = $("f-color-text").value.trim();
  if (/^[0-9a-f]{6}$/i.test(v)) v = `#${v}`;
  form.color = v;
  if (/^#[0-9a-f]{6}$/i.test(v)) { $("f-color").value = v; renderPreview(); }
});
$("add-hook").addEventListener("click", () => {
  form.webhooks.push("");
  renderHooks();
  const inputs = $("hooks").querySelectorAll("input");
  inputs[inputs.length - 1].focus();
});
$("test-hooks").addEventListener("click", (e) => testHooks(e.currentTarget));
$("add-schedule").addEventListener("click", () => {
  form.schedules.push({ days: [5, 6], times: ["12:00"] });
  renderSchedules();
});

refresh();
setInterval(() => { if (!$("list-view").hidden && !$("confirm").open) refresh(); }, 30000);
