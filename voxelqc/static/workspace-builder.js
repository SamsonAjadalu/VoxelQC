import {fetchOk} from "./http.js";
import {identifierText} from "./chart-values.js";
import {showInputMatches} from "./input-matches.js";

const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="voxelqc-builder"]').content;
const editing = Boolean(document.querySelector('meta[name="voxelqc-editing"]'));
const endpoint = "/api/builder/";
const tasks = [];
const metadata = [];
const headerInfo = new WeakMap();
const overlayOrder = new WeakMap();
const suggestionsWithNames = new WeakSet();
const reservedNames = new Set();
let legacyMetadata;
let current, chosenRoot, browsedRoot, parentFolder, suggestions = [], discovered = [], scanTimer;
// Resume this history entry's scan on reload, never another tab's latest scan.
let discoveryId = history.state?.discoveryId;
let browseRevision = 0, scanRevision = 0, selectingRoot = false;
let nextId = 0, preview, revision = 0, page = 0, pageRequest = 0, previewing = false, previousSavePath;

async function api(path, body, scanId) {
  const options = {headers:{"X-VoxelQC-Builder":token}};
  if (scanId) options.headers["X-VoxelQC-Discovery"] = scanId;
  if (body !== undefined) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  return (await fetchOk(endpoint + path, options)).json();
}
function node(tag, text, attrs = {}) {
  const value = document.createElement(tag);
  if (text !== undefined) value.textContent = text;
  for (const [key, contents] of Object.entries(attrs)) value.setAttribute(key, contents);
  return value;
}
function status(id, message) { $(id).textContent = message; }
function folderJoin(folder, name) { return folder.replace(/\/$/, "") + "/" + name; }
function options(select, entries, selected) {
  select.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
  if (selected !== undefined) select.value = selected;
}
function warnings(id, messages) {
  $(id).replaceChildren(...messages.map(message => node("li", message)));
  $(id).hidden = !messages.length;
}
function updatePreviewButton() {
  $("preview-workspace").disabled = selectingRoot || previewing || $("add-table").disabled;
}
function invalidatePreview() {
  revision++;
  preview = undefined;
  $("workspace-preview").hidden = true;
  status("preview-status", "");
}

async function browse(path) {
  const attempt = ++browseRevision;
  // Discovery reads this field. A slow listing must not leave the previous
  // dataset active after Open folder or Parent folder.
  $("folder-path").value = path;
  if (path !== browsedRoot) {
    $("folder-list").replaceChildren();
    $("open-folder").disabled = true;
    $("parent-folder").disabled = true;
  }
  status("folder-status", "Opening folder…");
  try {
    const result = await api("folders?" + new URLSearchParams({path}));
    if (attempt !== browseRevision) return;
    browsedRoot = result.path;
    parentFolder = result.parent;
    $("folder-path").value = browsedRoot;
    options($("folder-list"), result.names.map(name => [name, identifierText(name)]));
    $("open-folder").disabled = !result.names.length;
    $("parent-folder").disabled = parentFolder === browsedRoot;
    status("folder-status", result.count > result.names.length
      ? `Showing ${result.names.length} of ${result.count} subfolders. Enter a folder path to open the others.`
      : result.count ? "" : "No subfolders");
  } catch (error) {
    if (attempt === browseRevision) status("folder-status", error.message);
  }
}
$("browse-form").onsubmit = event => {event.preventDefault(); browse($("folder-path").value);};
$("folder-path").addEventListener("input", () => {
  // Typing or choosing a different folder supersedes any pending listing.
  browseRevision++;
  status("folder-status", "");
});
$("parent-folder").onclick = () => browse(parentFolder);
function openFolder() {
  if ($("folder-list").value) browse(folderJoin(browsedRoot, $("folder-list").value));
}
$("open-folder").onclick = openFolder;
$("folder-list").ondblclick = openFolder;

function chooseRoot(root) {
  if (root === chosenRoot) return;
  chosenRoot = root;
  discovered = [];
  $("metadata-path").value = "";
  status("metadata-status", "");
  tableFiles([]);
  renderSuggestions();
  status("selected-root", identifierText(root));
  $("task-setup").hidden = false;
  if (!tasks.length) addTask();
  invalidatePreview();
}

