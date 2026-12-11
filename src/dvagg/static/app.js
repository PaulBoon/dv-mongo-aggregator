"use strict";

// ---- Theme: follows the system until the user picks one with the header button ----
const THEME_KEY = "dvagg-theme";
const themeButton = document.getElementById("theme");
const systemDark = matchMedia("(prefers-color-scheme: dark)");

function storedTheme() {
  try { return localStorage.getItem(THEME_KEY); } catch { return null; }
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  const next = theme === "dark" ? "light" : "dark";
  themeButton.textContent = next === "dark" ? "Dark mode" : "Light mode";
  themeButton.title = themeButton.ariaLabel = `Switch to ${next} mode`;
}

themeButton.addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem(THEME_KEY, next); } catch { /* the choice just is not remembered */ }
  applyTheme(next);
});
systemDark.addEventListener("change", (e) => {
  if (!storedTheme()) applyTheme(e.matches ? "dark" : "light");
});
applyTheme(storedTheme() || (systemDark.matches ? "dark" : "light"));

const PAGE = 10;
const tree = document.getElementById("tree");
const detail = document.getElementById("detail");
const fmt = new Intl.NumberFormat();
let selectedNode = null;
let mode = "datasets";
let view = "explore";
const columns = []; // [{block, field, child}] in display order
const filters = []; // [{block, field, child, values: string}] values = raw textarea text
const checkboxes = new Map(); // column key -> tree checkbox
const filterButtons = new Map(); // column key -> tree filter button

function el(tag, props = {}, ...kids) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids);
  return e;
}

function loading(tag = "li") {
  return el(
    tag,
    { className: "loading muted", role: "status", ariaLabel: "Loading" },
    el("span", { className: "spinner", ariaHidden: "true" }),
    "Loading…",
  );
}

function setButtonLoading(button, on) {
  button.classList.toggle("is-loading", on);
  button.disabled = on;
  if (on) button.setAttribute("aria-busy", "true");
  else button.removeAttribute("aria-busy");
}

async function api(path, params = {}) {
  const url = withCollections(new URL(path, location.origin));
  for (const [k, v] of Object.entries(params)) if (v != null) url.searchParams.set(k, v);
  const res = await fetch(url);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || res.statusText);
  }
  return res.json();
}

// The collections in use: every request names them (repeated `collection` parameter).
let selected = []; // empty until known: the server then uses its default collection
const withCollections = (url) => {
  for (const name of selected) url.searchParams.append("collection", name);
  return url;
};

// Text with every http(s):// value made into a link that opens in a new tab. Table cells hold
// several values joined with "; ", so each part is checked on its own.
function linkify(value) {
  const parts = String(value ?? "").split("; ");
  return parts.flatMap((part, i) => {
    const node = /^https?:\/\/\S+$/i.test(part)
      ? el("a", { href: part, target: "_blank", rel: "noopener noreferrer", textContent: part })
      : part;
    return i ? ["; ", node] : [node];
  });
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {
    // Clipboard API unavailable (e.g. insecure context): fall back to a hidden textarea.
  }
  const area = el("textarea", { value: text });
  area.style.cssText = "position:fixed;opacity:0";
  document.body.append(area);
  area.select();
  document.execCommand("copy");
  area.remove();
}

// "Show pipeline" toggle plus a box with the MongoDB aggregation pipeline. It has two views:
// a commented mongosh script (readable, the default) and plain JSON to paste into Compass.
// `fetchPipeline` returns {database, collection, pipeline, script}.
const pipelineOpen = { facet: false, table: false };

