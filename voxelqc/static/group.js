import {fetchOk, workspaceOptions} from "./http.js";
import {bindViewResize} from "./case-viewport.js";
import {chartChoices, groupPreferences} from "./group-preferences.js";
import {createDataTable} from "./group-table.js";
import {directCase, linkMessage, showCaseLinks} from "./group-cases.js";
import {createRowPicker} from "./group-row-picker.js";
import {bindSavedQueue} from "./group-saved-queue.js";
import {createGroupQueue} from "./group-queue-controls.js";
import {columnLabels} from "./column-labels.js";
import {axisTicks, categoryValue, formatNumber as fmt, fraction, identifierText, interpolateValue, mix, numericMarkers, parseNumber as number} from "./chart-values.js";
import {createNavigationHistory, currentPath} from "./navigation-history.js";
import {bindGroupReport} from "./group-report.js";
import {migrateBrowserStorage} from "./browser-storage.js";

migrateBrowserStorage();

const byId = id => document.getElementById(id);
const el = (tag, value) => {
  const node = document.createElement(tag);
  if (value !== undefined) node.textContent = value;
  return node;
};
const svg = (tag, attrs, value) => {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, val] of Object.entries(attrs)) node.setAttribute(key, val);
  if (value !== undefined) node.textContent = value;
  return node;
};
function option(select, value, label) { select.add(new Option(label, value)); }
function text(id, value) { byId(id).textContent = value; }
function show(id, visible) { byId(id).toggleAttribute("hidden", !visible); }

const groupHistory = createNavigationHistory("voxelqc.group.pendingURL", "/group?");
const query = new URLSearchParams(location.search);
const task = query.get("task");
const workspaceCase = query.get("workspace_case");
const workspaceKey = query.get("workspace_key");
const savedRowKey = query.get("row_key");
const savedTableKey = query.get("table_key");
const savedUnavailableRow = query.get("row_unavailable") === "1";
let missingBookmark = false;
const state = {mode: "distribution", x: "", y: "", group: "", metrics: [], row: -1, page: 0};
const taskQuery = () => task === null ? new URLSearchParams() : new URLSearchParams({task});
const modes = ["distribution", "scatter", "heatmap", "pca"];
const palette = ["#8bd2db","#f1ad79","#bca6ed","#8fca97","#f2cd73","#ee9fb8","#86b4eb","#afca73"];
const groupCollator = new Intl.Collator(undefined, {numeric:true});
let data, dataTable, preferences, numeric, metricLabels, metricHelp, rowPicker, rowNames, groupKeys, groups, positions = [], renderedRows = [];
let marker, pageForRow = new Map(), overlapRows = [], pcaResult, pcaError, pcaRequest, lastWidth;
let heatRows, heatScale, missingGroupName, reviewQueue, missingCells, markerFields, exactFields;
let printLegend = () => [];
let heatColors = [], heatPaletteRequest;
let chartHeightBounds = [150, 720], resizeFrame;
const distributionMargin = 46;
let distributionPageShare = 1;
const chartHeights = new Map();
const plot = byId("plot");
const histogramTooltip = byId("histogram-tooltip");
const metricLabel = field => metricLabels.get(field) ?? field;
const rowCountFormat = new Intl.NumberFormat();
const rowShareFormat = new Intl.NumberFormat(undefined, {style:"percent", maximumFractionDigits:1});
const narrowInspector = matchMedia("(max-width: 55rem)");
const rowInspector = byId("row-inspector");
const inspectorResizer = byId("row-inspector-resizer");
const rowDetailsToggle = byId("row-details-toggle");
const inspectorChoices = new Map();
const inspectorKey = () => `voxelqc.group.rowDetails.${narrowInspector.matches ? "narrow" : "wide"}`;

function setRowInspector(open, remember = false) {
  const restoreFocus = (!open && rowInspector.contains(document.activeElement)) ||
    ((!open || narrowInspector.matches) && document.activeElement === inspectorResizer);
  rowInspector.hidden = !open;
  inspectorResizer.hidden = !open || narrowInspector.matches;
  rowDetailsToggle.setAttribute("aria-expanded", String(open));
  if (restoreFocus) rowDetailsToggle.focus({preventScroll:true});
  if (!remember) return;
  const key = inspectorKey(), choice = open ? "open" : "closed";
  inspectorChoices.set(key, choice);
  try {
    localStorage.setItem(key, choice);
  } catch { /* Keep the choice for this page when storage is unavailable. */ }
}

function restoreRowInspector() {
  const key = inspectorKey();
  let choice = inspectorChoices.get(key);
  try {
    choice = localStorage.getItem(key) ?? choice;
  } catch { /* Use the choice for this page. */ }
  setRowInspector(choice === "open" || (choice !== "closed" && !narrowInspector.matches));
}

function buildRowNames() {
  const identifiers = data.fields.filter(f=>f.kind==="identifier").map(f=>f.name);
  const categories = data.fields.filter(f=>f.kind==="category").map(f=>f.name);
  const repeated = new Map();
  rowNames = data.rows.map(({values}, index) => {
    const identity = identifiers.flatMap(k=>values[k] ? [identifierText(values[k])] : []).join(" · ");
    if (!repeated.has(identity)) repeated.set(identity, []);
    repeated.get(identity).push(index);
    return identity;
  });
  for (const [identity, rows] of repeated) {
    if (rows.length<2 && identity) continue;
    const informative = categories.filter(k=>rows.some(i=>data.rows[i].values[k]!==data.rows[rows[0]].values[k])).slice(0,3);
    for (const index of rows) {
      const labels = informative.map(k=>`${k}=${data.rows[index].values[k]?.trim() || "—"}`);
      rowNames[index] = [identity,...labels].filter(Boolean).join(" · ");
    }
  }
}
function rowLabel(index) {
  return rowNames[index] ? `${index + 1} · ${rowNames[index]}` : `Row ${index+1}`;
}
function chartQuery(name) {
  const params = name === null ? new URLSearchParams() : new URLSearchParams({task:name});
  if (workspaceCase && workspaceKey === data.workspace_key) {
    params.set("workspace_case",workspaceCase);
    params.set("workspace_key",workspaceKey);
  }
  if (name === task) params.set("mode", state.mode);
  else if (!data.row_unit) params.set("from_mode", state.mode);
  return params;
}
function urlForGroup(focus, scan) {
  const params = chartQuery(task);
  if (data.table_key) params.set("table_key", data.table_key);
  params.set("x", state.x);
  params.set("y", state.y);
  params.set("group", state.group);
  reviewQueue?.writeURL(params);
  for (const column of state.metrics) params.append("metric", column);
  if (!state.metrics.length) params.set("empty_metrics", "1");
  if (state.row >= 0) {
    const key = data.rows[state.row].row_key;
    if (key) params.set("row_key", key);
    if (key === null) params.set("row_unavailable", "1");
    else params.set("row", String(state.row));
  } else if (missingBookmark) {
    // A new chart selection belongs to this table. Never carry a foreign
    // row onto it just because that row has the same identifier.
    if (savedUnavailableRow || (savedTableKey !== null && savedTableKey !== data.table_key))
      params.set("row_unavailable", "1");
    else if (savedRowKey !== null) params.set("row_key", savedRowKey);
  }
  if (state.page) params.set("page", String(state.page));
  if (focus) {
    if (scan) params.set("scan", scan);
    params.set("focus",focus);
    params.set("scroll",String(Math.round(window.scrollY)));
    if (state.mode==="heatmap") {
      const heat = byId("heat-scroll");
      params.set("left",String(heat.scrollLeft));
      params.set("top",String(heat.scrollTop));
    }
    for (const id of ["metric-control","statistics","row-details"])
      if (byId(id).open) params.append("expanded",id);
  }
  return `/group?${params}`;
}
function saveState(focus, scan) {
  const url = urlForGroup(focus, scan);
  groupHistory.replace(url, Boolean(focus));
  return url;
}
function caseURL(caseId, returnURL = urlForGroup(), queueToken, revision = data.table_revision, queueTask = task) {
  const params = new URLSearchParams({case:caseId, from_group:returnURL});
  if (data.workspace_key) params.set("workspace_key", data.workspace_key);
  if (data.workspace_instance) params.set("workspace_instance", data.workspace_instance);
  if (queueToken) {
    params.set("review_queue", queueToken);
    if (revision) params.set("queue_revision", revision);
    if (queueTask) params.set("queue_task", queueTask);
  } else if (data.generated?.state === "ready") {
    params.set("metric_task", data.name);
    params.set("metric_revision", data.generated.revision);
  }
  return "/?" + params;
}
function categoryCell(value, field) {
  return categoryValue(value, markerFields.has(field), missingCells, exactFields.has(field));
}
function updateGroups() {
  heatRows = undefined;
  const counts = new Map();
  groupKeys = data.rows.map(({values}) => {
    const value = state.group ? categoryCell(values[state.group], state.group) : null;
    counts.set(value, (counts.get(value) ?? 0) + 1);
    return value;
  });
  missingGroupName = "(Missing)";
  while (counts.has(missingGroupName)) missingGroupName += " (blank)";
  const keys = [...counts.keys()].sort((a,b) =>
    a === null ? 1 : b === null ? -1 : groupCollator.compare(a,b));
  groups = new Map(keys.map((key,i) => [key, {rank:i, count:counts.get(key),
    color: key === null && state.group ? "#b5b9bf" : palette[i] || `hsl(${Math.round(i*137.508)%360} 60% 73%)`}]));
}
const groupName = key => key === null ? (state.group ? missingGroupName : "All rows") :
  exactFields.has(state.group) ? identifierText(key) : key;