function displayScan(result) {
  const busy = ["running", "cancelling"].includes(result.state);
  $("find-files").disabled = busy;
  $("cancel-scan").hidden = !busy;
  $("cancel-scan").disabled = result.state === "cancelling";
  if (result.root) chooseRoot(result.root);
  if (busy) {
    const progress = `${result.files.toLocaleString()} files · ${result.folders.toLocaleString()} folders checked`;
    status("scan-status", (result.state === "cancelling" ? "Cancelling · " : "Finding files · ") + progress);
  } else if (result.state === "done") {
    discovered = result.suggestions;
    tableFiles(result.tables);
    renderSuggestions();
    warnings("scan-warnings", result.warnings);
    status("scan-status", `${result.files.toLocaleString()} supported files · ${discovered.length.toLocaleString()} path suggestions` +
      (result.tables.length ? ` · ${result.tables.length.toLocaleString()} CSV or TSV files` : ""));
  } else if (result.state !== "idle") {
    status("scan-status", result.state === "failed" ? result.error : "Discovery cancelled. You can enter paths manually.");
  }
  return busy;
}
function pollScan(attempt) {
  clearTimeout(scanTimer);
  scanTimer = setTimeout(async () => {
    try {
      const result = await api("discovery", undefined, discoveryId);
      if (attempt !== scanRevision) return;
      if (displayScan(result)) pollScan(attempt);
    } catch (error) {
      if (attempt !== scanRevision) return;
      status("scan-status", error.message);
      $("find-files").disabled = false;
      $("cancel-scan").hidden = true;
    }
  }, 350);
}
$("find-files").onclick = async () => {
  const attempt = ++scanRevision;
  // Retire any existing or in-flight preview before the first response.
  // Manual setup can resume once the server confirms the root, even if
  // discovery is still walking the dataset.
  selectingRoot = true;
  invalidatePreview();
  updatePreviewButton();
  clearTimeout(scanTimer);
  $("find-files").disabled = true;
  try {
    warnings("scan-warnings", []);
    const result = await api("discovery", {root:$("folder-path").value});
    if (attempt !== scanRevision) return;
    discoveryId = result.id;
    history.replaceState({...history.state, discoveryId}, "");
    if (displayScan(result)) pollScan(attempt);
  } catch (error) {
    if (attempt !== scanRevision) return;
    status("scan-status", error.message);
    $("find-files").disabled = false;
  } finally {
    if (attempt === scanRevision) {
      selectingRoot = false;
      updatePreviewButton();
    }
  }
};
$("cancel-scan").onclick = async () => {
  const attempt = ++scanRevision;
  clearTimeout(scanTimer);
  $("cancel-scan").disabled = true;
  try {
    const result = await api("discovery/cancel", {}, discoveryId);
    if (attempt === scanRevision && displayScan(result)) pollScan(attempt);
  } catch (error) {
    if (attempt !== scanRevision) return;
    status("scan-status", error.message);
    if (error.status === 409) {
      $("find-files").disabled = false;
      $("cancel-scan").hidden = true;
      return;
    }
    $("cancel-scan").disabled = false;
    pollScan(attempt);
  }
};

function addTask() {
  let number = tasks.length + 1;
  while (reservedNames.has(`Review ${number}`) || tasks.some(task => task.name === `Review ${number}`)) number++;
  current = {key:String(++nextId), name:`Review ${number}`, files:[], ratings:[], metrics:[],
    underlay:null, overlays:[], mode:"mosaic", display:"grid"};
  tasks.push(current);
  renderTask();
  invalidatePreview();
}
function taskOptions() {
  options($("task-picker"), tasks.map(task => [task.key, task.name || "Unnamed task"]), current.key);
  $("remove-task").disabled = tasks.length === 1;
}
function renderTask() {
  taskOptions();
  $("task-name").value = current.name;
  renderFiles();
  renderView();
  renderRatings();
}
$("task-picker").onchange = () => {
  current = tasks.find(task => task.key === $("task-picker").value);
  renderTask();
};
$("task-name").oninput = () => {
  current.name = $("task-name").value;
  taskOptions();
  renderTables();
  invalidatePreview();
};
$("add-task").onclick = addTask;
$("remove-task").onclick = () => {
  const index = tasks.indexOf(current);
  for (const table of metadata) {
    if (table.tasks) table.tasks = table.tasks.filter(key => key !== current.key);
  }
  tasks.splice(index, 1);
  current = tasks[Math.min(index, tasks.length - 1)];
  renderTask();
  invalidatePreview();
};