function pipelineView(key, fetchPipeline) {
  const toggle = el("button", { title: "View the MongoDB aggregation pipeline behind this result" });
  const where = el("span");
  const view = el("select", { title: "How to show the pipeline" },
    el("option", { value: "script", textContent: "Readable (mongosh)" }),
    el("option", { value: "json", textContent: "JSON (Compass)" }));
  const copy = el("button", { textContent: "Copy" });
  const code = el("pre");
  const box = el("div", { className: "pipeline" }, el("header", {}, where, view, copy), code);
  let request = 0;
  let data = null;

  function sync() {
    box.hidden = !pipelineOpen[key];
    toggle.textContent = pipelineOpen[key] ? "Hide pipeline" : "Show pipeline";
  }

  function show() {
    const readable = view.value === "script" && data.script;
    where.textContent = readable
      ? `Run on ${data.database}.${data.collection}: paste into mongosh`
      : `Run on ${data.database}.${data.collection}: paste into the Aggregations tab in Compass (Text mode)`;
    code.textContent = readable ? data.script : JSON.stringify(data.pipeline, null, 2);
    copy.disabled = false;
  }

  async function refresh() {
    if (!pipelineOpen[key]) return;
    const current = ++request;
    toggle.classList.add("is-loading");
    toggle.setAttribute("aria-busy", "true");
    where.classList.add("loading");
    where.replaceChildren(
      el("span", { className: "spinner", ariaHidden: "true" }),
      "Loading pipeline…",
    );
    code.textContent = "";
    copy.disabled = true;
    try {
      const fetched = await fetchPipeline();
      if (current !== request) return;
      data = fetched;
      show();
    } catch (e) {
      if (current !== request) return;
      data = null;
      where.textContent = "";
      code.textContent = e.message;
      copy.disabled = true;
    } finally {
      if (current === request) {
        toggle.classList.remove("is-loading");
        toggle.removeAttribute("aria-busy");
        where.classList.remove("loading");
      }
    }
  }

  view.addEventListener("change", () => { if (data) show(); });
  toggle.addEventListener("click", () => {
    pipelineOpen[key] = !pipelineOpen[key];
    sync();
    refresh();
  });
  copy.addEventListener("click", async () => {
    await copyText(code.textContent);
    copy.textContent = "Copied!";
    setTimeout(() => { copy.textContent = "Copy"; }, 1500);
  });
  sync();
  refresh();
  return { toggle, box, refresh };
}

// Pseudo blocks for attributes that are not metadata fields (see pipelines.py).
const SECTIONS = {
  "@dataset": { label: "dataset", title: "dataset (top-level attributes)", tip: "Datasets that have this attribute" },
  "@datasetVersion": { label: "datasetVersion", title: "datasetVersion attributes", tip: "Datasets that have this attribute" },
  "@files": { label: "files", title: "files (per-file attributes)", tip: "Datasets with at least one file that has this attribute" },
};

function pathLabel({ block, field, child }) {
  if (block in SECTIONS) return [SECTIONS[block].label, ...field.split(".")].join(" › ");
  return [block, field, child].filter(Boolean).join(" › ");
}

function colKey({ block, field, child }) {
  return JSON.stringify([block, field, child ?? null]);
}

// A node is a block, a field or a compound child. `path` = {block, field, child}.
function makeNode(label, count, info, path, loadChildren, tip) {
  const expandable = typeof loadChildren === "function";
  const twisty = el("span", { className: "twisty", textContent: expandable ? "▸" : "" });
  const row = el("div", { className: "node" }, twisty);
  if (tip) row.title = tip;
  let pick = null;
  if (path && !expandable) {
    pick = el("input", { type: "checkbox", className: "pick", title: "Add as column" });
    pick.checked = columns.some((c) => colKey(c) === colKey(path));
    checkboxes.set(colKey(path), pick);
    pick.addEventListener("click", (e) => e.stopPropagation());
    pick.addEventListener("change", () => setColumn(path, pick.checked));
    row.append(pick);
  }
  row.append(el("span", { textContent: label }));
  if (info) row.append(el("span", { className: "type", textContent: info }));
  row.append(el("span", { className: "count", textContent: fmt.format(count) }));
  if (path && !expandable) {
    const fb = el("button", { className: "filter-btn", textContent: "filter", title: "Require a value (filter)" });
    fb.classList.toggle("on", filters.some((f) => colKey(f) === colKey(path)));
    filterButtons.set(colKey(path), fb);
    fb.addEventListener("click", (e) => {
      e.stopPropagation();
      setFilter(path, !filters.some((f) => colKey(f) === colKey(path)));
    });
    row.append(fb);
  }
  const li = el("li", {}, row);
  let kids = null;

  row.addEventListener("click", async () => {
    if (expandable) {
      if (kids) {
        kids.hidden = !kids.hidden;
      } else {
        kids = el("ul", {}, loading());
        li.append(kids);
        try {
          kids.replaceChildren(...(await loadChildren()));
        } catch (e) {
          kids.replaceChildren(el("li", { className: "error", textContent: e.message }));
        }
      }
      twisty.textContent = kids.hidden ? "▸" : "▾";
    } else if (view === "aggregate") {
      pick.checked = !pick.checked;
      setColumn(path, pick.checked);
    } else {
      selectedNode?.classList.remove("selected");
      selectedNode = row;
      row.classList.add("selected");
      showFacet(path);
    }
  });
  return li;
}

