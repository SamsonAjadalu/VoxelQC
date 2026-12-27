import {queueCandidates, showTasks, showPreview, exportQueue} from "./group-queue-preview.js";
import {identifierText, parseNumber, trimCell} from "./chart-values.js";
import {fetchOk, workspaceOptions} from "./http.js";
import {saveReviewQueue, loadReviewQueue} from "./group-review-queue.js";

const byId = id => document.getElementById(id);
const fields = ["column", "match", "value", "min", "max"];
const blank = {column: "", match: "exact", value: "", min: "", max: ""};
const escaped = {"\\":"\\\\", "\r":"\\r", "\n":"\\n"};
const unescaped = {"\\":"\\", r:"\r", n:"\n"};
const displayValue = value => value.replace(/[\\\r\n]/g, char => escaped[char]);
const exactValue = value => value.replace(/\\([\\rn])/g, (_, char) => unescaped[char]);

export function createGroupQueue(data, query, label, {exactFields, categoryCell, onLaunch, onChange, persistQueue}) {
  const details = byId("review-queue");
  const form = byId("queue-filter");
  const controls = Object.fromEntries(fields.map(field => [field, byId("queue-" + field)]));
  const suggestions = byId("queue-values");
  const whitespaceHint = byId("queue-whitespace");
  const open = byId("queue-open"), download = byId("queue-export"), clear = byId("queue-clear");
  const remaining = byId("queue-unreviewed");
  const resume = byId("queue-resume"), choices = byId("queue-choices");
  const pick = byId("queue-pick"), selection = byId("queue-selection");
  const selectionKey = "voxelqc.group.selection." + data.table_key;
  const summary = byId("queue-summary"), message = byId("queue-message");
  const columns = new Set(data.fields.map(field => field.name));
  const metrics = new Set(data.fields.filter(field => field.kind === "metric").map(field => field.name));
  const numeric = new Set(data.numeric_fields || metrics);
  const missing = (value, column) => categoryCell(value, column) === null;
  const cellText = (value, column) => exactFields.has(column) ? (value ?? "") : trimCell(value);
  const hasInspectionOnly = data.rows.some(row => row.case_id && row.reviewable === false);
  let filter, matches, entries = [], dirty = false, checking = false, stale = "";
  let filterVersion = 0, candidates, reviews, pending, manualToken, resumeToken, resumeCase;
  let tasks = new Set();
  const needsChoice = () => candidates?.tasks.size > 0 && !tasks.size;
  const isManual = () => Boolean(!filter && matches?.size);
  const selectionIdentity = () => JSON.stringify([data.table_key, filter || manualToken, ...tasks]);
  const unreviewed = ({id}) => (reviews[id]?.status || "Unreviewed") === "Unreviewed";
  const noneLeft = "No unreviewed scans remain in this selection.";
  const setMessage = text => { message.textContent = stale || text; };

  controls.column.add(new Option("Choose a column", ""));
  for (const column of columns) controls.column.add(new Option(label(column), column));
  function readControls() {
    const values = Object.fromEntries(fields.map(field => [field, controls[field].value]));
    values.value = cellText(exactValue(values.value), values.column);
    for (const key of ["min", "max"]) values[key] = values[key].trim();
    return values;
  }
  function updateControls(columnChanged = false) {
    const column = controls.column.value;
    const range = numeric.has(column);
    controls.match.querySelector('[value="range"]').disabled = !range;
    if (columnChanged || (!range && controls.match.value === "range")) {
      controls.match.value = range && metrics.has(column) ? "range" : "exact";
    }
    const exact = controls.match.value === "exact";
    byId("queue-exact").hidden = !exact;
    byId("queue-lower").hidden = byId("queue-upper").hidden = controls.match.value !== "range";
    suggestions.replaceChildren();
    whitespaceHint.hidden = true;
    if (exact && column) {
      const values = new Set();
      for (const row of data.rows) {
        const value = cellText(row.values[column], column);
        if (!missing(value, column)) values.add(displayValue(value));
        if (values.size === 100) break;
      }
      suggestions.append(...Array.from(values).sort().map(value =>
        new Option(exactFields.has(column) ? identifierText(value) : value, value)));
      whitespaceHint.hidden = ![...values].some(value => value.includes("\\"));
    }
  }
  function updateActions() {
    const count = reviews ? entries.reduce((n, entry) => n + Number(unreviewed(entry)), 0) : 0;
    open.textContent = `Start all (${entries.length.toLocaleString()})`;
    remaining.textContent = `Start unreviewed (${!reviews && entries.length ? "…" : count.toLocaleString()})`;
    open.disabled = dirty || checking || stale || !entries.length || !reviews;
    remaining.disabled = open.disabled || !count;
    if (count && message.textContent === noneLeft) setMessage("");
    resume.disabled = matches ? open.disabled : dirty || checking || stale || !resumeCase;
    resume.hidden = !resumeCase;
    download.disabled = dirty || checking || Boolean(pending) || stale || !matches?.size || needsChoice();
    clear.disabled = !matches && !dirty && !resumeCase;
    selection.hidden = !isManual();
    if (isManual()) selection.textContent = `Preview queue (${matches.size.toLocaleString()})`;
  }
  function apply(next) {
    const {column, match, value, min, max} = next;
    if (!columns.has(column) || !["exact", "range", "missing"].includes(match)) throw new Error("Choose a column and match type.");
    if (match === "exact" && !value) throw new Error("Enter a value to match.");
    // A rounded Number can merge distinct subject IDs. Keep integer
    // identifiers exact, including the bounds saved in a bookmark.
    function rangeValue(raw) {
      const n = parseNumber(raw);
      if (n === null || !exactFields.has(column) || Math.abs(n) <= Number.MAX_SAFE_INTEGER) return n;
      const text = trimCell(raw);
      if (/^[+-]?[0-9]+$/.test(text)) return BigInt(text);
      throw new Error("Use Exact value for identifiers outside the safe numeric range.");
    }
    const lower = match === "range" && min ? rangeValue(min) : -Infinity;
    const upper = match === "range" && max ? rangeValue(max) : Infinity;
    if (match === "range" && (!numeric.has(column) || (!min && !max) || lower === null || upper === null || lower > upper)) {
      throw new Error("Enter a valid minimum, maximum, or both. Use a decimal point, for example 0.25.");
    }
    const selected = new Set();
    for (const [index, row] of data.rows.entries()) {
      const cell = cellText(row.values[column], column);
      const measurement = match === "range" ? rangeValue(cell) : null;
      const included = match === "exact" ? cell === value : match === "missing" ? missing(cell, column) :
        measurement !== null && measurement >= lower && measurement <= upper;
      if (included) selected.add(index);
    }
    filter = {...blank, column, match, ...(match === "range" ? {min, max} : match === "exact" ? {value} : {})};
    matches = selected;
  }
  function preview() {
    showPreview(data, entries, candidates?.unresolved || [], reviews, needsChoice());
  }
  function chooseTasks() {
    entries = !candidates.tasks.size ? candidates.entries : candidates.entries.filter(entry => tasks.has(entry.task));
    preview();
    updateActions();
  }
  function rebuild(restore = false) {
    filterVersion++;
    dirty = false;
    resumeCase = resumeToken = undefined;
    const choicePending = needsChoice();
    candidates = queueCandidates(data, matches);
    const requested = restore ? query.getAll("queue_for") : [];
    // Never substitute the remaining task for a saved task that disappeared.
    if (requested.some(task => !candidates.tasks.has(task))) {
      candidates = matches = filter = manualToken = undefined;
      dirty = true;
      updateActions();
      throw new Error("A selected task no longer matches these rows. Check the available scans and apply the filter or select rows again.");
    }
    const changedTasks = [...tasks].some(task => !candidates.tasks.has(task));
    const alternate = data.workspace && data.shared_tasks?.length > 1 && candidates.tasks.size === 1 && !candidates.tasks.has(data.name);
    const confirm = alternate || (isManual() && (choicePending || changedTasks)) || (restore && query.has("queue_choose"));
    tasks = new Set(candidates.tasks.size === 1 && !confirm ? candidates.tasks.keys() : requested);
    showTasks(candidates.tasks, tasks, confirm);
    const count = candidates.entries.length.toLocaleString();
    const selected = isManual() ? "selected" : "matching";
    const rowLabel = data.row_unit && matches.size === 1 ? "row" : "rows";
    const caseLabel = data.row_unit && candidates.entries.length === 1 ? "case" : "cases";
    summary.textContent = `${matches.size.toLocaleString()} ${selected} ${rowLabel} · ${count} ${hasInspectionOnly ? "reviewable" : "linked"} ${caseLabel}. Charts keep all rows for reference.`;
    chooseTasks();
    if (restore && query.has("queue_resume")) {
      const id = query.get("queue_case"), token = query.get("queue_resume");
      const saved = loadReviewQueue(new URLSearchParams({case:id, review_queue:token,
        workspace_key:data.workspace_key, queue_revision:data.table_revision}), {candidates:entries, selection:selectionIdentity()});
      if (saved) {
        resumeCase = entries.find(entry => entry.id === id);
        resumeToken = token;
        updateActions();
      }
    }
    if (filter || !reviews) checkDecisions();
  }
  function checkDecisions() {
    if (!candidates?.entries.length || pending || stale) return;
    reviews = undefined;
    preview();
    pending = checkQueue(true).then(result => {
      reviews = result.reviews;
      if (!dirty && message.textContent.startsWith("Could not check saved decisions.")) setMessage("");
      preview();
    }).catch(error => {
      if (error.status === 409) stale = error.message;
      setMessage("Could not check saved decisions. " + error.message);
      byId("queue-preview").hidden = true;
      byId("queue-scans").hidden = true;
    }).finally(() => {
      pending = undefined;
      updateActions();
    });
    updateActions();
  }
  window.addEventListener("focus", () => {
    if (details.open && !checking) checkDecisions();
  });
  details.addEventListener("toggle", () => {
    if (details.open && !checking && !dirty) checkDecisions();
  });
  function resetForm() {
    for (const field of fields) controls[field].value = blank[field];
    updateControls();
  }
  function toggleRow(index) {
    if (filter || dirty) resetForm();
    filter = undefined;
    matches ??= new Set();
    if (matches.has(index)) matches.delete(index);
    else matches.add(index);
    if (!matches.size) {
      resetSelection();
      return;
    }
    setMessage("");
    // Positions only have meaning in this exact table revision. Store them
    // in the tab, keeping potentially large selections out of shared links.
    try {
      manualToken = crypto.randomUUID();
      sessionStorage.setItem(selectionKey, JSON.stringify({token:manualToken,
        revision:data.table_revision, rows:[...matches]}));
    } catch {
      manualToken = undefined;
      setMessage("This browser cannot remember the selection after navigation.");
    }
    rebuild();
    onChange();
  }
  if (query.has("queue_column") || query.has("queue_selection")) {
    details.open = true;
    try {
      if (query.get("queue_table") !== data.table_key) throw new Error("This filter belongs to another table.");
      if (query.has("queue_selection")) {
        const saved = JSON.parse(sessionStorage.getItem(selectionKey));
        if (saved?.token !== query.get("queue_selection") || saved.revision !== data.table_revision ||
            !Array.isArray(saved.rows) || !saved.rows.every(i => Number.isSafeInteger(i) && data.rows[i])) {
          throw new Error("This selection is unavailable. Select rows again in the current table.");
        }
        manualToken = saved.token;
        matches = new Set(saved.rows);
      } else {
        apply(Object.fromEntries(fields.map(field => [field, query.get("queue_" + field) ?? blank[field]])));
        for (const field of fields) controls[field].value = field === "value" ? displayValue(filter[field]) : filter[field];
      }
      rebuild(true);
    } catch (error) {
      setMessage(error.message);
    }
  }
  // Continue review restores an exact list, without inventing a filter or
  // selecting extra scans linked to those rows. Back can still resume this tab.
  if (!matches && query.has("queue_saved") && query.get("table_key") === data.table_key) {
    const id = query.get("queue_case"), token = query.get("queue_saved");
    const saved = loadReviewQueue(new URLSearchParams({case:id, review_queue:token,
      workspace_key:data.workspace_key, queue_revision:data.table_revision}));
    if (saved && [...saved.values()].every(entry => data.rows[entry.row]?.row_key === entry.key)) {
      resumeCase = saved.get(id);
      resumeToken = token;
      details.open = true;
      summary.textContent = `This tab · Case ${[...saved.keys()].indexOf(id) + 1} of ${saved.size.toLocaleString()} in review queue.`;
      updateActions();
    }
  }
  updateControls();
  if (query.get("focus") === "queue") requestAnimationFrame(() => controls.column.focus({preventScroll: true}));

  form.addEventListener("input", event => {
    if (event.target === controls.column || event.target === controls.match) updateControls(event.target === controls.column);
    filterVersion++;
    dirty = true;
    setMessage("Apply the filter to update the queue.");
    updateActions();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    try {
      apply(readControls());
      rebuild();
      setMessage("");
      onChange();
    } catch (error) {
      setMessage(error.message);
    }
  });
  function resetSelection() {
    filterVersion++;
    filter = matches = candidates = resumeCase = resumeToken = manualToken = undefined;
    entries = [];
    tasks.clear();
    dirty = false;
    resetForm();
    showTasks(new Map(), tasks);
    preview();
    updateActions();
    setMessage("");
    summary.textContent = "Choose a column to select runs for review.";
    onChange();
  }
  clear.addEventListener("click", () => {
    resetSelection();
    controls.column.focus();
  });
  pick.addEventListener("click", () => {
    const active = pick.getAttribute("aria-pressed") !== "true";
    pick.setAttribute("aria-pressed", String(active));
    byId("pick-help").hidden = !active;
    byId("open-overlap").textContent = active ? "Toggle selected row" : "Open selected row";
  });
  selection.addEventListener("click", () => {
    details.open = true;
    details.querySelector("summary").focus();
    details.scrollIntoView({block:"start"});
  });
  function taskChange() {
    filterVersion++;
    resumeCase = resumeToken = undefined;
    tasks = new Set([...choices.querySelectorAll("input:checked")].map(node => node.value));
    chooseTasks();
    onChange();
  }
  choices.addEventListener("change", taskChange);
  byId("queue-all").addEventListener("click", () => {
    for (const input of choices.querySelectorAll("input")) input.checked = true;
    taskChange();
  });
  byId("queue-scans").addEventListener("toggle", preview);
  async function checkQueue(includeReviews) {
    const params = new URLSearchParams({table_key:data.table_key, table_revision:data.table_revision});
    const task = query.get("task");
    if (task !== null) params.set("task", task);
    if (includeReviews) params.set("reviews", "1");
    const result = await (await fetchOk("/api/group/queue?" + params, workspaceOptions(data.workspace_key,
      {signal:AbortSignal.timeout(30_000)}, data.workspace_instance))).json();
    if (includeReviews && (!result?.reviews || typeof result.reviews !== "object" || Array.isArray(result.reviews))) {
      throw new Error("Saved decisions are unavailable. Try again.");
    }
    return result;
  }
  async function launch(mode) {
    const version = filterVersion;
    checking = true;
    updateActions();
    try {
      const unreviewedOnly = mode === "unreviewed";
      const result = await checkQueue(unreviewedOnly);
      if (version !== filterVersion) return;
      if (mode !== "resume") {
        if (unreviewedOnly) {
          reviews = result.reviews;
          preview();
        }
        const selected = unreviewedOnly ? entries.filter(unreviewed) : entries;
        if (!selected.length) {
          setMessage(noneLeft);
          return;
        }
        setMessage("Saving review queue…");
        const token = await saveReviewQueue(data.workspace_key, selected, data.table_revision,
          unreviewedOnly ? selectionIdentity() : undefined, () => persistQueue(selected, unreviewedOnly));
        if (version !== filterVersion) return;
        setMessage("");
        resumeToken = token;
        resumeCase = selected[0];
      }
      onLaunch(resumeCase, resumeToken);
    } catch (error) {
      if (error.status === 409) stale = error.message;
      if (version !== filterVersion && !stale) return;
      setMessage("Could not start the queue. " + error.message);
      if (error.status === 422) checkDecisions();
    } finally {
      checking = false;
      updateActions();
    }
  }
  remaining.addEventListener("click", () => launch("unreviewed"));
  open.addEventListener("click", () => launch("all"));
  resume.addEventListener("click", () => launch("resume"));
  download.addEventListener("click", async () => {
    const version = filterVersion;
    checking = true;
    updateActions();
    try {
      const result = await checkQueue(true);
      if (version !== filterVersion) return;
      reviews = result.reviews;
      preview();
      exportQueue(data, entries, candidates.unresolved, reviews);
      if (!dirty) setMessage("Queue CSV downloaded.");
    } catch (error) {
      if (error.status === 409) stale = error.message;
      setMessage("Could not export the queue. " + error.message);
    } finally {
      checking = false;
      updateActions();
    }
  });

  return {
    toggleRow,
    checkCurrent:() => checkQueue(false),
    isManual,
    picking:() => pick.getAttribute("aria-pressed") === "true",
    report() {
      if (matches) return {filter, matched: matches.size};
    },
    matches(index) {
      return matches?.has(index);
    },
    writeURL(params) {
      if (!matches) {
        if (resumeCase) {
          params.set("queue_saved", resumeToken);
          params.set("queue_case", resumeCase.id);
          params.set("table_key", data.table_key);
        }
        return;
      }
      params.set("queue_table", data.table_key);
      if (filter) {
        for (const field of fields) if (filter[field]) params.set("queue_" + field, filter[field]);
      } else if (manualToken) params.set("queue_selection", manualToken);
      for (const name of tasks) params.append("queue_for", name);
      if (needsChoice()) params.set("queue_choose", "1");
      if (resumeCase) {
        params.set("queue_resume", resumeToken);
        params.set("queue_case", resumeCase.id);
      }
    },
    highlight(...charts) {
      for (const chart of charts) {
        if (!matches && !chart.hasAttribute("data-queue-filtered")) continue;
        chart.toggleAttribute("data-queue-filtered", !!matches);
        for (const point of chart.querySelectorAll("[data-row]")) {
          point.toggleAttribute("data-queue-match", !!matches?.has(Number(point.dataset.row)));
        }
      }
    },
  };
}