const displayedValue = (value, field) => (exactFields.has(field) ? identifierText(value) : value?.trim()) || "—";
function renderLegend(plotted) {
  const legend = byId("legend");
  legend.replaceChildren();
  printLegend = () => [];
  if (!state.group || !plotted) return;

  const entries = [...groups];
  function entry([key,{color,count}]) {
    const label = el("span");
    label.className = "legend-key";
    const dot = el("span");
    dot.className = "swatch";
    dot.style.backgroundColor = color;
    const shown = plotted.get(key) || 0;
    label.append(dot, document.createTextNode(`${groupName(key)} (${shown === count ? count : `${shown} of ${count} plotted`})`));
    return label;
  }
  printLegend = () => entries.map(entry);
  legend.append(...entries.slice(0,8).map(entry));
  const extra = entries.slice(8);
  if (!extra.length) return;

  const details = el("details");
  const items = el("div");
  details.append(el("summary", `${extra.length.toLocaleString()} more groups`), items);
  const pageSize = 50;
  let start = 0;
  const controls = el("div");
  const previous = el("button","Previous legend page");
  const next = el("button","Next legend page");
  const range = el("span");
  if (extra.length > pageSize) {
    controls.append(previous,range,next);
    controls.hidden = true;
    details.append(controls);
  }
  function renderPage() {
    const end = Math.min(start+pageSize,extra.length);
    items.replaceChildren(...extra.slice(start,end).map(entry));
    range.textContent = `Groups ${start+9}–${end+8} of ${entries.length}`;
    const focused = document.activeElement;
    previous.disabled = start === 0;
    next.disabled = end === extra.length;
    if (focused === previous && previous.disabled) next.focus();
    if (focused === next && next.disabled) previous.focus();
    controls.hidden = false;
  }
  previous.onclick = () => {
    start -= pageSize;
    renderPage();
  };
  next.onclick = () => {
    start += pageSize;
    renderPage();
  };
  details.addEventListener("toggle", () => {
    if (details.open && !items.childElementCount) renderPage();
  });
  legend.append(details);
}
function updateMarker() {
  if (marker) {
    const pos = positions.find(p => p.row === state.row);
    if (pos) {
      marker.setAttribute("cx", pos.x);
      marker.setAttribute("cy", pos.y);
    }
    marker.style.display = pos ? "" : "none";
  }
  if (state.mode === "heatmap") {
    for (const tr of byId("heat-table").querySelectorAll("tbody tr")) {
      const current = Number(tr.dataset.row) === state.row;
      tr.tabIndex = current ? 0 : -1;
      tr.setAttribute("aria-current", String(current));
    }
    if (!byId("heat-table").querySelector("tr[tabindex='0']")) {
      const first = byId("heat-table").querySelector("tbody tr");
      if (first) first.tabIndex = 0;
    }
  }
}
function selectRow(index) {
  const row = data.rows[index];
  if (!row) return;
  missingBookmark = false;
  show("bookmark-status", false);
  const score = state.mode==="pca" ? pcaResult?.points.find(p=>p.row===index) : null;
  const fields = state.mode === "scatter" ? [state.x, state.y] :
    state.mode === "distribution" ? [state.x] : state.metrics;
  state.row = index;
  rowPicker.showRow(index);
  dataTable.current(index);
  text("row-title", rowLabel(index));
  show("mobile-selection", true);
  text("mobile-row", rowLabel(index));
  const values = [...new Set([state.group,...fields].filter(Boolean))]
    .map(k => `${metricLabel(k)} = ${displayedValue(row.values[k], k)}`);
  if (reviewQueue?.matches(index)) values.unshift(reviewQueue.isManual() ? "Selected for review" : "Matches review filter");
  if (score) values.unshift(`PC1 = ${fmt(score.x)}`, `PC2 = ${fmt(score.y)}`);
  else if (state.mode==="pca" && pcaResult) values.unshift("Excluded from this PCA");
  text("row-values", values.join(" · "));
  const preview = byId("preview-image");
  const previewParams = new URLSearchParams({workspace_key:data.workspace_key});
  if (data.workspace_instance) previewParams.set("workspace_instance", data.workspace_instance);
  const scopedPreview = row.preview?.startsWith("/api/assets/") && data.workspace_key
    ? row.preview + "?" + previewParams : row.preview;
  if ((preview.getAttribute("src") || "") !== (scopedPreview || "")) {
    // Browsers may keep painting the last decoded image while a new src
    // loads. A fresh element prevents the previous row's pixels (and late
    // error events) from following the selection.
    const image = document.createElement("img");
    image.id = preview.id;
    image.alt = preview.alt;
    image.hidden = true;
    image.onload = () => { image.hidden = false; };
    image.onerror = () => { if (image.isConnected) show("preview-error", true); };
    show("preview-error", false);
    preview.replaceWith(image);
    if (scopedPreview) image.src = scopedPreview;
  }
  show("preview", !!row.preview);
  const id = directCase(row);
  show("open-case", !!id);
  if (id) byId("open-case").href = caseURL(id);
  else byId("open-case").removeAttribute("href");
  text("link-status", linkMessage(row));
  showCaseLinks(byId("case-links"), row, caseURL);
  if (byId("row-details").open) renderMetadata();
  updateMarker();
}
function renderMetadata() {
  const dl = byId("metadata-values");
  dl.replaceChildren();
  if (state.row < 0) return;
  const row = data.rows[state.row];
  for (const {name} of data.fields) {
    const pair = el("div");
    const source = metricHelp.get(name)?.source;
    pair.append(el("dt", source ? `${metricLabel(name)} · ${source}` : name), el("dd", displayedValue(row.values[name], name)));
    dl.append(pair);
  }
}
function activate(index) {
  selectRow(index);
  if (index < 0) return;
  if (reviewQueue.picking()) {
    reviewQueue.toggleRow(index);
    return;
  }
  const id = directCase(data.rows[index]);
  if (id) {
    const url = caseURL(id, saveState("chart"));
    if (data.generated?.state === "ready") void openMeasuredCase(url);
    else location.assign(url);
  }
  else {
    saveState();
    setRowInspector(true);
    byId("row-details").open = !data.rows[index].cases?.length;
    if (byId("row-details").open) renderMetadata();
    byId("row-title").focus();
  }
}
function resetOverlap() {
  overlapRows = [];
  show("overlap", false);
}
function chooseAt(point) {
  const matches = positions.filter(p => Math.hypot(p.x - point.x, p.y - point.y) <= 6);
  if (matches.length <= 1) { activate(point.row); return; }
  overlapRows = matches.map(p => p.row);
  const sel = byId("overlap-select");
  sel.replaceChildren();
  for (const i of overlapRows) option(sel,String(i),rowLabel(i));
  sel.value = String(point.row);
  selectRow(point.row);
  show("overlap", true);
  sel.focus();
}
function revealHeatRow() {
  if (state.mode !== "heatmap") return;
  const scroll = byId("heat-scroll");
  const tr = byId("heat-table").querySelector(`tr[data-row="${state.row}"]`);
  if (!tr) return;
  const bounds = scroll.getBoundingClientRect(), row = tr.getBoundingClientRect();
  const top = bounds.top + byId("heat-table").tHead.offsetHeight;
  if (row.top < top) scroll.scrollTop -= top-row.top;
  else if (row.bottom > bounds.bottom) scroll.scrollTop += row.bottom-bounds.bottom;
}
function announceRow() {
  if (state.row >= 0) text("point-announcement", `${rowLabel(state.row)}. ${byId("row-values").textContent}`);
}
function selectChartRow(row) {
  const page = pageForRow.get(row);
  if (page !== undefined && page !== state.page) {
    state.row = row;
    state.page = page;
    renderChart();
  } else selectRow(row);
  revealHeatRow();
}
function modified(event) {
  return event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing;
}
function navigateRows(event) {
  if (!renderedRows.length || modified(event)) return;
  // Hover can change the visible row after the keyboard focused a
  // different one. Activation must follow the inspector and marker.
  const selected = state.row;
  if (event.key === "Enter") {
    event.preventDefault();
    if (!missingBookmark) activate(renderedRows.includes(selected) ? selected : renderedRows[0]);
    return;
  }
  const rows = pageForRow.size ? [...pageForRow.keys()] : renderedRows;
  const position = rows.indexOf(selected);
  let next;
  if (event.key === "ArrowRight" || event.key === "ArrowDown") next = Math.min(rows.length-1, position+1);
  else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = Math.max(0, position-1);
  else if (event.key === "Home") next = 0;
  else if (event.key === "End") next = rows.length-1;
  else return;
  event.preventDefault();
  resetOverlap();
  selectChartRow(rows[next]);
  if (!event.repeat) saveState();
  announceRow();
  if (state.mode === "heatmap") {
    byId("heat-table").querySelector(`tr[data-row="${state.row}"]`)?.focus({preventScroll:true});
  }
}
function statsTable(headers, rows) {
  const table = el("table");
  const head = table.createTHead().insertRow();
  for (const header of headers) head.append(el("th", header));
  const body = table.createTBody();
  for (const values of rows) {
    const row = body.insertRow();
    for (const value of values) row.insertCell().textContent = value;
  }
  return table;
}
function setStats(label, headers, rows) {
  text("statistics-label", label);
  byId("statistics-body").replaceChildren(statsTable(headers, rows));
  show("statistics", true);
}
function pageControls(total, perPage, unit) {
  const pages = Math.max(1, Math.ceil(total/perPage));
  state.page = Math.min(state.page, pages-1);
  show("pages", pages > 1);
  byId("prev-page").disabled = state.page === 0;
  byId("next-page").disabled = state.page === pages-1;
  text("page-label", `${unit} ${state.page*perPage+1}–${Math.min((state.page+1)*perPage,total)} of ${total}`);
  return state.page * perPage;
}
function extent(values) {
  let min = Infinity, max = -Infinity;
  for (const v of values) { min = Math.min(min,v); max = Math.max(max,v); }
  return [min,max];
}
function gridAxis(domain, start, end, fixed, side, length, narrow) {
  const horizontal = side === "x";
  const {origin, values, ticks} = axisTicks(domain, narrow ? 2 : 4);
  if (origin !== null) byId("chart-status").append(` ${side.toUpperCase()} values on the chart use offsets from ${origin}.`);
  for (const value of ticks) {
    const pos = mix(start,end,fraction(value,values));
    plot.append(svg("line",horizontal
      ? {x1:pos,x2:pos,y1:fixed,y2:fixed-length,class:"grid"}
      : {y1:pos,y2:pos,x1:fixed,x2:fixed+length,class:"grid"}));
    plot.append(svg("text", horizontal
      ? {x:pos,y:fixed+17,"text-anchor":"middle"} : {y:pos+4,x:fixed-5,"text-anchor":"end"},
      origin === null ? fmt(value) : `+${fmt(value)}`));
  }
  return {origin, values};
}
function beginPlot(height) {
  const width = Math.max(160, byId("chart-area").clientWidth);
  plot.setAttribute("viewBox",`0 0 ${width} ${height}`);
  plot.style.height = `${height}px`;
  show("plot", true);
  show("plot-help", true);
  return width;
}
function chartHeight(defaultHeight, minHeight) {
  chartHeightBounds = [minHeight, Math.max(defaultHeight, Math.min(1600, Math.round(innerHeight*1.5)))];
  return Math.max(minHeight, Math.min(chartHeightBounds[1], chartHeights.get(state.mode) ?? defaultHeight));
}
function applyHeatmapHeight() {
  const heat = byId("heat-scroll");
  const custom = chartHeights.get("heatmap");
  const minHeight = Math.min(110, byId("heat-table").getBoundingClientRect().height + 2);
  const height = chartHeight(34*parseFloat(getComputedStyle(document.documentElement).fontSize), minHeight);
  const value = custom === undefined ? "" : `${height}px`;
  heat.style.height = value;
  heat.style.maxHeight = value;
}
function scheduleChartResize() {
  if (state.mode === "heatmap" || resizeFrame !== undefined) return;
  resizeFrame = requestAnimationFrame(() => {
    resizeFrame = undefined;
    if (state.mode !== "heatmap") renderChart({keepLegend:true});
  });
}
function drawPoint(row, x, y, parent) {
  const point = svg("circle", {cx:x,cy:y,r:3.8,fill:groups.get(groupKeys[row]).color,
    opacity:.83,class:"point","data-row":row});
  parent.append(point);
  positions.push({row,x,y});
}
function drawMarker() {
  marker = svg("circle",{r:6.3,class:"selected"});
  plot.append(marker);
  updateMarker();
}
function quantile(values, q) {
  const position = (values.length-1)*q, index = Math.floor(position);
  return interpolateValue(values[index], values[Math.ceil(position)], position-index);
}
function histogramAxis(left, right, baseline, height, maxCount) {
  const top = baseline-height;
  const axis = svg("g", {class:"histogram-axis"});
  const midpoint = Math.floor(maxCount/2);
  const ticks = height >= 70 && midpoint ? [0,midpoint,maxCount] : [0,maxCount];
  for (const value of ticks) {
    const y = baseline-height*value/maxCount;
    axis.append(svg("line", {x1:left-4, x2:right, y1:y, y2:y, class:"grid"}));
    axis.append(svg("text", {x:left-8, y:y+4, "text-anchor":"end"}, rowCountFormat.format(value)));
  }
  const center = (top+baseline)/2;
  axis.append(svg("line", {x1:left, x2:left, y1:top, y2:baseline, class:"histogram-axis-line"}));
  axis.append(svg("text", {x:14, y:center, transform:`rotate(-90 14 ${center})`, "text-anchor":"middle"}, "Rows"));
  plot.append(axis);
}
function distribution({followSelection, keepLegend}) {
  text("chart-title", state.x ? `Distribution of ${metricLabel(state.x)}` : "Distribution");
  if (!state.x) { text("chart-status","Choose a numeric column to plot a distribution."); return; }
  const buckets = new Map();
  for (const key of groups.keys()) buckets.set(key, []);
  let count = 0;
  const all = [];
  data.rows.forEach(({values},row) => {
    const value = number(values[state.x]);
    if (value === null) return;
    buckets.get(groupKeys[row]).push({row,value});
    all.push(value); count++;
  });
  const usable = [...buckets].filter(([,items]) => items.length);
  text("chart-status", `${count} of ${data.rows.length} rows plotted · ${data.rows.length-count} missing or nonnumeric. Bars show row counts on a shared scale. Percentages use the plotted rows in each group. The box spans the middle 50% and the line marks the median.`);
  if (!keepLegend) renderLegend(new Map(usable.map(([key,items])=>[key,items.length])));
  if (!count) return;
  const fullPage = Math.min(5, usable.length);
  for (const [n,[,items]] of usable.entries()) {
    for (const item of items) pageForRow.set(item.row,Math.floor(n/fullPage));
  }
  if (followSelection) state.page = pageForRow.get(state.row) ?? state.page;
  const start = pageControls(usable.length,fullPage,"Groups");
  const page = usable.slice(start,start+fullPage);
  const largestGroup = usable.reduce((size,[,items]) => Math.max(size,items.length),0);
  // Resize in full-page units so the same count has the same height even
  // on a short final page. Only the visible bands take up chart space.
  const naturalBand = 74+(usable.length === 1 ? 90 : 42);
  const fullHeight = chartHeight(distributionMargin+naturalBand*fullPage, distributionMargin+104*fullPage);
  const band = (fullHeight-distributionMargin)/fullPage, histHeight = band-74;
  const height = distributionMargin+page.length*band;
  distributionPageShare = page.length/fullPage;
  chartHeightBounds = chartHeightBounds.map(h => distributionMargin+(h-distributionMargin)*distributionPageShare);
  const width = beginPlot(height), left = Math.max(48, 27+7*rowCountFormat.format(largestGroup).length);
  const right = width-32, bottom = height-27;
  const domain = extent(all);
  const {origin, values:summaryDomain} = gridAxis(domain, left,right,bottom,"x",bottom-10,width<450);
  const scale = value => mix(left,right,fraction(value,summaryDomain));
  const constant = domain[0] === domain[1];
  const targetBins = Math.min(50,Math.ceil(Math.sqrt(largestGroup)));
  const edges = Array.from({length:targetBins+1},(_,i)=>interpolateValue(...summaryDomain,i/targetBins));
  const binEdges = edges.filter((value,i)=>!i || value>edges[i-1]);
  const binCount = Math.max(1,binEdges.length-1);
  const histogram = new Map();
  let maxBin = 0;
  for (const [key,items] of usable) {
    const bins = Array(binCount).fill(0);
    for (const {value} of items) {
      const coordinate = origin === null ? value : value-origin;
      // Compare with the displayed boundaries. Normalizing first can round a
      // decimal value exactly on a boundary into the preceding interval.
      const upper = binEdges.findIndex(edge=>coordinate<edge);
      const bin = upper === -1 ? binCount-1 : Math.max(0,upper-1);
      maxBin = Math.max(maxBin, ++bins[bin]);
    }
    histogram.set(key,bins);
  }
  const summaries = [];
  let firstBar = true;
  for (const [n,[key,items]] of page.entries()) {
    const values = items.map(({value})=>origin === null ? value : value-origin).sort((a,b)=>a-b);
    const [min,max] = [values[0],values.at(-1)], q1 = quantile(values,.25), median = quantile(values,.5), q3 = quantile(values,.75);
    const color = groups.get(key).color, y = 36+histHeight+n*band;
    const label = `${groupName(key)} (${items.length})`;
    const limit = Math.max(12,Math.floor((width-28)/8));
    const title = svg("text",{x:10,y:y-histHeight-17}, label.length>limit ? label.slice(0,limit-1)+"…" : label);
    title.append(svg("title",{},label));
    histogramAxis(left,right,y-11,histHeight,maxBin);
    const bins = histogram.get(key);
    bins.forEach((count,i) => {
      if (!count) return;
      const h = count/maxBin*histHeight;
      const a = binEdges[i], b = binEdges[i+1];
      const x = constant ? (left+right-14)/2 : scale(a);
      const width = constant ? 14 : scale(b)-x;
      const range = constant ? String(domain[0]) : `[${a}, ${b}${i === bins.length-1 ? "]" : ")"}`;
      const baseline = origin === null ? "" : ` relative to ${origin}`;
      const share = count/items.length;
      const percentage = share < .001 ? `<${rowShareFormat.format(.001)}` :
        share > .999 && share < 1 ? `>${rowShareFormat.format(.999)}` : rowShareFormat.format(share);
      const group = state.group ? ` · ${groupName(key)}` : "";
      const label = `${rowCountFormat.format(count)} ${count === 1 ? "row" : "rows"} (${percentage}) · ${range}${baseline}${group}`;
      const bar = svg("rect",{x,y:y-11-h,width:Math.max(1,width-1),height:h,fill:color,opacity:.45,
        class:"histogram-bar", "data-bin":`${start+n}-${i}`, tabindex:firstBar ? 0 : -1, role:"img", "aria-label":label});
      plot.append(bar);
      firstBar = false;
    });
    plot.append(title,svg("line",{x1:scale(min),x2:scale(max),y1:y,y2:y,stroke:color}),
      svg("rect",{x:scale(q1),y:y-5,width:Math.max(1,scale(q3)-scale(q1)),height:10,fill:color}),
      svg("line",{x1:scale(median),x2:scale(median),y1:y-8,y2:y+8,stroke:"#fff","stroke-width":2}));
    const dots = document.createDocumentFragment();
    for (const {row,value} of items) drawPoint(row,scale(origin === null ? value : value-origin),y+15+(row*17%11),dots);
    plot.append(dots);
    summaries.push([groupName(key),items.length,...[min,q1,median,q3,max].map(fmt)]);
  }
  setStats(origin === null ? "Distribution statistics" : `Distribution statistics · offsets from ${origin}`,
    ["Group","Rows","Min","Q1","Median","Q3","Max"],summaries);
  text("histogram-readout", "Inspect a bar to see its range, row count, and percentage.");
  show("histogram-readout", true);
  renderedRows = positions.map(p=>p.row);
  drawMarker();
}
function drawScatter(points, keepLegend) {
  if (!keepLegend) {
    const counts = new Map();
    for (const {row} of points) counts.set(groupKeys[row],(counts.get(groupKeys[row]) || 0)+1);
    renderLegend(counts);
  }
  if (!points.length) return;
  const height = chartHeight(315, 180), width = beginPlot(height);
  const left = Math.min(width*.25,70), right = width-30, top = 18, bottom = height-28;
  const dx = extent(points.map(p=>p.x)), dy = extent(points.map(p=>p.y));
  gridAxis(dx,left,right,bottom,"x",bottom-top,width<450);
  gridAxis(dy,bottom,top,left,"y",right-left,false);
  // Coincident reference dots can accumulate enough opacity to hide
  // a match. Paint matches last without changing keyboard/picker order.
  const dots = document.createDocumentFragment(), matches = document.createDocumentFragment();
  for (const {row,x,y} of points) {
    drawPoint(row, mix(left,right,fraction(x,dx)), mix(bottom,top,fraction(y,dy)),
      reviewQueue.matches(row) ? matches : dots);
  }
  plot.append(dots, matches);
  renderedRows = points.map(p=>p.row);
  drawMarker();
}
function scatter({keepLegend}) {
  text("chart-title", state.x && state.y ? `${metricLabel(state.y)} vs. ${metricLabel(state.x)}` : "Scatter");
  if (!state.x || !state.y) { text("chart-status","Choose numeric columns for both axes."); return; }
  const points = [];
  data.rows.forEach(({values},row) => {
    const x = number(values[state.x]), y = number(values[state.y]);
    if (x !== null && y !== null) points.push({row,x,y});
  });
  text("chart-status",`${points.length} of ${data.rows.length} rows plotted · ${data.rows.length-points.length} missing or nonnumeric pairs. X = ${metricLabel(state.x)} · Y = ${metricLabel(state.y)}`);
  drawScatter(points, keepLegend);
}
function heatColor(r, g, b) {
  const [red, green, blue] = [r, g, b].map(channel => {
    const s = channel / 255;
    return s <= .04045 ? s / 12.92 : ((s + .055) / 1.055) ** 2.4;
  });
  const luminance = .2126 * red + .7152 * green + .0722 * blue;
  // At this luminance, black and white give equal contrast.
  return {background:`rgb(${r}, ${g}, ${b})`, foreground:luminance > .179 ? "#000" : "#fff"};
}
function paintHeatmap() {
  if (!heatColors.length || byId("heat-scroll").hidden) return;
  for (const cell of byId("heat-table").querySelectorAll("[data-heat-fraction]")) {
    const index = Math.round(Number(cell.dataset.heatFraction) * (heatColors.length - 1));
    const {background, foreground} = heatColors[index];
    cell.style.backgroundColor = background;
    cell.style.color = foreground;
  }
  show("heat-legend", true);
}
function updatePrintAvailability() {
  const waitingForColors = state.mode === "heatmap" && heatPaletteRequest && !heatColors.length;
  byId("print-report").disabled = !renderedRows.length || Boolean(waitingForColors);
}
function loadHeatPalette() {
  heatPaletteRequest ??= fetchOk("/api/palette/berlin")
    .then(response => response.json())
    .then(({I, R, G, B}) => {
      heatColors = I.map((_, i) => heatColor(R[i], G[i], B[i]));
      const stops = heatColors.map(color => color.background).join(", ");
      byId("heat-color-band").style.backgroundImage = `linear-gradient(to right, ${stops})`;
      paintHeatmap();
    })
    .catch(() => {
      heatPaletteRequest = undefined;
      if (!byId("heat-scroll").hidden) byId("chart-status").append(" Heatmap colors unavailable. Cell values are still shown.");
    })
    .finally(updatePrintAvailability);
}
function heatmap({followSelection}) {
  text("chart-title","Metric heatmap");
  if (!state.metrics.length) { text("chart-status","Choose at least one numeric metric."); return; }
  if (!heatRows) {
    heatRows = data.rows.map((_,row) => row);
    if (state.group) heatRows.sort((a,b)=>groups.get(groupKeys[a]).rank - groups.get(groupKeys[b]).rank || a-b);
  }
  const rows = heatRows;
  rows.forEach((row,i) => pageForRow.set(row,Math.floor(i/24)));
  if (followSelection) state.page = pageForRow.get(state.row) ?? state.page;
  const start = pageControls(rows.length,24,"Rows");
  renderedRows = rows.slice(start,start+24);

  if (heatScale?.metrics !== state.metrics) {
    let missing = 0;
    const scales = state.metrics.map(column => {
      const values = data.rows.map(r => number(r.values[column])).filter(v => v !== null);
      missing += data.rows.length-values.length;
      // A power-of-two division preserves the original precision. Sum offsets
      // around an observed value before centering to retain small real variations.
      const [min,max] = extent(values), magnitude = Math.max(Math.abs(min),Math.abs(max));
      const unit = values.length && magnitude ? 2**Math.min(1023,Math.floor(Math.log2(magnitude))) : 1;
      const origin = values.length ? values[0]/unit : 0;
      const offsets = values.map(v=>v/unit-origin);
      const avg = offsets.length ? offsets.reduce((sum,v)=>sum+v,0)/offsets.length : 0;
      const sd = offsets.length > 1 ? Math.sqrt(offsets.reduce((sum,v)=>sum+(v-avg)**2,0)/(offsets.length-1)) : 0;
      return {unit,origin,avg,sd};
    });
    heatScale = {metrics:state.metrics, scales, missing};
  }
  const {scales,missing} = heatScale;
  text("chart-status",`${rows.length} rows · ${state.metrics.length} metrics · ${missing} missing or nonnumeric cells. Cell labels show original values.`);
  show("heat-scroll", true);
  const table = byId("heat-table");
  table.replaceChildren();
  const header = table.createTHead().insertRow();
  header.append(el("th", "Row"));
  for (const col of [...(state.group ? [state.group] : []),...state.metrics]) {
    const th = el("th",metricLabel(col));
    const suffix = ` (${col})`;
    th.title = th.textContent === col || th.textContent.endsWith(suffix) ? th.textContent : th.textContent + suffix;
    header.append(th);
  }
  const body = table.createTBody();
  for (const i of renderedRows) {
    const row = body.insertRow();
    row.dataset.row = String(i);
    const th = el("th",rowLabel(i));
    th.scope = "row";
    th.title = th.textContent;
    row.append(th);
    if (state.group) row.insertCell().textContent = groupName(groupKeys[i]);
    state.metrics.forEach((key,j) => {
      const cell = row.insertCell(), raw = data.rows[i].values[key], value = number(raw);
      if (value === null) {
        cell.textContent = "—";
        const missing = categoryCell(raw, key) === null;
        cell.title = !raw?.trim() ? "Missing" : `${missing ? "Missing" : "Nonnumeric"}: ${raw}`;
        return;
      }
      const {unit,origin,avg,sd} = scales[j];
      const z = sd ? (value/unit-origin-avg)/sd : 0;
      cell.dataset.heatFraction = (Math.max(-3, Math.min(3, z)) + 3) / 6;
      cell.textContent = raw;
      cell.title = `${metricLabel(key)} = ${raw} · ${sd ? `z = ${fmt(z)}` : "No variation among finite values"}`;
    });
  }
  paintHeatmap();
  loadHeatPalette();
  applyHeatmapHeight();
  updateMarker();
}
function showPca({keepLegend}) {
  text("chart-title","Principal component analysis");
  if (state.metrics.length < 2) { text("chart-status","Choose at least two numeric metrics for PCA."); return; }
  if (pcaError) { text("chart-status",pcaError); return; }
  if (!pcaResult) { text("chart-status","Calculating principal components…"); return; }
  const {points,variance,loadings,excluded,dropped = [],dropped_after_screening = []} = pcaResult;
  const omissions = excluded ? ` · ${excluded} incomplete rows excluded` : "";
  const summary = [`${points.length} rows plotted${omissions}. X = PC1 (${fmt(variance[0])}%) · Y = PC2 (${fmt(variance[1])}%).`];
  const droppedBeforeScreening = dropped.filter(column=>!dropped_after_screening.includes(column));
  if (droppedBeforeScreening.length)
    summary.push(`Dropped before checking for missing values (constant or no finite values): ${droppedBeforeScreening.map(metricLabel).join(", ")}.`);
  if (dropped_after_screening.length)
    summary.push(`Constant in the complete rows and omitted from PCA: ${dropped_after_screening.map(metricLabel).join(", ")}. These columns still counted when checking for missing values.`);
  text("chart-status", summary.join(" "));
  drawScatter(points, keepLegend);
  setStats("Component loadings",["Metric","PC1","PC2"],loadings.map(p=>[metricLabel(p.column),fmt(p.x),fmt(p.y)]));
  const explanation = el("p", "PCA puts the selected measurements on a common scale before combining them. A larger weight, positive or negative, means that measurement contributes more to the axis.");
  explanation.className = "muted";
  byId("statistics-body").prepend(explanation);
}
async function loadPca(delay = 0) {
  pcaRequest?.abort();
  pcaResult = null;
  pcaError = null;
  if (state.mode !== "pca" || state.metrics.length < 2) return;
  const controller = new AbortController();
  pcaRequest = controller;
  if (delay) {
    await new Promise(resolve => setTimeout(resolve, delay));
    if (controller.signal.aborted) return;
  }
  const params = taskQuery();
  if (data.table_revision) params.set("table_revision", data.table_revision);
  for (const col of state.metrics) params.append("column",col);
  try {
    const response = await fetchOk("/api/group/pca?" + params,
      workspaceOptions(data.workspace_key, {signal:controller.signal}, data.workspace_instance));
    const result = await response.json();
    if (controller !== pcaRequest || controller.signal.aborted) return;
    pcaResult = result;
  } catch (error) {
    if (controller.signal.aborted) return;
    pcaError = error.message;
  }
  renderChart();
}
function renderChart({followSelection = false, selectPage = false, keepLegend = false} = {}) {
  const focusedRow = byId("heat-table").contains(document.activeElement);
  const focusedBin = plot.contains(document.activeElement) ? document.activeElement.dataset.bin : undefined;
  positions = []; renderedRows = []; marker = null; pageForRow = new Map();
  if (!keepLegend) resetOverlap();
  plot.replaceChildren();
  for (const id of ["plot","heat-legend","heat-scroll","pages","plot-help","statistics","histogram-readout","histogram-tooltip"]) show(id,false);
  if (!keepLegend) renderLegend();
  ({distribution,scatter,heatmap,pca:showPca})[state.mode]({followSelection, keepLegend});
  updatePrintAvailability();
  show("chart-resizer", !plot.hasAttribute("hidden") || !byId("heat-scroll").hidden);
  if (state.row < 0 || (selectPage && !renderedRows.includes(state.row))) {
    if (selectPage || !missingBookmark) selectRow(renderedRows[0] ?? (data.rows.length ? 0 : -1));
  } else selectRow(state.row);
  reviewQueue.highlight(plot, byId("heat-table"));
  if (focusedRow) focusChart();
  if (focusedBin !== undefined) plot.querySelector(`[data-bin="${focusedBin}"]`)?.focus({preventScroll:true});
}
function focusChart() {
  const target = state.mode === "heatmap" ? byId("heat-table").querySelector('tr[aria-current=true]') : plot;
  if (target && !target.closest("[hidden]")) target.focus({preventScroll:true});
}
function chartMetrics() {
  if (state.mode === "distribution") return [state.x].filter(Boolean);
  if (state.mode === "scatter") return [...new Set([state.x, state.y].filter(Boolean))];
  return state.metrics;
}
function setControls() {
  for (const button of byId("chart-modes").querySelectorAll("button"))
    button.setAttribute("aria-pressed", String(button.dataset.mode===state.mode));
  show("x-control", state.mode==="scatter" || state.mode==="distribution");
  text("x-label",state.mode==="scatter" ? "X axis" : "Metric");
  show("y-control",state.mode==="scatter");
  show("metric-control",state.mode==="heatmap" || state.mode==="pca");
  const definitions = byId("metric-definitions");
  definitions.replaceChildren();
  for (const column of chartMetrics()) {
    const {description, source} = metricHelp.get(column) || {};
    if (source || description) {
      const title = [metricLabel(column), source].filter(Boolean).join(" · ");
      definitions.append(el("dt", title), el("dd", description || column));
    }
  }
  show("metric-help", !!definitions.childElementCount);
}
function controlChange(field, delay = 0) {
  preferences.save({[field]:state[field]});
  state.page = 0;
  setControls();
  if (field === "mode" || field === "metrics") loadPca(delay);
  renderChart({followSelection:true});
  revealHeatRow();
  saveState();
}
function setupTableHeader() {
  const tableName = data.active_table ?? data.name;
  text("table-name", tableName);
  const choices = new Set(data.table_choices);
  // An inherited table has a single menu entry, but a link from a different
  // scan task should preserve the selected task and its direct links.
  if (data.shared_tasks) choices.add(tableName);
  if (choices.size > 1) {
    const picker = byId("table-select");
    picker.replaceChildren();
    for (const name of choices) option(picker, name, name);
    picker.value = tableName;
    picker.onchange = () => location.assign("/group?" + chartQuery(picker.value));
    show("table-choice", true);
  }
  if (data.source_file) {
    text("table-path", data.source_file);
    show("table-source", true);
    if (data.config_file) {
      text("workspace-path", data.config_file);
      show("config-source", true);
    }
  }
  document.title = `${tableName} · Group QC · VoxelQC`;
  show("workspace-link", !!data.workspace);
  if (data.review_history_available) {
    const params = new URLSearchParams({workspace_key:data.workspace_key});
    if (data.workspace_instance) params.set("workspace_instance", data.workspace_instance);
    byId("review-history").href = "/api/review-history.csv?" + params;
    show("review-history", true);
  }
  if (data.workspace && workspaceCase && workspaceKey === data.workspace_key)
    byId("workspace-link").href = "/?" + new URLSearchParams({case:workspaceCase, workspace_key:workspaceKey});
}