function fieldNodes(items, block, parent) {
  return items.map((f) => {
    const path = parent ? { block, field: parent, child: f.name } : { block, field: f.name };
    const compound = f.typeClass === "compound";
    const info = `${f.typeClass === "controlledVocabulary" ? "cv" : f.typeClass}${f.multiple ? " ×" : ""}`;
    const load = compound
      ? async () => fieldNodes((await api("/api/fields", { block, parent: f.name })).fields, block, f.name)
      : null;
    return makeNode(f.name, f.count, info, path, load);
  });
}

// Attributes of a section; `parentField` is the dotted path of the object being expanded.
function sectionNodes(block, items, parentField) {
  return items.map((f) => {
    const field = parentField ? `${parentField}.${f.name}` : f.name;
    const load = f.typeClass === "compound"
      ? async () => sectionNodes(block, (await api("/api/fields", { block, parent: field })).fields, field)
      : null;
    return makeNode(f.name, f.count, f.valueType, { block, field }, load, SECTIONS[block].tip);
  });
}

// A titled tree section. Built immediately; its attributes fill in as soon as they arrive
// (the files scan in particular takes a moment).
function attributeSection(block, gen) {
  const { title, tip } = SECTIONS[block];
  const list = el("ul", {}, loading());
  api("/api/fields", { block })
    .then(({ fields }) => {
      if (gen !== generation) return; // the collections changed meanwhile
      list.replaceChildren(...(fields.length
        ? sectionNodes(block, fields, null)
        : [el("li", { className: "muted", textContent: "No attributes found" })]));
    })
    .catch((e) => {
      if (gen === generation) list.replaceChildren(el("li", { className: "error", textContent: e.message }));
    });
  return treeSection(title, tip, list, true);
}

// `collapsed` sections start closed; only the metadataBlocks section starts open.
function treeSection(title, tip, list, collapsed = false) {
  list.hidden = collapsed;
  const twisty = el("span", { className: "twisty", textContent: collapsed ? "▸" : "▾" });
  const heading = el("div", { className: "section-title", title: `${tip}. Click to collapse or expand.` },
    twisty, el("span", { textContent: title }));
  heading.addEventListener("click", () => {
    list.hidden = !list.hidden;
    twisty.textContent = list.hidden ? "▸" : "▾";
  });
  return el("div", { className: "tree-section" }, heading, list);
}

let generation = 0; // counts tree (re)loads, so answers for earlier collections are dropped

async function loadTree() {
  const gen = generation;
  // Start the attribute sections right away so they load in parallel with the blocks.
  const dataset = attributeSection("@dataset", gen);
  const version = attributeSection("@datasetVersion", gen);
  const files = attributeSection("@files", gen);
  const data = await api("/api/blocks");
  if (gen !== generation) return;
  document.getElementById("total").textContent = `${fmt.format(data.total)} datasets`;
  const nodes = data.blocks.map((b) =>
    makeNode(b.name, b.count, null, null, async () =>
      fieldNodes((await api("/api/fields", { block: b.name })).fields, b.name, null)
    )
  );
  const blocks = treeSection("metadataBlocks", "Datasets that have this metadata block", el("ul", {}, ...nodes));
  const sections = [dataset, version, blocks, files];
  tree.replaceChildren(...sections.flatMap((s, i) => (i ? [el("hr", { className: "tree-divider" }), s] : [s])));
}

function exportUrl({ block, field, child }) {
  const url = withCollections(new URL("/api/facet/export", location.origin));
  for (const [k, v] of Object.entries({ block, field, ...(child ? { child } : {}), mode })) {
    url.searchParams.set(k, v);
  }
  return url.toString();
}

