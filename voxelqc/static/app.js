import { bindViewResize, captureImageCenter, fitImage, holdCaseViewport, keepFocusedScanVisible,
  keepImageCenter, linkMosaicScroll, restoreImageCenter, viewResizeHandle } from "./case-viewport.js";
import { categoryValue, formatNumber, identifierText, numericMarkers, parseNumber } from "./chart-values.js";
import { fetchOk, workspaceOptions } from "./http.js";
import { mountTimeline, mountVoxelTrace } from "./timeline.js";
import { drawSignedScale, mountDisplayScale } from "./display-scale.js";
import { loadReviewQueue } from "./group-review-queue.js";
import { addImageComparison } from "./image-comparison.js";
import { createNavigationHistory } from "./navigation-history.js";
import { migrateBrowserStorage } from "./browser-storage.js";
import { columnLabels } from "./column-labels.js";
import { ratingLabel, showRatings } from "./ratings.js";
import {chooseBase, initialLayerChoices, namedPaneLayers, resolveNamedLayers} from "./named-layers.js";
import {supportingFigureViewer} from "./supporting-figures.js";
import {identity as inputIdentity, showInputMatches} from "./input-matches.js";

migrateBrowserStorage();

const $ = (id) => document.getElementById(id);
const own = (object, key) => object && Object.hasOwn(object, key) ? object[key] : undefined;
const el = (tag, text, attrs = {}) => {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  return n;
};
function button(label, action, active) {
  const b = el("button", label);
  if (active !== undefined) b.setAttribute("aria-pressed", active);
  b.onclick = action;
  return b;
}
function options(select, values, value) {
  select.replaceChildren(...values.map(([v, label]) => new Option(label, v)));
  select.value = value;
}
function panel(title, ...nodes) {
  const d = el("details", null, { class: "panel" });
  d.append(el("summary", title), ...nodes);
  return d;
}
async function json(url, opts) {
  return (await fetchForWorkspace(url, opts)).json();
}
// A tab can survive a worker restart. Never treat an older backup as a
// merely delayed response to a request made after a confirmed decision.
let latestReviewGeneration = 0;
function fetchForWorkspace(url, options) {
  const scoped = workspaceOptions(model?.workspace_key, options, model?.workspace_instance);
  if (model?.source_snapshot) scoped.headers.set("X-VoxelQC-Source-Snapshot", model.source_snapshot);
  if (latestReviewGeneration) scoped.headers.set("X-VoxelQC-Review-Generation", latestReviewGeneration);
  return fetchOk(url, scoped);
}
function reviewHistoryURL() {
  const params = new URLSearchParams({workspace_key:model.workspace_key});
  if (model.workspace_instance) params.set("workspace_instance", model.workspace_instance);
  return "/api/review-history.csv?" + params;
}
const supportingFigures = supportingFigureViewer($("supporting-figures"),
  (asset, signal, c, role) => {
    const headers = {"X-VoxelQC-Case":c.id, "X-VoxelQC-Supporting-Figure":role};
    if (c.reviewContext?.revision) headers["X-VoxelQC-Review-Revision"] = c.reviewContext.revision;
    return fetchForWorkspace(assetUrl(asset), {signal, headers, cache:"no-cache"});
  }, asset => model.filenames[asset]);
const caseLabels = new WeakMap();
const visibleKey = key => key.map(identifierText).filter(Boolean).join(" / ");
const identity = c => caseLabels.get(c)?.full || c?.label || (c?.key ? visibleKey(c.key) : "");
function labelCases(cases) {
  const collisions = new Map();
  for (const c of cases) {
    const label = visibleKey(c.key);
    if (!collisions.has(label)) collisions.set(label, new Set());
    collisions.get(label).add(JSON.stringify(c.key));
  }
  for (const c of cases) {
    const ids = c.key.map(identifierText);
    const [subject, session, run] = ids;
    const duplicate = collisions.get(ids.filter(Boolean).join(" / ")).size > 1;
    const detail = [session && (duplicate ? `Session ${session}` : session),
      run && (duplicate ? `Run ${run}` : run)].filter(Boolean).join(" / ");
    const suffix = c.label?.endsWith(` · Row ${c.table_row}`) ? ` · Row ${c.table_row}` : "";
    const full = [subject, detail].filter(Boolean).join(" / ") + suffix;
    caseLabels.set(c, {full, detail, ids});
  }
}
const same = (a, b) => a.length === b.length && a.every((x, i) => x === b[i]);
const label = (t, k) =>
  t.options[k + "_name"] ||
  {
    underlay: "Underlay",
    overlay: "Overlay",
    combined: "Combined",
    side_by_side: "Side by side",
    grid: "View separately",
  }[k] ||
  k.replace("figure_", "Figure ");
const status = (c) => model.reviews[c.id]?.status || "Unreviewed";
const pipelineAlerts = (c) => model.pipeline_flags?.[c?.id] ?? [];
const reviewSymbols = { Passed: "✓", Flagged: "⚑", Unreviewed: "•" };
const collator = new Intl.Collator(undefined, { numeric: true });
let model,
  task,
  anchor,
  anchorCaseId,
  anchorMeta = {},
  anchorRow,
  item,
  ascending = true,
  page = 0;
let mode,
  preferredMode,
  preferredDisplay,
  display,
  maskOn,
  changes,
  geom,
  zoom,
  volumes,
  keyShown,
  pending,
  showSettings = false, sidebarOpen = false;
let groupReturn, saving = Promise.resolve(), activeReviewSave;
const volumePositions = new Map();
const savedGridPositions = new Map();
const volumeFrames = new Map();
const volumeFrameWindows = new Map();
const stopFramePlayback = new Set();
let activeLayer, refreshLayerFields;
let compareVoxelSignals = false;
const layerListeners = new Set();
const reviewIntents = new Map();
const reviewBaselines = new Map();
// Preserve an ambiguous delivery even when the user has already entered
// a replacement. Only that case and criterion need to wait for settlement.
const unconfirmedSaves = new Map();
const reviewTimeout = 20_000;
// A decision and each score have independent requests, retries and conflicts.
const ratingKey = (c, id) => c.id + "-rating-" + id;
const intentKey = (c, record) => record.ratings ? ratingKey(c, Object.keys(record.ratings)[0]) : c.id;
const flagDrafts = new Map();
function warnBeforeLeavingReview(event) {
  event.preventDefault();
  event.returnValue = true;
}
const imageOffsets = new Map();
const caseCameras = new Map();
let geometryError = "";
let caseViewport, readingRole, shownMosaicColumns;
let mosaicEvidence, mosaicReplay;
let figurePair = [];
// Only link back into this same-origin explorer.
const caseHistory = createNavigationHistory("voxelqc.case.pendingURL", "/?");
const caseAddress = new URLSearchParams(location.search);
const source = caseAddress.get("from_group");
const groupReturnURL = source === "/group" || source?.startsWith("/group?") ? source : undefined;
let reviewQueue, queuedCases, mixedQueue = false, pipelineQueue = false;
const columnChoices = new Map();
const caseFields = new Map();
let missingCells;
const fieldLabels = new Map();
const collapsedGroups = new Map();
const taskSort = new Map();
const taskLayers = new Map();
let namedView, layerSettings;
let gridPage = 0;
const usesNamedLayers = () => Boolean(task?.images?.length);
const layerLabel = (id, context = task) => context.images?.find(image => image.id === id)?.name ?? label(context, id);
const separatedPane = (id) => "image:" + id;
function paneLayers(pane, view = namedView) {
  if (usesNamedLayers()) return pane.startsWith("image:") ? [pane.slice(6)] : namedPaneLayers(view, pane);
  return pane === "combined" ? ["underlay", "overlay"] : [pane];
}
function viewPanes(layout = display, view = namedView) {
  if (layout === "grid") return view.selected.map(separatedPane);
  if (layout === "side_by_side") return ["underlay", "overlay"];
  return layout === "empty" ? [] : [layout];
}
function pagedInteractiveGrid() {
  return display === "grid" && mode === "interactive" && namedView?.selected.length > model.interactive_grid_page_size;
}
function pagePanes(panes, page) {
  const size = model.interactive_grid_page_size;
  return panes.slice(page * size, (page + 1) * size);
}
function displayedPanes() {
  const panes = viewPanes();
  return pagedInteractiveGrid() ? pagePanes(panes, gridPage) : panes;
}
const isNamedOverlay = (id) => id !== namedView.underlay;
const scanLabel = (pane) => usesNamedLayers() && pane !== "combined" ? layerLabel(paneLayers(pane)[0]) : label(task, pane);
const alignedPanes = () => usesNamedLayers()
  ? namedView.aligned.has(namedView.comparison)
  : geom.aligned;

function resamplingEvidence() {
  if (display !== "combined") return {};
  const target = usesNamedLayers() ? namedView.base : "underlay";
  const overlays = usesNamedLayers() ? namedView.overlays.filter(id => !namedView.aligned.has(id))
    : geom.aligned ? [] : ["overlay"];
  return overlays.length ? {resampling:{method:"nearest", target, overlays}} : {};
}

function layerChoices() {
  if (!taskLayers.has(task.name)) taskLayers.set(task.name, initialLayerChoices(task));
  return taskLayers.get(task.name);
}

function separateLayout() {
  return task.options.default_display === "side_by_side" ? "prefer-pair" : "grid";
}

function redrawLayers(menu, focusId) {
  mosaicReplay = undefined;
  rememberImageOffsets();
  if (usesNamedLayers())
    preferredDisplay = ["side_by_side", "prefer-pair", "grid"].includes(preferredDisplay) ? separateLayout() : "stack";
  display = preferredDisplay;
  void showView(new Map(), true);
  const dropdown = $("display-options-" + menu);
  if (dropdown) dropdown.open = Boolean(focusId);
  ($(focusId) || dropdown?.firstElementChild)?.focus({preventScroll:true});
}