function renderSuggestions() {
  const query = $("pattern-search").value.trim().toLowerCase();
  suggestions = discovered.filter(row => row.path.toLowerCase().includes(query));
  const previous = $("path-suggestions").value;
  options($("path-suggestions"), suggestions.map(row => [row.path, `${identifierText(row.path)} · ${row.count} file${row.count === 1 ? "" : "s"}`]));
  if (suggestions.some(row => row.path === previous)) $("path-suggestions").value = previous;
  $("add-suggestion").disabled = !suggestions.length;
  suggestionDetail();
}
function suggestionDetail() {
  const row = suggestions.find(row => row.path === $("path-suggestions").value);
  status("suggestion-detail", row ? [`Example: ${identifierText(row.example)}`, row.note].filter(Boolean).join(" · ")
    : "Enter a path manually if the desired file is not listed.");
}
$("pattern-search").oninput = renderSuggestions;
$("path-suggestions").onchange = suggestionDetail;
function labelFor(path) {
  const leaf = path.split("/").at(-1).replace(/\.(nii\.gz|nii|mgz|mgh|png|jpeg|jpg|svg)$/i, "");
  return leaf.replace(/(?:^|_)(?:sub|ses|run)-\{(?:subject|session|run)\}/g, "")
    .replace(/\{(?:subject|session|run)\}/g, "").replace(/[_-]+/g, " ").trim() || "Image";
}
function addFile(kind, path = "") {
  const key = String(++nextId);
  const row = {key, kind, path, name:path ? labelFor(path) : kind === "image" ? "MRI image" : "Figure"};
  if (!path) {
    // Manual paths have no filename yet. Reserve existing labels as displayed
    // and number only the new default, leaving user-entered names intact.
    const names = new Set(current.files.map(file => file.name.trim().replace(/\s+/g, " ")));
    const base = row.name;
    for (let number = 2; names.has(row.name); number++) row.name = base + " " + number;
  } else {
    // Disambiguate generated labels only. Existing and hand-edited names
    // retain their exact spelling, as do the image keys used by ratings.
    const matches = current.files.filter(file => file.name === row.name);
    const base = row.name;
    suggestionsWithNames.add(row);
    if (matches.length) {
      for (const file of [...matches, row]) {
        if (!suggestionsWithNames.has(file)) continue;
        const folder = file.path.split("/").slice(0,-1).reverse().find(part => !part.includes("{"));
        const label = folder ? base + " (" + folder + ")" : base;
        let unique = label, number = 2;
        while (current.files.some(other => other !== file && other.name === unique))
          unique = label + " " + number++;
        file.name = unique;
      }
    }
  }
  if (kind === "image") {
    if (!current.files.some(file => file.kind === "image")) current.underlay = key;
    else current.overlays.push(key);
  }
  current.files.push(row);
  renderFiles();
  renderView();
  invalidatePreview();
}
$("add-suggestion").onclick = () => {
  const row = suggestions.find(row => row.path === $("path-suggestions").value);
  if (row) addFile(row.kind, row.path);
};
$("add-image").onclick = () => addFile("image");
$("add-figure").onclick = () => addFile("figure");