async function showFacet(path) {
  let loaded = 0;
  let max = 1; // highest count overall: the first value of the first page (sorted by count)
  const title = document.getElementById("explore-title");
  const stats = document.getElementById("facet-stats");
  const table = document.getElementById("facet-table");
  const tbody = el("tbody");
  const more = document.getElementById("facet-more");
  const all = document.getElementById("facet-all");
  const exp = document.getElementById("facet-export");
  const modeSel = document.getElementById("facet-mode");
  const msg = document.getElementById("facet-msg");
  title.textContent = pathLabel(path);
  more.hidden = all.hidden = modeSel.hidden = exp.hidden = false;
  modeSel.value = mode;
  const pipe = pipelineView("facet", () => api("/api/facet/pipeline", { ...path, mode }));
  pipe.toggle.dataset.dynamic = "true";
  document.getElementById("explore-controls").replaceChildren(
    more,
    all,
    modeSel,
    exp,
    pipe.toggle,
  );
  document.getElementById("facet-pipeline").replaceChildren(pipe.box);
  table.replaceChildren(el("table", {}, tbody));

  async function load(limit, trigger = null) {
    const previousStats = stats.textContent;
    msg.textContent = "";
    more.disabled = all.disabled = true;
    stats.classList.add("loading");
    stats.setAttribute("aria-busy", "true");
    stats.replaceChildren(
      el("span", { className: "spinner", ariaHidden: "true" }),
      loaded ? "Loading more values…" : "Loading values and counts…",
    );
    if (trigger) {
      trigger.classList.add("is-loading");
      trigger.setAttribute("aria-busy", "true");
    }
    try {
      const d = await api("/api/facet", { ...path, limit, offset: loaded, mode });
      if (loaded === 0) max = Math.max(d.values[0]?.count ?? 1, 1);
      for (const v of d.values) {
        const bar = el("div", { className: "bar", style: `width:${(v.count / max) * 100}%` });
        tbody.append(el("tr", {},
          el("td", { className: "v" }, bar, el("span", {}, ...linkify(v.value))),
          el("td", { className: "n", textContent: fmt.format(v.count) })));
      }
      loaded += d.values.length;
      stats.textContent =
        `${fmt.format(d.distinctValues)} distinct values · ${fmt.format(d.datasetsWithValue)} datasets with a value · ` +
        `${fmt.format(d.datasetsWithoutValue)} without · showing ${fmt.format(loaded)}`;
      more.disabled = all.disabled = loaded >= d.distinctValues;
      more.textContent = `Show ${Math.min(PAGE, d.distinctValues - loaded) || PAGE} more`;
    } catch (e) {
      msg.textContent = e.message;
      more.disabled = all.disabled = false;
      stats.textContent = previousStats || "Values and counts unavailable.";
    } finally {
      stats.classList.remove("loading");
      stats.removeAttribute("aria-busy");
      if (trigger) {
        trigger.classList.remove("is-loading");
        trigger.removeAttribute("aria-busy");
      }
    }
  }

  exp.href = exportUrl(path);
  modeSel.onchange = () => { mode = modeSel.value; showFacet(path); };
  more.onclick = () => load(PAGE, more);
  all.onclick = () => load(10000, all);
  await load(PAGE);
}

// ---- Aggregate view: one row per dataset, chosen fields as columns ----
const chips = document.getElementById("chips");
const aggMsg = document.getElementById("agg-msg");
const aggStats = document.getElementById("agg-stats");
const aggTable = document.getElementById("agg-table");
const aggMore = document.getElementById("agg-more");
const aggPipe = pipelineView("table", async () => {
  if (!columns.length) throw new Error("Select at least one column to see the pipeline.");
  return (await postJson("/api/table/pipeline", tableBody())).json();
});
document.getElementById("agg-controls").append(aggPipe.toggle);
document.getElementById("agg-pipeline").append(aggPipe.box);
let aggLoaded = 0;
let aggRequest = 0;
let aggTimer = null;

function setColumn(path, on) {
  const key = colKey(path);
  const i = columns.findIndex((c) => colKey(c) === key);
  if (on && i < 0) columns.push({ block: path.block, field: path.field, child: path.child ?? null });
  if (!on && i >= 0) columns.splice(i, 1);
  const box = checkboxes.get(key);
  if (box) box.checked = on;
  columnsChanged();
}