function metricJobStatus(job) {
  const busy = ["running", "cancelling"].includes(job.state);
  const ready = job.state === "ready";
  const progress = `${job.completed} of ${job.total} cases`;
  const messages = {
    running: `Computing metrics · ${progress}`,
    cancelling: `Cancelling · ${progress}`,
    ready: `Metrics available · ${job.total} cases`,
    stale: "The inputs changed. Recompute metrics to update this table.",
    idle: "Compute QC metrics from the configured MRI images.",
    cancelled: "Metric calculation cancelled.",
    failed: "Metric calculation failed.",
  };
  let message = messages[job.state];
  if (job.unavailable) message += ` · ${job.unavailable} unavailable measurements`;
  if (job.state === "failed" && job.message) message += " " + job.message;
  text("generated-status", message);
  show("generated-metrics", true);
  show("generate-metrics", !busy);
  byId("generate-metrics").textContent = ready ? "Recompute metrics" : "Compute metrics";
  show("cancel-metrics", busy);
  byId("cancel-metrics").disabled = job.state === "cancelling";
  show("download-metrics", ready);
  show("download-metric-provenance", ready);
  if (ready) {
    const params = new URLSearchParams({task:data.name, workspace_key:data.workspace_key, revision:job.revision});
    if (data.workspace_instance) params.set("workspace_instance", data.workspace_instance);
    byId("download-metrics").href = "/api/metrics/export.csv?" + params;
    byId("download-metric-provenance").href = "/api/metrics/provenance.json?" + params;
  }
  return busy;
}