function labelledInput(label, value, oninput, attrs = {}) {
  const field = node("label", label);
  const input = node("input", undefined, {autocomplete:"off", ...attrs});
  input.value = value;
  input.oninput = () => oninput(input.value);
  field.append(input);
  return field;
}
function renderFiles() {
  $("task-files").replaceChildren(...current.files.map((row, index) => {
    const container = node("div", undefined, {class:"builder-file"});
    const prefix = row.kind === "image" ? "MRI" : "Figure";
    const name = labelledInput("Name", row.name, value => {suggestionsWithNames.delete(row); row.name = value; renderView(); invalidatePreview();},
      {"aria-label":`${prefix} ${index + 1} name`});
    const path = node("label", row.reference ? "Built-in reference" : "Path");
    const pathField = node("textarea", undefined, {"aria-label":`${prefix} ${index + 1} path`,
      rows:String(Math.min(3, row.path.split("\n").length)), autocomplete:"off"});
    pathField.value = row.path;
    pathField.readOnly = Boolean(row.reference);
    pathField.oninput = () => {row.path = pathField.value; updateScope(); invalidatePreview();};
    path.append(pathField);
    const remove = node("button", "Remove", {type:"button", "aria-label":`Remove ${prefix} ${index + 1}`});
    remove.onclick = () => {
      current.files.splice(index, 1);
      if (current.underlay === row.key) current.underlay = null;
      current.overlays = current.overlays.filter(key => key !== row.key);
      renderFiles(); renderView(); invalidatePreview();
    };
    container.append(node("span", prefix, {class:"muted"}), name, path, remove);
    return container;
  }));
}
function renderView() {
  const images = current.files.filter(row => row.kind === "image");
  updateScope();
  renderMeasurements(images);
  $("starting-view").hidden = !images.length;
  const label = row => row.name.trim() || "Unnamed image";
  options($("starting-underlay"), [["","None"], ...images.map(row => [row.key, label(row)])], current.underlay ?? "");
  // The first checked overlay is the required review image when there
  // is no underlay. Remember its configured position, even while unchecked.
  if (!overlayOrder.has(current)) overlayOrder.set(current, [...current.overlays]);
  const order = overlayOrder.get(current);
  for (const key of current.overlays) if (!order.includes(key)) order.push(key);
  $("starting-overlays").replaceChildren(...images.map(row => {
    const field = node("label");
    const checkbox = node("input", undefined, {type:"checkbox"});
    checkbox.disabled = row.key === current.underlay;
    checkbox.checked = current.overlays.includes(row.key);
    checkbox.onchange = () => {
      if (checkbox.checked && !order.includes(row.key)) order.push(row.key);
      current.overlays = order.filter(key => key === row.key ? checkbox.checked : current.overlays.includes(key));
      invalidatePreview();
    };
    field.append(checkbox, node("span", label(row)));
    return field;
  }));
  $("starting-mode").value = current.mode;
  const displays = [["grid", "View separately"], ["combined", "Stack"]];
  const additional = {underlay:"Underlay", overlay:"Overlay", side_by_side:"Side by side"};
  if (Object.hasOwn(additional, current.display)) displays.push([current.display, additional[current.display]]);
  options($("starting-display"), displays, current.display);
}
$("starting-underlay").onchange = () => {
  current.underlay = $("starting-underlay").value || null;
  current.overlays = current.overlays.filter(key => key !== current.underlay);
  renderView();
  invalidatePreview();
};
$("starting-mode").onchange = () => {current.mode = $("starting-mode").value; invalidatePreview();};
$("starting-display").onchange = () => {current.display = $("starting-display").value; invalidatePreview();};

function action(label, click, accessible = label) {
  const button = node("button", label, {type:"button", "aria-label":accessible});
  button.onclick = click;
  return button;
}
function choice(label, value, entries, change) {
  const field = node("label", label);
  const select = node("select");
  if (value && !entries.some(([key]) => key === value)) entries.push([value, `Missing · ${identifierText(value)}`]);
  options(select, entries, value ?? "");
  select.onchange = () => {change(select.value); invalidatePreview();};
  field.append(select);
  return field;
}
function property(row, key, label, attrs = {}) {
  return labelledInput(label, row[key] ?? "", value => {row[key] = value; invalidatePreview();}, attrs);
}
function removeItem(rows, row, name, render) {
  return action("Remove", () => {
    rows.splice(rows.indexOf(row), 1);
    render();
    invalidatePreview();
  }, "Remove " + name);
}
function box(...children) {
  const group = node("div", undefined, {class:"builder-fields builder-block"});
  group.append(...children);
  return group;
}
function line(...children) {
  const fields = node("div", undefined, {class:"builder-line"});
  fields.append(...children);
  return fields;
}
function hasCases(task) {
  const kind = task.files.some(row => row.kind === "image") ? "image" : "figure";
  return task.files.some(row => row.kind === kind && row.path.includes("{subject}"));
}
function updateScope() {
  $("add-criterion").disabled = !hasCases(current);
  $("ratings-unavailable").hidden = hasCases(current);
  renderTables();
}

