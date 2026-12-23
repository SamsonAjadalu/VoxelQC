import {fetchOk} from "./http.js";
import {identifierText} from "./chart-values.js";

const $ = id => document.getElementById(id);
const token = document.querySelector('meta[name="voxelqc-builder"]').content;
const editing = Boolean(document.querySelector('meta[name="voxelqc-editing"]'));
const endpoint = "/api/builder/";
const tasks = [];
const reservedNames = new Set();
let current, chosenRoot, browsedRoot, parentFolder, suggestions = [], discovered = [], scanTimer;
let browseRevision = 0, scanRevision = 0;
let nextId = 0, preview, revision = 0, page = 0, pageRequest = 0, previewing = false, previousSavePath;

async function api(path, body) {
  const options = {headers:{"X-VoxelQC-Builder":token}};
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
function invalidatePreview() {
  revision++;
  preview = undefined;
  $("workspace-preview").hidden = true;
  status("preview-status", "");
}

async function browse(path) {
  const attempt = ++browseRevision;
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
    renderSuggestions();
    warnings("scan-warnings", result.warnings);
    status("scan-status", `${result.files.toLocaleString()} supported files · ${discovered.length.toLocaleString()} path suggestions`);
  } else if (result.state !== "idle") {
    status("scan-status", result.state === "failed" ? result.error : "Discovery cancelled. You can enter paths manually.");
  }
  return busy;
}
function pollScan(attempt) {
  clearTimeout(scanTimer);
  scanTimer = setTimeout(async () => {
    try {
      const result = await api("discovery");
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
  clearTimeout(scanTimer);
  $("find-files").disabled = true;
  try {
    warnings("scan-warnings", []);
    const result = await api("discovery", {root:$("folder-path").value});
    if (attempt === scanRevision && displayScan(result)) pollScan(attempt);
  } catch (error) {
    if (attempt !== scanRevision) return;
    status("scan-status", error.message);
    $("find-files").disabled = false;
  }
};
$("cancel-scan").onclick = async () => {
  const attempt = ++scanRevision;
  clearTimeout(scanTimer);
  $("cancel-scan").disabled = true;
  try {
    const result = await api("discovery/cancel", {});
    if (attempt === scanRevision && displayScan(result)) pollScan(attempt);
  } catch (error) {
    if (attempt !== scanRevision) return;
    status("scan-status", error.message);
    $("cancel-scan").disabled = false;
    pollScan(attempt);
  }
};

function addTask() {
  let number = tasks.length + 1;
  while (reservedNames.has(`Review ${number}`) || tasks.some(task => task.name === `Review ${number}`)) number++;
  current = {key:String(++nextId), name:`Review ${number}`, files:[], underlay:null, overlays:[], mode:"mosaic", display:"grid"};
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
}
$("task-picker").onchange = () => {
  current = tasks.find(task => task.key === $("task-picker").value);
  renderTask();
};
$("task-name").oninput = () => {
  current.name = $("task-name").value;
  taskOptions();
  invalidatePreview();
};
$("add-task").onclick = addTask;
$("remove-task").onclick = () => {
  const index = tasks.indexOf(current);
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
    const name = labelledInput("Name", row.name, value => {row.name = value; renderView(); invalidatePreview();},
      {"aria-label":`${prefix} ${index + 1} name`});
    const path = node("label", row.reference ? "Built-in reference" : "Path");
    const pathField = node("textarea", undefined, {"aria-label":`${prefix} ${index + 1} path`,
      rows:String(Math.min(3, row.path.split("\n").length)), autocomplete:"off"});
    pathField.value = row.path;
    pathField.readOnly = Boolean(row.reference);
    pathField.oninput = () => {row.path = pathField.value; invalidatePreview();};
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
  $("starting-view").hidden = !images.length;
  const label = row => row.name.trim() || "Unnamed image";
  options($("starting-underlay"), [["","None"], ...images.map(row => [row.key, label(row)])], current.underlay ?? "");
  $("starting-overlays").replaceChildren(...images.map(row => {
    const field = node("label");
    const checkbox = node("input", undefined, {type:"checkbox"});
    checkbox.disabled = row.key === current.underlay;
    checkbox.checked = current.overlays.includes(row.key);
    checkbox.onchange = () => {
      if (checkbox.checked) current.overlays.push(row.key);
      else current.overlays = current.overlays.filter(key => key !== row.key);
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

async function previewPage() {
  if (!preview) return;
  const request = ++pageRequest, currentPreview = preview;
  const task = preview.tasks.find(row => row.name === $("preview-task").value);
  status("preview-counts", `${task.cases.toLocaleString()} ${task.scope === "case" ? "cases" : "fixed sets"} · ` +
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
  $("preview-workspace").disabled = true;
  status("preview-status", "Matching files…");
  try {
    const result = await api("preview", {root:chosenRoot, tasks});
    if (revision !== start) return;
    preview = result;
    warnings("preview-warnings", result.warnings);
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
    $("preview-workspace").disabled = false;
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
  try {
    const draft = await api("draft");
    for (const name of draft.reserved_names) reservedNames.add(name);
    tasks.push(...draft.tasks);
    if (tasks.length) {
      current = tasks.find(task => task.name === draft.selected_task) ?? tasks[0];
      chooseRoot(draft.root);
      renderTask();
    }
  } catch (error) {
    status("edit-status", error.message);
  }
}
await browse($("folder-path").value);
const initialScan = scanRevision;
try {
  const result = await api("discovery");
  if (initialScan === scanRevision && displayScan(result)) pollScan(initialScan);
} catch (error) {
  if (initialScan === scanRevision) status("scan-status", error.message);
}