function moveColumn(i, delta) {
  [columns[i], columns[i + delta]] = [columns[i + delta], columns[i]];
  columnsChanged();
}

function renderChips() {
  chips.replaceChildren(...columns.map((c, i) => {
    const btn = (text, title, fn, disabled = false) =>
      el("button", { textContent: text, title, disabled, onclick: fn });
    return el("li", {},
      el("span", { textContent: pathLabel(c) }),
      btn("◂", "Move left", () => moveColumn(i, -1), i === 0),
      btn("▸", "Move right", () => moveColumn(i, 1), i === columns.length - 1),
      btn("✕", "Remove", () => setColumn(c, false)));
  }));
  document.getElementById("col-count").textContent = columns.length ? `(${columns.length})` : "";
}

function columnsChanged() {
  renderChips();
  updateHints();
  loadTable(true);
}

const filterList = document.getElementById("filters");
const filterValues = (f) => f.values.split("\n").map((v) => v.trim()).filter(Boolean);

function setFilter(path, on) {
  const key = colKey(path);
  const i = filters.findIndex((f) => colKey(f) === key);
  if (on && i < 0) filters.push({ block: path.block, field: path.field, child: path.child ?? null, values: "" });
  if (!on && i >= 0) filters.splice(i, 1);
  filterButtons.get(key)?.classList.toggle("on", on);
  renderFilters();
  loadTable(true);
}

function renderFilters() {
  filterList.replaceChildren(...filters.map((f) => {
    const box = el("textarea", {
      value: f.values,
      rows: 2,
      placeholder: "Any value — or accepted values, one per line",
    });
    box.addEventListener("input", () => {
      f.values = box.value;
      scheduleReload();
    });
    return el("li", {},
      el("span", { className: "path", textContent: pathLabel(f) }),
      el("button", { textContent: "✕", title: "Remove filter", onclick: () => setFilter(f, false) }),
      box);
  }));
}

function scheduleReload() {
  clearTimeout(aggTimer);
  aggTimer = setTimeout(() => loadTable(true), 300);
}

const tableBody = () => ({
  columns,
  filters: filters.map((f) => ({ block: f.block, field: f.field, child: f.child, values: filterValues(f) })),
  rows: rowMode.value,
});

const rowMode = document.getElementById("row-mode");
const hint = document.getElementById("agg-hint");
const filtersHint = document.getElementById("filters-hint");

function updateHints() {
  const perFile = rowMode.value === "file";
  let text = 'Tick fields in the tree to add columns. Multiple values of a field are joined into one cell with "; ".';
  if (perFile) {
    text = "Tick fields in the tree to add columns. The dataset id and the file id (dataFile.id) are always the first columns. " +
      "File attributes show the values of that file; every other column repeats the values of the file's dataset. " +
      "Datasets without files have no rows.";
    if (columns.length && !columns.some((c) => c.block === "@files")) {
      text += " No file attribute is selected yet, so the dataset values repeat for every file.";
    }
  }
  hint.textContent = text;
  filtersHint.textContent = 'Use the "filter" button next to a field in the tree to require a value. ' +
    'Leave the box empty for "has any value", or list accepted values, one per line. All filters must match.' +
    (perFile ? " A filter on a file attribute keeps only the files that match it." : "");
}

async function postJson(path, body) {
  const res = await fetch(withCollections(new URL(path, location.origin)), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    const reason = err.detail;
    throw new Error(typeof reason === "string" ? reason : res.statusText);
  }
  return res;
}

const exportButton = document.getElementById("export");