function matchingCases() {
  if (queuedCases) return queuedCases;
  if (task.scope === "direct") return task.cases;
  const q = $("query").value.toLowerCase().trim();
  return task.cases.filter(c => (!pipelineQueue || pipelineAlerts(c).length) &&
    (identity(c).toLowerCase().includes(q) || c.key.filter(Boolean).join(" / ").toLowerCase().includes(q)));
}
function ordered() {
  if (queuedCases || task.scope === "direct") return matchingCases();
  const col = $("sort").value;
  const filter = $("filter").value;
  const rows = matchingCases().filter(c => !filter || status(c) === filter);
  const values = col && new Map(rows.map(c => [c, caseSortValue(c, col)]));
  return rows.sort((a, b) => compare(a, b, col, values));
}
function caseSortValue(c, col) {
  const field = own(task.field_sources, col);
  const numeric = numericMarkers(field) || task.generated_metric_numeric?.includes(col);
  const exact = field?.kind === "identifier" || field?.kind === "path";
  const text = categoryValue(own(c.meta, col), numeric, missingCells, exact);
  if (text === null) return {rank:2};
  const value = numeric ? parseNumber(text) : null;
  return value === null ? {rank:1, text} : {rank:0, value};
}
function compare(a, b, col, values) {
  // Resolve a natural-sort tie within each identifier before comparing the
  // next component. Distinct subjects such as 001 and 1 must remain grouped.
  const exactOrder = (x, y) => collator.compare(x, y) || x.localeCompare(y) || (x < y ? -1 : x > y ? 1 : 0);
  const tie = exactOrder(a.key[0] || "", b.key[0] || "") ||
    exactOrder(a.key[1] || "", b.key[1] || "") ||
    exactOrder(a.key[2] || "", b.key[2] || "") || exactOrder(identity(a), identity(b));
  if (!col) return ascending ? tie : -tie;
  // Never switch between numeric and lexical comparison for the same
  // value. Error text and missing cells follow finite measures both ways.
  const x = values?.get(a) ?? caseSortValue(a, col);
  const y = values?.get(b) ?? caseSortValue(b, col);
  if (x.rank !== y.rank) return x.rank - y.rank;
  if (x.rank === 2) return tie;
  const cmp = x.rank === 0 ? x.value - y.value : exactOrder(x.text, y.text);
  return (ascending ? cmp : -cmp) || tie;
}
function match(key) {
  if (!key) return task.cases[0];
  if (anchorRow) return task.cases.find(c => c.table_row === anchorRow);
  const exact = task.cases.find((c) => same(c.key, key));
  if (exact) return exact;
  const subjectCases = task.cases.filter(c => c.key[0] === key[0]);
  const sameSession = subjectCases.filter(c => c.key[1] === key[1]);
  const sessionCase = sameSession.find(c => !c.key[2]) || (!key[2] && sameSession[0]);
  if (sessionCase) return sessionCase;
  const compatible = subjectCases.filter(c =>
    key.every((value, i) => !value || !c.key[i] || c.key[i] === value));
  return compatible.length === 1 ? compatible[0] : undefined;
}
function resetView() {
  releaseCaseViewport(false);
  zoom = 1;
  compareVoxelSignals = false;
  imageOffsets.clear();
  caseCameras.clear();
  gridPage = 0;
  readingRole = undefined;
  mode = preferredMode ?? task.options.default_mode ?? "mosaic";
  preferredDisplay = task.options.default_display;
  figurePair = [];
  resetCaseView();
}
function resetCaseView() {
  pending?.abort();
  // Saved pairs describe the captured case. Resolve the current selection
  // again on navigation, when either image may be unavailable.
  if (usesNamedLayers() && ["side_by_side", "grid"].includes(preferredDisplay)) preferredDisplay = separateLayout();
  volumes = [];
  volumePositions.clear();
  savedGridPositions.clear();
  volumeFrames.clear();
  volumeFrameWindows.clear();
  activeLayer = undefined;
  display = preferredDisplay;
  changes = {};
  maskOn = true;
  geom = null;
  namedView = undefined;
  layerSettings = {};
  mosaicReplay = undefined;
  mosaicEvidence = undefined;
}
function releaseCaseViewport(restore) {
  caseViewport?.release(restore);
  caseViewport = undefined;
}
function rememberCase(c) {
  anchor = c.key;
  anchorCaseId = c.id;
  anchorRow = c.table_row;
  anchorMeta = Object.fromEntries((model.shared_columns || []).map(k => [k, own(c.meta, k)]));
}
function updateCaseLink(c, rememberURL = true) {
  const url = new URL(caseHistory.pending || location.href, location.origin);
  if (!c || task.scope === "cohort") {
    // A missing scan and a cohort figure must not leave the previous
    // editable case in the address bar. Retain only its navigation anchor.
    url.searchParams.delete("case");
    url.searchParams.set("review_task", task.name);
    if (anchorCaseId) url.searchParams.set("anchor_case", anchorCaseId);
    if (model.workspace_key) url.searchParams.set("workspace_key", model.workspace_key);
    caseHistory.replace(url.pathname + url.search + url.hash);
    return;
  }
  if (rememberURL || url.searchParams.has("case") || url.searchParams.has("review_task")) {
    url.searchParams.delete("review_task");
    url.searchParams.delete("anchor_case");
    url.searchParams.set("case", c.id);
    if (model.workspace_key) url.searchParams.set("workspace_key", model.workspace_key);
  }
  const link = $("group-link");
  if (task.scope === "case" && !groupReturnURL && !link.hidden && model.workspace_key) {
    const group = new URL(link.href);
    group.searchParams.set("workspace_case", c.id);
    group.searchParams.set("workspace_key", model.workspace_key);
    link.href = group.pathname + group.search;
  }
  if (reviewQueue) {
    const {key, row} = reviewQueue.get(c.id);
    const parent = new URL(groupReturnURL, location.origin);
    parent.searchParams.delete("row_unavailable");
    parent.searchParams.set("row_key", key);
    parent.searchParams.set("row", String(row));
    parent.searchParams.set("queue_case", c.id);
    const returnURL = parent.pathname + parent.search;
    url.searchParams.set("from_group", returnURL);
    link.href = returnURL;
  }
  caseHistory.replace(url.pathname + url.search + url.hash);
}
function rememberImageOffsets(centers) {
  for (const pane of $("viewer").querySelectorAll("figure[data-role]")) {
    const scroll = pane.querySelector(".image-scroll:has(img)");
    if (!scroll) continue;
    if (centers) centers[pane.dataset.role] = captureImageCenter(scroll);
    imageOffsets.set(pane.dataset.role, {
      x:Math.max(0, Math.min(1, scroll.scrollLeft / Math.max(1, scroll.scrollWidth - scroll.clientWidth))),
      y:Math.max(0, Math.min(1, scroll.scrollTop / Math.max(1, scroll.scrollHeight - scroll.clientHeight))),
    });
  }
}
function selectCase(c) {
  if (c === item) return;
  const queuedTask = reviewQueue?.get(c.id)?.task;
  if (queuedTask && queuedTask !== task.name) {
    rememberCase(c);
    switchTask(queuedTask, c);
    return;
  }
  if (item && !caseViewport) {
    const viewer = $("viewer");
    caseViewport = holdCaseViewport(viewer, preferredDisplay && display !== preferredDisplay ? readingRole : undefined);
    readingRole = caseViewport.role;
    rememberImageOffsets();
    for (const v of volumes) caseCameras.set(v.role, v.camera());
  }
  item = c;
  rememberCase(c);
  updateCaseLink(c);
  resetCaseView();
  render(true);
}
function switchTask(name, exactCase) {
  const previous = task;
  if (previous) taskSort.set(previous.name, { column: $("sort").value, ascending });
  const sort = taskSort.get(name) || { column: "", ascending: true };
  ascending = sort.ascending;
  task = model.tasks.find((t) => t.name === name);
  if (previous !== task) pipelineQueue = false;
  $("task").value = task.name;
  const link = $("group-link");
  const groupTask = model.tasks.find(t => t.kind === "group" && t.options.case_task === name);
  const table = groupTask?.name || own(model.group_table_for_task, name);
  link.hidden = !groupReturnURL && !model.standalone_table && !model.group_tables.length;
  link.setAttribute("aria-label", groupReturnURL ? "Back to Group QC" : "Group QC");
  link.href = groupReturnURL || (table ? "/group?" + new URLSearchParams({task:table}) : "/group");
  if (task.scope === "cohort" && previous?.scope === "case")
    groupReturn = previous.name;
  item = exactCase || (task.scope === "case" ? match(anchor) : task.cases[0]);
  if (!anchor && item && task.scope === "case") rememberCase(item);
  if (task.scope === "case" && item && !ordered().includes(item))
    item = undefined;
  updateCaseLink(item, Boolean(previous));
  options(
    $("sort"),
    [["", "Subject ID"], ...visibleCaseFields(task).map((s) => [s, fieldLabel(s)])],
    sort.column,
  );
  resetView();
  page = 0;
  render(true);
}
function neighbors(rows) {
  if (!rows.length) return [];
  const idx = item ? rows.findIndex((c) => c.id === item.id) : -1;
  if (idx >= 0) return [rows[idx - 1], rows[idx + 1]];
  // A subject absent from this task has no meaningful sort position in it.
  if (!item && anchor && !task.cases.some(c => c.key[0] === anchor[0])) return [undefined, rows[0]];
  const ref = item || task.cases.find(c => anchor && same(c.key, anchor)) ||
    { key: anchor || [], meta: anchorMeta };
  const pos = rows.findIndex((c) => compare(c, ref, $("sort").value) > 0);
  const next = pos === -1 ? rows.length : pos;
  return [rows[next - 1], rows[next]];
}
const narrowLayout = matchMedia("(max-width: 760px)");
const rootPixels = rem => rem * parseFloat(getComputedStyle(document.documentElement).fontSize);
function setSidebar(open) {
  sidebarOpen = open;
  const visible = open && (!task || task.scope === "case" || showSettings);
  if (!visible && ($("case-sidebar").contains(document.activeElement) || document.activeElement === $("sidebar-resizer")))
    $(showSettings ? "settings" : "sidebar").focus({preventScroll:true});
  document.querySelector(".layout").classList.toggle("wide", !visible);
  $("case-tools").hidden = showSettings;
  $("sidebar").setAttribute("aria-expanded", String(visible && !showSettings));
  $("settings").setAttribute("aria-expanded", String(visible && showSettings));
}
function caseDescription(c) {
  const metric = $("sort").value;
  return [status(c), metric && `${metric} ${caseMetricValue(c, metric) || "unavailable"}`,
    pipelineAlerts(c).length && "Pipeline flagged"].filter(Boolean).join(", ");
}
function focusActiveCaseRow() {
  const list = $("cases");
  const row = sidebarOpen && !showSettings && list.querySelector(".case.active");
  if (!row) {
    $("case-toolbar").focus({preventScroll:true});
    return;
  }
  const group = row.closest("details[data-subject]");
  if (group) group.open = true;
  row.focus({preventScroll:true});
  if (document.activeElement !== row) {
    $("case-toolbar").focus({preventScroll:true});
    return;
  }
  revealCaseRow(list, row);
}
function revealCaseRow(list, row) {
  // Keep the active row visible within the list without scrolling the scan.
  const bounds = list.getBoundingClientRect();
  const rect = row.getBoundingClientRect();
  if (rect.top < bounds.top) list.scrollTop += rect.top - bounds.top;
  else if (rect.bottom > bounds.bottom) list.scrollTop += rect.bottom - bounds.bottom;
}
function sidebar(rows) {
  const withoutCases = task.scope !== "case";
  document.querySelector(".layout").classList.toggle("cohort", withoutCases);
  $("sidebar").hidden = withoutCases;
  setSidebar(sidebarOpen);
  if (withoutCases) return;
  $("case-count").textContent = rows.length + (reviewQueue ? " in review queue" :
    pipelineQueue ? " in pipeline flag queue" : " available");
  const alerts = task.cases.filter(c => pipelineAlerts(c).length).length;
  const flagQueue = $("pipeline-queue");
  flagQueue.hidden = Boolean(reviewQueue) || !alerts;
  flagQueue.textContent = `Pipeline flagged (${alerts})`;
  flagQueue.setAttribute("aria-pressed", String(pipelineQueue));
  $("direction").textContent = ascending ? "↑ Asc" : "↓ Desc";
  $("direction").setAttribute("aria-description", ascending ? "Ascending" : "Descending");
  const list = $("cases");
  const restoreCaseFocus = list.contains(document.activeElement) && document.activeElement.matches(".case");
  const previousGroups = collapsedGroups.get(list.dataset.task);
  for (const group of list.querySelectorAll("details[data-subject]")) {
    if (group.open) previousGroups.delete(group.dataset.subject);
    else previousGroups.add(group.dataset.subject);
  }
  list.dataset.task = task.name;
  if (!collapsedGroups.has(task.name)) collapsedGroups.set(task.name, new Set());
  const collapsed = collapsedGroups.get(task.name);
  list.replaceChildren();
  const groups = new Map();
  const groupBySubject = !reviewQueue && !pipelineQueue && !$("sort").value && !$("query").value.trim() && !$("filter").value;
  page = Math.min(page, Math.max(0, Math.ceil(rows.length / 100) - 1));
  for (const c of rows.slice(page * 100, page * 100 + 100)) {
    let node = list;
    if (groupBySubject && (c.key[1] || c.key[2])) {
      if (!groups.has(c.key[0])) {
        const group = panel(caseLabels.get(c)?.ids[0] ?? identifierText(c.key[0]));
        group.dataset.subject = c.key[0];
        group.open = !collapsed.has(c.key[0]);
        list.append(group);
        groups.set(c.key[0], group);
      }
      node = groups.get(c.key[0]);
    }
    const b = button(null, () => {
      selectCase(c);
      if (narrowLayout.matches) {
        setSidebar(false);
      }
      focusActiveCaseRow();
    });
    const queueTask = mixedQueue && reviewQueue.get(c.id).task;
    b.setAttribute("aria-label", queueTask ? queueTask + " · " + identity(c) : identity(c));
    b.dataset.caseId = c.id;
    b.setAttribute("aria-description", caseDescription(c));
    b.append(el("span", node === list || c.label ? identity(c) : caseLabels.get(c)?.detail));
    b.className = "case" + (item === c ? " active" : "");
    b.setAttribute("aria-current", item === c);
    b.prepend(
      el(
        "span",
        reviewSymbols[status(c)],
        { class: "dot" },
      ),
    );
    if ($("sort").value)
      b.append(el("span", caseMetricValue(c, $("sort").value) || "—", { class: "metric" }));
    if (queueTask) b.append(el("span", queueTask, { class: "metric" }));
    if (pipelineAlerts(c).length)
      b.append(el("small", "Pipeline flagged", {class:"pipeline-badge"}));
    node.append(b);
  }
  if (!rows.length && task.cases.length) list.append(el("small", "No matching cases"));
  if (page > 0)
    list.append(
      button("Earlier cases", () => {
        page--;
        sidebar(rows);
      }),
    );
  if ((page + 1) * 100 < rows.length)
    list.append(
      button("More cases", () => {
        page++;
        sidebar(rows);
      }),
    );
  if (restoreCaseFocus) focusActiveCaseRow();
  updateCounts();
}
function updateCounts() {
  const cases = matchingCases();
  const search = Boolean($("query").value.trim());
  $("review-summary-scope").textContent = reviewQueue ? "Review queue" : pipelineQueue
    ? (search ? "Matching pipeline flag queue" : "Pipeline flag queue")
    : search ? "Matching search" : "Current QC task";
  $("counts").replaceChildren(
    ...["Unreviewed", "Passed", "Flagged"].map((s) => {
      const row = el("div", null, { class: "count" });
      row.append(el("span", s), el("strong", cases.filter((c) => status(c) === s).length));
      return row;
    }),
  );
}
function navigate(offset) {
  const c = neighbors(ordered())[offset < 0 ? 0 : 1];
  if (c) selectCase(c);
}
function horizontalArrowStep(event) {
  if (event.defaultPrevented || event.isComposing || event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return 0;
  if (event.key === "ArrowLeft") return -1;
  if (event.key === "ArrowRight") return 1;
  return 0;
}
function focusCaseWorkspace(event) {
  const target = event.target;
  if (task?.scope !== "case" || event.defaultPrevented || event.button !== 0 || !(target instanceof Element) ||
      document.querySelector("dialog[open]") || window.getSelection()?.isCollapsed === false ||
      target.closest("#viewer, dialog, button, input, textarea, select, label, a, summary, [contenteditable], [tabindex]:not(#case-toolbar)")) return;
  // An explicit click on passive workspace content establishes case navigation.
  // Accidental focus loss from a replaced control leaves focus on the body instead.
  $("case-toolbar").focus({preventScroll:true});
}
function selectors() {
  const n = $("selectors");
  const focused = n.contains(document.activeElement) && document.activeElement.getAttribute("aria-label");
  n.replaceChildren();
  if (!item || reviewQueue || task.scope !== "case") return;
  for (const [index, title] of [
    [1, "Session"],
    [2, "Run"],
  ]) {
    const siblings = ordered().filter(
      (c) =>
        c.key[0] === item.key[0] && (index === 1 || c.key[1] === item.key[1]),
    );
    const ids = [...new Set(siblings.map((c) => c.key[index]))];
    if (ids.length <= 1) continue;
    const s = el("select", null, { "aria-label": title });
    options(
      s,
      ids.map((id) => [id, id ? caseLabels.get(siblings.find(c => c.key[index] === id))?.ids[index] ?? identifierText(id)
        : "Unspecified"]),
      item.key[index],
    );
    s.onchange = () => {
      const hits = siblings.filter((c) => c.key[index] === s.value);
      selectCase(hits.find((c) => c.key[2] === item.key[2]) || hits[0]);
    };
    const l = el("label", title + " ");
    l.append(s);
    n.append(l);
    if (focused === title) s.focus({preventScroll:true});
  }
}
function updateSavedReview(c, result) {
  const prior = status(c);
  model.reviews[c.id] = result;
  if (!task.cases.includes(c) && !reviewQueue?.has(c.id)) return;
  const filter = $("filter").value;
  if (prior !== result.status && (filter === prior || filter === result.status))
    return applyFilter();
  const row = $("cases").querySelector(`[data-case-id="${c.id}"]`);
  if (row) {
    row.querySelector(".dot").textContent = reviewSymbols[result.status];
    row.setAttribute("aria-description", caseDescription(c));
  }
  updateCounts();
  if (item === c) review();
}
function setFlagReason(select, value) {
  const old = select.querySelector("option[data-saved-reason]");
  if (old && old.value !== value) old.remove();
  if (value && !Array.from(select.options).some(option => option.value === value)) {
    const saved = new Option(value + " (saved)", value);
    saved.dataset.savedReason = "";
    select.add(saved);
  }
  select.value = value;
}
function removeReviewError(key) {
  const error = $("review-error-" + key);
  if (!error) return;
  const focused = error.contains(document.activeElement);
  error.remove();
  if (focused) {
    const next = $("review-errors").querySelector("button") ? $("case-toolbar") :
      $("reviewbar").querySelector("[aria-pressed=true]") || $("reviewbar").querySelector("button") || $("task");
    // A retry can finish before Pass is available. Keep keyboard navigation
    // on the toolbar without transferring activation to a different decision.
    (next.disabled ? $("case-toolbar") : next).focus({preventScroll:true});
  }
}
function updateFlagFields(c, review, previous) {
  if (item !== c || review.status !== "Flagged") return;
  const fields = $("flag-settings");
  for (const [key, selector] of [["reason", "select"], ["notes", "textarea"]]) {
    const input = fields.querySelector(selector);
    if (input && (!previous || input.value === previous[key])) {
      if (key === "reason") setFlagReason(input, review.reason);
      else input.value = review.notes;
    }
  }
}
function mergeSavedFlag(c, saved, submitted) {
  // A queued detail save can travel with a later Pass or clear. Retire
  // committed fields even when the details panel is no longer shown.
  if (saved.status !== "Flagged" && !Object.hasOwn(submitted, "reason") && !Object.hasOwn(submitted, "notes")) return;
  // A score or saved view may return a newer note from another reviewer.
  // Refresh untouched inputs, retaining the original baseline for local edits.
  const draft = flagDraft(c);
  if (draft) {
    const next = {...draft, expected:{...draft.expected}, superseded:{...draft.superseded}};
    for (const key of ["reason", "notes"]) {
      // Returning to the original value while our PUT is in flight is an
      // edit too. Advance its baseline without adopting the outgoing value.
      if (Object.hasOwn(submitted, key)) {
        // A receipt can confirm our write but return a newer correction.
        // The displayed draft then matches our baseline, but is still an
        // explicit edit relative to the server. Keep it through rating saves.
        next.expected[key] = submitted[key];
        next.superseded[key] = submitted[key] !== saved[key];
      } else if (!next.superseded[key] && draft[key] === draft.expected[key]) {
        next[key] = next.expected[key] = saved[key];
      }
    }
    reconcileFlagDraft(c, next, saved);
  }
  // Drafts contain only the editable fields. Keep the saved status so the
  // form can refresh the untouched field while preserving the local edit.
  updateFlagFields(c, {...saved, ...flagDraft(c)});
}
const emptyReview = () => ({status:"Unreviewed", reason:"", notes:""});
let reviewView;
function reviewReady(c) {
  return reviewView?.case === c && reviewView.context && !reviewView.error && !metricViewMismatch(c) &&
    [...reviewView.panes.values()].some(isReady => isReady(reviewView.context.required_role));
}
function syncReviewReadiness() {
  const ready = item && reviewReady(item);
  const changed = metricViewMismatch(item);
  const contextError = reviewView?.case === item && reviewView?.error;
  const pass = $("pass-review");
  if (pass) pass.disabled = !ready;
  const flag = $("flag-review");
  if (flag) flag.disabled = changed || Boolean(contextError);
  const reload = $("reload-review-case");
  if (reload) reload.hidden = !contextError;
  for (const control of $("flag-settings").querySelectorAll('[data-view-action="save"], [data-save-details]'))
    control.disabled = changed || Boolean(contextError);
  for (const select of $("rating-settings").querySelectorAll("select")) select.disabled = !ready;
  const notice = $("review-readiness");
  if (notice) {
    notice.hidden = Boolean(ready);
    notice.textContent = contextError || (changed ? "Reload the changed scan before reviewing it." :
      "Display the required review image to pass or score this case.");
  }
}
function reloadReviewCase(c) {
  if (item !== c) return;
  geom = null;
  void showView(new Map(), true);
}
function scanChanged(view, message = "The scan inputs changed. Reload this case to review the current images.") {
  if (reviewView !== view) return;
  view.error = message;
  syncReviewReadiness();
  if (task.scope !== "case") {
    $("view-notice").replaceChildren(el("span", message), button("Reload scan", () => reloadReviewCase(view.case)));
  }
}
function scanFetcher(geometry, c, view) {
  const assetRevisions = new Map(Object.entries(c.assets).map(([role, asset]) => [asset, geometry.asset_revisions[role]]));
  return async (url, options) => {
    const headers = new Headers(options?.headers);
    headers.set("X-VoxelQC-Review-Revision", geometry.review_revision);
    if (url.startsWith("/api/assets/")) {
      const revision = assetRevisions.get(url.split("/")[3]);
      if (!revision) throw new Error("This image does not belong to the loaded case.");
      headers.set("X-VoxelQC-Source-Revision", revision);
      headers.set("X-VoxelQC-Case", c.id);
    }
    try {
      return await fetchForWorkspace(url, {...options, headers, cache:"no-cache"});
    } catch (error) {
      if (error.status === 409 && !options?.signal?.aborted) scanChanged(view, error.message);
      throw error;
    }
  };
}
function queueParameters(c) {
  if (!reviewQueue?.has(c.id) || !caseAddress.has("queue_revision")) return;
  return {queue_revision:caseAddress.get("queue_revision"), queue_task:caseAddress.get("queue_task") || ""};
}
function reviewContextURL(c) {
  const queue = queueParameters(c);
  return "/api/review/" + c.id + "/context" + (queue ? "?" + new URLSearchParams(queue) : "");
}
function beginReviewView(c, signal, geometryLoaded) {
  const context = geometryLoaded && reviewView && reviewView.case === c && !reviewView.error ? reviewView.context : undefined;
  const view = {case:c, panes:new Map(), context};
  reviewView = view;
  syncReviewReadiness();
  if (!c || task.scope !== "case") return view;
  if (context) {
    c.reviewContextPending = Promise.resolve(context);
    return view;
  }
  const check = AbortSignal.any([signal, AbortSignal.timeout(reviewTimeout)]);
  c.reviewContextPending = json(reviewContextURL(c), {signal:check}).then(context => {
    if (reviewView !== view || signal.aborted) return;
    const current = c.reviewContext;
    // An old context response can arrive after a newer save, or vice versa.
    // Order them by their SQLite snapshot, independently of the scan revision.
    if (current?.revision === context.revision && current.generation > context.generation)
      context = current;
    view.context = context;
    c.reviewContext = context;
    latestReviewGeneration = Math.max(latestReviewGeneration, context.generation);
    if (!current || current.revision !== context.revision) {
      if (current) {
        // Keep drafts under the old input revision, never rebind a retry,
        // proposed decision or pending rating to a replacement scan.
        for (const key of reviewIntents.keys()) {
          if (key === c.id || key.startsWith(c.id + "-rating-")) {
            clearReviewIntent(key);
            removeReviewError(key);
          }
        }
      }
      c.previousDrafts = earlierDrafts(c);
      $("flag-settings").replaceChildren();
      updateSavedReview(c, context.record || emptyReview());
    } else if (!reviewIntents.has(c.id)) {
      const saved = context.record || emptyReview();
      if (JSON.stringify(model.reviews[c.id] ?? emptyReview()) !== JSON.stringify(saved)) {
        if (!flagDraft(c)) updateFlagFields(c, saved);
        updateSavedReview(c, saved);
      }
    }
    syncReviewReadiness();
    return context;
  }).catch(error => {
    if (reviewView === view && !signal.aborted) {
      view.error = error.status === 409 ? error.message : "Could not check the review inputs. Reload this case.";
      syncReviewReadiness();
    }
    return undefined;
  });
  return view;
}
function flagDraftPrefix(c) {
  // The same dataset and port can be reopened with another reviewer's --state.
  return `voxelqc.flagDraft:${model.workspace_key}:` + (c ? c.id + ":" : "");
}
function flagDraftKey(c) {
  return flagDraftPrefix(c) + c.reviewContext?.revision;
}
function flagDraft(c) {
  if (!c.reviewContext) return;
  return storedDraft(flagDraftKey(c));
}
function storedDraft(key) {
  if (!flagDrafts.has(key)) {
    try {
      const draft = JSON.parse(sessionStorage.getItem(key));
      if (typeof draft?.reason === "string" && typeof draft.notes === "string" && draft.expected)
        flagDrafts.set(key, draft);
    } catch { /* Drafts still work in memory when session storage is unavailable. */ }
  }
  return flagDrafts.get(key);
}
function restoreDraftLinks() {
  try {
    const prefix = flagDraftPrefix();
    for (const key of Object.keys(sessionStorage)) if (key.startsWith(prefix)) storedDraft(key);
  } catch { /* In-memory drafts are still available. */ }
  updateDraftLinks();
}
function updateDraftLinks() {
  const prefix = flagDraftPrefix();
  const ids = new Set();
  for (const [key, draft] of flagDrafts) if (draft) ids.add(key.slice(prefix.length).split(":")[0]);
  const links = $("draft-links");
  links.replaceChildren();
  links.hidden = !ids.size;
  updateUnsavedCount();
  if (!ids.size) return;
  for (const t of model.tasks) {
    for (const c of t.cases) {
      if (!ids.has(c.id)) continue;
      const title = `Open draft · ${identity(c)} (${t.name})`;
      if (reviewQueue && !reviewQueue.has(c.id)) {
        // Never insert an unrelated case into a fixed Group QC selection.
        const query = new URLSearchParams({case:c.id, workspace_key:model.workspace_key});
        if (model.workspace_instance) query.set("workspace_instance", model.workspace_instance);
        links.append(el("a", title + " outside this queue", {href:"/?" + query}));
      } else links.append(button(title, () => openDraft(t, c)));
      ids.delete(c.id);
    }
  }
  if (ids.size) links.append(el("small", "Some drafts belong to cases no longer in this workspace."));
}
async function openDraft(t, c) {
  if (!reviewQueue) {
    $("query").value = $("filter").value = "";
    if (!pipelineAlerts(c).length) pipelineQueue = false;
  }
  rememberCase(c);
  switchTask(t.name, c);
  if (narrowLayout.matches) setSidebar(false);
  // A replacement scan must only expose an older draft for copying.
  const context = await c.reviewContextPending;
  if (item !== c || !context || reviewView?.context !== context) return;
  const panels = [...$("reviewbar").querySelectorAll("[data-previous-draft]")];
  if (flagDraft(c) && status(c) === "Flagged") panels.unshift($("flag-settings").firstElementChild);
  for (const panel of panels) panel.open = true;
  panels[0]?.firstElementChild.focus();
}
function earlierDrafts(c) {
  const prefix = flagDraftPrefix(c);
  const keys = new Set(flagDrafts.keys());
  try {
    for (const key of Object.keys(sessionStorage)) if (key.startsWith(prefix)) keys.add(key);
  } catch { /* In-memory drafts are still readable. */ }
  return [...keys].filter(key => key.startsWith(prefix) && key !== flagDraftKey(c)).map(storedDraft).filter(Boolean);
}
function setFlagDraft(c, draft) {
  const key = flagDraftKey(c);
  const changed = Boolean(flagDrafts.get(key)) !== Boolean(draft);
  flagDrafts.set(key, draft);
  try {
    if (draft) sessionStorage.setItem(key, JSON.stringify(draft));
    else sessionStorage.removeItem(key);
  } catch { /* Keep the latest edit in memory. */ }
  if (changed) updateDraftLinks();
  if (item === c) {
    const indicator = $("flag-settings").querySelector("[data-flag-draft]");
    if (indicator) indicator.hidden = !draft;
  }
}
function sameFlagDetails(a, b) {
  return a?.reason === (b?.reason ?? "") && a?.notes === (b?.notes ?? "");
}
function reconcileFlagDraft(c, draft, saved) {
  const pending = reviewIntents.get(c.id);
  // A correction can match the old baseline while an interrupted save can
  // still commit. Remember the edited field across reloads. An independent
  // rating response confirms neither delivery nor cancellation of that save.
  const superseded = {...draft.superseded};
  let differs = false;
  if (pending) for (const key of ["reason", "notes"]) {
    if (Object.hasOwn(pending, key) && draft[key] !== pending[key]) {
      superseded[key] = true;
      differs = true;
    }
  }
  setFlagDraft(c, !differs && sameFlagDetails(draft, saved) ? null : {...draft, superseded});
}
function reviewAction(record, taskName) {
  if (!record.ratings) return record.status;
  const [id] = Object.keys(record.ratings);
  const criterion = model.tasks.find(t => t.name === taskName).options.ratings.find(r => r.id === id);
  return `${criterion.name} · ${ratingLabel(record.ratings[id], criterion.choices)}`;
}
function placeReviewError(key, error) {
  // Retrying removes an error while its request is in flight. Insert a
  // subsequent failure in the original intent order, even across tasks.
  const keys = [...reviewIntents.keys()];
  const next = keys.slice(keys.indexOf(key) + 1).map(id => $("review-error-" + id)).find(Boolean);
  $("review-errors").insertBefore(error, next ?? null);
}
function showPendingReview(c, record, taskName) {
  const id = "pending-review-" + intentKey(c, record);
  const pending = $(id) || el("div", null, {id});
  pending.replaceChildren(el("span", `Pending · ${reviewAction(record, taskName)} · ${identity(c)} (${taskName})`));
  if (record.evidence) pending.append(el("span", " · View awaiting confirmation"));
  if (record.reason) pending.append(el("span", " · " + record.reason));
  if (record.notes) pending.append(el("p", record.notes));
  if (!pending.isConnected) $("review-pending").append(pending);
}
function describeEvidenceChanges(section, value, other, fields = []) {
  // Compare nested settings by field, ignoring JSON object order. Keep the
  // actual values so close but distinct crosshair or camera positions remain
  // distinguishable even when their short frame labels match.
  if (value === other) return;
  const object = v => v && typeof v === "object" && !Array.isArray(v);
  if (object(value) && object(other)) {
    for (const key of new Set([...Object.keys(value), ...Object.keys(other)]))
      describeEvidenceChanges(section, own(value, key), own(other, key), [...fields, key]);
    return;
  }
  if (JSON.stringify(value) === JSON.stringify(other)) return;
  const position = fields[0] === "positions";
  const label = fields.map((field, index) =>
    position && !index ? "Position (mm)" : field.replaceAll("_", " ")).join(" · ");
  const detail = position && Array.isArray(value) ? value.join(", ") : JSON.stringify(value) ?? "Not set";
  section.append(el("dd", label + " · " + detail));
}
function showReviewConflict(c, taskName, record, expected, current) {
  if (item === c && record.evidence) review();
  // The conflict comparison below shows the full proposal alongside the saved record.
  const key = intentKey(c, record);
  $("pending-review-" + key)?.remove();
  const reviewTask = model.tasks.find(entry => entry.name === taskName);
  const proposed = { ...current, ...record };
  const changedRatings = Object.keys(record.ratings ?? {});
  if (changedRatings.length) proposed.ratings = {...current.ratings, ...record.ratings};
  function describe(title, r, other) {
    const section = el("div");
    section.append(el("dt", title), el("dd", r.status));
    if (r.status === "Flagged" || r.reason || r.notes) {
      const notes = el("dd", r.notes || "No notes");
      notes.style.whiteSpace = "pre-wrap";
      section.append(el("dd", r.reason || "No reason selected"), notes);
    }
    if (r.evidence) section.append(el("dd", evidenceLabel(r.evidence, reviewTask)));
    else if (other.evidence) section.append(el("dd", "No saved view"));
    if (r.evidence && other.evidence) describeEvidenceChanges(section, r.evidence, other.evidence);
    for (const id of changedRatings) {
      const criterion = reviewTask.options.ratings.find(criterion => criterion.id === id);
      section.append(el("dd", `${criterion.name} · ${ratingLabel(r.ratings?.[id], criterion.choices)}`));
    }
    return section;
  }
  const error = el("div", null, {id: "review-error-" + key, class: "panel"});
  const draftWasSubmitted = () => (Object.hasOwn(record, "reason") || Object.hasOwn(record, "notes")) &&
    sameFlagDetails(flagDraft(c), {...expected, ...record});
  const comparison = el("dl", null, {class: "metadata"});
  comparison.append(describe("Saved review", current, proposed), describe("Proposed review", proposed, current));
  error.append(
    el("strong", `Review changed for ${identity(c)} (${taskName}).`),
    comparison,
    button("Use saved review", () => {
      // A revisit, save or second conflict can supply a newer snapshot
      // while this proposal is pending. Only the proposal keeps its original
      // comparison for optimistic concurrency.
      const latest = c.reviewContext.record ?? emptyReview();
      clearReviewIntent(key);
      const draft = flagDraft(c);
      if (!record.ratings && draft) {
        // Reject each submitted field independently. Editing a reason during
        // the conflict must not keep the rejected note (or vice versa).
        // A retained edit was compared with the record in the dialog.
        // A later refresh only advances fields the reviewer did not edit.
        const next = {...draft, expected:{...current}, superseded:{...draft.superseded}};
        for (const field of ["reason", "notes"]) {
          const submitted = Object.hasOwn(record, field);
          const untouched = !draft.superseded?.[field] && draft[field] === draft.expected[field];
          if (submitted ? draft[field] === record[field] : untouched) {
            // The accepted value and its baseline must come from the
            // same snapshot. An unrelated edit keeps its original baseline.
            next[field] = next.expected[field] = latest[field];
            delete next.superseded[field];
          }
        }
        setFlagDraft(c, sameFlagDetails(next, latest) ? null : next);
      }
      mergeSavedFlag(c, latest, {});
      updateSavedReview(c, latest);
      removeReviewError(key);
    }),
    button("Save proposed review", () => {
      if (draftWasSubmitted())
        setFlagDraft(c, {reason:proposed.reason, notes:proposed.notes, expected:current});
      updateFlagFields(c, proposed, {...expected, ...record});
      save(c, record, taskName, current);
    }),
  );
  placeReviewError(key, error);
}
function confirmedRecord(c, record, generation) {
  const context = c.reviewContext;
  if (generation != null && Number(generation) < context.generation) return context.record ?? emptyReview();
  if (generation != null) {
    context.generation = Number(generation);
    latestReviewGeneration = Math.max(latestReviewGeneration, context.generation);
  }
  context.record = record;
  return record;
}
async function settleReview(c, delivery, signal) {
  const saved = await json("/api/review/" + c.id + "/dismiss", {
    method:"POST", headers:{"Content-Type":"application/json"}, body:delivery.body, signal,
  });
  if (saved.revision !== delivery.revision || typeof saved.committed !== "boolean")
    throw new Error("Unexpected review confirmation.");
  return saved;
}
async function persist(c, record, taskName, expected, contextPromise, operationId) {
  const key = intentKey(c, record);
  const errorId = "review-error-" + key;
  if (reviewIntents.get(key) !== record) return;
  const deadline = AbortSignal.timeout(reviewTimeout);
  let context, body;
  try {
    context = await contextPromise;
    if (!context) throw new Error("Reopen the case to check the current review inputs.");
    if (context.revision !== c.reviewContext?.revision || reviewIntents.get(key) !== record) return;
    const earlier = unconfirmedSaves.get(key);
    if (earlier && earlier.operationId !== operationId) {
      // Even a no-op correction (e.g. back to Unscored) must exclude a
      // delayed write. Keep the original comparison for peer conflicts.
      const saved = await settleReview(c, earlier, deadline);
      if (context.revision !== c.reviewContext?.revision || reviewIntents.get(key) !== record) return;
      confirmedRecord(c, saved.record, saved.generation);
      unconfirmedSaves.delete(key);
    }
    activeReviewSave = {key, record, expected, revision:context.revision};
    body = JSON.stringify({...record, expected, ...queueParameters(c), review_revision:context.revision, operation_id:operationId});
    const response = await fetchForWorkspace("/api/review/" + c.id, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body,
      signal: deadline,
    });
    const returned = await response.json();
    if (context.revision !== c.reviewContext?.revision) return;
    unconfirmedSaves.delete(key);
    const result = confirmedRecord(c, returned, response.headers.get("X-VoxelQC-Review-Generation"));
    // A retry can return a newer review. Only advance a follow-up edit by
    // the changes this request submitted, never by another reviewer's work.
    const {review_frame, ...changes} = record;
    activeReviewSave.confirmed = record.ratings
      ? {...expected, ratings:{...expected.ratings, ...record.ratings}}
      : {...expected, ...changes};
    if (reviewIntents.get(key) === record) clearReviewIntent(key);
    mergeSavedFlag(c, result, record);
    updateSavedReview(c, result);
    removeReviewError(key);
  } catch (e) {
    if (body && (!e.status || e.status >= 500) && context.revision === c.reviewContext?.revision)
      unconfirmedSaves.set(key, {operationId, body, record, revision:context.revision});
    if (reviewIntents.get(key) !== record) return;
    if (e.status === 409 && e.body?.current) {
      showReviewConflict(c, taskName, record, expected, confirmedRecord(c, e.body.current, e.body.generation));
      return;
    }
    const error = $(errorId) || el("div", null, {id:errorId, class:"toolbar"});
    const missingContext = !context;
    const unconfirmed = !missingContext && !e.status;
    const message = deadline.aborted ? "The server did not confirm the review in time." :
      unconfirmed ? "The viewer lost contact before it could confirm the save." : e.message;
    const staleFigure = e.status === 422 && e.message === "The displayed supporting figure changed or is unavailable";
    const staleTimeline = e.status === 422 && e.message === "The displayed timeline changed or is unavailable";
    const staleEvidence = staleFigure || staleTimeline;
    const staleInputs = e.status === 409 && /review inputs changed/i.test(e.message);
    if (staleInputs && item === c && task.name === taskName) scanChanged(reviewView, e.message);
    let timelineReloaded = false;
    const action = `${reviewAction(record, taskName)} for ${identity(c)} (${taskName})`;
    const feedback = el("span", unconfirmed ? `${action}. ${message}` : `Could not save ${action}. ${message}`,
      {id:errorId + "-target"});
    const guidance = el("span", staleInputs ? "The attempted review was not saved. Reopen the case and review the current scan." :
      staleTimeline ? "Reload the timeline, inspect it, then save the current view." :
      staleFigure ? "Reopen or close the supporting figure, then save the current view." :
      missingContext ? "Reload the case, review the scan, then retry saving." :
      unconfirmed ? "Retry save when the connection returns. Check the terminal for session status. " +
        "If you need to relaunch, copy pending notes before closing this tab. " +
        "Only reviews that reached the server can be restored." : "",
      {role:"status"});
    guidance.hidden = !guidance.textContent;
    const retry = button(staleInputs ? "Review current scan" : staleEvidence ? "Save current view" : "Retry save", () => {
      if (reviewIntents.get(key) !== record) return;
      if (staleInputs) {
        if (item !== c || task.name !== taskName) {
          guidance.textContent = "Return to this case to review the current scan.";
          return;
        }
        clearReviewIntent(key);
        removeReviewError(key);
        reloadReviewCase(c);
        return;
      }
      if (missingContext) {
        if (item !== c || task.name !== taskName) {
          guidance.textContent = "Return to this case to review its current scan.";
          return;
        }
        if (!reviewView?.context || reviewView.error) {
          reloadReviewCase(c);
          return;
        }
        const sources = record.evidence?.sources;
        if (sources && !geom) {
          guidance.textContent = "Wait for the scan to finish loading before retrying.";
          return;
        }
        if (sources && Object.entries(sources).some(([role, revision]) =>
          evidenceRevision(geom, role, record.evidence.mode) !== revision)) {
          guidance.textContent = "The original displayed inputs changed. Dismiss this attempt and review the current scan.";
          return;
        }
        save(c, record, taskName, expected, c.reviewContextPending);
        return;
      }
      if (!staleEvidence) {
        save(c, record, taskName, expected, contextPromise, operationId);
        return;
      }
      if (item !== c || task.name !== taskName) {
        guidance.textContent = "Return to this case to review and save its current view.";
        return;
      }
      const figure = supportingFigures.capture();
      const previous = record.evidence.supporting_figure;
      if (staleFigure && $("supporting-figures").querySelector("details[open]") &&
          (!figure || (figure.id === previous.id && figure.revision === previous.revision))) {
        guidance.textContent = "Reopen the supporting figure to load its current version, or close it.";
        return;
      }
      if (staleTimeline) {
        const timelines = volumes.flatMap(volume => [...(volume.timelines ?? new Map()).entries()]);
        const involved = timelines.filter(([role]) => Object.hasOwn(record.evidence.timeline_revisions, role));
        if (!timelineReloaded && involved.some(([role, timeline]) => timeline.revision() === record.evidence.timeline_revisions[role])) {
          timelineReloaded = true;
          for (const [, timeline] of involved) timeline.reload();
          guidance.textContent = "Inspect the reloaded timeline, then save the current view.";
          return;
        }
        if (involved.some(([, timeline]) => timeline.node.open && (timeline.loading() || !timeline.revision()))) {
          guidance.textContent = "Wait for the timeline, or close an unavailable timeline before saving.";
          return;
        }
      }
      for (const stop of stopFramePlayback) stop();
      const evidence = captureEvidence();
      if (!evidence) {
        guidance.textContent = "Wait for the scan to finish loading before saving the current view.";
        return;
      }
      save(c, {...record, evidence}, taskName, expected);
    });
    retry.dataset.reviewRetry = "";
    error.replaceChildren(
      feedback, guidance, retry,
      button("Dismiss", async event => {
        if (reviewIntents.get(key) !== record) return;
        // Settle the exact pending change. A plain read can overtake a
        // delayed PUT, and a new edit can supersede this one while we wait.
        const delivery = unconfirmedSaves.get(key);
        let committed = false;
        if (delivery) {
          const dismiss = event.currentTarget;
          retry.disabled = dismiss.disabled = true;
          guidance.hidden = false;
          guidance.textContent = "Checking the saved review…";
          try {
            const saved = await settleReview(c, delivery, AbortSignal.timeout(reviewTimeout));
            if (reviewIntents.get(key) !== record || delivery.revision !== c.reviewContext?.revision) return;
            confirmedRecord(c, saved.record, saved.generation);
            committed = saved.committed;
          } catch (failure) {
            if (reviewIntents.get(key) !== record) return;
            if (failure.status === 409 && reviewView?.case === c) scanChanged(reviewView, failure.message);
            guidance.textContent = failure.status === 409 ? failure.message :
              "Could not verify the saved review. Try again after reconnecting.";
            return;
          } finally {
            retry.disabled = dismiss.disabled = false;
          }
        }
        clearReviewIntent(key);
        removeReviewError(key);
        if (c.reviewContext) {
          // A revisit can refresh the record while the failed decision keeps
          // the form open. Reconcile its untouched fields with that record.
          const latest = c.reviewContext.record ?? emptyReview();
          mergeSavedFlag(c, latest, committed ? delivery.record : {});
          updateSavedReview(c, latest);
        } else if (item === c) review();
      }),
    );
    for (const control of error.querySelectorAll("button"))
      control.setAttribute("aria-describedby", feedback.id);
    placeReviewError(key, error);
  } finally {
    activeReviewSave = undefined;
  }
}
function clearReviewIntent(key) {
  unconfirmedSaves.delete(key);
  reviewIntents.delete(key);
  reviewBaselines.delete(key);
  $("pending-review-" + key)?.remove();
  if (!reviewIntents.size) $("group-navigation-status").textContent = "";
  updateUnsavedCount();
}
function pendingSave(c, key, expected) {
  const active = activeReviewSave;
  if (active?.key !== key || active.revision !== c.reviewContext?.revision || !reviewIntents.has(key)) return;
  if (expected && (expected.status !== active.expected.status || !sameFlagDetails(expected, active.expected))) return;
  return active;
}
function save(c, record, taskName = task.name, expected, contextPromise = c.reviewContextPending, operationId = crypto.randomUUID()) {
  const key = intentKey(c, record);
  const queued = reviewIntents.get(key);
  // Keep the click-time baseline even when superseding an unsent edit. Only
  // an actual write to this same control can advance it while we wait.
  // Refreshing the case (or saving a different criterion) can update the
  // model behind a pending control. Its visible edit still belongs to the
  // original comparison, including after a lost request or response.
  expected ??= reviewBaselines.get(key) ?? model.reviews[c.id] ?? emptyReview();
  const previous = pendingSave(c, key, expected);
  if (queued?.status === "Flagged" && record.status === "Flagged" &&
      Object.hasOwn(queued, "evidence") && !Object.hasOwn(record, "evidence") && !$("review-error-" + c.id))
    record = {...record, evidence:queued.evidence};
  if (c === item && task.kind === "mri" && (record.status === "Passed" || record.ratings) && !record.review_frame)
    record = {...record, review_frame:(volumeFrames.get(c.reviewContext?.required_role) ?? 0) + 1};
  reviewIntents.set(key, record);
  reviewBaselines.set(key, expected);
  showPendingReview(c, record, taskName);
  updateUnsavedCount();
  removeReviewError(key);
  saving = saving.then(() => {
    if (reviewIntents.get(key) !== record) return;
    const baseline = previous?.confirmed ?? expected;
    reviewBaselines.set(key, baseline);
    return persist(c, record, taskName, baseline, contextPromise, operationId);
  });
}
async function waitForReviewQueue() {
  // A new decision can be queued while the earlier one is still saving.
  let queued;
  do {
    queued = saving;
    await queued;
  } while (queued !== saving);
}
async function openGroupQC(event) {
  // Opening another tab leaves the review queue on this page intact.
  if (event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || !reviewIntents.size)
    return;
  event.preventDefault();
  const link = event.currentTarget;
  if (link.getAttribute("aria-busy") === "true") return;
  const message = $("group-navigation-status");
  link.setAttribute("aria-busy", "true");
  message.textContent = "Saving reviews before opening Group QC…";
  try {
    await waitForReviewQueue();
    if (reviewIntents.size) {
      message.textContent = "Resolve unsaved reviews before opening Group QC.";
      $("review-errors").querySelector("button")?.focus();
      return;
    }
    if (!link.hidden) location.assign(link.href);
  } finally {
    link.removeAttribute("aria-busy");
  }
}
async function editWorkspace() {
  const control = $("edit-workspace");
  const message = $("edit-workspace-status");
  control.disabled = true;
  message.textContent = reviewIntents.size ? "Saving reviews…" : "";
  try {
    await waitForReviewQueue();
    if (reviewIntents.size) {
      message.textContent = "Resolve unsaved reviews before editing the workspace.";
      return;
    }
    const params = new URLSearchParams();
    if (item) {
      params.set("case", item.id);
      const previous = new URL(caseHistory.pending || location.href, location.origin);
      previous.searchParams.set("case", item.id);
      previous.searchParams.set("workspace_key", model.workspace_key);
      const returnPath = previous.pathname + previous.search;
      caseHistory.replace(returnPath, true);
      params.set("return", returnPath);
    }
    location.assign("/workspace/edit?" + params);
  } finally {
    control.disabled = false;
  }
}
function toggleReviewStatus(c, selected) {
  const intended = reviewIntents.get(c.id);
  const failed = intended && $("review-error-" + c.id);
  const active = (failed ? undefined : intended?.status) ?? status(c);
  const next = active === selected ? "Unreviewed" : selected;
  if (next === "Flagged") for (const stop of stopFramePlayback) stop();
  if (failed && intended.status === next) {
    const retry = failed.querySelector("[data-review-retry]");
    if (retry) retry.click();
    else save(c, intended);
  }
  else {
    const record = { ...(failed ? {} : intended), status:next };
    if (next !== "Flagged") delete record.evidence;
    if (next === "Flagged") {
      const evidence = captureEvidence();
      if (evidence) record.evidence = evidence;
    }
    save(c, record);
  }
}