function renderRatings() {
  const rows = current.ratings;
  status("rating-count", rows.length ? `· ${rows.length} for this task` : "· optional");
  $("rating-criteria").replaceChildren(...rows.map((row, index) => {
    const types = [["text", "Text"], ["score", "Numeric"], ["pair", "Score and label"]];
    const card = box(line(property(row, "name", "Criterion name"),
      choice("Choice type", row.type, types, value => {row.type = value; renderRatings();}),
      removeItem(rows, row, `criterion ${index + 1}`, renderRatings)));
    if (row.id) card.append(node("small", `Criterion ID · ${row.id}`));
    row.choices.forEach((item, i) => {
      const fields = line();
      if (row.type !== "text") fields.append(property(item, "score", `Score ${i + 1}`, {inputmode:"decimal"}));
      if (row.type !== "score") fields.append(property(item, "label", `Label ${i + 1}`));
      fields.append(removeItem(row.choices, item, `choice ${i + 1}`, renderRatings));
      card.append(fields);
    });
    card.append(line(action("Add choice", () => {row.choices.push({}); renderRatings(); invalidatePreview();})));
    return card;
  }));
}
$("add-criterion").onclick = () => {
  current.ratings.push({name:"", type:"text", choices:[{}, {}]});
  renderRatings();
  invalidatePreview();
  $("rating-criteria").lastElementChild.querySelector("input").focus();
};

const measurements = [
  ["image", "Image intensity", "Image dimensions, spacing and intensity statistics."],
  ["mask", "Mask volume", "Active voxels and volume in a 3D binary mask."],
  ["overlap", "Mask overlap", "Dice, Jaccard and volume difference for two aligned binary masks."],
  ["correlation", "Image correlation", "Pearson correlation between registered 3D images of the same contrast."],
  ["temporal", "Temporal quality", "Mean tSNR and DVARS for a 4D image with at least two frames."],
];
function renderMeasurements(images = current.files.filter(row => row.kind === "image")) {
  const rows = current.metrics;
  $("task-metrics").hidden = !images.length && !rows.length;
  $("add-measurement").disabled = !images.length;
  status("metric-count", rows.length ? `· ${rows.length} for this task` : "· optional");
  const inputs = images.map((row, i) => [row.key, `${i + 1} · ${row.name || "Unnamed image"}`]);
  $("metric-definitions").replaceChildren(...rows.map((row, index) => {
    const paired = ["overlap", "correlation"].includes(row.type);
    const mask = ["mask", "overlap"].includes(row.type);
    const type = choice("Measurement type", row.type, measurements.map(([key, label]) => [key, label]), value => {
      row.type = value;
      if (!["correlation", "overlap"].includes(value)) delete row.second;
      if (["mask", "overlap"].includes(value)) delete row.mask;
      renderMeasurements();
    });
    function input(label, field, prompt = "Choose an image") {
      return choice(label, row[field], [["", prompt], ...inputs], value => {row[field] = value;});
    }
    const selections = line(input(mask ? "Mask" : "Image", "image"));
    if (paired) selections.append(input(mask ? "Second mask" : "Second image", "second"));
    if (!mask) selections.append(input("Region mask", "mask", "None · whole image"));
    return box(line(property(row, "name", "Measurement name"), type,
      removeItem(rows, row, `measurement ${index + 1}`, renderMeasurements)),
      node("small", measurements.find(([key]) => key === row.type)[2]), selections);
  }));
}
$("add-measurement").onclick = () => {
  current.metrics.push({name:"", type:"image", image:current.underlay ?? ""});
  renderMeasurements();
  invalidatePreview();
  $("metric-definitions").lastElementChild.querySelector("input").focus();
};

function tableFiles(files) {
  $("discovered-table-label").hidden = !files.length;
  options($("metadata-files"), [["", "Choose a file"], ...files.map(file => [file, identifierText(file)])]);
}
$("metadata-files").onchange = () => {$("metadata-path").value = $("metadata-files").value;};
$("metadata-path").oninput = () => {$("metadata-files").value = "";};