let metricPoll;
let metricCheck, metricNavigation;
function checkGeneratedTable() {
  if (metricCheck) return metricCheck;
  if (!data.generated || byId("explorer").hidden || byId("generate-metrics").disabled)
    return Promise.resolve(false);
  metricCheck = (async () => {
    try {
      const params = new URLSearchParams({task:data.name});
      const response = await fetchOk("/api/metrics/status?" + params, workspaceOptions(data.workspace_key, undefined, data.workspace_instance));
      const status = await response.json();
      if (byId("explorer").hidden) return false;
      if (status.state !== "ready" && data.generated.state !== "ready") {
        if (metricJobStatus(status)) pollMetricJob();
        return false;
      }
      if (status.state === "ready" && status.revision === data.generated.revision) {
        metricJobStatus(status);
        return true;
      }
      show("explorer", false);
      location.reload();
    } catch (error) {
      text("generated-status", `Could not check the generated table. ${error.message}`);
    } finally {
      metricCheck = undefined;
    }
    return false;
  })();
  return metricCheck;
}
async function openMeasuredCase(url) {
  const navigation = metricNavigation = {};
  if (await checkGeneratedTable() && navigation === metricNavigation) location.assign(url);
}

function pollMetricJob() {
  clearTimeout(metricPoll);
  metricPoll = setTimeout(async () => {
    try {
      const response = await fetchOk("/api/metrics/status?" + taskQuery(), workspaceOptions(data.workspace_key, undefined, data.workspace_instance));
      const status = await response.json();
      if (status.state === "ready") {
        location.reload();
      } else if (metricJobStatus(status)) {
        pollMetricJob();
      } else if (data.match_summary && byId("explorer").hidden) location.reload();
    } catch (error) {
      text("generated-status", error.message);
      show("cancel-metrics", false);
      show("generate-metrics", true);
    }
  }, 700);
}