// A later 4D frame can still be using the first finite frame's intensity window.
function* displayedWindows() {
  for (const volume of volumes) {
    for (const [index, id] of paneLayers(volume.role).entries()) {
      const {low, high, signed} = volume.displayWindow(index);
      if (!signed && Number.isFinite(low) && Number.isFinite(high) && low < high)
        yield [id, {low, high}];
    }
  }
}

function legacyWindows() {
  const settings = {};
  for (const [role, {low, high}] of displayedWindows()) {
    const prefix = role === "underlay" ? "underlay_" : "";
    settings[prefix + "vmin"] = low;
    settings[prefix + "vmax"] = high;
  }
  return settings;
}

function namedSnapshot(useDisplayedWindows = false) {
  const visible = displayedLayers();
  const comparison = ["overlay", "side_by_side"].includes(display) ? namedView.comparison : null;
  const overlays = display === "combined" ? namedView.overlays : [];
  const {underlay, base} = namedView;
  const checked = task.images.map(image => image.id).filter(id => id !== underlay && layerChoices().overlays.has(id));
  const settings = Object.fromEntries(visible.filter(id => Object.hasOwn(layerSettings, id))
    .map(id => [id, layerSettings[id]]));
  if (useDisplayedWindows) {
    for (const [id, window] of displayedWindows())
      settings[id] = {...(Object.hasOwn(settings, id) ? settings[id] : {}), ...window};
  }
  return {underlay, checked, base:display === "grid" ? null : base, overlays, comparison,
    selected:selectedLayer(), settings};
}

function snapshotSettings() {
  return Object.fromEntries(Object.entries({...task.settings, ...viewChanges(display, changes)}).map(([key, value]) =>
    [key, Array.isArray(value) ? value.join(" ") : value]));
}

function captureEvidence() {
  const supportingFigure = supportingFigures.capture();
  const supporting = supportingFigure ? {supporting_figure:supportingFigure} : {};
  if (mosaicEvidence) {
    const centers = {};
    rememberImageOffsets(centers);
    const offsets = Object.fromEntries(Object.keys(mosaicEvidence.offsets).map(role => [role, imageOffsets.get(role)]));
    return {...mosaicEvidence, ...supporting, zoom, centers, offsets,
      ...(usesNamedLayers() ? {layers:namedSnapshot()} : {})};
  }
  if (!geom || mode !== "interactive" || !volumes.length) return;
  const panes = displayedPanes();
  if (panes.length !== volumes.length || panes.some(role => !volumes.some(volume => volume.role === role))) return;
  const positions = Object.fromEntries(volumes.map(volume => {
    const nv = volume.viewer;
    return [volume.role, Array.from(nv.frac2mm(nv.scene.crosshairPos)).slice(0, 3)];
  }));
  if (Object.values(positions).some(point => !point.every(Number.isFinite))) return;
  const mask = display === "combined" && Boolean(maskOn && item.assets.mask && maskApplies(true));
  const roles = panes.flatMap(pane => paneLayers(pane));
  const appearance = Object.fromEntries(volumes.flatMap(volume => {
    const state = volume.comparison?.capture();
    return state ? [[volume.role, state]] : [];
  }));
  if (mask || Object.values(appearance).includes("mask-outline")) roles.push("mask");
  const cameras = Object.fromEntries(volumes.map(volume => [volume.role, volume.camera()]));
  const timelineRevisions = Object.fromEntries(volumes.flatMap(volume => [...(volume.timelines ?? new Map())]
    .flatMap(([role, timeline]) => timeline.revision() ? [[role, timeline.revision()]] : [])));
  const named = usesNamedLayers();
  const settings = named ? snapshotSettings() : {...viewChanges(display, changes), ...legacyWindows()};
  return {display, positions, zoom, cameras, mask, settings,
    ...supporting,
    ...resamplingEvidence(),
    ...(Object.keys(timelineRevisions).length ? {timeline_revisions:timelineRevisions} : {}),
    ...(pagedInteractiveGrid() ? {grid_page:gridPage} : {}),
    frames:Object.assign({}, ...volumes.map(volume => volume.frameSettings())),
    ...(named ? {layers:namedSnapshot(true)} : {}),
    ...(Object.keys(appearance).length ? {appearance} : {}),
    sources:Object.fromEntries(roles.map(role => [role, evidenceRevision(geom, role)]))};
}

function evidenceRevision(geometry, role, mode) {
  if (role === "output" && !usesNamedLayers()) return geometry.output_revision;
  const header = geometry.headers[role];
  return mode === "mosaic" ? header?.source_revision : header?.interactive_revision ?? header?.source_revision;
}

function mosaicBookmark(panes, elements, columns) {
  const roles = panes.flatMap(pane => paneLayers(pane)).filter(role => Object.hasOwn(geom.headers, role));
  const prepared = elements.filter(frame => frame.hasAttribute("data-prepared-mosaic")).map(frame => frame.dataset.role);
  const sources = [...roles];
  if (prepared.length) sources.push("output");
  if (maskOn && maskApplies(false)) sources.push("mask");
  const named = usesNamedLayers();
  return {mode:"mosaic", display, columns:columns ?? 0, frames:mosaicFrames(roles), mask:maskOn && maskApplies(false),
    ...resamplingEvidence(),
    settings:snapshotSettings(), prepared, ...(named ? {layers:namedSnapshot()} : {}),
    offsets:Object.fromEntries(panes.map(role => [role, {x:0,y:0}])),
    sources:Object.fromEntries(sources.map(role => [role, evidenceRevision(geom, role, "mosaic")]))};
}

function evidenceLabel(evidence, context = task) {
  const order = evidence.layers
    ? [evidence.layers.underlay, ...(evidence.layers.checked ?? evidence.layers.overlays), evidence.layers.comparison]
    : ["underlay", "overlay"];
  const frames = [...new Set(order)].filter(role => Object.hasOwn(evidence.frames, role))
    .map(role => `${layerLabel(role, context)} frame ${evidence.frames[role]}`);
  return (evidence.mode === "mosaic" ? "Saved Mosaic · " : "Saved view · ") + (frames.join(" · ") || label(context, evidence.display));
}

let latestEvidenceRequest;
async function openEvidence(c, evidence, output) {
  const request = {view:pending};
  latestEvidenceRequest = request;
  const isCurrent = () => latestEvidenceRequest === request && item === c &&
    pending === request.view && !request.view?.signal.aborted;
  output.textContent = "Opening saved view…";
  try {
    const fresh = await json("/api/geometry/" + c.id + (evidence.timeline_revisions ? "?timeline_revisions=1" : ""),
      {signal:request.view?.signal});
    if (!isCurrent()) return;
    const context = await json(reviewContextURL(c), {signal:request.view?.signal});
    if (!isCurrent()) return;
    const changedSources = Object.entries(evidence.sources).some(([role, revision]) =>
      evidenceRevision(fresh, role, evidence.mode) !== revision);
    if (context.revision !== c.reviewContext?.revision || context.revision !== fresh.review_revision) {
      reviewView.error = "The review inputs changed. Reload this case to review the current images.";
      syncReviewReadiness();
      if (changedSources) throw new Error("An image used by this saved view has changed or is unavailable.");
      throw new Error("This saved view belongs to an earlier version of the review inputs.");
    }
    if (JSON.stringify(context.record?.evidence) !== JSON.stringify(evidence)) {
      reviewView.error = "The saved review changed. Reload this case to see its current review.";
      syncReviewReadiness();
      throw new Error("This saved view has changed in another session.");
    }
    const traces = Object.entries(evidence.timeline_revisions ?? {}).filter(([role, revision]) =>
      fresh.timeline_revisions?.[role] !== revision).map(([role]) => layerLabel(role));
    const opened = "Saved view opened." + (traces.length ? ` Timeline changed or is unavailable · ${traces.join(", ")}.` : "");
    if (changedSources)
      throw new Error("An image used by this saved view has changed or is unavailable.");
    if (usesNamedLayers()) {
      if (!evidence.layers) throw new Error("This saved view uses a previous image configuration.");
      const {underlay, overlays, comparison, selected, settings} = evidence.layers;
      if (underlay !== null && !Object.hasOwn(fresh.headers, underlay))
        throw new Error("The saved layers can no longer be displayed together.");
      const ids = task.images.map(image => image.id);
      if ([underlay, ...overlays, comparison, selected].some(id => id != null && !ids.includes(id)) ||
          !same(overlays, ids.filter(id => overlays.includes(id))))
        throw new Error("The saved layers are no longer configured in the same order.");
      const choices = layerChoices();
      const storedChecks = evidence.layers.checked;
      if (storedChecks && !same(storedChecks, ids.filter(id => storedChecks.includes(id))))
        throw new Error("The saved layers are no longer configured in the same order.");
      const checked = new Set(storedChecks ?? choices.overlays);
      if (["combined", "underlay"].includes(evidence.display)) {
        const base = evidence.layers.base ?? underlay;
        // An earlier view may have checked layers that were restricted to
        // separate panes. Reopen only the layers actually recorded in its stack.
        for (const id of fresh.stackable[base] ?? []) checked.delete(id);
        for (const id of overlays) checked.add(id);
      }
      const next = {underlay, overlays:checked, comparison:comparison ?? choices.comparison, selected};
      // A fallback is evidence of what was visible here, not a new choice
      // for later cases. Keep the requested base if it resolves identically.
      if (choices.underlay && !Object.hasOwn(fresh.headers, choices.underlay) &&
          resolveNamedLayers(task.images, fresh, choices).underlay === underlay)
        next.underlay = choices.underlay;
      const effective = resolveNamedLayers(task.images, fresh, next);
      const panes = viewPanes(evidence.display, effective);
      const rendered = (evidence.grid_page === undefined ? panes : pagePanes(panes, evidence.grid_page))
        .flatMap(pane => paneLayers(pane, effective));
      if (rendered.length !== Object.keys(evidence.sources).length ||
          rendered.some(id => !Object.hasOwn(evidence.sources, id)) ||
          (evidence.display === "combined" && !same(overlays, effective.overlays)))
        throw new Error("The saved layers can no longer be displayed together.");
      taskLayers.set(task.name, next);
      layerSettings = {...settings};
      if (evidence.display === "grid")
        gridPage = evidence.grid_page ?? Math.max(0, Math.floor(effective.selected.indexOf(selected) / model.interactive_grid_page_size));
    }
    geom = fresh;
    mode = evidence.mode ?? "interactive";
    preferredDisplay = display = evidence.display;
    changes = mode === "mosaic" || evidence.layers ? {
      ...Object.fromEntries(Object.keys(task.settings).map(key => [key, ""])), ...evidence.settings,
    } : {...evidence.settings};
    maskOn = evidence.mask;
    zoom = evidence.zoom ?? 1;
    mosaicReplay = mode === "mosaic" ? {columns:evidence.columns, prepared:evidence.prepared} : undefined;
    imageOffsets.clear();
    for (const [role, offset] of Object.entries(evidence.offsets ?? {})) imageOffsets.set(role, offset);
    volumePositions.clear();
    savedGridPositions.clear();
    if (display === "grid" && mode === "interactive")
      for (const [role, position] of Object.entries(evidence.positions)) savedGridPositions.set(role, position);
    caseCameras.clear();
    for (const [role, camera] of Object.entries(evidence.cameras ?? {})) caseCameras.set(role, camera);
    volumeFrames.clear();
    volumeFrameWindows.clear();
    for (const [role, number] of Object.entries(evidence.frames)) volumeFrames.set(role, number - 1);
    let restoredView = false, restoredFigure;
    const announceOpened = () => {
      if (isCurrent() && restoredView && restoredFigure !== undefined)
        output.textContent = opened + (restoredFigure ? "" : " The saved supporting figure has changed or is unavailable.");
    };
    const recordFigure = result => {
      restoredFigure = result;
      announceOpened();
    };
    const figureReady = supportingFigures.restore(evidence.supporting_figure, recordFigure).then(recordFigure);
    const rendering = showView(new Map(), mode === "mosaic", false, evidence, () => {
      // This also runs when an initially failed scan pane is retried.
      restoredView = true;
      announceOpened();
    });
    request.view = pending;
    await Promise.all([rendering, figureReady]);
    if (isCurrent() && !restoredView) output.textContent = "Could not display the saved view.";
  } catch (error) {
    if (isCurrent()) output.textContent = error.message;
  } finally {
    if (latestEvidenceRequest === request && !isCurrent()) output.textContent = "";
  }
}