$("add-table").onclick = async () => {
  const root = chosenRoot, file = $("metadata-path").value;
  invalidatePreview();
  $("add-table").disabled = true;
  updatePreviewButton();
  status("metadata-status", "Reading table headers…");
  let message = "";
  try {
    const result = await api("metadata", {root, file});
    if (chosenRoot !== root || $("metadata-path").value !== file) return;
    const base = file.split("/").at(-1).replace(/\.(csv|tsv)$/i, "").replace(/[_-]+/g, " ").trim() || "Table";
    const row = {file, name:base[0].toUpperCase() + base.slice(1), ...result.suggested};
    metadata.push(row);
    headerInfo.set(row, result);
    renderTables();
    invalidatePreview();
    $("metadata-path").value = $("metadata-files").value = "";
    $("metadata-tables").lastElementChild.querySelector("input").focus();
  } catch (error) {
    if (root === chosenRoot && file === $("metadata-path").value) message = error.message;
  } finally {
    $("add-table").disabled = false;
    updatePreviewButton();
    status("metadata-status", message);
  }
};

function taskScope(row) {
  const field = choice("Apply table to", row.tasks ? "some" : "all",
    [["all", "All case tasks"], ["some", "Selected tasks"]], scope => {
      if (scope === "all") delete row.tasks;
      else row.tasks = hasCases(current) ? [current.key] : [];
      renderTables();
    });
  const controls = line(field);
  if (!row.tasks) return controls;
  const tasksList = node("div", undefined, {class:"builder-checks"});
  for (const task of tasks) {
    const label = node("label");
    const check = node("input", undefined, {type:"checkbox"});
    check.checked = row.tasks.includes(task.key);
    check.disabled = !check.checked && !hasCases(task);
    check.onchange = () => {
      if (check.checked) row.tasks.push(task.key);
      else row.tasks = row.tasks.filter(key => key !== task.key);
      invalidatePreview();
    };
    label.append(check, node("span", (task.name || "Unnamed task") + (hasCases(task) ? "" : " (needs {subject})")));
    tasksList.append(label);
  }
  controls.append(tasksList);
  return controls;
}

function metricDetails(row, headers) {
  const identifiers = [row.subject_column, row.session_column, row.run_column];
  const fields = headers.filter(column => !identifiers.includes(column));
  const columns = fields.map(column => [column, identifierText(column)]);
  const container = node("div", undefined, {class:"builder-fields"});
  for (const detail of row.details ?? []) {
    container.append(line(
      choice("Metric column", detail.column, [["", "Choose a column"], ...columns], value => {detail.column = value;}),
      property(detail, "name", "Metric label"), property(detail, "unit", "Unit"),
      property(detail, "description", "Description"),
      removeItem(row.details, detail, "metric details", renderTables)));
  }
  const add = action("Add metric details", () => {
    (row.details ??= []).push({column:""});
    renderTables();
    invalidatePreview();
  });
  add.disabled = !fields.length;
  container.append(line(add));
  return container;
}