async function loadTable(reset) {
  const request = ++aggRequest;
  const previousStats = aggStats.textContent;
  aggMsg.textContent = "";
  if (reset) aggLoaded = 0;
  if (reset) aggPipe.refresh();
  if (!columns.length) {
    exportButton.disabled = true;
    aggMore.classList.remove("is-loading");
    aggMore.removeAttribute("aria-busy");
    aggTable.replaceChildren();
    aggStats.textContent = "";
    aggStats.classList.remove("loading");
    aggStats.removeAttribute("aria-busy");
    aggMore.hidden = true;
    return;
  }
  aggMore.disabled = true;
  exportButton.disabled = true;
  setButtonLoading(aggMore, !reset);
  aggStats.classList.add("loading");
  aggStats.setAttribute("aria-busy", "true");
  aggStats.replaceChildren(
    el("span", { className: "spinner", ariaHidden: "true" }),
    reset ? "Loading rows and counts…" : "Loading more rows…",
  );
  try {
    const res = await postJson("/api/table", { ...tableBody(), limit: PAGE, offset: aggLoaded });
    const data = await res.json();
    if (request !== aggRequest) return; // superseded by a newer selection
    const rows = data.rows.map((r) => el("tr", {}, ...r.map((v) => el("td", {}, ...linkify(v)))));
    if (reset) {
      aggTable.replaceChildren(el("table", {},
        el("thead", {}, el("tr", {}, ...data.columns.map((c) => el("th", { textContent: c })))),
        el("tbody", {}, ...rows)));
    } else {
      aggTable.querySelector("tbody").append(...rows);
    }
    aggLoaded += data.rows.length;
    aggStats.textContent =
      `Showing ${fmt.format(aggLoaded)} of ${fmt.format(data.matchingRows)} ` +
      (filters.length ? `matching ${data.rowUnit} (${fmt.format(data.totalRows)} in total)` : data.rowUnit) +
      ` · ${columns.length} column${columns.length === 1 ? "" : "s"}`;
    aggMore.hidden = aggLoaded >= data.matchingRows;
  } catch (e) {
    if (request === aggRequest) {
      aggMsg.textContent = e.message;
      aggStats.textContent = previousStats || "Results unavailable.";
    }
  } finally {
    if (request === aggRequest) {
      aggStats.classList.remove("loading");
      aggStats.removeAttribute("aria-busy");
      aggMore.classList.remove("is-loading");
      aggMore.removeAttribute("aria-busy");
      aggMore.disabled = false;
      exportButton.disabled = !columns.length;
    }
  }
}

async function exportTable() {
  if (!columns.length) return;
  aggMsg.textContent = "";
  setButtonLoading(exportButton, true);
  try {
    const blob = await (await postJson("/api/table/export", tableBody())).blob();
    const a = el("a", { href: URL.createObjectURL(blob), download: "datasets.csv" });
    a.click();
    URL.revokeObjectURL(a.href);
  } catch (e) {
    aggMsg.textContent = e.message;
  } finally {
    setButtonLoading(exportButton, false);
    exportButton.disabled = !columns.length;
  }
}

function setView(next) {
  view = next;
  document.body.classList.toggle("aggregate", next === "aggregate");
  document.getElementById("tab-explore").classList.toggle("active", next === "explore");
  document.getElementById("tab-aggregate").classList.toggle("active", next === "aggregate");
  document.getElementById("explore").hidden = next !== "explore";
  document.getElementById("aggregate").hidden = next !== "aggregate";
}

document.getElementById("tab-explore").addEventListener("click", () => setView("explore"));
document.getElementById("tab-aggregate").addEventListener("click", () => setView("aggregate"));
exportButton.addEventListener("click", exportTable);
rowMode.addEventListener("change", () => {
  updateHints();
  loadTable(true);
});
updateHints();
aggMore.addEventListener("click", () => loadTable(false));

let treeLoaded = false;
let treeLoading = null;

function loadTreeOnce() {
  if (treeLoading) return treeLoading;
  const gen = generation;
  const run = loadCollections()
    .then(loadTree)
    .then(() => { if (gen === generation) treeLoaded = true; })
    .catch((e) => {
      if (gen === generation) tree.replaceChildren(el("p", { className: "error", textContent: e.message }));
    })
    .finally(() => { if (treeLoading === run) treeLoading = null; });
  treeLoading = run;
  return run;
}

// ---- Collections: one or several, combined into one set of datasets ----
const COLLECTIONS_KEY = "dvagg-collections";
const collectionsBox = document.getElementById("collections");
const collectionsSummary = document.getElementById("collections-summary");
const collectionsList = document.getElementById("collections-list");
const collectionsApply = document.getElementById("collections-apply");
let collectionsLoaded = false;

const checkedCollections = () =>
  [...collectionsList.querySelectorAll("input:checked")].map((box) => box.value);

function syncCollectionButtons() {
  const wanted = checkedCollections();
  collectionsApply.disabled = !wanted.length || wanted.join() === selected.join();
}