function flagEvidenceControls(c, record, container) {
  if (!container) return;
  const focused = container.contains(document.activeElement) ? document.activeElement.dataset.viewAction : null;
  const output = el("span", null, {role:"status", class:"feedback"});
  container.replaceChildren();
  if (record.evidence) {
    const openView = button("Open saved view", () => void openEvidence(c, record.evidence, output));
    openView.dataset.viewAction = "open";
    container.append(el("span", evidenceLabel(record.evidence)), openView);
  }
  if (task.kind === "mri") {
    const saveView = button(record.evidence ? "Replace saved view" : "Save current view", () => {
      for (const stop of stopFramePlayback) stop();
      const evidence = captureEvidence();
      if (!evidence) {
        output.textContent = "Wait for the scan to finish loading before saving the view.";
        return;
      }
      const queued = $("review-error-" + c.id) ? undefined : reviewIntents.get(c.id);
      save(c, {...queued, status:"Flagged", evidence});
    });
    saveView.dataset.viewAction = "save";
    container.append(saveView);
  }
  container.append(output);
  if (focused) container.querySelector(`[data-view-action="${focused}"]`)?.focus({preventScroll:true});
}
function review() {
  const bar = $("reviewbar"),
    flags = $("flag-settings");
  const c = item;
  // A decision can move the next scan into the current filter. Never
  // transfer keyboard activation (particularly a held Enter) to that scan.
  if (bar.dataset.case !== c?.id && bar.contains(document.activeElement))
    $("case-toolbar").focus({preventScroll:true});
  bar.dataset.case = c?.id ?? "";
  const focusedAction = bar.contains(document.activeElement) ? document.activeElement.textContent : null;
  const sameCase = flags.dataset.case === item?.id;
  const editing = flags.querySelector("textarea");
  const keepDetails = sameCase && editing && item && status(item) === "Flagged";
  const previousDetailsOpen = sameCase && !editing && flags.firstElementChild?.open;
  bar.replaceChildren();
  $("review-readiness")?.remove();
  if (!keepDetails) flags.replaceChildren();
  const criteria = c && task.scope === "case" ? task.options.ratings ?? [] : [];
  const ratings = Object.assign(Object.create(null), model.reviews[c?.id]?.ratings);
  for (const {id} of criteria) {
    const pending = reviewIntents.get(ratingKey(c, id));
    if (pending) ratings[id] = pending.ratings[id];
  }
  showRatings($("rating-settings"), c?.id, criteria, ratings, (id, choice) => save(c, {ratings:{[id]:choice}}));
  if (!c || task.scope !== "case") return;
  const s = status(c);
  const pass = button("Pass", () => toggleReviewStatus(c, "Passed"), s === "Passed");
  pass.id = "pass-review";
  pass.setAttribute("aria-describedby", "review-readiness");
  const flag = button("Flag", () => toggleReviewStatus(c, "Flagged"), s === "Flagged");
  flag.id = "flag-review";
  const reload = button("Reload case", () => reloadReviewCase(c));
  reload.id = "reload-review-case";
  reload.hidden = true;
  bar.append(
    el("strong", s),
    pass,
    flag,
  );
  bar.append(reload);
  // Put the notice below the flag controls so finishing a load cannot move
  // an action out from under a pointer between press and release.
  flags.after(el("small", "", {id:"review-readiness", class:"muted"}));
  if (c.reviewContext?.previous) {
    const archived = el("a", "Previous reviews", {
      href:reviewHistoryURL(),
      title:"Download reviews associated with an earlier or unknown version of the inputs",
    });
    bar.append(archived);
  }
  function readOnlyDraft(title, draft) {
    const text = el("p", [draft.reason, draft.notes].filter(Boolean).join("\n"));
    text.style.whiteSpace = "pre-wrap";
    const details = panel(title, text);
    details.dataset.previousDraft = "";
    bar.append(details);
  }
  for (const draft of c.previousDrafts ?? []) readOnlyDraft("Unsaved draft from a previous scan", draft);
  if (s !== "Flagged" && flagDraft(c)) readOnlyDraft("Unsaved flag draft", flagDraft(c));
  syncReviewReadiness();
  const pendingReview = reviewIntents.get(c.id);
  // Pending details remain editable, but Open saved view must always be
  // bound to a server-confirmed snapshot, including during reconciliation.
  const record = {...model.reviews[c.id], ...pendingReview, evidence:c.reviewContext?.record?.evidence};
  if (s === "Flagged" && task.kind === "mri" && !record.evidence)
    bar.append(el("span", "No saved view. Use Flag details to capture it.", {class:"muted", role:"status"}));
  if (focusedAction) {
    const buttons = [...bar.querySelectorAll("button")];
    (buttons.find(b => !b.disabled && b.textContent === focusedAction) || buttons.find(b => !b.disabled))
      ?.focus({preventScroll:true});
  }
  if (s !== "Flagged") {
    const saved = model.reviews[c.id];
    if (saved?.reason || saved?.notes) {
      const history = el("dl", null, {class:"metadata"});
      for (const [label, value] of [["Reason", saved.reason], ["Notes", saved.notes]]) {
        if (!value) continue;
        const field = el("div"), detail = el("dd", value);
        detail.style.whiteSpace = "pre-wrap";
        field.append(el("dt", label), detail);
        history.append(field);
      }
      const previous = panel("Previous flag details", history);
      previous.open = Boolean(previousDetailsOpen);
      flags.dataset.case = c.id;
      flags.append(previous);
    }
    return;
  }
  if (keepDetails) {
    flagEvidenceControls(c, record, flags.querySelector(".flag-evidence"));
    syncReviewReadiness();
    return;
  }
  if (!c.reviewContext) return;
  const reason = el("select", null, { "aria-label": "Flag reason" });
  const draft = flagDraft(c);
  const detailsValues = draft || record;
  const configured = task.options.flag_reasons;
  const reasons = Array.isArray(configured)
    ? configured
    : (configured || "Other").split(",").map((v) => v.trim());
  options(
    reason,
    [["", "Choose a reason"], ...reasons.map((v) => [v, v])],
    detailsValues.reason,
  );
  setFlagReason(reason, detailsValues.reason);
  const notes = el("textarea", null, {
    "aria-label": "Optional notes",
    "aria-describedby": "flag-note-limit",
    placeholder: "Optional notes",
  });
  notes.value = detailsValues.notes;
  const noteLimit = model.review_note_limit ?? 12000;
  const maxNotes = noteLimit.toLocaleString();
  const noteHint = el("small", null, {id:"flag-note-limit", class:"muted", role:"status"});
  function updateNoteLimit() {
    const tooLong = Array.from(notes.value).length > noteLimit;
    const message = tooLong ? "Shorten notes to " + maxNotes + " characters or fewer." : "";
    notes.setCustomValidity(message);
    noteHint.textContent = message || "Up to " + maxNotes + " characters.";
  }
  updateNoteLimit();
  const saveDetails = button("Save details", () => {
    updateNoteLimit();
    if (!notes.reportValidity()) return;
    const draft = flagDraft(c);
    const expected = draft?.expected ?? model.reviews[c.id];
    // A previous save may have reached the server even if its reply was
    // lost. Send explicit reversions so a conflict cannot look successful.
    const pending = pendingSave(c, c.id, expected)?.record ?? reviewIntents.get(c.id);
    const patch = {status:"Flagged"};
    for (const [key, input] of [["notes", notes], ["reason", reason]]) {
      if (input.value !== expected[key] || pending?.[key] !== undefined || draft?.superseded?.[key])
        patch[key] = input.value;
    }
    save(c, patch, task.name, expected);
  });
  saveDetails.dataset.saveDetails = "";
  const evidenceControls = el("div", null, {class:"flag-evidence"});
  flagEvidenceControls(c, record, evidenceControls);
  const details = panel(
    "Flag details (optional)",
    reason,
    notes,
    noteHint,
    saveDetails,
    evidenceControls,
  );
  const summary = details.firstElementChild;
  const indicator = el("small", "Unsaved draft", {"data-flag-draft":"", role:"status"});
  indicator.hidden = !draft;
  summary.replaceChildren(el("span", summary.textContent), indicator);
  details.oninput = () => {
    updateNoteLimit();
    const next = {reason:reason.value, notes:notes.value};
    const saved = model.reviews[c.id];
    const prior = flagDraft(c);
    const baseline = prior?.expected ?? saved ?? emptyReview();
    reconcileFlagDraft(c, {...next, expected:baseline, superseded:prior?.superseded}, saved);
  };
  flags.dataset.case = c.id;
  flags.append(details);
  syncReviewReadiness();
}
function disclosureOpen(node, initial = false) {
  if (node.firstElementChild) node.dataset.open = node.firstElementChild.open;
  return node.dataset.open === undefined ? initial : node.dataset.open === "true";
}
function visibleCaseFields(t) {
  const fields = caseFields.get(t.name);
  return t.generated_metric_revision ? fields : fields.filter(key => !t.generated_metric_columns?.includes(key));
}
function fieldLabel(key) {
  return fieldLabels.get(task.name)?.get(key) ?? key;
}
function viewerChoices(t) {
  const storageKey = "voxelqc.fields:" + JSON.stringify([model.workspace_key, t.name]);
  const available = new Set([...caseFields.get(t.name), ...(t.generated_metric_columns ?? [])]);
  let selected = new Set([...t.display_columns, ...(t.generated_metric_preferred ?? [])]);
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    if (Array.isArray(saved) && saved.every(key => typeof key === "string")) {
      const valid = saved.filter(key => available.has(key));
      if (valid.length || !saved.length) selected = new Set(valid);
    }
  } catch { /* Browser storage may be disabled. */ }
  return {selected, open:false, save() {
    try { localStorage.setItem(storageKey, JSON.stringify([...selected])); }
    catch { /* Keep changes in this tab. */ }
  }};
}
function metricViewMismatch(c) {
  if (!c || c !== item || !geom) return false;
  const metric = c.generatedMetricStatus;
  if (!metric) return false;
  if (c.reviewContext && metric.review_revision && metric.review_revision !== c.reviewContext.revision) return true;
  return Object.entries(metric.source_revisions ?? {}).some(([role, revision]) =>
    own(geom.headers, role) && geom.headers[role].source_revision !== revision);
}
function caseMetricValue(c, column) {
  if (task.generated_metric_columns?.includes(column) && metricViewMismatch(c)) return "";
  return own(c.meta, column);
}
function showCaseMetricStatus() {
  metadata();
  syncReviewReadiness();
  const column = $("sort").value;
  if (!item || !task.generated_metric_columns?.includes(column)) return;
  const row = $("cases").querySelector(`[data-case-id="${item.id}"]`);
  const badge = row?.querySelector(".metric");
  if (badge) {
    badge.textContent = caseMetricValue(item, column) || "—";
    row.setAttribute("aria-description", caseDescription(item));
  }
}

function applyGeneratedMetrics(t, fresh) {
  const columns = t.generated_metric_columns;
  const values = new Map((fresh?.cases ?? []).map(c => [c.id, c.meta]));
  for (const c of t.cases) {
    for (const column of columns) delete c.meta[column];
    const source = values.get(c.id);
    if (source) for (const column of columns) c.meta[column] = own(source, column);
  }
  t.generated_metric_revision = fresh?.generated_metric_revision;
  if (!fresh) return;
  const preferred = t.generated_metric_preferred.filter(column => !t.display_columns.includes(column));
  t.display_columns.push(...preferred);
}

let metricRefresh;
async function refreshCaseMetrics(c, t, signal) {
  if (!c || !t.generated_metric_columns?.length || signal.aborted) return;
  const checking = metricRefresh = {};
  const isCurrent = () => checking === metricRefresh && !signal.aborted && item === c && task === t;
  const previous = t.generated_metric_revision;
  c.generatedMetricStatus = {...c.generatedMetricStatus, state:"checking"};
  metadata();
  let result, fresh;
  try {
    result = await json("/api/metrics/case/" + c.id, {signal});
    if (!isCurrent()) return;
    if (result.state === "ready" && result.revision !== previous) {
      const workspace = await json("/api/workspace", {signal});
      fresh = workspace.tasks.find(entry => entry.name === t.name && entry.generated_metric_revision === result.revision);
      if (!fresh) result = {...result, state:"stale"};
    }
  } catch (error) {
    result = {...c.generatedMetricStatus, state:"unavailable", message:error.message};
  }
  if (!isCurrent()) return;
  c.generatedMetricStatus = result;
  if (result.state !== "ready" && previous) applyGeneratedMetrics(t, null);
  if (fresh) applyGeneratedMetrics(t, fresh);
  if (result.state === "ready") Object.assign(c.meta, result.values);
  if (t.generated_metric_revision !== previous) {
    const sort = $("sort").value;
    const fields = visibleCaseFields(t);
    options($("sort"), [["", "Subject ID"], ...fields.map(column => [column, fieldLabel(column)])], fields.includes(sort) ? sort : "");
    render(false);
  } else showCaseMetricStatus();
}