function tableCard(row, legacyTitle) {
  if (!headerInfo.has(row)) {
    // Headers are display hints. Only confirmed mappings go back to Preview.
    headerInfo.set(row, {headers:row.headers, error:row.error});
    delete row.headers;
    delete row.error;
  }
  const info = headerInfo.get(row);
  const file = labelledInput("CSV or TSV path", row.file, value => {
    row.file = value;
    invalidatePreview();
  });
  const report = node("small", info.error ?? "", {role:"status"});
  const refresh = action("Read headers", async () => {
    const root = chosenRoot, filename = row.file;
    invalidatePreview();
    const pending = {headers:info.headers, error:"Reading table headers…"};
    headerInfo.set(row, pending);
    renderTables();
    let result;
    try {
      result = await api("metadata", {root, file:filename});
    } catch (error) {
      result = {headers:info.headers, error:error.message};
    }
    if (headerInfo.get(row) !== pending) return;
    headerInfo.set(row, root === chosenRoot && filename === row.file ? result : info);
    renderTables();
  });
  const card = box();
  if (legacyTitle) card.append(node("h3", legacyTitle));
  const source = line(file, refresh);
  if (!legacyTitle) {
    source.prepend(property(row, "name", "Table name"));
    source.append(removeItem(metadata, row, "table", renderTables));
  }
  card.append(source, report);
  const identifiers = line();
  for (const field of ["Subject", "Session", "Run"]) {
    const key = field.toLowerCase() + "_column";
    const fields = info.headers.map(column => [column, identifierText(column)]);
    identifiers.append(choice(field + " column", row[key], [["", key === "subject_column" ? "Choose a column" : "None"],
      ...fields], value => {row[key] = value; renderTables();}));
  }
  card.append(identifiers);
  if (!legacyTitle) card.append(taskScope(row), metricDetails(row, info.headers));
  return card;
}
function renderTables() {
  const cards = [];
  if (legacyMetadata) cards.push(tableCard(legacyMetadata, "Existing shared table"));
  for (const task of tasks) {
    if (task.legacy_metadata) cards.push(tableCard(task.legacy_metadata, `Existing task table · ${task.name}`));
  }
  cards.push(...metadata.map(row => tableCard(row)));
  $("metadata-tables").replaceChildren(...cards);
  $("legacy-shared").hidden = !legacyMetadata;
  $("table-picker").hidden = Boolean(legacyMetadata);
  status("metadata-count", cards.length ? `· ${cards.length} in this workspace` : "· optional for the workspace");
}
function previewTables(tables) {
  const entries = Object.entries(tables);
  const examples = [];
  $("metadata-preview").hidden = !entries.length;
  const header = node("tr"), head = node("thead"), body = node("tbody");
  for (const title of ["Table", "Rows", "Matched", "Unused", "Duplicate rows", "Incomplete", "Scans without a match"])
    header.append(node("th", title, {scope:"col"}));
  head.append(header);
  for (const [name, counts] of entries) {
    const row = node("tr");
    row.append(node("th", identifierText(name), {scope:"row"}));
    for (const field of ["total", "matched", "unused", "duplicates", "incomplete", "missing"])
      row.append(node("td", counts[field].toLocaleString()));
    body.append(row);
    if (counts.examples.length) examples.push(`${identifierText(name)} · ${counts.examples.join(" · ")}`);
  }
  $("metadata-summary").replaceChildren(head, body);
  return examples;
}

