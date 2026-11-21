"use strict";

const PAGE = 10;
const tree = document.getElementById("tree");
const detail = document.getElementById("detail");
const fmt = new Intl.NumberFormat();
let selectedNode = null;
let mode = "datasets";

function el(tag, props = {}, ...kids) {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids);
  return e;
}

async function api(path, params = {}) {
  const url = new URL(path, location.origin);
  for (const [k, v] of Object.entries(params)) if (v != null) url.searchParams.set(k, v);
  const res = await fetch(url);
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || res.statusText);
  }
  return res.json();
}

// A node is a block, a field or a compound child. `path` = {block, field, child}.
function makeNode(label, count, info, path, loadChildren) {
  const expandable = typeof loadChildren === "function";
  const twisty = el("span", { className: "twisty", textContent: expandable ? "▸" : "" });
  const row = el("div", { className: "node" }, twisty, el("span", { textContent: label }));
  if (info) row.append(el("span", { className: "type", textContent: info }));
  row.append(el("span", { className: "count", textContent: fmt.format(count) }));
  const li = el("li", {}, row);
  let kids = null;

  row.addEventListener("click", async () => {
    if (expandable) {
      if (kids) {
        kids.hidden = !kids.hidden;
      } else {
        kids = el("ul", {}, el("li", { className: "muted", textContent: "Loading…" }));
        li.append(kids);
        try {
          kids.replaceChildren(...(await loadChildren()));
        } catch (e) {
          kids.replaceChildren(el("li", { className: "error", textContent: e.message }));
        }
      }
      twisty.textContent = kids.hidden ? "▸" : "▾";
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

async function loadTree() {
  const data = await api("/api/blocks");
  document.getElementById("total").textContent = `${fmt.format(data.total)} datasets`;
  const nodes = data.blocks.map((b) =>
    makeNode(b.name, b.count, null, null, async () =>
      fieldNodes((await api("/api/fields", { block: b.name })).fields, b.name, null)
    )
  );
  tree.replaceChildren(el("ul", {}, ...nodes));
}

function exportUrl({ block, field, child }) {
  const url = new URL("/api/facet/export", location.origin);
  url.search = new URLSearchParams({ block, field, ...(child ? { child } : {}), mode });
  return url.toString();
}

async function showFacet(path) {
  const rows = [];
  let loaded = 0;
  const title = [path.block, path.field, path.child].filter(Boolean).join(" › ");
  const stats = el("div", { className: "stats" });
  const tbody = el("tbody");
  const more = el("button", { textContent: `Show ${PAGE} more` });
  const all = el("button", { textContent: "Show all" });
  const exp = el("a", { className: "btn", textContent: "Export CSV" });
  const modeSel = el("select", { title: "What to count" },
    el("option", { value: "datasets", textContent: "count datasets" }),
    el("option", { value: "occurrences", textContent: "count occurrences" }));
  modeSel.value = mode;
  const msg = el("div", { className: "error" });
  const controls = el("div", { className: "controls" }, more, all, modeSel, exp);
  detail.replaceChildren(el("h2", { textContent: title }), stats, controls, msg, el("table", {}, tbody));

  async function load(limit) {
    msg.textContent = "";
    more.disabled = all.disabled = true;
    try {
      const d = await api("/api/facet", { ...path, limit, offset: loaded, mode });
      const max = Math.max(d.values[0]?.count ?? 1, 1);
      for (const v of d.values) {
        const bar = el("div", { className: "bar", style: `width:${(v.count / max) * 100}%` });
        tbody.append(el("tr", {},
          el("td", { className: "v" }, bar, el("span", { textContent: v.value })),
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
    }
  }

  exp.href = exportUrl(path);
  modeSel.addEventListener("change", () => { mode = modeSel.value; showFacet(path); });
  more.addEventListener("click", () => load(PAGE));
  all.addEventListener("click", () => load(10000));
  await load(PAGE);
}

loadTree().catch((e) => {
  tree.replaceChildren(el("p", { className: "error", textContent: e.message }));
});