async function changeMetricJob(action) {
  const button = byId(action === "start" ? "generate-metrics" : "cancel-metrics");
  button.disabled = true;
  try {
    const response = await fetchOk("/api/metrics/job", workspaceOptions(data.workspace_key, {
      method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({task:data.name, action})
    }, data.workspace_instance));
    const job = await response.json();
    button.disabled = false;
    show("explorer", false);
    show("row-details-toggle", false);
    show("load-status", false);
    text("table-size", "");
    if (metricJobStatus(job)) pollMetricJob();
    else if (job.state === "ready" || data.match_summary) location.reload();
  } catch (error) {
    button.disabled = false;
    text("generated-status", error.message);
  }
}
byId("generate-metrics").onclick = () => changeMetricJob("start");
byId("cancel-metrics").onclick = () => changeMetricJob("cancel");

async function setup(persistQueue) {
  const fields = data.fields.map(f=>f.name);
  numeric = data.numeric_fields || data.fields.filter(f=>f.kind==="metric").map(f=>f.name);
  buildRowNames();
  markerFields = new Set(data.fields.filter(numericMarkers).map(f => f.name));
  // Whitespace can identify a different participant or a different file.
  exactFields = new Set(data.fields.filter(f => f.kind === "identifier" || f.kind === "path").map(f => f.name));
  missingCells = new Set(data.missing_cells);
  const defaults = data.defaults || {};
  const aliases = new Map(Object.entries(defaults.metric_labels || {}));
  metricHelp = new Map(Object.entries(defaults.metric_help || {}));
  metricLabels = columnLabels(fields.map(field => {
    const unit = metricHelp.get(field)?.unit;
    const name = aliases.get(field) || field;
    return [field, field, unit ? `${name} (${unit})` : name];
  }), ["Choose a column", "All rows"]);
  preferences = groupPreferences(data);
  // A familiar header can now refer to an entirely different measurement.
  const boundTable = savedTableKey ?? query.get("queue_table");
  const differentTable = boundTable !== null && boundTable !== data.table_key;
  if (!differentTable) Object.assign(state, chartChoices(data, numeric, query, preferences.saved, modes));
  const oldPosition = /^\d+$/.test(query.get("row") ?? "") ? Number(query.get("row")) : -1;
  const row = differentTable || savedUnavailableRow ? -1 :
    savedRowKey === null ? oldPosition : data.rows.findIndex(r => r.row_key === savedRowKey);
  missingBookmark = differentTable || savedUnavailableRow || (savedRowKey !== null && row < 0);
  if (Number.isSafeInteger(row) && row >= 0 && row < data.rows.length) {
    state.row = row;
    if ((savedRowKey === null || savedTableKey === null) && data.rows[row].row_key) {
      const url = new URL(location.href);
      url.searchParams.set("row_key", data.rows[row].row_key);
      if (data.table_key) url.searchParams.set("table_key", data.table_key);
      history.replaceState(null, "", url);
    }
  }
  if (missingBookmark) {
    const message = differentTable ? "This bookmark belongs to a different table." : savedUnavailableRow
      ? "The selected row could not be restored uniquely." : "The saved row is unavailable in this table.";
    text("bookmark-status", message + " Choose a row to continue.");
    show("bookmark-status", true);
  }
  if (data.review_messages?.length) {
    byId("table-messages").append(...data.review_messages.map(message => el("li", message)));
    show("table-messages", true);
  }
  const page = Number(query.get("page"));
  if (Number.isSafeInteger(page) && page>=0) state.page = page;

  setupTableHeader();
  const count = (n, unit) => `${n.toLocaleString()} ${unit}${n === 1 ? "" : "s"}`;
  const participantTable = data.row_unit === "participant";
  const counts = [count(participantTable ? data.participant_count : data.rows.length, data.row_unit || "row")];
  if (data.row_unit && !participantTable) counts.push(count(data.participant_count, "participant"));
  counts.push(count(fields.length, "column"));
  text("table-size", counts.join(" · "));
  if (data.match_summary) {
    const {total, matched, unused, missing, duplicates, incomplete, examples} = data.match_summary;
    const summary = byId("match-summary");
    summary.textContent = [`${matched} of ${count(total, "row")} matched`, `${unused} unused`,
      `${duplicates} duplicate`, `${incomplete} incomplete`, `${count(missing, "scan")} without a unique CSV match`].join(" · ");
    summary.hidden = false;
    if (examples?.length) {
      const list = el("ul");
      list.append(...examples.map(item => el("li", item)));
      byId("table-source").append(list);
    }
  }
  const x = byId("x-field"), y = byId("y-field"), g = byId("group-field");
  option(x,"","Choose a column"); option(y,"","Choose a column"); option(g,"","All rows");
  for (const field of numeric) {
    const name = metricLabel(field);
    option(x,field,name); option(y,field,name);
    const label = el("label"), input = el("input");
    input.type = "checkbox"; input.value = field; input.checked = state.metrics.includes(field);
    label.append(input, document.createTextNode(name));
    byId("metric-list").append(label);
  }
  for (const field of fields) option(g,field,metricLabel(field));
  x.value = state.x; y.value = state.y; g.value = state.group;
  rowPicker = createRowPicker(data, rowLabel, () => groupHistory.pending ?? currentPath(), state.row);
  reviewQueue = createGroupQueue(data, query, metricLabel, {
    exactFields, categoryCell, persistQueue,
    onLaunch(entry, token) {
      selectChartRow(entry.row);
      location.assign(caseURL(entry.id, saveState("queue"), token));
    },
    onChange() {
      if (state.mode === "scatter" || state.mode === "pca") renderChart({keepLegend:true});
      else {
        reviewQueue.highlight(plot, byId("heat-table"));
        selectRow(state.row);
      }
      dataTable.highlight();
      saveState();
    },
  });
  dataTable = createDataTable(data, preferences, reviewQueue, {
    label:metricLabel, display:displayedValue,
    inspect(index) {
      resetOverlap();
      selectChartRow(index);
      setRowInspector(true);
      if (narrowInspector.matches) byId("row-title").focus();
      saveState();
    },
  });
  bindGroupReport(() => ({metrics:chartMetrics(), group:state.group, queue:reviewQueue.report(),
    label:metricLabel, legend:printLegend(), source:data.source_file?.split(/[\\/]/).pop()}));
  if (data.comma_decimal_fields?.length) {
    const names = data.comma_decimal_fields.map(metricLabel).join(", ");
    byId("table-messages").append(el("li", `Possible decimal commas in ${names}. Use a period for numeric values, for example 0.25.`));
    show("table-messages", true);
  }
  if (rowPicker.linkedCount && !data.row_unit) byId("table-size").append(` · ${rowPicker.linkedCount.toLocaleString()} with linked cases`);
  else if (data.workspace && data.rows.length && !rowPicker.linkedCount) {
    byId("table-size").append(" · 0 linked cases");
    byId("table-messages").append(el("li", "Check that the identifiers in the CSV match the IDs in the configured scan paths."));
    show("table-messages", true);
  }
  if (!data.rows.length) text("row-title","No rows");
  updateGroups();
  setControls();
  rowDetailsToggle.hidden = false;
  restoreRowInspector();
  narrowInspector.addEventListener("change", restoreRowInspector);
  window.addEventListener("pageshow", event => {
    if (event.persisted) restoreRowInspector();
  });
  show("load-status",false); show("explorer",true);
  for (const id of ["metric-control","statistics","row-details"])
    if (query.getAll("expanded").includes(id)) byId(id).open = true;
  renderChart({followSelection:true});
  if (state.mode === "pca") await loadPca();
  const heat = byId("heat-scroll");
  if (query.has("left")) heat.scrollLeft = Number(query.get("left"));
  if (query.has("top") && state.row === oldPosition) heat.scrollTop = Number(query.get("top"));
  if (state.row >= 0) revealHeatRow();
  if (!missingBookmark && query.get("focus")==="chart") focusChart();
  if (query.get("focus") === "inspector") {
    const selected = [...byId("case-links").querySelectorAll("a")].find(link => link.dataset.case === query.get("scan"));
    (rowInspector.hidden ? rowDetailsToggle : selected || byId("open-case")).focus({preventScroll:true});
  }
  const scroll = Number(query.get("scroll"));
  if (query.has("scroll") && Number.isFinite(scroll)) window.scrollTo(0,scroll);
  lastWidth = Math.round(byId("chart-area").getBoundingClientRect().width);
  const explorer = byId("explorer"), chartArea = byId("chart-area");
  const rem = () => parseFloat(getComputedStyle(document.documentElement).fontSize);
  bindViewResize(inspectorResizer, {
    axis:"x", direction:-1, observe:rowInspector,
    size:() => rowInspector.getBoundingClientRect().width,
    limits:() => [12*rem(), Math.min(33*rem(), explorer.clientWidth*.44)],
    apply:width => explorer.style.setProperty("--row-inspector-width", `${width}px`),
    reset:() => explorer.style.removeProperty("--row-inspector-width"),
  });
  function setChartHeight(height) {
    if (height === undefined) chartHeights.delete(state.mode);
    else if (state.mode === "distribution")
      chartHeights.set(state.mode, distributionMargin+(height-distributionMargin)/distributionPageShare);
    else chartHeights.set(state.mode, height);
    if (state.mode === "heatmap") applyHeatmapHeight();
    else scheduleChartResize();
  }
  bindViewResize(byId("chart-resizer"), {
    axis:"y", observe:chartArea,
    size:() => chartArea.getBoundingClientRect().height,
    limits:() => chartHeightBounds,
    apply:setChartHeight,
    reset:() => setChartHeight(),
  });
  new ResizeObserver(entries => {
    const width = Math.round(entries[0].contentRect.width);
    if (width > 0 && width !== lastWidth) { lastWidth = width; scheduleChartResize(); }
  }).observe(chartArea);
  window.addEventListener("resize", () => {
    if (!heat.hidden) applyHeatmapHeight();
    else if (chartHeights.has(state.mode)) scheduleChartResize();
  });
}