async function previewPage() {
  if (!preview) return;
  const request = ++pageRequest, currentPreview = preview;
  const task = preview.tasks.find(row => row.name === $("preview-task").value);
  showInputMatches($("input-matches"), preview.input_matches, task, true);
  status("preview-counts", `${task.cases.toLocaleString()} ${task.scope === "case" ? "cases" : "fixed sets"} · ` +
    (task.required ? "Required for Pass: " + task.required + " · " : "") +
    task.roles.map(role => `${role.name} ${role.matched}/${task.cases} found${role.shared ? " (shared across cases)" : ""}`).join(" · "));
  $("preview-prev").disabled = true;
  $("preview-next").disabled = true;
  $("preview-table").replaceChildren();
  try {
    const data = await api("preview?" + new URLSearchParams({token:preview.token, task:task.name, page:String(page)}));
    if (preview !== currentPreview || request !== pageRequest) return;
    const header = node("thead"), titles = node("tr");
    for (const title of ["Subject","Session","Run", ...task.roles.map(role => role.name)]) titles.append(node("th", title, {scope:"col"}));
    header.append(titles);
    const body = node("tbody");
    for (const item of data.cases) {
      const row = node("tr");
      for (const id of item.key) row.append(node("td", id ? identifierText(id) : "—"));
      for (const role of task.roles) {
        const path = Object.hasOwn(item.files, role.id) ? item.files[role.id] : undefined;
        row.append(node("td", path ? identifierText(path) : "Missing", {class:path ? "" : "muted"}));
      }
      body.append(row);
    }
    $("preview-table").append(header, body);
    const start = data.page * data.page_size;
    status("preview-page", data.total ? `${start + 1}–${start + data.cases.length} of ${data.total}` : "0 cases");
    $("preview-prev").disabled = !data.page;
    $("preview-next").disabled = start + data.cases.length >= data.total;
  } catch (error) {
    if (request === pageRequest) status("preview-page", error.message);
  }
}
$("preview-task").onchange = () => {page = 0; previewPage();};
$("preview-prev").onclick = () => {page--; previewPage();};
$("preview-next").onclick = () => {page++; previewPage();};
$("preview-workspace").onclick = async () => {
  if (previewing) return;
  previewing = true;
  invalidatePreview();
  const start = revision;
  updatePreviewButton();
  status("preview-status", "Matching files…");
  try {
    const result = await api("preview", {root:chosenRoot, tasks, metadata, legacy_metadata:legacyMetadata});
    if (revision !== start) return;
    preview = result;
    const examples = previewTables(result.metadata);
    warnings("preview-warnings", [...result.warnings, ...examples]);
    options($("preview-task"), result.tasks.map(task => [task.name, task.name]));
    if (result.tasks.some(task => task.name === current.name)) $("preview-task").value = current.name;
    $("workspace-yaml").value = result.yaml;
    if (!$("save-path").value || $("save-path").value === previousSavePath)
      $("save-path").value = result.save_path;
    previousSavePath = result.save_path;
    $("save-workspace").disabled = !result.can_save;
    status("save-status", $("save-workspace").disabled ? "Correct tasks with no matched files and preview again." : "");
    $("workspace-preview").hidden = false;
    status("preview-status", "Preview ready");
    page = 0;
    await previewPage();
  } catch (error) {
    if (revision === start) status("preview-status", error.message);
  } finally {
    previewing = false;
    updatePreviewButton();
  }
};
$("download-yaml").onclick = () => {
  if (!preview) return;
  const url = URL.createObjectURL(new Blob([preview.yaml], {type:"application/yaml"}));
  const link = node("a", undefined, {href:url, download:"workspace.yaml"});
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
};
$("save-form").onsubmit = async event => {
  event.preventDefault();
  if (!preview) return;
  $("save-workspace").disabled = true;
  if (editing) $("cancel-edit").disabled = true;
  $("task-setup").inert = true;
  $("folder-heading").parentElement.inert = true;
  status("save-status", "Saving and opening the workspace…");
  try {
    const result = await api("save", {token:preview.token, path:$("save-path").value});
    location.replace(result.url);
  } catch (error) {
    status("save-status", error.message);
    $("save-workspace").disabled = false;
    if (editing) $("cancel-edit").disabled = false;
    $("task-setup").inert = false;
    $("folder-heading").parentElement.inert = false;
  }
};

if (editing) {
  $("cancel-edit").onclick = async () => {
    $("cancel-edit").disabled = true;
    try {
      const result = await api("cancel", {});
      const previous = document.referrer ? new URL(document.referrer) : null;
      if (previous?.origin === location.origin && previous.pathname + previous.search === result.url && history.length > 1)
        history.back();
      else location.replace(result.url);
    } catch (error) {
      if ([403, 409].includes(error.status)) location.replace("/");
      else {
        status("edit-status", error.message);
        $("cancel-edit").disabled = false;
      }
    }
  };
}

async function loadDraft() {
  // Discovery creates a blank task when none exist. Never let it run against
  // an incomplete editor, which would replace the existing YAML on save.
  try {
    const draft = await api("draft");
    if (!draft.tasks?.length) throw new Error("No review tasks were loaded.");
    for (const name of draft.reserved_names) reservedNames.add(name);
    legacyMetadata = draft.legacy_metadata;
    metadata.push(...draft.metadata ?? []);
    tasks.push(...draft.tasks);
    current = tasks.find(task => task.name === draft.selected_task) ?? tasks[0];
    chooseRoot(draft.root);
    renderTask();
    status("edit-status", "");
    $("find-files").disabled = false;
    return true;
  } catch (error) {
    $("task-setup").hidden = true;
    status("edit-status", `Could not load the workspace. Reload the editor or cancel. ${error.message}`);
    return false;
  }
}

if (!editing || await loadDraft()) {
  if (discoveryId && !editing) {
    try {
      const result = await api("discovery", undefined, discoveryId);
      if (!scanRevision && !browseRevision) {
        if (result.root) $("folder-path").value = result.root;
        if (displayScan(result)) pollScan(scanRevision);
      }
    } catch (error) {
      if (!scanRevision) status("scan-status", error.message);
    }
  }
  if (!browseRevision) await browse($("folder-path").value);
}