function describeSelection() {
  const total = collectionsList.querySelectorAll("input").length;
  collectionsSummary.textContent = !selected.length ? "Collections…"
    : selected.length === 1 ? selected[0]
    : selected.length === total ? `all ${total} collections`
    : `${selected[0]} + ${selected.length - 1} more`;
  collectionsSummary.title = `Collections in use: ${selected.join(", ")}`;
}

function showCollectionChoices() {
  for (const box of collectionsList.querySelectorAll("input")) box.checked = selected.includes(box.value);
  syncCollectionButtons();
}

async function loadCollections() {
  if (collectionsLoaded) return;
  const data = await api("/api/collections");
  const usable = data.collections.filter((c) => c.dataverse).map((c) => c.name);
  let saved = [];
  try { saved = JSON.parse(localStorage.getItem(COLLECTIONS_KEY)) ?? []; } catch { /* nothing saved */ }
  saved = saved.filter((name) => usable.includes(name));
  selected = saved.length ? saved : usable.includes(data.default) ? [data.default] : usable.slice(0, 1);
  collectionsList.replaceChildren(...data.collections.map((c) => {
    const box = el("input", { type: "checkbox", value: c.name, disabled: !c.dataverse });
    box.addEventListener("change", syncCollectionButtons);
    return el("label", {
      className: c.dataverse ? "" : "off",
      title: c.dataverse ? "" : "Its first document has no Dataverse metadata blocks",
    }, box, el("span", { textContent: c.name }), el("span", { className: "count", textContent: fmt.format(c.count) }));
  }));
  showCollectionChoices();
  describeSelection();
  collectionsLoaded = true;
}

function applyCollections() {
  selected = checkedCollections();
  try { localStorage.setItem(COLLECTIONS_KEY, JSON.stringify(selected)); } catch { /* not remembered */ }
  collectionsBox.open = false;
  describeSelection();
  syncCollectionButtons();
  // Start over with the new collections. Chosen columns and filters are kept, so the
  // same table can be compared across collections.
  generation++;
  treeLoaded = false;
  checkboxes.clear();
  filterButtons.clear();
  selectedNode = null;
  tree.replaceChildren(loading("p"));
  document.getElementById("explore-title").textContent = "Explore";
  const exploreControls = document.getElementById("explore-controls");
  exploreControls.querySelectorAll("[data-dynamic]").forEach((node) => node.remove());
  for (const id of ["facet-more", "facet-all", "facet-mode", "facet-export"]) {
    document.getElementById(id).hidden = true;
  }
  document.getElementById("facet-pipeline").replaceChildren();
  document.getElementById("facet-msg").textContent = "";
  document.getElementById("facet-stats").textContent =
    "Select a field in the tree to see its values.";
  document.getElementById("facet-table").replaceChildren();
  document.getElementById("total").textContent = "";
  treeLoading = null;
  loadTreeOnce();
  loadTable(true);
}

collectionsApply.addEventListener("click", applyCollections);
document.getElementById("collections-all").addEventListener("click", () => {
  for (const box of collectionsList.querySelectorAll("input:not(:disabled)")) box.checked = true;
  syncCollectionButtons();
});
// Close the panel when clicking elsewhere; unapplied changes are dropped.
document.addEventListener("click", (e) => {
  if (collectionsBox.open && !collectionsBox.contains(e.target)) {
    collectionsBox.open = false;
    showCollectionChoices();
  }
});

const conn = document.getElementById("conn");

async function checkConnection() {
  let s;
  try {
    s = await api("/api/status");
  } catch (e) {
    s = { connected: false, error: `Cannot reach the server: ${e.message}`, uri: "", database: "", collection: "" };
  }
  const target = `${s.uri} · ${s.database}`;
  conn.classList.toggle("ok", s.connected);
  conn.classList.toggle("fail", !s.connected);
  conn.textContent = s.connected ? `MongoDB: ${target}` : `MongoDB connection failed: ${s.uri} — ${s.error}`;
  conn.title = s.connected ? `Connected to ${target}` : s.error;
  if (s.connected && !treeLoaded) loadTreeOnce();
}

loadTreeOnce();
checkConnection();
setInterval(checkConnection, 15000);