byId("chart-modes").addEventListener("click",event=>{
  const mode = event.target.closest("button")?.dataset.mode;
  if (!mode || mode===state.mode) return;
  state.mode = mode;
  controlChange("mode");
});
byId("x-field").addEventListener("change",event=>{state.x=event.target.value; controlChange("x");});
byId("y-field").addEventListener("change",event=>{state.y=event.target.value; controlChange("y");});
byId("group-field").addEventListener("change",event=>{state.group=event.target.value; updateGroups(); controlChange("group");});
byId("metric-list").addEventListener("change",()=>{
  state.metrics = [...byId("metric-list").querySelectorAll("input:checked")].map(node=>node.value);
  controlChange("metrics", 100);
});
for (const [id,delta] of [["prev-page",-1],["next-page",1]]) {
  byId(id).addEventListener("click",()=>{
    state.page += delta;
    renderChart({selectPage:true});
    revealHeatRow();
    saveState();
  });
}
rowDetailsToggle.addEventListener("click", () => {
  const open = rowInspector.hidden;
  setRowInspector(open, true);
  if (open && narrowInspector.matches) byId("row-inspector-heading").focus();
});
byId("inspect-row").addEventListener("click",()=>{
  if (state.row >= 0) {
    setRowInspector(true, true);
    byId("row-details").open = true;
    byId("row-title").focus();
  }
});
byId("row-select").addEventListener("change",event=>{
  resetOverlap();
  selectChartRow(Number(event.target.value));
  saveState();
});
byId("row-details").addEventListener("toggle",()=>{if (byId("row-details").open) renderMetadata();});
byId("overlap-select").addEventListener("change",event=>{
  selectRow(Number(event.target.value));
  saveState();
});
byId("open-overlap").addEventListener("click",()=>activate(Number(byId("overlap-select").value)));
rowInspector.addEventListener("click",event=>{
  const link = event.target.closest("a");
  if (!link || state.row < 0) return;
  link.href = caseURL(link.dataset.case || data.rows[state.row].case_id, saveState("inspector", link.dataset.case));
  if (data.generated?.state === "ready" && event.button === 0 && !modified(event)) {
    event.preventDefault();
    void openMeasuredCase(link.href);
  }
});
function plotPoint(event) {
  if (!positions.length) return null;
  const row = event.target.closest("circle[data-row]")?.dataset.row;
  if (row !== undefined) return positions.find(p=>p.row===Number(row));
  const rect = plot.getBoundingClientRect(), viewBox = plot.viewBox.baseVal;
  const x = (event.clientX-rect.left)*viewBox.width/rect.width, y = (event.clientY-rect.top)*viewBox.height/rect.height;
  let nearest, distance = event.pointerType==="touch" ? 14 : 8;
  for (const p of positions) {
    const d = Math.hypot(p.x-x,p.y-y);
    if (d<=distance) {nearest=p; distance=d;}
  }
  return nearest;
}
function showHistogramTooltip(event, label) {
  histogramTooltip.textContent = label;
  histogramTooltip.hidden = false;
  const bounds = histogramTooltip.parentElement.getBoundingClientRect();
  const gap = 8, x = event.clientX-bounds.left, y = event.clientY-bounds.top;
  const width = histogramTooltip.offsetWidth, height = histogramTooltip.offsetHeight;
  const above = y-height-gap;
  histogramTooltip.style.left = `${Math.max(gap,Math.min(x+gap,bounds.width-width-gap))}px`;
  histogramTooltip.style.top = `${Math.max(gap,Math.min(above >= gap ? above : y+gap,bounds.height-height-gap))}px`;
}
plot.addEventListener("pointermove",event=>{
  if (missingBookmark || overlapRows.length || event.pointerType==="touch") return;
  const p = plotPoint(event);
  if (p && p.row!==state.row) selectRow(p.row);
});
for (const name of ["pointerover","click","focusin"]) {
  plot.addEventListener(name,event=>{
    const bar = event.target.closest(".histogram-bar");
    if (!bar) {
      if (name==="click") {
        const point = plotPoint(event);
        if (point) chooseAt(point);
      }
      return;
    }
    const label = bar.getAttribute("aria-label");
    text("histogram-readout",label);
    if (name==="pointerover" && event.pointerType!=="touch") showHistogramTooltip(event,label);
    if (name==="focusin") {
      if (!bar.matches(":hover")) histogramTooltip.hidden = true;
      plot.querySelector('.histogram-bar[tabindex="0"]')?.setAttribute("tabindex","-1");
      bar.setAttribute("tabindex","0");
    }
  });
}
plot.addEventListener("pointerout",event=>{
  if (event.target.closest(".histogram-bar")) histogramTooltip.hidden = true;
});
plot.addEventListener("pointercancel",()=>{histogramTooltip.hidden = true;});
document.addEventListener("keydown",event=>{
  if (event.key!=="Escape") return;
  histogramTooltip.hidden = true;
  if (overlapRows.length && event.target.closest("#overlap")) {
    event.preventDefault();
    resetOverlap();
    plot.focus({preventScroll:true});
  }
});
plot.addEventListener("keydown", event=>{
  if (modified(event)) return;
  const bar = event.target.closest(".histogram-bar");
  if (!bar) {
    navigateRows(event);
    return;
  }
  if (!["ArrowLeft","ArrowRight","Home","End"].includes(event.key)) return;
  const bars = [...plot.querySelectorAll(".histogram-bar")];
  const index = bars.indexOf(bar);
  const next = {ArrowLeft:index-1, ArrowRight:index+1, Home:0, End:bars.length-1}[event.key];
  event.preventDefault();
  bars[Math.max(0,Math.min(next,bars.length-1))].focus();
});
plot.addEventListener("focus",()=>{
  if (!missingBookmark && !renderedRows.includes(state.row) && renderedRows.length) selectRow(renderedRows[0]);
  announceRow();
});
const heat = byId("heat-table");
function heatRow(event) {
  const tr = event.target.closest("tbody tr");
  return tr ? Number(tr.dataset.row) : null;
}
for (const kind of ["focusin","pointermove","click"]) {
  heat.addEventListener(kind,event=>{
    if (kind==="pointermove" && (event.pointerType==="touch" || (!event.movementX && !event.movementY))) return;
    const i = heatRow(event);
    if (i===null) return;
    if (kind==="click") activate(i);
    else if (!missingBookmark && i!==state.row) {
      selectRow(i);
      if (kind === "pointermove" && heat.contains(document.activeElement)) focusChart();
    }
  });
}
byId("heat-scroll").addEventListener("keydown",navigateRows);
for (const chart of [plot, byId("heat-scroll")]) {
  chart.addEventListener("keyup",event=>{
    if (!modified(event) && !event.target.closest(".histogram-bar") &&
        ["ArrowRight","ArrowLeft","ArrowUp","ArrowDown","Home","End"].includes(event.key)) saveState();
  });
}

try {
  const response = await fetchOk("/api/group/table?"+taskQuery(),
    workspaceOptions(workspaceKey, {headers:{"X-VoxelQC-Bootstrap":"1"}}));
  data = await response.json();
  const persistQueue = bindSavedQueue(data, task, caseURL);
  if (data.generated && metricJobStatus(data.generated)) pollMetricJob();
  if (!data.rows && data.generated) {
    setupTableHeader();
    show("load-status", false);
  } else {
    await setup(persistQueue);
    if (data.generated) window.addEventListener("focus", () => void checkGeneratedTable());
  }
} catch (error) {
  text("load-status",`Could not load the group table. ${error.message}`);
  show("load-status",true);
  show("workspace-link", true);
  text("workspace-link","Return to workspace");
}