function metadata() {
  const node = $("metadata");
  const wasOpen = disclosureOpen(node, true);
  const previousChooser = node.querySelector(".column-choices")?.closest("details");
  if (previousChooser) columnChoices.get(node.dataset.task).open = previousChooser.open;
  node.replaceChildren();
  if (!item || task.scope === "cohort")
    return;
  const changed = metricViewMismatch(item);
  const fields = visibleCaseFields(task).filter(key => (!changed && item.generatedMetricStatus?.state === "ready") ||
    !task.generated_metric_columns?.includes(key));
  const generated = own(model.generated_metric_tables, task.name);
  const generatedLink = generated && el("a", "Generated QC metrics", {href:"/group?" + new URLSearchParams({
    task:generated, workspace_case:item.id, workspace_key:model.workspace_key
  })});
  if (generatedLink) generatedLink.onclick = openGroupQC;
  const metricStatus = item.generatedMetricStatus ?? {state:"checking"};
  const metricMessage = generated && ({
    checking:"Checking generated QC metrics…",
    stale:"Generated QC metrics are outdated. Recompute in Group QC.",
    running:"QC metric calculation is running.",
    cancelling:"QC metric calculation is being cancelled.",
    failed:"QC metric calculation failed.",
    cancelled:"QC metric calculation was cancelled.",
    unavailable:"Could not check generated QC metrics.",
  })[metricStatus.state];
  function addMetricLink(panel) {
    if (generatedLink) panel.append(generatedLink);
    if (metricMessage) panel.append(el("p", [metricMessage, metricStatus.message].filter(Boolean).join(" "),
      {class:"feedback", role:"status"}));
    if (changed) panel.append(el("p", "The displayed scan changed on disk. Reload it before continuing the review.",
      {class:"feedback", role:"status"}), button("Reload scan", () => {
      geom = null;
      void showView(new Map(), true);
    }));
  }
  if (!fields.length) {
    if (generatedLink) {
      const d = panel("QC information");
      addMetricLink(d);
      d.open = wasOpen;
      node.append(d);
    }
    return;
  }
  const choices = columnChoices.get(task.name) || viewerChoices(task);
  columnChoices.set(task.name, choices);
  const {selected} = choices;
  const table = el("dl", null, { class: "metadata" });
  const controls = el("div", null, { class: "column-choices" });
  const chooser = panel("Choose columns", controls);
  chooser.open = choices.open;
  node.dataset.task = task.name;
  function drawTable() {
    const visible = fields.filter((k) => selected.has(k));
    table.replaceChildren(...visible.map((k) => {
      const row = el("div");
      const detail = own(task.metadata_details, k);
      const caption = el("dt", fieldLabel(k));
      if (detail) caption.title = [detail.source, detail.description].filter(Boolean).join(" · ");
      row.append(caption, el("dd", own(item.meta, k) || "—"));
      return row;
    }));
    chooser.querySelector("summary").textContent = "Choose columns · " + visible.length + " of " + fields.length;
  }
  fields.forEach((key) => {
    const check = el("input", null, { type: "checkbox" });
    check.checked = selected.has(key);
    check.onchange = () => {
      if (check.checked) selected.add(key);
      else selected.delete(key);
      choices.save();
      drawTable();
    };
    const choice = el("label");
    choice.append(check, el("span", fieldLabel(key)));
    controls.append(choice);
  });
  drawTable();
  const d = panel("QC information", table, chooser);
  addMetricLink(d);
  d.open = wasOpen;
  node.append(d);
}
function showImageHeader(role, trigger) {
  const header = own(geom?.headers, role);
  if (!header) return;
  const dialog = el("dialog", null, {class:"image-header", "aria-labelledby":"image-header-title"});
  const title = el("h2", "Image header", {id:"image-header-title"});
  const filename = model.filenames[item.assets[role]];
  const facts = el("dl", null, {class:"header-facts"});
  for (const [name, value] of [
    ["Dimensions", header.shape.join(" × ") + " voxels"],
    ["Voxel spacing", header.voxel_spacing.map(formatNumber).join(" × ") +
      (header.unit === "mm" ? " mm" : " (unit unspecified)")],
    ["Orientation", header.axes], ["Stored data type", header.data_type],
    ...(header.frames > 1 ? [["Frames", header.frames],
      ["Frame interval", header.seconds_per_frame ? formatNumber(header.seconds_per_frame) + " s" : "Unspecified"]] : []),
  ]) {
    facts.append(el("dt", name), el("dd", value));
  }
  const transforms = panel("Spatial transform", el("dl", null, {class:"header-facts"}));
  transforms.lastElementChild.append(el("dt", "qform"), el("dd", header.qform_space),
    el("dt", "sform"), el("dd", header.sform_space));
  const matrix = el("pre", header.affine.map(row => row.map(value => Number(value.toPrecision(7))).join("  ")).join("\n"),
    {"aria-label":"Voxel-to-world affine matrix"});
  transforms.append(matrix);
  const close = button("Close", () => dialog.close());
  close.autofocus = true;
  dialog.append(title, el("p", filename, {class:"muted"}), facts);
  if (header.transforms_disagree) dialog.append(el("p", "The qform and sform describe different spatial transforms."));
  if (header.fallback_transform)
    dialog.append(el("p", "No coded spatial transform. The viewer uses a centered, image-relative coordinate system."));
  dialog.append(transforms, close);
  dialog.addEventListener("close", () => {
    dialog.remove();
    if (trigger.isConnected) trigger.focus({preventScroll:true});
  }, {once:true});
  document.body.append(dialog);
  dialog.showModal();
}
function assetInfo() {
  const node = $("asset-info");
  const open = disclosureOpen(node);
  node.replaceChildren();
  if (!item || !Object.keys(item.assets).length) return;
  const table = el("dl", null, { class: "metadata" });
  for (const [role, id] of Object.entries(item.assets)) {
    const row = el("div");
    row.append(el("dt", layerLabel(role)), el("dd", model.filenames[id]));
    const header = own(geom?.headers, role);
    if (header) {
      const facts = el("dd", header.shape.join(" × ") + " voxels · " + header.axes +
        (header.frames > 1 ? " · " + header.frames + " frames" : ""));
      const show = button("Show header", () => showImageHeader(role, show));
      show.setAttribute("aria-label", "Show header for " + layerLabel(role));
      const actions = el("dd");
      actions.append(show);
      row.append(facts, actions);
    }
    table.append(row);
  }
  const details = panel("Source images", table);
  details.open = Boolean(open);
  node.append(details);
}
function showPipelineAlerts() {
  const node = $("pipeline-alerts");
  const alerts = task.scope === "case" ? pipelineAlerts(item) : [];
  const open = disclosureOpen(node);
  node.replaceChildren();
  if (!alerts.length) return;
  const queue = button(pipelineQueue ? "Show all cases" : "Open pipeline flag queue", togglePipelineQueue);
  if (reviewQueue) queue.hidden = true;
  const details = panel("Pipeline flagged", queue);
  for (const alert of alerts) {
    const scope = inputIdentity([alert.subject, alert.session, alert.run], true);
    details.append(el("p", [scope, alert.reason, alert.note].filter(Boolean).join(" · ")));
  }
  details.open = Boolean(open);
  node.append(details);
}
function togglePipelineQueue() {
  pipelineQueue = !pipelineQueue;
  $("query").value = $("filter").value = "";
  applyFilter();
}
function showTaskSource() {
  const matches = $("input-matches");
  if (matches.dataset.task !== task.name) {
    matches.dataset.task = task.name;
    showInputMatches(matches, model.input_matches, task);
  }
  const coverage = own(model.review_coverage, task.name);
  const type = task.kind === "mri" ? "MRI" : "Figure";
  const purpose = task.scope === "case" ? type + " case review" : type + " inspection";
  $("source-task").textContent = `${task.name} · ${purpose}`;
  $("source-review-target").hidden = !coverage;
  $("source-review-coverage").hidden = !coverage;
  if (coverage) {
    $("source-review-roles").textContent = coverage.required_roles.map(role => layerLabel(role, task)).join(", ");
    $("source-review-count").textContent = `${coverage.discovered} of ${task.cases.length} discovered at startup`;
  }
}
function render(force) {
  const rows = ordered(),
    withoutCases = task.scope !== "case";
  const idx = rows.indexOf(item);
  // Earlier / More deliberately call sidebar() directly. Reordering or
  // filtering the rows should follow the active scan without reloading it.
  if (!withoutCases && idx >= 0) page = Math.floor(idx / 100);
  sidebar(rows);
  const active = $("cases").querySelector(".case.active");
  if (active?.getClientRects().length) revealCaseRow($("cases"), active);
  selectors();
  review();
  showPipelineAlerts();
  metadata();
  $("case-nav").hidden = withoutCases;
  $("identity").textContent =
    (rows.length && identity(item || { key: anchor || [] })) || task.name;
  $("identity").title = $("identity").textContent;
  $("position").textContent = idx < 0 ? "" : idx + 1 + " of " + rows.length + (reviewQueue ? " in review queue" :
    pipelineQueue ? " in pipeline flag queue" : "");
  const [prev, next] = neighbors(rows);
  const navFocus = document.activeElement;
  $("previous").disabled = !prev;
  $("next").disabled = !next;
  if (navFocus === $("previous") && !prev && next) $("next").focus({preventScroll:true});
  if (navFocus === $("next") && !next && prev) $("previous").focus({preventScroll:true});
  const key = task.name + "|" + (item?.id || identity({ key: anchor || [] }));
  if (force || key !== keyShown) {
    keyShown = key;
    showTaskSource();
    supportingFigures.show(task, item);
    void showView();
  }
}
function applyFilter() {
  page = 0;
  const rows = ordered();
  if (item && rows.includes(item)) return render(false);
  if (!rows.length) {
    releaseCaseViewport(false);
    item = undefined;
    resetCaseView();
    render(true);
    return;
  }
  // Two table observations can share every subject, visit and run field.
  selectCase(rows.find(c => c.id === anchorCaseId) ||
    rows.find(c => anchorRow && c.table_row === anchorRow) ||
    rows.find(c => anchor && same(c.key, anchor)) || rows[0]);
}
function defaultsForDisplay() {
  const roles = Object.keys(item.assets)
    .filter((k) => k.startsWith("figure_"))
    .sort((a, b) => +a.slice(7) - +b.slice(7));
  if (task.kind === "figure") return roles;
  const available = ["underlay", "overlay"].filter((k) => geom.headers[k]);
  if (available.length === 2) {
    if (geom.combined) available.push("combined");
    available.push("side_by_side");
  }
  if (!available.length && item.assets.output) available.push("underlay");
  return available;
}
function compareFigures(roles, selected, focused) {
  const pickers = el("div", null, {class:"figure-pickers"});
  for (const [i, title] of ["First figure", "Second figure"].entries()) {
    const other = selected[1-i];
    const pick = el("select", null, {id:"figure-pair-" + i});
    options(pick, roles.filter(r => r !== other).map(r => [r, label(task, r)]), selected[i]);
    pick.onchange = () => {
      figurePair = selected.map((role, index) => index === i ? pick.value : role);
      void showView();
    };
    const field = el("label", title);
    field.append(pick);
    pickers.append(field);
  }
  $("viewer").prepend(pickers);
  if (focused) $(focused)?.focus({preventScroll:true});
}
function enableImagePan(scroll) {
  let start;
  scroll.onpointerdown = event => {
    if (event.button === 0) scroll.focus({preventScroll:true});
    if (event.pointerType === "touch" || event.button !== 0 || zoom <= 1 ||
        (scroll.scrollWidth <= scroll.clientWidth && scroll.scrollHeight <= scroll.clientHeight)) return;
    event.preventDefault();
    start = {x:event.clientX, y:event.clientY, left:scroll.scrollLeft, top:scroll.scrollTop};
    scroll.setPointerCapture(event.pointerId);
  };
  scroll.onpointermove = event => {
    if (!start || !scroll.hasPointerCapture(event.pointerId)) return;
    scroll.scrollTo(start.left + start.x - event.clientX, start.top + start.y - event.clientY);
  };
  scroll.onlostpointercapture = () => { start = null; };
}
function setZoom(value) {
  zoom = Math.min(4, Math.max(1, value));
  if (zoom === 1) {
    imageOffsets.clear();
    if (mosaicReplay) mosaicReplay.columns = undefined;
    for (const camera of caseCameras.values()) camera.pan = [0, 0, 0];
  }
  $("viewer")
    .querySelectorAll("img")
    .forEach(img => fitImage(img, zoom));
  for (const volume of volumes) volume.zoom(zoom);
  const range = $("view-zoom");
  if (range) updateZoomControl(range);
  if (zoom === 1) refreshMosaicLayout();
}
function updateZoomControl(range) {
  range.value = zoom;
  range.setAttribute("aria-valuetext", Math.round(zoom * 100) + "%");
}
function zoomControls() {
  const controls = el("div", null, {class:"view-zoom"});
  const range = el("input", null, {id:"view-zoom", type:"range", min:1, max:4, step:0.25,
    "aria-label":"View zoom"});
  updateZoomControl(range);
  range.oninput = () => setZoom(Number(range.value));
  const fit = button("Fit", () => setZoom(1));
  fit.title = "Reset zoom and pan";
  controls.append(fit, range);
  return controls;
}
function toggleSidebar(viewer) {
  const open = !sidebarOpen || showSettings !== viewer;
  showSettings = viewer;
  setSidebar(open);
  editSettings(true);
}
function closeSidebar() {
  const toggle = $(showSettings ? "settings" : "sidebar");
  const focus = narrowLayout.matches && toggle.getBoundingClientRect().bottom <= 0
    ? $("case-toolbar") : toggle;
  setSidebar(false);
  editSettings(true);
  focus.focus({preventScroll:true});
}
function uncoverDrawerFocus({target}) {
  if (!narrowLayout.matches || !sidebarOpen || !(target instanceof HTMLElement)) return;
  const sidebar = $("case-sidebar");
  // WebKit can focus the viewer itself on mousedown over a child button.
  // Scrolling this whole container would move the button before mouseup.
  if (target === $("viewer") || sidebar.contains(target) || target.closest("dialog[open]")) return;
  const rect = target.getBoundingClientRect();
  const drawer = sidebar.getBoundingClientRect();
  if (!drawer.height || !rect.width || !rect.height || rect.bottom <= drawer.top ||
      rect.top >= drawer.bottom || rect.right <= drawer.left || rect.left >= drawer.right) return;
  setSidebar(false);
  editSettings(true);
  target.scrollIntoView({block:"nearest", inline:"nearest"});
}
function maskApplies(interactive) {
  if (usesNamedLayers()) return false;
  const shared = geom.mask && geom.overlay_mask;
  if (display === "combined") return shared;
  if (interactive) return false;
  if (display === "side_by_side") return geom.aligned ? shared : geom.mask || geom.overlay_mask;
  return display === "overlay" ? geom.overlay_mask : geom.mask;
}
function displayedLayers() {
  if (!geom) return [];
  return displayedPanes().flatMap(pane => paneLayers(pane)).filter(id => Object.hasOwn(geom.headers, id));
}
function namedDisplay() {
  if (!namedView.base) return "empty";
  if (preferredDisplay === "grid") return "grid";
  if (preferredDisplay === "prefer-pair") {
    // Link only the two requested images. A missing image must never cause
    // an unchecked fallback to stand in for either member of a pair.
    const {underlay, overlays} = layerChoices();
    // A promoted overlay keeps its check for when it stops being the base.
    const peerCount = overlays.size - Number(overlays.has(underlay));
    if (!underlay || underlay !== namedView.underlay || peerCount !== 1 ||
        namedView.selected.length !== 2) return "grid";
    namedView.comparison = namedView.selected[1];
    return "side_by_side";
  }
  // Previously saved overlay-only and pair views still reopen as captured.
  if (["side_by_side", "overlay"].includes(preferredDisplay) && namedView.underlay && namedView.comparison)
    return preferredDisplay;
  return namedView.overlays.length ? "combined" : "underlay";
}
function chooseNamedLayer(id) {
  if (pagedInteractiveGrid() && namedView.selected.includes(id) && !displayedLayers().includes(id)) {
    layerChoices().selected = id;
    gridPage = Math.floor(namedView.selected.indexOf(id) / model.interactive_grid_page_size);
    void showView(new Map(), true);
    $("display-options-overlays")?.firstElementChild.focus({preventScroll:true});
    return;
  }
  if (displayedLayers().includes(id)) {
    selectLayer(id);
  } else {
    layerChoices().selected = id;
    refreshLayerFields?.();
    for (const listener of layerListeners) listener();
  }
}
function layerRadio(group, name, checked, available, select) {
  const row = el("label");
  const choice = el("input", null, {type:"radio", name:group});
  choice.checked = checked;
  choice.disabled = !available;
  choice.onclick = select;
  row.append(choice, el("span", name + (available ? "" : " · unavailable")));
  return row;
}
function layerDropdown(target, displayButton, role, description, title = "") {
  const cluster = el("div", null, {class:displayButton ? "layer-display" : "layer-display layer-menu-full"});
  const menu = el("details", null, {id:"display-options-" + role, class:"layer-dropdown"});
  const toggle = el("summary", title ? title + " ▾" : "▾", {"aria-label":description, title:description});
  const body = el("div", null, {class:"layer-dropdown-panel"});
  menu.append(toggle, body);
  if (displayButton) cluster.append(displayButton);
  cluster.append(menu);
  target.append(cluster);
  return body;
}
function bindToolbarMenus(toolbar) {
  const openMenus = "details.layer-dropdown[open]";
  function fit(menu) {
    const body = menu.querySelector(".layer-dropdown-panel");
    body.style.insetInlineStart = "";
    const bounds = body.getBoundingClientRect();
    const inset = 8;
    const shift = Math.max(0, inset - bounds.left) - Math.max(0, bounds.right + inset - document.documentElement.clientWidth);
    body.style.insetInlineStart = shift ? `${shift}px` : "";
  }
  toolbar.addEventListener("toggle", ({target:menu}) => {
    if (!menu.matches(openMenus)) return;
    for (const other of toolbar.querySelectorAll(openMenus)) if (menu !== other) other.open = false;
    fit(menu);
  }, true);
  function refitOpenMenu() {
    const menu = toolbar.querySelector(openMenus);
    if (menu) fit(menu);
  }
  window.addEventListener("resize", refitOpenMenu);
  // The review notice can disappear as a scan loads, rewrapping the toolbar
  // and moving an open menu even though the viewport hasn't changed.
  const layout = new ResizeObserver(refitOpenMenu);
  layout.observe(toolbar);
  for (const section of toolbar.children) layout.observe(section);
  toolbar.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    const menu = event.target.closest(openMenus);
    if (!menu) return;
    event.preventDefault();
    event.stopPropagation();
    menu.open = false;
    menu.firstElementChild.focus({preventScroll:true});
  });
  document.addEventListener("pointerdown", event => {
    const menu = toolbar.querySelector(openMenus);
    if (menu && !menu.contains(event.target)) menu.open = false;
  });
}
function unavailableImageReason(id) {
  return Object.hasOwn(geom.errors, id) ? "Image unreadable" : "Image missing";
}
function separateImageReason(id) {
  return own(own(geom.stack_errors, namedView.base), id) ?? "Incompatible coordinates";
}
function showNamedLayerDisplays(signal, changeDisplay) {
  const target = $("displays");
  const choices = layerChoices();
  const readable = id => Object.hasOwn(geom.headers, id);
  const underlay = layerDropdown(target, null, "underlay", "Choose underlay", "Underlay");
  function selectUnderlay(id) {
    if (id === choices.underlay) {
      if (id !== null) chooseNamedLayer(id);
      const menu = underlay.parentElement;
      menu.open = false;
      menu.firstElementChild.focus({preventScroll:true});
      return;
    }
    chooseBase(choices, id);
    redrawLayers("underlay");
  }
  underlay.append(layerRadio("choose-underlay", "None", choices.underlay === null, true, () => selectUnderlay(null)));
  for (const {id, name} of task.images) {
    underlay.append(layerRadio("choose-underlay", name, id === namedView.underlay, readable(id), () => selectUnderlay(id)));
  }

  const overlays = layerDropdown(target, null, "overlays", "Choose overlays", "Overlays");
  for (const {id, name} of task.images) {
    if (id === namedView.underlay) continue;
    const available = readable(id);
    const input = el("input", null, {type:"checkbox", id:"named-visible-" + id, "aria-label":"Show " + name});
    input.disabled = !available;
    input.checked = choices.overlays.has(id);
    input.onchange = () => {
      if (input.checked) {
        choices.overlays.add(id);
        choices.selected = id;
      } else {
        choices.overlays.delete(id);
        if (choices.selected === id) choices.selected = undefined;
      }
      redrawLayers("overlays", input.id);
    };
    const choose = button(name, () => chooseNamedLayer(id), false);
    choose.disabled = !available;
    choose.setAttribute("aria-label", "Select " + name + " layer");
    watchLayer(() => choose.setAttribute("aria-pressed", String((choices.selected ?? selectedLayer()) === id)), signal);
    const row = el("div", null, {class:"layer-overlay-row"});
    row.append(input, choose);
    if (!available) row.append(el("small", "Unavailable for this case · " + unavailableImageReason(id)));
    else if (namedView.base && id !== namedView.base && !namedView.stackable.has(id))
      row.append(el("small", "View separately only · " + separateImageReason(id)));
    overlays.append(row);
  }
  if (!overlays.childElementCount) overlays.append(el("small", "No other images in this task."));
  const separate = ["grid", "side_by_side", "overlay"].includes(display) ||
    ["grid", "prefer-pair"].includes(preferredDisplay);
  const layout = button(separate ? "Back to stack" : "View separately", () => {
    changeDisplay(separate ? "stack" : separateLayout());
    $("separate-layout")?.focus({preventScroll:true});
  });
  layout.id = "separate-layout";
  layout.disabled = !separate && namedView.selected.length < 2;
  target.append(layout);
  return true;
}
function showLayerDisplays(roles, signal, changeDisplay) {
  const target = $("displays");
  if (usesNamedLayers()) return showNamedLayerDisplays(signal, changeDisplay);
  if (!roles.includes("side_by_side")) return false;
  function modeButton(role) {
    const control = button(label(task, role), () => changeDisplay(role), display === role);
    control.disabled = !roles.includes(role);
    return control;
  }
  target.append(modeButton("underlay"));
  const combined = layerDropdown(target, modeButton("combined"), "combined", "Choose overlays");
  const name = layerLabel("overlay");
  const input = el("input", null, {type:"checkbox", id:"named-visible-overlay", "aria-label":"Show " + name});
  input.checked = display === "combined";
  input.disabled = !geom.combined;
  input.onchange = () => {
    preferredDisplay = input.checked ? "combined" : "underlay";
    redrawLayers("combined", input.id);
  };
  const row = el("div", null, {class:"layer-overlay-row"});
  row.append(input, el("label", name, {for:input.id}));
  if (!geom.combined) row.append(el("small", (geom.stack_error ?? "Image unavailable") + " · Side by side only"));
  combined.append(row);
  const pair = layerDropdown(target, modeButton("side_by_side"), "side_by_side", "Choose comparison image");
  if (roles.includes("overlay"))
    pair.append(button("Overlay only", () => {
      changeDisplay("overlay");
      $("display-options-side_by_side")?.firstElementChild.focus({preventScroll:true});
    }, display === "overlay"));
  return true;
}
function selectedLayer() {
  const roles = displayedLayers();
  if (usesNamedLayers()) {
    const selected = layerChoices().selected;
    return roles.includes(selected) ? selected : roles.find(id => geom.headers[id].frames > 1) ??
      (display === "combined" ? roles[1] : roles[0]);
  }
  return roles.includes(activeLayer) ? activeLayer : display === "combined" ? "overlay" : roles[0];
}
function selectLayer(role) {
  if (!displayedLayers().includes(role)) return;
  if (usesNamedLayers()) {
    const choices = layerChoices();
    if (choices.selected !== role)
      for (const stop of stopFramePlayback) stop(false);
    choices.selected = role;
  }
  activeLayer = role;
  refreshLayerFields?.();
  for (const listener of layerListeners) listener();
}
function watchLayer(listener, signal) {
  layerListeners.add(listener);
  signal.addEventListener("abort", () => layerListeners.delete(listener), {once:true});
  listener();
}
function sliceNavigator(parent) {
  const section = el("section", null, {class:"settings-section slice-navigator", id:"slice-positions"});
  const heading = el("div", null, {class:"slice-heading"});
  const directions = el("div", null, {class:"slice-directions"});
  const coordinates = el("form", null, {class:"position-form", "aria-label":"Coordinates (X, Y, Z)",
    "aria-description":"Enter coordinates in millimetres, then press Enter."});
  const row = el("div", null, {class:"coordinate-fields"});
  const problem = el("span", null, {id:"position-error", role:"alert"});
  const fields = Array.from("XYZ", axis => el("input", null, {
    inputmode:"decimal", enterkeyhint:"go", "aria-label":axis + " (mm)", "aria-describedby":problem.id,
  }));
  let volume, unwatch, shown = [];
  const render = button("3D view", () => volume.set3D(!volume.is3D()), false);
  render.type = "button";
  heading.append(el("h4", "Scan navigation"), render);
  function clearError() {
    fields.forEach(input => input.removeAttribute("aria-invalid"));
    problem.textContent = "";
  }
  function sync(replace = false) {
    const rendered = volume.is3D();
    render.setAttribute("aria-pressed", String(rendered));
    directions.hidden = coordinates.hidden = rendered;
    if (rendered) return;
    const next = volume.position().map(value => String(Number(value.toFixed(3))));
    fields.forEach((input, axis) => {
      if (replace || input.value === shown[axis]) input.value = next[axis];
    });
    shown = next;
  }
  for (const [letter, label, axis, step] of [
    ["L", "Left", 0, -1], ["A", "Anterior", 1, 1], ["P", "Posterior", 1, -1],
    ["R", "Right", 0, 1], ["S", "Superior", 2, 1], ["I", "Inferior", 2, -1],
  ]) {
    const control = el("button", letter, {type:"button", "data-direction":letter,
      "aria-label":"Move " + label.toLowerCase(), title:label});
    control.onclick = () => {
      clearError();
      volume.moveSlice(axis, step);
      sync(true);
    };
    directions.append(control);
  }
  function go() {
    clearError();
    const mm = volume.position().map((value, axis) => {
      const input = fields[axis].value.trim();
      return input === shown[axis] ? value : input === "" ? NaN : Number(input);
    });
    try {
      if (!mm.every(Number.isFinite)) throw new Error("Enter three coordinates in mm.");
      volume.go(mm);
      sync(true);
    } catch (error) {
      fields.forEach(input => input.setAttribute("aria-invalid", "true"));
      problem.textContent = error.message;
    }
  }
  coordinates.oninput = clearError;
  coordinates.onkeydown = event => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    go();
  };
  row.append(...fields);
  coordinates.append(el("span", "Coordinates (X, Y, Z)"), row, problem);
  section.append(heading, directions, coordinates, zoomControls());
  section.hidden = true;
  parent.append(section);
  return next => {
    if (next === volume) return;
    unwatch?.();
    volume = next;
    section.hidden = !volume;
    if (!volume) return;
    clearError();
    sync(true);
    unwatch = volume.onChange(() => sync());
  };
}
function overlayOpacity() {
  // The settings API removes a cleared override (including a workspace
  // default absent from a saved view). Mosaic then uses the renderer default.
  const value = changes.overlay_alpha ?? task.settings.overlay_alpha;
  return value === "" || value == null ? .5 : Number(value);
}
function editSettings(visibilityOnly = false) {
  const node = $("controls");
  node.hidden = !sidebarOpen || !showSettings || $("settings").hidden;
  // Collapsing the same view must preserve its draft and any pending Apply.
  if (visibilityOnly && (node.hidden || node.childElementCount)) return;
  refreshLayerFields = undefined;
  node.replaceChildren();
  if (node.hidden) return;
  if (task.kind === "mri" && !geom) {
    node.append(el("h3", "View settings", { id: "settings-title" }), el("p", geometryError || "Loading image geometry…"));
    return;
  }
  const named = usesNamedLayers();
  const editableMRI = task.kind === "mri" && (named ? namedView?.base : geom?.headers.underlay || geom?.headers.overlay);
  if (named && !editableMRI) {
    node.append(el("h3", "View settings", {id:"settings-title"}), el("p", "Choose an underlay or an overlay."));
    return;
  }
  const interactive = editableMRI && mode === "interactive";
  const name = editableMRI ? (mode === "mosaic" ? "Mosaic" : "Volume")
    : "Figure";
  if (!interactive) node.append(el("h3", name + " settings", { id: "settings-title" }), zoomControls());
  if (!editableMRI) return;
  const current = { ...task.settings, ...changes };
  const form = el("form", null, { class: interactive ? "settings-form compact-layers" : "settings-form" });
  node.append(form);
  function section(title) {
    const section = el("section", null, { class: "settings-section" });
    section.append(el("h4", title));
    form.append(section);
    return section;
  }
  function grid(parent) {
    const group = el("div", null, { class: "option-grid" });
    parent.append(group);
    return group;
  }
  function field(parent, key, title, fallback = "", attrs = {}) {
    const label = el("label", null);
    label.append(el("span", title));
    const value = current[key] ?? fallback;
    let input;
    if (key.endsWith("_cmap")) {
      input = el("select", null, { name: key });
      options(input, model.colormaps.map((map) => [map, map]), value);
    } else {
      input = el("input", null, { name: key, ...attrs });
      input.value = Array.isArray(value) ? value.join(" ") : value;
    }
    input.setAttribute("aria-label", title);
    input.dataset.initial = input.value;
    label.append(input);
    parent.append(label);
    return input;
  }
  function check(parent, key, title, checked) {
    const label = el("label", null, { class: "check" });
    const input = el("input", null, { name: key, type: "checkbox" });
    input.checked = checked;
    label.append(input, el("span", title));
    parent.append(label);
    return input;
  }
  const combined = display === "combined";
  const applicableMask = maskApplies(mode === "interactive");
  let manualFields, sliceMode, maskInput, showSliceFields;
  if (mode === "mosaic") {
    const slices = section("Slice selection");
    const axes = ["sagittal", "coronal", "axial"];
    sliceMode = el("select", null, { id:"slice-selection", "aria-label": "Slice selection" });
    options(sliceMode, [["auto", "Automatic"], ["manual", "Manual"]],
      axes.some((axis) => current[axis + "_mm"]?.length) ? "manual" : "auto");
    slices.append(sliceMode);
    const automatic = grid(slices);
    field(automatic, "n_slices", "Axial slice count", 10, { type: "number", min: 1 });
    const activity = field(automatic, "min_active_percent", "Minimum activity (%)", 1, { type: "number", min: 0, step: "any" });
    const voxels = applicableMask && field(automatic, "min_active_voxels", "Minimum mask voxels", 10, { type: "number", min: 0 });
    manualFields = grid(slices);
    for (const axis of axes) field(manualFields, axis + "_mm", axis + " positions (mm)");
    showSliceFields = () => {
      automatic.hidden = sliceMode.value === "manual";
      manualFields.hidden = !automatic.hidden;
      for (const input of automatic.querySelectorAll("input")) input.disabled = automatic.hidden;
      if (voxels) {
        const masked = maskInput?.checked ?? maskOn;
        const label = masked ? "Minimum relative mask coverage (%)" : "Minimum activity (%)";
        activity.labels[0].firstChild.textContent = label;
        activity.setAttribute("aria-label", label);
        voxels.labels[0].hidden = !masked;
        voxels.disabled = !masked || automatic.hidden;
      }
      for (const input of manualFields.querySelectorAll("input")) {
        input.disabled = manualFields.hidden;
        input.setCustomValidity("");
      }
    };
    sliceMode.onchange = showSliceFields;
    manualFields.oninput = () => manualFields.querySelector("input").setCustomValidity("");
    showSliceFields();
    const image = grid(section("Mosaic image"));
    field(image, "title", "Mosaic title");
    field(image, "dpi", "PNG resolution (DPI)", 300, { type: "number", min: 1 });
  }
  const visualization = section("Layers");
  if (interactive) visualization.firstElementChild.id = "settings-title";
  const updateNavigator = interactive ? sliceNavigator(node) : undefined;
  const roles = displayedLayers();
  const editableLayers = named ? Object.keys(geom.headers) : roles;
  const layerPicker = el("div", null, {class:"layer-selector", role:"group", "aria-label":"Active layer"});
  const namedLayer = named ? el("strong") : null;
  const panels = new Map();
  const layerButtons = new Map();
  const advanced = el("details", null, {class:"layer-options"});
  const layerActions = el("div", null, {class:"form-actions"});
  const settingsLayer = () => named && editableLayers.includes(layerChoices().selected) ? layerChoices().selected : selectedLayer();
  const showHeader = button("Show header", () => showImageHeader(settingsLayer(), showHeader));
  const resetRange = button("Reset contrast", () => {
    const role = settingsLayer();
    const keys = named ? ["low", "high", "signed_threshold", "signed_max"]
      : role === "underlay" ? ["underlay_vmin", "underlay_vmax"]
      : ["vmin", "vmax", "signed_threshold", "signed_max"];
    const draft = {...changes};
    const draftLayers = named ? {...layerSettings, [role]:{...layerSettings[role]}} : layerSettings;
    const overrides = named ? draftLayers[role] : draft;
    for (const key of keys) delete overrides[key];
    const fields = named ? namedFields.filter(({id, key}) => id === role && keys.includes(key))
      : keys.map(key => ({input:form.elements.namedItem(key), fallback:task.settings[key]}));
    void applySettings(draft, maskOn, resetRange, {role, fields}, draftLayers);
  });
  resetRange.title = "Restore this layer’s configured intensity range";
  showHeader.type = resetRange.type = "button";
  layerActions.append(showHeader, resetRange);
  advanced.append(el("summary", "Options"), layerActions);
  const signedControls = !named && interactive && roles.includes("overlay") ? grid(advanced) : undefined;
  visualization.append(layerPicker);
  if (named) {
    namedLayer.oncontextmenu = event => {
      event.preventDefault();
      advanced.open = true;
      advanced.firstElementChild.focus();
    };
    layerPicker.append(namedLayer);
  } else for (const role of roles) {
    const name = label(task, role);
    const choice = roles.length > 1 ? button(name, () => selectLayer(role), role === selectedLayer()) : el("strong", name);
    if (roles.length > 1) {
      choice.type = "button";
      if (interactive) choice.setAttribute("aria-label", "Select " + name + " layer");
    }
    choice.oncontextmenu = event => {
      event.preventDefault();
      selectLayer(role);
      advanced.open = true;
      advanced.firstElementChild.focus();
    };
    const file = model.filenames[item.assets[role]];
    if (!interactive && file && file !== name) choice.append(el("small", file));
    layerPicker.append(choice);
    layerButtons.set(role, choice);
    const fields = grid(visualization);
    fields.classList.add("layer-fields");
    panels.set(role, fields);
  }
  visualization.append(advanced);
  refreshLayerFields = () => {
    const currentLayer = settingsLayer();
    if (namedLayer) namedLayer.textContent = layerLabel(currentLayer);
    for (const [role, fields] of panels) fields.hidden = role !== currentLayer;
    if (roles.length > 1) for (const [role, choice] of layerButtons)
      choice.setAttribute("aria-pressed", String(role === currentLayer));
    if (signedControls) signedControls.hidden = currentLayer !== "overlay";
    updateNavigator?.(volumes.find(volume => paneLayers(volume.role).includes(selectedLayer())));
  };
  const numeric = { type: "number", step: "any" };
  const namedFields = [];
  if (named) for (const id of editableLayers) {
    const fields = grid(visualization);
    fields.classList.add("layer-fields");
    panels.set(id, fields);
    const isBase = id === namedView.underlay;
    const values = Object.hasOwn(layerSettings, id) ? layerSettings[id] : {};
    const definitions = [
      ["cmap", "Colormap", (isBase ? current.underlay_cmap : current.overlay_cmap) || (isBase ? "gray" : "jet"), {}],
      ["low", "Darkest", (isBase ? current.underlay_vmin : current.vmin) ?? "", numeric],
      ["high", "Brightest", (isBase ? current.underlay_vmax : current.vmax) ?? "", numeric],
      ["opacity", "Opacity", id === namedView.base || display !== "combined" ? 1 : overlayOpacity(),
        {type:"range", min:0, max:1, step:"any"}],
    ];
    for (const [key, title, fallback, attrs] of definitions) {
      const input = field(fields, `image.${id}.${key === "cmap" ? "layer_cmap" : key}`, title, values[key] ?? fallback, attrs);
      namedFields.push({id, key, input, fallback});
      if (key === "opacity") input.setAttribute("aria-label", isBase ? "Underlay opacity" : "Overlay opacity");
    }
    if (!isBase) {
      const options = el("details", null, {class:"layer-options"});
      options.append(el("summary", "Signed range"));
      fields.append(options);
      const toggle = check(options, `image.${id}.signed`, "Signed overlay", values.signed ?? Boolean(current.signed_overlay));
      toggle.dataset.initial = String(toggle.checked);
      namedFields.push({id, key:"signed", input:toggle});
      for (const [key, title] of [["signed_threshold", "Hide below magnitude"], ["signed_max", "Full color at magnitude"]]) {
        const input = field(options, `image.${id}.${key}`, title, values[key] ?? current[key] ?? "", numeric);
        namedFields.push({id, key, input, fallback:current[key]});
      }
    }
  }
  refreshLayerFields();
  // A named image can itself be called "underlay" or "overlay". It already
  // has per-image controls and must not also edit the legacy role defaults.
  const base = !named && panels.get("underlay");
  if (base) {
    field(base, "underlay_cmap", "Colormap", "gray");
    field(base, "underlay_vmin", "Darkest", "", numeric);
    field(base, "underlay_vmax", "Brightest", "", numeric);
  }
  const overlay = !named && panels.get("overlay");
  const signed = Boolean(overlay) && String(current.signed_overlay) === "true";
  const unsignedFields = overlay ? [
    field(overlay, "overlay_cmap", "Colormap", "jet"),
    field(overlay, "vmin", "Darkest", "", numeric),
    field(overlay, "vmax", "Brightest", "", numeric),
  ] : [];
  if (overlay) {
    if (combined) {
      const opacity = field(overlay, "overlay_alpha", interactive ? "Opacity" : "Overlay opacity", 0.5,
        {type:interactive ? "range" : "number", step:"any", min:0, max:1});
      opacity.setAttribute("aria-label", "Overlay opacity");
    }
    const signedPanel = signedControls ?? overlay;
    const toggle = check(signedPanel, "signed_overlay", "Signed overlay", signed);
    const range = el("fieldset", null, {class:"signed-range", "aria-describedby":"signed-range-help"});
    range.append(el("legend", "Signed display range"), el("p",
      "Magnitude is distance from zero. Both signs use the same range, so −3 and +3 have magnitude 3. " +
      "Values past the full-color point stay visible.",
      {id:"signed-range-help"}));
    signedPanel.append(range);
    const rangeFields = grid(range);
    const signedFields = [
      field(rangeFields, "signed_threshold", "Hide below magnitude", "", numeric),
      field(rangeFields, "signed_max", "Full color at magnitude", "", {...numeric, placeholder:"Auto"}),
    ];
    function showOverlayFields() {
      range.hidden = !toggle.checked;
      for (const input of [...unsignedFields, ...signedFields]) {
        input.disabled = signedFields.includes(input) !== toggle.checked;
        input.labels[0].hidden = input.disabled;
      }
    }
    toggle.onchange = showOverlayFields;
    showOverlayFields();
  }
  if (applicableMask) {
    maskInput = check(visualization, "use_mask", "Use mask", maskOn);
    if (showSliceFields) maskInput.onchange = showSliceFields;
  }
  const actions = el("div", null, { class: "form-actions" });
  const reset = button("Reset settings", () => {
    changes = {};
    layerSettings = {};
    maskOn = true;
    mosaicReplay = undefined;
    redrawSettings(new Map(), reset);
  });
  reset.type = "button";
  reset.id = "reset-settings";
  const apply = el("button", "Apply settings", { type: "submit", id: "apply-settings" });
  const problem = el("span", null, { id: "settings-error", role: "alert", tabindex: "-1" });
  actions.append(apply, reset);
  form.append(actions, problem);
  function redrawSettings(prepared, focus) {
    const active = document.activeElement;
    const restore = !node.hidden && (active === document.body || form.contains(active));
    // The reviewer can tab to another field while a rendering request is in flight.
    if (form.contains(active) && (active.name || active.id)) focus = active;
    const optionsOpen = advanced.open;
    rememberImageOffsets();
    void showView(prepared, true);
    const layerOptions = optionsOpen && node.querySelector(".layer-options");
    if (layerOptions) layerOptions.open = true;
    if (restore && document.activeElement === document.body) {
      const field = focus?.name && node.querySelector(".settings-form")?.elements.namedItem(focus.name);
      const options = field && field.closest("details");
      if (options) options.open = true;
      (field || $(focus?.id || apply.id))?.focus({preventScroll:true});
    }
  }
  let validation;
  function busy(value) {
    apply.disabled = value;
    // The old view is still mounted until the requested settings are ready.
    const copy = $("copy-view-settings");
    if (copy) copy.disabled = value;
    apply.textContent = value ? "Applying…" : "Apply settings";
    form.setAttribute("aria-busy", String(value));
  }
  function clearSettingsError() {
    problem.textContent = "";
    form.append(problem);
    for (const input of form.querySelectorAll('[aria-invalid="true"]')) {
      input.removeAttribute("aria-invalid");
      input.removeAttribute("aria-describedby");
    }
  }
  form.oninput = () => {
    validation?.abort();
    busy(false);
    clearSettingsError();
  };
  form.onsubmit = event => {
    event.preventDefault();
    if (sliceMode?.value === "manual" && !Array.from(manualFields.children).some((label) => label.control.value.trim())) {
      const first = manualFields.querySelector("input");
      first.setCustomValidity("Enter at least one slice position.");
      first.reportValidity();
      return;
    }
    const draft = { ...changes };
    let useMask = maskOn;
    for (const input of form.querySelectorAll("[name]")) {
      const key = input.name;
      if (key.startsWith("image.")) continue;
      if (key === "use_mask") useMask = input.checked;
      else if (key === "signed_overlay") {
        if (input.checked !== signed) draft[key] = input.checked;
      } else if (input.disabled) {
        if (key.endsWith("_mm") && current[key]?.length) draft[key] = "";
      } else if (input.value !== input.dataset.initial) draft[key] = input.value;
    }
    const draftLayers = {...layerSettings};
    for (const {id, key, input} of namedFields) {
      const value = input.type === "checkbox" ? input.checked : input.value;
      if (String(value) === input.dataset.initial) continue;
      const settings = {...(Object.hasOwn(draftLayers, id) ? draftLayers[id] : {})};
      if (value === "") delete settings[key];
      else settings[key] = ["cmap", "signed"].includes(key) ? value : Number(value);
      draftLayers[id] = settings;
    }
    if (useMask === maskOn && JSON.stringify(draft) === JSON.stringify(changes) &&
        JSON.stringify(draftLayers) === JSON.stringify(layerSettings)) return;
    const focus = form.contains(document.activeElement) ? document.activeElement : event.submitter;
    void applySettings(draft, useMask, focus, undefined, draftLayers);
  };
  function restoreContrastFields(fields) {
    for (const {input, fallback} of fields) {
      if (!input) continue;
      input.value = fallback ?? "";
      input.dataset.initial = input.value;
    }
  }
  async function applySettings(draft, useMask, focus, contrast, draftLayers = layerSettings) {
    validation?.abort();
    validation = new AbortController();
    const signal = AbortSignal.any([pending.signal, validation.signal]);
    clearSettingsError();
    busy(true);
    const prepared = new Map();
    const columns = mosaicColumns(draft);
    const roles = displayedPanes();
    let validatingRole;
    try {
      if (named) await json("/api/settings/" + item.id, {
        method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({settings:draft, layers:draftLayers}), signal,
      });
      for (const role of roles) {
        validatingRole = role;
        const result = mode === "mosaic"
          ? await fetchImage(mosaicUrl(role, draft, useMask, columns, true, draftLayers), signal)
          : await validatedSettings(role, draft, signal);
        prepared.set(role, result);
      }
      if (signal.aborted || !form.isConnected) return;
      if ((!named || contrast) && mode === "interactive" && useMask === maskOn && volumes.length === roles.length) {
        const panes = volumes.slice();
        const validators = await Promise.all(panes.map(volume =>
          volume.prepareDisplay(prepared.get(volume.role), contrast?.role, draftLayers)));
        signal.throwIfAborted();
        if (same(panes, volumes) && validators.every(Boolean)) {
          const updates = validators.map((validate, index) => {
            validatingRole = panes[index].role;
            return validate();
          });
          changes = draft;
          layerSettings = draftLayers;
          for (const apply of updates) apply();
          if (contrast) restoreContrastFields(contrast.fields);
          else for (const field of form.querySelectorAll("[name]")) field.dataset.initial = field.value;
          return;
        }
      }
      changes = draft;
      layerSettings = draftLayers;
      maskOn = useMask;
      mosaicReplay = undefined;
      if (mosaicColumns() !== columns) prepared.clear();
      if (contrast) {
        restoreContrastFields(contrast.fields);
        busy(false);
        rememberImageOffsets();
        void showView(prepared, true, true);
      } else redrawSettings(prepared, focus);
    } catch (error) {
      if (signal.aborted || !form.isConnected) return;
      const axis = { S: "sagittal_mm", C: "coronal_mm", A: "axial_mm" }[error.message.match(/^([SCA]) coordinate/)?.[1]];
      const keys = error.message.toLowerCase().replaceAll("-", "_").match(/[a-z][a-z0-9_]*/g) || [];
      if (error.message === "Overlay minimum and maximum must be specified together")
        keys.unshift(form.elements.vmin?.value ? "vmax" : "vmin");
      const field = [axis, ...keys].map(key => form.elements.namedItem(key)).find(input => input && !input.disabled);
      problem.textContent = roles.length > 1 ? label(task, validatingRole) + ": " + error.message : error.message;
      if (field) {
        field.setAttribute("aria-invalid", "true");
        field.setAttribute("aria-describedby", problem.id);
        field.parentElement.append(problem);
        if (!node.hidden) field.focus();
      } else if (!node.hidden) problem.focus();
    } finally {
      if (!signal.aborted) {
        busy(false);
        refreshMosaicLayout();
      }
    }
  }
}
function assetUrl(id) {
  return "/api/assets/" + id + "/" + encodeURIComponent(model.filenames[id]);
}
function imageUrl(role) {
  return assetUrl(item.assets[role]);
}
function inactiveLayerSettings(role, signedOverlay) {
  const signed = role !== "underlay" && String(signedOverlay) === "true";
  const inactive = signed ? ["vmin", "vmax"] : ["signed_threshold", "signed_max"];
  if (role !== "combined") inactive.push("overlay_alpha");
  if (role === "underlay") inactive.push("signed_overlay", "vmin", "vmax", "overlay_cmap");
  if (role === "overlay") inactive.push("underlay_cmap", "underlay_vmin", "underlay_vmax");
  if (signed) inactive.push("overlay_cmap");
  return inactive;
}
// Keep the case's preferences across displays. An empty override clears
// an inapplicable setting inherited from the workspace.
function viewChanges(role, draft) {
  const overrides = { ...draft };
  if (usesNamedLayers()) return overrides;
  if (!Object.keys(overrides).length) return overrides;
  for (const key of inactiveLayerSettings(role, draft.signed_overlay ?? task.settings.signed_overlay)) {
    if (key in task.settings) overrides[key] = "";
    else delete overrides[key];
  }
  return overrides;
}
function validatedSettings(role, draft, signal) {
  const overrides = viewChanges(role, draft);
  if (!Object.keys(overrides).length) return task.settings;
  return json("/api/settings/" + item.id, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(overrides), signal,
  });
}
function frameIndex(role) {
  return Math.min(geom.headers[role].frames - 1, volumeFrames.get(role) ?? 0);
}
function mosaicFrames(roles) {
  return Object.fromEntries(roles.flatMap(role => geom.headers[role]?.frames > 1
    ? [[role, frameIndex(role) + 1]] : []));
}
function mosaicUrl(role, draft = changes, useMask = maskOn, columns = mosaicColumns(draft), allowPrepared = true,
  draftLayers = layerSettings) {
  const params = new URLSearchParams({
    settings: JSON.stringify(viewChanges(role, draft)),
    mask: useMask && maskApplies(false) ? "1" : "0",
  });
  if (usesNamedLayers()) {
    const layers = paneLayers(role);
    const reference = display === "side_by_side" && alignedPanes() ? namedView.underlay : undefined;
    params.set("layers", JSON.stringify(layers));
    params.set("frames", JSON.stringify(mosaicFrames([...layers, ...(reference ? [reference] : [])])));
    params.set("layer_settings", JSON.stringify(Object.fromEntries(layers.filter(id => Object.hasOwn(draftLayers, id))
      .map(id => [id, draftLayers[id]]))));
    if (reference) params.set("reference", reference);
    if (columns) params.set("columns", String(columns));
    const imageMode = layers.length > 1 ? "combined" : isNamedOverlay(layers[0]) ? "overlay" : "underlay";
    if (imageMode === "combined" && isNamedOverlay(layers[0])) params.set("base_overlay", "1");
    return "/api/mosaic/" + item.id + "/" + imageMode + ".png?" + params;
  }
  const paired = display === "side_by_side" && geom.aligned;
  if (paired) params.set("pair", "1");
  const layers = role === "combined" || (role === "overlay" && paired) ? ["underlay", "overlay"] : [role];
  for (const [layer, frame] of Object.entries(mosaicFrames(layers))) params.set(layer + "_frame", frame);
  if (columns) params.set("columns", String(columns));
  if (!allowPrepared) params.set("prepared", "0");
  return "/api/mosaic/" + item.id + "/" + role + ".png?" + params;
}
async function fetchImage(url, signal, fetchData = scanFetcher(geom, item, reviewView)) {
  const response = await fetchData(url, {signal});
  const stackStatus = JSON.parse(response.headers.get("X-VoxelQC-Stack-Status") ?? "{}");
  return {blob:await response.blob(), preparedMosaic:response.headers.get("X-VoxelQC-Cache") === "prepared", stackStatus};
}
function mosaicColumns(draft = changes) {
  if (task?.kind !== "mri" || mode !== "mosaic") return undefined;
  if (draft === changes && mosaicReplay?.columns !== undefined) return mosaicReplay.columns || undefined;
  const viewer = $("viewer");
  const width = viewer.clientWidth;
  const twoPanes = (display === "side_by_side" || display === "grid" && namedView.selected.length > 1) &&
    width >= 48 * parseFloat(getComputedStyle(document.documentElement).fontSize);
  const split = Number(viewer.style.getPropertyValue("--comparison-fraction")) || .5;
  const paneWidth = twoPanes ? (width - 12) * (display === "grid" ? .5 : Math.min(split, 1-split)) : width;
  const columns = Math.max(2, Math.min(10, Math.floor(paneWidth / 110)));
  const settings = { ...task.settings, ...draft };
  const manual = ["sagittal_mm", "coronal_mm", "axial_mm"].map(axis => {
    const positions = settings[axis];
    if (Array.isArray(positions)) return positions.length;
    return positions?.trim() ? positions.trim().split(/[\s,]+/).length : 0;
  });
  const counts = manual.some(Boolean) ? manual : [Number(settings.n_slices ?? 10)];
  // Estimate the space needed for a readable grid. Each orientation starts a new row.
  const rows = counts.reduce((sum, count) => sum + Math.ceil(count / columns), 0);
  return rows * (paneWidth / columns) > 0.62 * innerHeight ? columns : undefined;
}
function refreshMosaicLayout() {
  // Keep the same slice grid while a reviewer inspects a magnified region.
  // Fit can reflow the tiles to suit the current pane size.
  const viewer = $("viewer");
  if ($("sidebar-resizer").hasAttribute("data-resizing") || viewer.querySelector(".comparison-resizer[data-resizing]") ||
      zoom > 1 || shownMosaicColumns === undefined || shownMosaicColumns === (mosaicColumns() ?? 0) ||
      $("controls").querySelector('form[aria-busy="true"]')) return;
  const restoreDivider = document.activeElement.matches(".comparison-resizer");
  caseViewport ??= holdCaseViewport(viewer, readingRole);
  rememberImageOffsets();
  void showView(new Map(), true, true).then(loaded => {
    if (loaded && restoreDivider && document.activeElement === document.body)
      viewer.querySelector(".comparison-resizer")?.focus({preventScroll:true});
  });
}
async function loadImage(target, url, title, signal, prepared, fitWidth, fetchData) {
  const {blob, preparedMosaic, stackStatus} = prepared ?? await fetchImage(url, signal, fetchData);
  signal.throwIfAborted();
  const objectURL = URL.createObjectURL(blob);
  signal.addEventListener("abort", () => URL.revokeObjectURL(objectURL), {
    once: true,
  });
  const img = el("img", null, { alt: title });
  img.draggable = false;
  img.classList.toggle("mosaic-raster", fitWidth);
  img.src = objectURL;
  try {
    await img.decode();
  } catch {
    throw new Error("Unreadable image: " + title);
  }
  signal.throwIfAborted();
  fitImage(img, zoom);
  target.replaceChildren(img);
  const hint = target.parentElement.querySelector(".mosaic-scroll-hint");
  keepImageCenter(target, img, signal, hint && (size => {
    hint.hidden = zoom !== 1 || size.imageHeight <= size.height + 1;
  }));
  return {preparedMosaic, stackStatus};
}
function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = el("a", null, {href:url, download:filename});
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
function updateUnsavedCount() {
  const count = reviewIntents.size;
  const drafts = [...flagDrafts.values()].filter(Boolean).length;
  if (count || drafts) window.addEventListener("beforeunload", warnBeforeLeavingReview);
  else window.removeEventListener("beforeunload", warnBeforeLeavingReview);
  $("csv-drafts").textContent = drafts
    ? `${drafts} unsaved ${drafts === 1 ? "draft" : "drafts"} in this tab. CSV includes saved reviews only.` : "";
  $("csv-unsaved").textContent = count
    ? `${count} review ${count === 1 ? "change remains" : "changes remain"} unsaved.` : "";
}
async function exportReviews() {
  const trigger = $("csv"), message = $("csv-result");
  if (trigger.getAttribute("aria-busy") === "true") return;
  trigger.setAttribute("aria-busy", "true");
  message.textContent = "Preparing CSV…";
  try {
    await waitForReviewQueue();
    const response = await fetchForWorkspace("/api/export.csv");
    if (response.headers.get("Content-Type")?.split(";")[0] !== "text/csv")
      throw new Error("The server returned an unexpected file type.");
    downloadBlob(await response.blob(), "voxelqc_reviews.csv");
    message.textContent = "CSV downloaded.";
  } catch (error) {
    message.textContent = "Could not export reviews. " + error.message;
  } finally {
    trigger.removeAttribute("aria-busy");
  }
}
async function exportImage(output) {
  output.textContent = "";
  const frames = [...$("viewer").querySelectorAll(".image-frame")];
  const sources = frames.map(
    (frame, i) => frame.querySelector("img") || volumes[i]?.snapshot(),
  );
  if (!sources.length || sources.some((x) => !x)) return;
  const out = el("canvas");
  const sizes = sources.map((s) => [
    s.naturalWidth || s.width,
    s.naturalHeight || s.height,
  ]);
  const ctx = out.getContext("2d");
  const font = "18px system-ui", padding = 8, lineHeight = 22;
  const panelWidths = sizes.map(([width]) => Math.max(width, 96));
  ctx.font = font;
  const captions = frames.map((frame, i) => {
    const time = frame.dataset.frameLabel || volumes[i]?.frameCaption();
    const title = volumes[i]?.comparison?.caption() || scanLabel(frame.dataset.role);
    const words = [title, time].filter(Boolean).join(" · ").split(/\s+/);
    const lines = [];
    let line = "";
    for (const word of words) {
      const next = line ? `${line} ${word}` : word;
      if (line && ctx.measureText(next).width > panelWidths[i] - 2*padding) {
        lines.push(line);
        line = word;
      } else line = next;
    }
    return [...lines, line];
  });
  const signedScales = frames.map((frame, i) => {
    const volume = volumes[i];
    if (!volume || frame.querySelector("img")) return [];
    const visible = volume.comparison?.visibleLayer();
    return paneLayers(frame.dataset.role).flatMap((id, index) => {
      if (visible && visible !== id) return [];
      const window = volume.displayWindow(index);
      return window.signed && !window.empty ? [{title:layerLabel(id), window}] : [];
    });
  });
  const legendHeight = 43;
  const captionHeights = captions.map((lines, i) => 14 + lineHeight * lines.length + legendHeight * signedScales[i].length);
  const columns = display === "grid"
    ? Math.min(frames.length, getComputedStyle($("scan-panes")).gridTemplateColumns.split(" ").length)
    : frames.length;
  const columnWidths = Array(columns).fill(0);
  const rowHeights = Array(Math.ceil(frames.length / columns)).fill(0);
  sizes.forEach(([, height], index) => {
    const column = index % columns, row = Math.floor(index / columns);
    columnWidths[column] = Math.max(columnWidths[column], panelWidths[index]);
    rowHeights[row] = Math.max(rowHeights[row], height + captionHeights[index]);
  });
  const span = (sizes, count) => sizes.slice(0, count).reduce((total, size) => total + size, 0);
  out.width = span(columnWidths, columnWidths.length);
  out.height = span(rowHeights, rowHeights.length);
  ctx.fillStyle = "#000";
  ctx.fillRect(0, 0, out.width, out.height);
  ctx.font = font;
  ctx.fillStyle = "white";
  sources.forEach((source, i) => {
    const column = i % columns, row = Math.floor(i / columns);
    const width = columnWidths[column], x = span(columnWidths, column), y = span(rowHeights, row);
    ctx.font = font;
    captions[i].forEach((line, index) => ctx.fillText(line, x + padding, y + 24 + index*lineHeight, width - 2*padding));
    signedScales[i].forEach(({title, window}, index) => {
      const top = y + 15 + lineHeight * captions[i].length + index * legendHeight;
      const legendWidth = Math.min(280, width - 2*padding);
      ctx.font = "12px system-ui";
      ctx.fillText(title, x + padding, top, legendWidth);
      drawSignedScale(ctx, x + padding, top + 5, legendWidth, window);
    });
    ctx.drawImage(source, x + Math.floor((width - sizes[i][0])/2), y + captionHeights[i]);
  });
  const blob = await new Promise(resolve => out.toBlob(resolve, "image/png"));
  if (!blob) throw new Error(frames.length > 1
    ? "The combined image exceeds the browser’s export limits. Choose one image and export it separately."
    : "The image exceeds the browser’s export limits.");
  downloadBlob(blob, "voxelqc-view.png");
}
function stateMessage(text) {
  $("viewer").replaceChildren(
    el("p", text, { class: "empty", role: "status" }),
  );
}
function loadError(message, action, retry) {
  const box = el("div", null, { class: "empty" });
  box.append(el("p", message, { role: "alert" }), button(action, retry));
  return box;
}
function mountComparisonResize(viewer, panes, frame, signal) {
  const handle = viewResizeHandle("Resize comparison panes", "x", panes.id, "comparison-resizer");
  const span = () => panes.clientWidth - parseFloat(getComputedStyle(panes).columnGap);
  bindViewResize(handle, {
    axis:"x", observe:frame, signal,
    size:() => frame.getBoundingClientRect().width,
    limits:() => [span()*.32, span()*.68],
    apply:width => viewer.style.setProperty("--comparison-fraction", width/span()),
    reset:() => viewer.style.removeProperty("--comparison-fraction"),
    finish:() => requestAnimationFrame(refreshMosaicLayout),
  });
  panes.append(handle);
}
function mountScanResize(viewer, panes, interactive, signal) {
  const handle = viewResizeHandle(interactive ? "Resize scan" : "Resize images", "y", panes.id);
  const property = interactive ? "--scan-height" : "--image-pane-height";
  const size = () => panes.querySelector(interactive ? "canvas" : ".image-scroll")?.getBoundingClientRect().height ?? 0;
  let originalSize;
  handle.hidden = true;
  bindViewResize(handle, {
    axis:"y", observe:panes, size, signal,
    limits:() => {
      originalSize ??= size();
      return [Math.min(originalSize, interactive ? (narrowLayout.matches ? 136 : 180) : 120), 1200];
    },
    apply:height => {
      if (interactive && viewer.querySelector(".voxel-resizer")?.getClientRects().length) {
        const style = getComputedStyle(panes.parentElement);
        const defaultGraph = rootPixels(parseFloat(style.getPropertyValue("--voxel-default-height")));
        const plots = viewer.querySelectorAll(".voxel-trace:not([hidden]) svg");
        const adjustment = [...plots].reduce((total, plot) => total+plot.getBoundingClientRect().height-defaultGraph, 0);
        viewer.style.setProperty("--voxel-height-adjustment", `${adjustment}px`);
        height += adjustment / Number(style.getPropertyValue("--scan-rows"));
      }
      viewer.style.setProperty(property, `${height}px`);
    },
    reset:() => viewer.style.removeProperty(property),
  });
  return handle;
}
function mountVoxelPanel(viewer, signal) {
  const node = el("div", null, {class:"voxel-graphs", id:"voxel-graphs"});
  const handle = el("div", null, {class:"resize-handle voxel-resizer", role:"separator", tabindex:0,
    "aria-label":"Resize voxel signal", "aria-controls":node.id, "aria-orientation":"horizontal",
    title:"Drag up to enlarge the signal or down to enlarge the scan. Double-click to restore the default heights."});
  const toolbar = el("div", null, {class:"voxel-compare-tools", hidden:""});
  const graphs = el("div", null, {id:"voxel-traces"});
  const hint = el("small", "Each plot uses its own frame and intensity scales.", {hidden:""});
  const compare = button("Compare signals", () => {
    compareVoxelSignals = !compareVoxelSignals;
    sync();
  }, false);
  compare.setAttribute("aria-controls", graphs.id);
  toolbar.append(compare, hint);
  node.append(handle, toolbar, graphs);
  const traces = new Map();

  function sync() {
    if (signal.aborted) return;
    const paired = traces.size >= 2;
    const comparing = paired && compareVoxelSignals;
    const active = traces.get(selectedLayer()) ?? (!usesNamedLayers() && traces.values().next().value);
    toolbar.hidden = !paired;
    hint.hidden = !comparing;
    compare.setAttribute("aria-pressed", String(comparing));
    node.toggleAttribute("data-comparing", comparing);
    node.parentElement?.style.setProperty("--voxel-count", comparing ? traces.size : 1);
    for (const trace of traces.values()) {
      trace.node.hidden = !comparing && trace !== active;
      trace.sample();
    }
  }
  const plots = () => [...graphs.querySelectorAll(".voxel-trace:not([hidden]) svg")];
  bindViewResize(handle, {
    axis:"y", direction:-1, signal, observe:graphs,
    size:() => plots().reduce((height, plot) => height + plot.getBoundingClientRect().height, 0),
    limits:() => {
      const visible = plots();
      const {minHeight, maxHeight} = getComputedStyle(visible[0]);
      return [parseFloat(minHeight) * visible.length, parseFloat(maxHeight) * visible.length];
    },
    apply:height => {
      const defaultHeight = getComputedStyle(viewer).getPropertyValue("--voxel-default-height");
      const adjustment = height - rootPixels(parseFloat(defaultHeight)) * plots().length;
      viewer.style.setProperty("--voxel-height-adjustment", `${adjustment}px`);
    },
    reset:() => viewer.style.removeProperty("--voxel-height-adjustment"),
  });
  watchLayer(sync, signal);
  return {
    node,
    add(role, trace, paneSignal) {
      traces.set(role, trace);
      const layerOrder = displayedLayers();
      trace.node.dataset.layer = role;
      graphs.insertBefore(trace.node, [...graphs.children].find(child =>
        layerOrder.indexOf(child.dataset.layer) > layerOrder.indexOf(role)) || null);
      paneSignal.addEventListener("abort", () => {
        traces.delete(role);
        trace.node.remove();
        sync();
      }, {once:true});
      sync();
    },
  };
}
function frameControls(layer, view, index, signal, showLayerName, timelineParent, voxelPanel, fetchData) {
  const repeatsTitle = displayedLayers().some(role => role !== layer.role && layerLabel(role) === layer.title);
  if (repeatsTitle) {
    const qualifier = usesNamedLayers() ? layer.role : layer.role === "underlay" ? "Underlay" : "Overlay";
    layer = {...layer, title:`${layer.title} (${qualifier})`};
  }
  const group = el("div", null, {class:"frame-controls", role:"group", "aria-label":layer.title + " frames"});
  const activate = () => selectLayer(layer.role);
  const error = el("span", null, {role:"alert", id:"frame-error-" + layer.role});
  const number = el("input", null, {id:"frame-number-" + layer.role, type:"number", min:1, max:layer.frames, step:1,
    inputmode:"numeric", enterkeyhint:"go", title:"Enter a frame number and press Enter",
    "aria-label":layer.title + " frame", "aria-describedby":error.id});
  const progress = el("output", null, {class:"frame-progress", "aria-live":"off"});
  let shown = layer.frame, target = shown, playing = false, editing = false, timer, request;
  const previous = button("Prev", () => select(target - 1));
  const next = button("Next", () => select(target + 1));
  previous.setAttribute("aria-label", "Previous frame");
  next.setAttribute("aria-label", "Next frame");
  const play = button("Play", () => {
    playing = !playing;
    play.textContent = playing ? "Pause" : "Play";
    if (playing) requestFrame(shown + 1 === layer.frames ? 0 : shown + 1);
    else select(shown);
  });
  const timeline = own(task.timelines, layer.role) && mountTimeline(
    "/api/timeline/" + item.id + "/" + layer.role, layer.title, shown, () => target, frame => {
      activate();
      select(frame);
    }, signal, fetchData,
  );
  const volumePrefix = usesNamedLayers() ? "/image/" : "/";
  const voxel = mountVoxelTrace(`/api/volume/${item.id}${volumePrefix}${layer.source}/voxel/`, layer.title,
    layer.frames, shown, () => target, frame => {
      activate();
      select(frame);
    }, () => view.voxel(index), signal, fetchData);
  voxelPanel.add(layer.role, voxel, signal);
  view.onChange(voxel.sample);
  if (timeline) {
    view.timelines ??= new Map();
    view.timelines.set(layer.role, timeline);
    timelineParent.append(timeline.node);
    timeline.node.addEventListener("focusin", event => {
      if (!event.target.closest(".resize-handle")) activate();
    });
  }
  function sync() {
    if (!editing) number.value = shown + 1;
    const status = target === shown ? "" : `Loading frame ${target + 1}…`;
    progress.textContent = status ? "…" : "";
    progress.title = status;
    progress.setAttribute("aria-label", status);
    const first = target === 0, last = target === layer.frames - 1;
    if ((first && document.activeElement === previous) || (last && document.activeElement === next))
      number.focus({preventScroll:true});
    previous.disabled = first;
    next.disabled = last;
  }
  function select(index) {
    playing = false;
    play.textContent = "Play";
    requestFrame(index);
  }
  function requestFrame(index) {
    clearTimeout(timer);
    error.textContent = "";
    number.removeAttribute("aria-invalid");
    const frame = Math.min(layer.frames - 1, Math.max(0, index));
    if (request && target === frame) return;
    target = frame;
    sync();
    request?.abort();
    request = undefined;
    if (target !== shown) {
      request = new AbortController();
      void load(frame, request);
    }
  }
  async function load(frame, controller) {
    const readSignal = AbortSignal.any([signal, controller.signal]);
    try {
      if (await view.showFrame(index, frame, readSignal) && !readSignal.aborted) {
        shown = frame;
        volumeFrames.set(layer.role, frame);
        timeline?.setFrame(shown);
        voxel.setFrame(shown);
        sync();
      }
    } catch (e) {
      if (readSignal.aborted) return;
      select(shown);
      error.textContent = `Could not load frame ${frame + 1}. ${e.message}`;
    } finally {
      if (request === controller) request = undefined;
    }
    if (readSignal.aborted || !playing) return;
    if (shown + 1 === layer.frames) select(shown);
    else timer = setTimeout(() => requestFrame(shown + 1), 150);
  }
  function clearNumberError() {
    if (!number.hasAttribute("aria-invalid")) return;
    number.removeAttribute("aria-invalid");
    error.textContent = "";
  }
  function cancelEdit() {
    if (!editing) return;
    editing = false;
    clearNumberError();
    sync();
  }
  number.oninput = () => {
    editing = true;
    clearNumberError();
    if (playing) select(shown);
  };
  number.onblur = cancelEdit;
  number.onkeydown = event => {
    if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.key === "Enter") {
      event.preventDefault();
      const frame = number.valueAsNumber;
      if (!Number.isInteger(frame) || frame < 1 || frame > layer.frames) {
        number.setAttribute("aria-invalid", "true");
        error.textContent = `Enter a whole frame number from 1 to ${layer.frames}.`;
        return;
      }
      editing = false;
      select(frame - 1);
    } else if (event.key === "Escape" && editing) {
      event.preventDefault();
      cancelEdit();
    } else if (!editing && ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight"].includes(event.key)) {
      event.preventDefault();
      select(target + (["ArrowUp", "ArrowRight"].includes(event.key) ? 1 : -1));
    }
  };
  group.addEventListener("keydown", event => {
    const direction = horizontalArrowStep(event);
    if (!direction || ![previous, play, next].includes(event.target)) return;
    event.preventDefault();
    select(target + direction);
  });
  const stopPlayback = (includeManual = true) => {
    if (playing || (includeManual && target !== shown)) select(shown);
  };
  stopFramePlayback.add(stopPlayback);
  watchLayer(() => {
    const isSelected = selectedLayer() === layer.role;
    group.toggleAttribute("data-active-layer", isSelected);
    if (usesNamedLayers()) {
      group.hidden = !isSelected;
      if (timeline) timeline.node.hidden = !isSelected;
    }
  }, signal);
  group.addEventListener("focusin", activate);
  group.addEventListener("pointerdown", activate);
  signal.addEventListener("abort", () => {
    clearTimeout(timer);
    stopFramePlayback.delete(stopPlayback);
  }, {once:true});
  const toolbar = el("div", null, {class:"frame-buttons"});
  const position = el("div", null, {class:"frame-position"});
  position.style.setProperty("--frame-digits", String(layer.frames).length);
  position.append(el("label", "Frame", {for:number.id}), number, el("span", "/ " + layer.frames), progress);
  play.classList.add("frame-play");
  if (showLayerName) toolbar.append(el("strong", layer.title));
  toolbar.append(previous, play, next, position);
  group.append(toolbar, error);
  sync();
  return group;
}
async function showView(prepared = new Map(), retryPosition = false, preserveSettings = false, savedEvidence, onRestored) {
  shownMosaicColumns = undefined;
  mosaicEvidence = undefined;
  const transition = caseViewport;
  const resumePosition = Boolean(transition || retryPosition);
  geometryError = "";
  const focusedChoices = document.activeElement.closest("#modes, #displays");
  const focusedFigure = document.activeElement.closest(".figure-pickers select")?.id;
  function restoreChoiceFocus() {
    if (!focusedChoices || document.activeElement !== document.body) return;
    focusedChoices.querySelector(':scope > button[aria-pressed="true"], .layer-display > button[aria-pressed="true"]')
      ?.focus({preventScroll:true});
  }
  if (!savedEvidence) {
    for (const volume of volumes) {
      const pose = volume.pose();
      volumePositions.set(volume.positionKey, pose);
      caseCameras.set(volume.role, pose.camera);
    }
  }
  pending?.abort();
  layerListeners.clear();
  if (!preserveSettings) refreshLayerFields = undefined;
  pending = new AbortController();
  const { signal } = pending;
  void refreshCaseMetrics(item, task, signal);
  const priorRevision = item?.reviewContext?.revision;
  const reviewing = beginReviewView(item, signal, Boolean(geom));
  volumes = [];
  if (preserveSettings) refreshLayerFields?.();
  for (const id of [
    "modes",
    "displays",
    "view-notice",
    "viewer",
    "exports",
    "controls",
    "feedback",
  ]) {
    if (!preserveSettings || id !== "controls") $(id).replaceChildren();
  }
  assetInfo();
  $("settings").hidden = !item;
  $("reset-view").hidden = $("settings").hidden;
  if (!preserveSettings) $("controls").hidden = true;
  if (task.scope === "cohort" && groupReturn)
    $("exports").append(
      button("Back to case QC", () => switchTask(groupReturn)),
    );
  if (!item) {
    stateMessage(
      !task.cases.length
        ? "No assets available for this task. Open Config to check the dataset root and locate the workspace file."
        : !ordered().length ? "No matching cases."
        : anchor
          ? match(anchor)
            ? "This case is hidden by the current filters."
            : "No image available for " +
              identity({ key: anchor }) +
              (task.cases.some(c => c.key[0] === anchor[0])
                ? " with this exact selection. Choose a case from Cases."
                : " in this task. Choose a case from Cases or use Next to open the first available case.")
          : "No matching cases.",
    );
    return;
  }
  try {
    stateMessage("Loading…");
    if (task.scope === "case" && !reviewing.context) {
      await item.reviewContextPending;
      signal.throwIfAborted();
      if (reviewQueue && !reviewing.context) throw new Error(reviewing.error);
      if (priorRevision && reviewing.context?.revision !== priorRevision) {
        geom = null;
        prepared.clear();
      }
    }
    if (!geom) {
      const next = await json("/api/geometry/" + item.id, { signal });
      signal.throwIfAborted();
      geom = next;
      assetInfo();
      if (task.generated_metric_columns?.length) showCaseMetricStatus();
    }
    if (reviewing.context && reviewing.context.revision !== geom.review_revision) {
      scanChanged(reviewing);
      throw new Error(reviewing.error);
    }
    const fetchData = scanFetcher(geom, item, reviewing);
    const named = usesNamedLayers();
    if (named) namedView = resolveNamedLayers(task.images, geom, layerChoices());
    if (named) display = namedDisplay();
    if (pagedInteractiveGrid()) gridPage = Math.min(gridPage, Math.ceil(namedView.selected.length / model.interactive_grid_page_size) - 1);
    const available = named ? [display] : defaultsForDisplay();
    const isMRI = task.kind === "mri";
    const roles = !isMRI && available.length > 1 ? [...available, "side_by_side"] : available;
    if (!roles.length)
      throw new Error(
        Object.values(geom?.errors || {})[0] || "No readable assets",
      );
    if (!roles.includes(display)) {
      if (isMRI && roles.includes("combined")) display = "combined";
      else if (!named && isMRI && roles.includes("side_by_side")) display = "side_by_side";
      else display = roles[0];
    }
    const hasVolume = isMRI && (named ? Object.keys(geom.headers).length > 0 : Boolean(geom.headers.underlay || geom.headers.overlay));
    const interactive = hasVolume && mode === "interactive";
    const notices = [];
    if (isMRI && Object.values(geom.headers).some(h => h.conflicting))
      notices.push("Conflicting coded transforms. The viewer uses sform. Check the source geometry before reviewing.");
    if (isMRI && !named && mode === "interactive" && !hasVolume)
      notices.push("Only a prepared mosaic is available for this case.");
    if (isMRI && !named && !interactive && display === "side_by_side" && geom.aligned && item.assets.mask && !maskApplies(false))
      notices.push("The mask must match both grids. Showing both panes without a mask.");
    if (isMRI && !named && display === "combined" && maskOn && item.assets.mask && !maskApplies(interactive))
      notices.push("The mask is unreadable or differs from the image grids. Showing Combined without the mask.");
    if (isMRI && !named && geom.headers.underlay && geom.headers.overlay && !geom.combined) {
      const names = `${layerLabel("underlay")} and ${layerLabel("overlay")}`;
      notices.push(`${names} · ${geom.stack_error}. Use Side by side to see both images.`);
    }
    if (!named && preferredDisplay && !roles.includes(preferredDisplay)) {
      const paired = ["side_by_side", "combined"].includes(preferredDisplay);
      const missing = !named && paired && hasVolume &&
        ["underlay", "overlay"].find((role) => !item.assets[role]);
      const reason = missing ? label(task, missing) + " is missing"
        : label(task, preferredDisplay) + " is unavailable";
      notices.push(reason + " for this case. Showing " + label(task, display) + ".");
    }
    if (named) {
      const choice = layerChoices();
      if (namedView.underlay && namedView.underlay !== choice.underlay)
        notices.push(layerLabel(choice.underlay) + " is unavailable. Showing " + layerLabel(namedView.underlay) + " as underlay.");
      const missing = task.images.filter(({id}) => choice.overlays.has(id) && !Object.hasOwn(geom.headers, id));
      if (missing.length) notices.push("Unavailable for this case · " + missing.map(image =>
        `${image.name} (${unavailableImageReason(image.id)})`).join(", "));
      if (["underlay", "combined"].includes(display)) {
        const separateOnly = namedView.selected.filter(id => id !== namedView.base && !namedView.stackable.has(id));
        if (separateOnly.length) notices.push("View separately only · " + separateOnly.map(id =>
          `${layerLabel(id)} (${separateImageReason(id)})`).join(", "));
      }
    }
    if (isMRI && resamplingEvidence().resampling)
      notices.push("Different voxel grids · resampled using image headers. Verify anatomical registration.");
    $("view-notice").textContent = notices.join(" ");
    function changeMode(next) {
      preferredMode = next;
      if (mode === next) return;
      mode = next;
      mosaicReplay = undefined;
      zoom = 1;
      imageOffsets.clear();
      caseCameras.clear();
      void showView();
    }
    if (hasVolume) {
      for (const m of ["mosaic", "interactive"])
        $("modes").append(
          button(
            m === "mosaic" ? "Mosaic" : "Interactive",
            () => changeMode(m),
            m === mode,
          ),
        );
    }
    function changeDisplay(role) {
      if (display === role) {
        const open = $("displays").querySelector("details[open]");
        if (open) {
          open.open = false;
          open.firstElementChild.focus({preventScroll:true});
        }
        return;
      }
      if (role === "side_by_side" && !isMRI && available.length > 2)
        figurePair = [display, figurePair.find(value => value !== display && available.includes(value))];
      preferredDisplay = display = role;
      mosaicReplay = undefined;
      if (named) rememberImageOffsets();
      void showView(new Map(), named);
    }
    const layerToolbar = isMRI && (named || hasVolume) && showLayerDisplays(roles, signal, changeDisplay);
    if (!layerToolbar && roles.length > 1)
      for (const r of roles)
        $("displays").append(button(label(task, r), () => changeDisplay(r), display === r));
    restoreChoiceFocus();
    editSettings(preserveSettings);
    if (named && display === "empty") {
      stateMessage(Object.keys(geom.headers).length ? "Choose an underlay or an overlay." : "No readable images for this case.");
      return;
    }
    const columns = mosaicColumns();
    const pair = display === "side_by_side";
    const separate = display === "grid";
    const linkedMosaics = pair && isMRI && !interactive && alignedPanes();
    const mosaicStarts = new Map();
    let selected = displayedPanes();
    if (pair && !isMRI) {
      const first = available.includes(figurePair[0]) ? figurePair[0] : available[0];
      const second = available.includes(figurePair[1]) && figurePair[1] !== first
        ? figurePair[1] : available.find(role => role !== first);
      selected = [first, second];
    }
    const choosePane = separate || pair && interactive && (named || selected.every(role => geom.headers[role].frames > 1));
    const paneClass = pair ? "panes comparison" : separate && selected.length > 1 ? "panes separate-grid" : "panes";
    const container = el("div", null, { class: paneClass, id:"scan-panes" });
    const viewer = $("viewer");
    const voxelPanel = interactive ? mountVoxelPanel(viewer, signal) : null;
    const scanResizer = mountScanResize(viewer, container, interactive, signal);
    if (interactive) {
      const split = el("div", null, {class:"scan-voxel-layout"});
      if (separate) {
        split.style.setProperty("--grid-rows-narrow", selected.length);
        split.style.setProperty("--grid-rows-wide", Math.ceil(selected.length / 2));
      }
      split.append(container, voxelPanel.node, scanResizer);
      viewer.replaceChildren(split);
      if (pagedInteractiveGrid()) {
        const total = namedView.selected.length;
        const start = gridPage * model.interactive_grid_page_size;
        const end = start + selected.length;
        const pager = el("div", null, {class:"toolbar grid-pages", role:"group", "aria-label":"Image grid pages"});
        const move = (direction, event) => {
          gridPage += direction;
          void showView(new Map(), true);
          const sameButton = $(event.currentTarget.id);
          const otherButton = $(direction > 0 ? "previous-grid-page" : "next-grid-page");
          (sameButton?.disabled ? otherButton : sameButton)?.focus({preventScroll:true});
        };
        const previous = button("Previous images", event => move(-1, event));
        const next = button("Next images", event => move(1, event));
        previous.id = "previous-grid-page";
        next.id = "next-grid-page";
        previous.disabled = start === 0;
        next.disabled = end === total;
        pager.append(previous, el("span", `Images ${start + 1}–${end} of ${total}`, {role:"status"}), next);
        viewer.prepend(pager);
      }
    } else {
      viewer.replaceChildren(container, scanResizer);
      if (pair && !isMRI && available.length > 2) compareFigures(available, selected, focusedFigure);
    }
    const frames = selected.map(role => {
      const frame = el("figure", null, { class: "image-frame", "data-role":role });
      const caption = el("figcaption", scanLabel(role));
      if (isMRI && !interactive) {
        const hint = el("small", "Scroll for more slices", {class:"mosaic-scroll-hint"});
        hint.hidden = true;
        caption.append(hint);
      }
      frame.append(caption);
      container.append(frame);
      return frame;
    });
    if (pair) mountComparisonResize(viewer, container, frames[0], signal);
    if (isMRI && Object.keys(geom.errors).length)
      $("feedback").textContent = Object.entries(geom.errors)
        .map(([k, v]) => layerLabel(k) + ": " + v)
        .join(" · ");
    if (pair && isMRI && !alignedPanes())
      $("feedback").append(
        " Independent views · image grids or coordinate spaces differ.",
      );
    if (isMRI && Object.values(geom.headers).some((h) => h.unit === "unknown"))
      $("feedback").append(
        " Spatial unit unspecified in source; single-image coordinates assume mm.",
      );
    if (isMRI && Object.values(geom.headers).some((h) => h.fallback_transform))
      $("feedback").append(" Uncoded spatial transform · centered image-relative coordinates.");
    const loaded = new Set();
    const mosaicStatuses = new Map();
    async function drawPane(index, r, signal, onFailure) {
      const title = scanLabel(r), frame = frames[index];
      if (!interactive) {
        if (isMRI) {
          const selectedFrames = mosaicFrames(paneLayers(r));
          const frameLabel = Object.entries(selectedFrames).map(([role, number]) =>
            r === "combined" ? `${layerLabel(role)} · Frame ${number}` : `Frame ${number}`).join(" · ");
          if (frameLabel) {
            frame.dataset.frameLabel = frameLabel;
            frame.firstElementChild.append(el("small", frameLabel + " · switch to Interactive to browse frames",
              {class:"mosaic-scroll-hint"}));
          }
        }
        const scroll = el("div", null, { class: "image-scroll", tabindex:0, role:"region", "aria-label":title + " image" });
        enableImagePan(scroll);
        scroll.append(el("p", "Loading image…", { class: "empty", role: "status" }));
        frame.append(scroll);
        const replayPrepared = mosaicReplay?.prepared.includes(r);
        const {preparedMosaic, stackStatus} = await loadImage(
          scroll,
          replayPrepared ? imageUrl("output") : isMRI ? mosaicUrl(r, changes, maskOn, columns, !mosaicReplay) : imageUrl(r),
          title,
          signal,
          prepared.get(r),
          Boolean(columns),
          fetchData,
        );
        frame.toggleAttribute("data-prepared-mosaic", replayPrepared || preparedMosaic);
        mosaicStatuses.set(r, stackStatus);
        const messages = Object.entries(stackStatus).map(([id, status]) =>
          `${layerLabel(id)} ${status === "off-slice" ? "has no signal on the selected slices" :
            status === "no-finite" ? "contains no finite voxels" : "contains no nonzero finite voxels"}.`);
        if (messages.length) frame.append(el("figcaption", messages.join(" · "), {class:"location", role:"status"}));
        const offset = resumePosition && imageOffsets.get(r);
        if (offset && savedEvidence?.centers?.[r]) restoreImageCenter(scroll, savedEvidence.centers[r]);
        else if (offset) {
          // Older bookmarks and ordinary case navigation use scroll-range fractions.
          // WebKit truncates fractional offsets, including near-integer round trips.
          scroll.scrollTo(Math.round(offset.x * (scroll.scrollWidth - scroll.clientWidth)),
            Math.round(offset.y * (scroll.scrollHeight - scroll.clientHeight)));
        }
        if (linkedMosaics)
          mosaicStarts.set(scroll, {scrollLeft:scroll.scrollLeft, scrollTop:scroll.scrollTop});
      } else {
        const canvas = el("canvas", null, {
          "aria-label": title + " orthogonal views",
        });
        canvas.addEventListener("webglcontextlost", () => {
          onFailure(new Error("The browser released this interactive image."));
        }, {signal});
        const position = el("figcaption", "Loading volume…", { class: "location" });
        frame.append(canvas, position);
        const spec = paneLayers(r);
        const layers = spec.map(role => {
          const name = model.filenames[item.assets[role]];
          const masked = !named && role === "overlay" && r === "combined" && maskOn && maskApplies(true);
          const { frames } = geom.headers[role];
          const title = layerLabel(role);
          const volumeBase = "/api/volume/" + item.id + (named ? "/image/" : "/");
          if (frames > 1) {
            const source = masked ? "masked" : role;
            return {role, source, title, frames, frame:frameIndex(role),
              frameUrl:volumeBase + source + "/frame/", name:source + ".nii"};
          }
          if (masked || geom.headers[role].interactive_nifti) {
            const file = (masked ? "masked" : role) + ".nii.gz";
            return {role, title, url: volumeBase + file, name: file};
          }
          return {role, title, url: imageUrl(role), name};
        });
        const { mountVolume } = await import("/static/volume.bundle.js");
        signal.throwIfAborted();
        const settings = prepared.get(r) ?? await validatedSettings(r, changes, signal);
        const renderLayers = named ? layers.map(layer => ({
          ...layer, id:layer.role, role:isNamedOverlay(layer.role) ? "overlay" : "underlay",
          settings:Object.hasOwn(layerSettings, layer.role) ? layerSettings[layer.role] : {},
        })) : layers;
        const v = await mountVolume(canvas, position, renderLayers, settings, signal, title, setZoom,
          volumeFrameWindows, fetchData);
        signal.throwIfAborted();
        const separateMask = r !== "combined" || item.assets.mask !== item.assets.overlay;
        const outlineMask = r !== "overlay" && separateMask && geom.mask && item.assets.mask
          ? geom.headers.mask.interactive_nifti
            ? {url:"/api/volume/" + item.id + "/mask.nii.gz", name:"mask.nii.gz"}
            : {url:imageUrl("mask"), name:model.filenames[item.assets.mask]} : null;
        if (!named || renderLayers.length === 2)
          v.comparison = addImageComparison(frame, canvas, v, renderLayers, outlineMask, signal);
        const appearance = savedEvidence?.appearance?.[r];
        if (appearance) {
          if (!v.comparison) throw new Error("Saved comparison is unavailable");
          await v.comparison.restore(appearance);
          signal.throwIfAborted();
        }
        renderLayers.forEach((layer, index) => {
          if (!v.displayWindow(index).signed && (layer.role !== "overlay" || v.isBinary(index))) return;
          const id = layer.id ?? layer.role;
          const scale = mountDisplayScale(layer.title, () => v.displayWindow(index),
            () => v.hasFiniteVoxels(index) && (v.comparison?.visibleLayer() ?? selectedLayer()) === id, signal);
          frame.firstElementChild.append(scale.node);
          watchLayer(scale.sync, signal);
          v.onChange(scale.sync);
        });
        layers.forEach((layer, index) => {
          if (layer.frameUrl)
            frame.insertBefore(frameControls(layer, v, index, signal, layers.length > 1, frame, voxelPanel, fetchData), canvas);
        });
        if (layers.length === 1) {
          const activate = () => selectLayer(layers[0].role);
          canvas.addEventListener("pointerdown", activate, {signal});
          canvas.addEventListener("focus", activate, {signal});
        }
        v.positionKey = named ? (pair && alignedPanes() ? namedView.underlay : spec[0]) : geom.aligned ? "aligned" : r;
        v.role = r;
        const previousPosition = volumePositions.get(v.positionKey);
        const linkedPeer = pair && alignedPanes() ? volumes[0] : null;
        v.zoom(zoom);
        // Matching grids share a landmark, but each named pane keeps its own view.
        const camera = caseCameras.get(r) ?? previousPosition?.camera;
        if (camera || previousPosition) v.restore({camera, crosshair:previousPosition?.crosshair}, zoom);
        const savedPosition = savedGridPositions.get(r) ?? savedEvidence?.positions[r];
        if (savedPosition) {
          const fraction = Array.from(v.viewer.mm2frac(savedPosition));
          if (fraction.some(value => !Number.isFinite(value) || value < -1e-5 || value > 1 + 1e-5))
            throw new Error("Saved position is outside the image");
          v.restore({crosshair:fraction.map(value => Math.max(0, Math.min(1, value)))}, zoom);
          savedGridPositions.delete(r);
        }
        if (linkedPeer) {
          linkedPeer.viewer.doSync2d(v.viewer);
          v.viewer.drawScene();
          v.viewer.createOnLocationChange();
        }
        volumes.push(v);
        volumes.sort((a, b) => selected.indexOf(a.role) - selected.indexOf(b.role));
        refreshLayerFields?.();
      }
    }
    async function loadPane(index, retrying = false) {
      const r = selected[index], frame = frames[index];
      const attempt = new AbortController();
      const paneSignal = AbortSignal.any([signal, attempt.signal]);
      if (retrying) frame.firstElementChild.textContent = scanLabel(r);
      frame.replaceChildren(frame.firstElementChild);
      function fail(error) {
        if (paneSignal.aborted) return;
        reviewing.panes.delete(r);
        syncReviewReadiness();
        const volume = volumes.find(v => v.role === r);
        if (volume) {
          const pose = volume.pose();
          volumePositions.set(volume.positionKey, pose);
          caseCameras.set(r, pose.camera);
          volumes = volumes.filter(v => v !== volume);
        }
        if (loaded.delete(r)) {
          $("exports").replaceChildren();
          if (pair && interactive) for (const survivor of volumes) survivor.link(null);
        }
        attempt.abort();
        prepared.delete(r);
        const title = scanLabel(r);
        const failure = loadError("Cannot display " + title + ". " + error.message, "Retry " + title, () => {
          frame.tabIndex = -1;
          frame.focus({preventScroll:true});
          if (reviewing.error) reloadReviewCase(reviewing.case);
          else void loadPane(index, true);
        });
        if (interactive) failure.append(button("Switch to Mosaic", () => changeMode("mosaic")));
        const restoreFocus = frame.contains(document.activeElement);
        frame.replaceChildren(frame.firstElementChild, failure);
        if (restoreFocus) failure.querySelector("button").focus({preventScroll:true});
        refreshLayerFields?.();
      }
      try {
        await drawPane(index, r, paneSignal, fail);
        paneSignal.throwIfAborted();
      } catch (error) {
        fail(error);
        return;
      }
      if (choosePane) {
        const title = scanLabel(r), [layer] = paneLayers(r);
        const choose = button(title, () => selectLayer(layer));
        choose.className = "scan-title-select";
        choose.setAttribute("aria-label", "Inspect " + title);
        choose.title = "Inspect this image";
        frame.firstElementChild.firstChild.replaceWith(choose);
        watchLayer(() => choose.setAttribute("aria-pressed", String(selectedLayer() === layer)), paneSignal);
      }
      loaded.add(r);
      const shownRoles = paneLayers(r);
      if (!interactive && !named && r === "underlay" && item.assets.output && !geom?.headers.underlay)
        shownRoles.push("output");
      const volume = interactive ? volumes.find(v => v.role === r) : null;
      let comparedRole;
      function isReviewRoleReady(role) {
        const index = shownRoles.indexOf(role);
        if (index < 0) return false;
        const active = volume?.comparison?.visibleLayer();
        if (volume) {
          const valid = volume.hasFiniteVoxels(index) && volume.layerEnabled(index);
          // Alternating frames are one inspection. Count the required image
          // only after it was shown in this comparison, on this loaded pane.
          if (!active || !valid) comparedRole = undefined;
          else if (active === role) comparedRole = role;
          return valid && (!active || comparedRole === role);
        }
        const opacity = named ? own(layerSettings, role)?.opacity : undefined;
        const defaultOpacity = r === "combined" && index > 0 ? overlayOpacity() : 1;
        return Number(opacity ?? defaultOpacity) > 0 && mosaicStatuses.get(r)?.[role] !== "no-finite";
      }
      reviewing.panes.set(r, isReviewRoleReady);
      if (volume && reviewing.context) {
        const {required_role:required} = reviewing.context;
        let previous = isReviewRoleReady(required);
        volume.onChange(() => {
          const ready = isReviewRoleReady(required);
          if (ready !== previous) syncReviewReadiness();
          previous = ready;
        });
      }
      syncReviewReadiness();
      scanResizer.hidden = false;
      if (retrying && document.activeElement === frame)
        frame.querySelector("canvas, .image-scroll")?.focus({preventScroll:true});
      if (loaded.size === selected.length) finishView();
    }
    function finishView() {
      shownMosaicColumns = columns ?? 0;
      if (isMRI && !interactive) {
        mosaicEvidence = mosaicBookmark(selected, frames, columns);
        requestAnimationFrame(refreshMosaicLayout);
      }
      if (linkedMosaics) {
        // The first pane to finish may already have been scrolled while its peer loaded.
        const [first, second] = Array.from(loaded, role =>
          frames[selected.indexOf(role)].querySelector(".image-scroll"));
        linkMosaicScroll(first, second, mosaicStarts.get(second), signal);
        $("feedback").append(" Matching grids · same slice positions and linked scrolling.");
      }
      if (pair && interactive && alignedPanes()) {
        volumes[0].link(volumes[1]);
        volumes[1].link(volumes[0]);
        $("feedback").append(" Linked positions and pan · matching spatial grids.");
      }
      const exportStatus = el("span", null, {role:"status", class:"feedback", "aria-label":"Image export status"});
      $("exports").append(button("Export image", () => {
        exportImage(exportStatus).catch(error => {
          exportStatus.textContent = "Could not export image. " + error.message;
        });
      }), exportStatus);
      onRestored?.();
      if (isMRI) {
        const copyStatus = el("span", null, {role:"status", class:"feedback", "aria-label":"View settings status"});
        let pendingCopy;
        const copy = button("Copy view settings", async () => {
          pendingCopy?.abort();
          pendingCopy = new AbortController();
          const copySignal = AbortSignal.any([signal, pendingCopy.signal]);
          const frames = interactive
            ? Object.assign({}, ...volumes.map(volume => volume.frameSettings()))
            : mosaicFrames(selected.flatMap(pane => paneLayers(pane)));
          try {
            // Playback can advance and the active layer can change while
            // the server validates settings. Capture both with the frame.
            const layers = named ? namedSnapshot(interactive) : undefined;
            const windows = interactive && !named ? legacyWindows() : {};
            const settings = { ...await validatedSettings(display, changes, copySignal), ...windows };
            copySignal.throwIfAborted();
            if (!named) for (const key of inactiveLayerSettings(display, settings.signed_overlay)) delete settings[key];
            const mask = maskOn && maskApplies(interactive);
            const axes = ["sagittal_mm", "coronal_mm", "axial_mm"];
            if (interactive || axes.some(key => settings[key]?.length)) {
              for (const key of ["n_slices", "min_active_percent", "min_active_voxels"]) delete settings[key];
            }
            if (interactive) for (const key of [...axes, "dpi", "title"]) delete settings[key];
            if (!mask) delete settings.min_active_voxels;
            const snapshot = { task: task.name, mode: interactive ? "interactive" : "mosaic", display, mask,
              ...(pagedInteractiveGrid() ? {grid_page:gridPage} : {}),
              ...(Object.keys(frames).length ? {frames} : {}), ...settings,
              ...(named ? {layers} : {}) };
            await navigator.clipboard.writeText(JSON.stringify(snapshot, null, 2));
            if (!copySignal.aborted) copyStatus.textContent = "View settings copied.";
          } catch (e) {
            if (!copySignal.aborted) copyStatus.textContent = e.message;
          }
        });
        copy.id = "copy-view-settings";
        copy.disabled = Boolean($("apply-settings")?.disabled);
        $("exports").append(copy, copyStatus);
      }
    }
    await Promise.all(selected.map((_, index) => loadPane(index)));
    if (!signal.aborted && retryPosition && document.activeElement === $("viewer"))
      $("viewer").querySelector("canvas, .image-scroll, button")?.focus({preventScroll:true});
    return !signal.aborted && loaded.size === selected.length;
  } catch (e) {
    if (signal.aborted) return;
    if (e.status === 409) scanChanged(reviewing, e.message);
    const viewer = $("viewer");
    const error = "Cannot display this view. " + e.message;
    if (task.kind === "mri" && !geom) {
      geometryError = error;
      editSettings();
    }
    const failure = loadError(error, "Retry view", () => {
      viewer.focus({preventScroll:true});
      geom = null;
      void showView(new Map(), true);
    });
    viewer.replaceChildren(failure);
    if (document.activeElement === viewer) failure.querySelector("button").focus({preventScroll:true});
  } finally {
    if (transition && transition === caseViewport && !signal.aborted) releaseCaseViewport(true);
  }
}
async function start() {
  const linkedInstance = caseAddress.get("workspace_instance");
  const bootstrap = linkedInstance ? "?" + new URLSearchParams({workspace_instance:linkedInstance}) : "";
  model = await json("/api/workspace" + bootstrap, {headers:{"X-VoxelQC-Bootstrap":"1"}});
  missingCells = new Set(model.missing_cells);
  if (linkedInstance) {
    const url = new URL(location.href);
    url.searchParams.delete("workspace_instance");
    caseAddress.delete("workspace_instance");
    caseHistory.replace(url.pathname + url.search + url.hash);
  }
  $("dataset").textContent = model.dataset;
  if (model.standalone_table) {
    $("source-kind").textContent = "Table";
    $("source-file-label").textContent = "Source table";
  }
  $("config-name").textContent = model.config_file.split(/[\\/]/).pop();
  $("config-file").textContent = model.config_file;
  $("dataset-root").textContent = model.dataset_root;
  $("edit-workspace").hidden = !model.workspace_instance;
  $("edit-workspace").onclick = editWorkspace;
  $("review-history").hidden = !model.review_history_available;
  $("review-history").href = reviewHistoryURL();
  for (const t of model.tasks) {
    for (const c of t.cases) c.meta = Object.assign(Object.create(null), c.meta);
    labelCases(t.cases);
    caseFields.set(t.name, [
      ...new Set([...Object.keys(t.metadata_details || {}), ...t.cases.flatMap((c) => Object.keys(c.meta)),
        ...(t.generated_metric_columns ?? [])]),
    ]);
    fieldLabels.set(t.name, columnLabels(caseFields.get(t.name).map(field => {
      const detail = own(t.metadata_details, field);
      return [field, field, detail?.unit ? `${detail.name} (${detail.unit})` : detail?.name];
    }), ["Subject ID"]));
  }
  if (model.warnings.length) {
    $("warnings").hidden = false;
    $("warnings")
      .querySelector("ul")
      .append(...model.warnings.map((s) => el("li", s)));
  }
  const reviewTasks = model.tasks.filter(t => t.kind !== "group");
  options($("task"), reviewTasks.map(t => [t.name, t.name]), reviewTasks[0].name);
  $("task").onchange = () => switchTask($("task").value);
  $("query").oninput = applyFilter;
  $("filter").onchange = applyFilter;
  $("pipeline-queue").onclick = togglePipelineQueue;
  $("sort").onchange = () => {
    page = 0;
    render(false);
  };
  $("direction").onclick = () => {
    ascending = !ascending;
    render(false);
  };
  $("previous").onclick = () => navigate(-1);
  $("next").onclick = () => navigate(1);
  const layout = $("sidebar-resizer").parentElement;
  bindViewResize($("sidebar-resizer"), {
    axis:"x",
    size:() => $("case-sidebar").getBoundingClientRect().width,
    limits:() => [rootPixels(13.5), Math.min(rootPixels(26), layout.clientWidth * .44)],
    apply:width => layout.style.setProperty("--sidebar-width", `${width}px`),
    reset:() => layout.style.removeProperty("--sidebar-width"),
    finish:refreshMosaicLayout,
  });
  const caseList = $("cases"), sidebar = $("case-sidebar");
  bindViewResize($("cases-resizer"), {
    axis:"y", observe:caseList,
    size:() => caseList.getBoundingClientRect().height,
    limits:() => [Math.min(72, caseList.scrollHeight), Math.max(160, Math.min(960, caseList.scrollHeight))],
    apply:height => caseList.style.setProperty("--case-list-height", `${height}px`),
    reset:() => caseList.style.removeProperty("--case-list-height"),
  });
  bindViewResize($("case-drawer-resizer"), {
    axis:"y", direction:-1, observe:sidebar,
    size:() => sidebar.getBoundingClientRect().height,
    limits:() => [Math.min(115, innerHeight*.31), innerHeight*.7],
    apply:height => sidebar.style.setProperty("--drawer-height", `${height}px`),
    reset:() => sidebar.style.removeProperty("--drawer-height"),
  });
  // Keep the loading pane's space until a click on the fields beneath it
  // completes, even if the first image finishes decoding during the press.
  function holdViewerDuringPress(event) {
    const viewer = $("viewer");
    if (!event.isPrimary || event.button !== 0 || (!caseViewport && !viewer.querySelector(".empty"))) return;
    const pressed = new AbortController();
    // A case change also releases the space held for the preceding visit's
    // flag details and other panels. Keep those rows until the same release.
    const rows = [...viewer.parentElement.querySelectorAll(":scope > .case-reserve, #review-readiness")]
      .filter(row => row.offsetHeight);
    for (const row of rows) {
      row.style.setProperty("--press-height", row.getBoundingClientRect().height + "px");
      row.classList.add("hold-space");
    }
    viewer.style.height = viewer.getBoundingClientRect().height + "px";
    viewer.style.overflow = "clip";
    function release() {
      pressed.abort();
      for (const row of rows) {
        row.classList.remove("hold-space");
        row.style.removeProperty("--press-height");
      }
      viewer.style.removeProperty("height");
      viewer.style.removeProperty("overflow");
    }
    window.addEventListener("blur", release, {signal:pressed.signal});
    for (const type of ["pointerup", "pointercancel"])
      window.addEventListener(type, release, {capture:true, signal:pressed.signal});
  }
  $("metadata").addEventListener("pointerdown", holdViewerDuringPress);
  $("supporting-figures").addEventListener("pointerdown", holdViewerDuringPress);
  bindToolbarMenus($("case-toolbar"));
  keepFocusedScanVisible($("viewer"), $("case-toolbar"), sidebar);
  new ResizeObserver(refreshMosaicLayout).observe($("viewer"));
  new ResizeObserver(() => {
    document.documentElement.style.setProperty("--case-nav-height", $("case-toolbar").offsetHeight + "px");
  }).observe($("case-toolbar"));
  new ResizeObserver(() => {
    const drawer = $("case-sidebar").getBoundingClientRect();
    const covered = drawer.height ? Math.ceil(drawer.height + parseFloat(getComputedStyle(document.documentElement).fontSize)) : 0;
    document.documentElement.style.setProperty("--case-drawer-height", covered + "px");
  }).observe($("case-sidebar"));
  $("settings").onclick = () => toggleSidebar(true);
  $("close-drawer").onclick = closeSidebar;
  $("reset-view").onclick = () => {
    taskLayers.delete(task.name);
    preferredMode = undefined;
    resetView();
    void showView();
  };
  $("reviewbar").addEventListener("keydown", event => {
    if (event.repeat && event.key === "Enter" && event.target.matches("#pass-review, #flag-review"))
      event.preventDefault();
  });
  $("csv").onclick = exportReviews;
  $("group-link").onclick = openGroupQC;
  window.addEventListener("focus", () => {
    if (pending) void refreshCaseMetrics(item, task, pending.signal);
  });
  setSidebar(!narrowLayout.matches);
  $("sidebar").onclick = () => toggleSidebar(false);
  document.addEventListener("focusin", uncoverDrawerFocus);
  document.addEventListener("click", focusCaseWorkspace);
  // Let an open dialog or an in-progress frame edit handle Escape first.
  document.addEventListener("keydown", (e) => {
    if (e.isComposing) return;
    if (e.key === "Escape" && !e.defaultPrevented && sidebarOpen && $("case-sidebar").getBoundingClientRect().height &&
        !e.target.closest("dialog[open], details.layer-dropdown[open]")) {
      const desktopControl = !e.target.matches("input, textarea, select") &&
        (e.target === document.body || e.target.closest("#case-sidebar, #sidebar-resizer, #settings, #sidebar, #reset-view"));
      if (narrowLayout.matches || desktopControl) {
        e.preventDefault();
        closeSidebar();
      } else if (e.target === $("query") && e.target.value) {
        // WebKit leaves search inputs unchanged on Escape.
        e.preventDefault();
        e.target.value = "";
        applyFilter();
      }
    }
  });
  document.addEventListener("keydown", (e) => {
    const direction = horizontalArrowStep(e);
    if (task.scope !== "case" || !direction || document.querySelector("dialog[open]") ||
        (e.target !== $("case-toolbar") && !e.target.closest("#previous, #next, #case-tools .case"))) return;
    e.preventDefault();
    e.stopPropagation();
    navigate(direction);
  }, true);
  const caseId = caseAddress.get("case");
  const linked = caseId && model.tasks.find(t => t.cases.some(c => c.id === caseId));
  if (caseAddress.has("review_queue")) {
    const saved = groupReturnURL && linked && loadReviewQueue(caseAddress);
    if (saved) {
      const found = new Map();
      for (const t of model.tasks.filter(t => t.scope === "case")) {
        for (const c of t.cases) if (saved.has(c.id)) found.set(c.id, {item: c, task: t.name});
      }
      if (found.size === saved.size) {
        reviewQueue = new Map([...saved].map(([id, entry]) => [id, {...entry, ...found.get(id)}]));
        mixedQueue = new Set(Array.from(found.values(), entry => entry.task)).size > 1;
        queuedCases = Array.from(reviewQueue.values(), entry => entry.item);
        $("case-filters").hidden = true;
        $("task").disabled = true;
      }
    }
    if (!reviewQueue) {
      $("queue-notice").hidden = false;
      $("queue-notice").textContent = "This review queue is unavailable. Return to Group QC to start it again.";
    }
  }
  restoreDraftLinks();
  const restored = !caseId && reviewTasks.find(t => t.name === caseAddress.get("review_task"));
  const anchorId = restored ? caseAddress.get("anchor_case") : caseId;
  const priorCase = anchorId && reviewTasks.find(t => t.scope === "case" && t.cases.some(c => c.id === anchorId));
  if (priorCase) rememberCase(priorCase.cases.find(c => c.id === anchorId));
  $("workspace-load").hidden = true;
  $("workspace").hidden = false;
  switchTask((linked || restored || reviewTasks.find(t => t.cases.length) || reviewTasks[0]).name,
    reviewQueue?.get(caseId).item);
}
start().catch(error => {
  $("workspace").hidden = true;
  const opening = $("workspace-load");
  opening.hidden = false;
  opening.replaceChildren(loadError("Could not open the workspace. " + error.message,
    "Retry workspace", () => location.reload()));
});
