import {categoryValue, identifierText, parseNumber} from "./chart-values.js";
import {fetchOk, workspaceOptions} from "./http.js";
import {saveReviewQueue} from "./group-review-queue.js";

const byId = id => document.getElementById(id);
const fields = ["column", "match", "value", "min", "max"];
const blank = {column: "", match: "exact", value: "", min: "", max: ""};
const escaped = {"\\":"\\\\", "\r":"\\r", "\n":"\\n"};
const unescaped = {"\\":"\\", r:"\r", n:"\n"};
const displayValue = value => value.replace(/[\\\r\n]/g, char => escaped[char]);
const exactValue = value => value.replace(/\\([\\rn])/g, (_, char) => unescaped[char]);

function csvCell(raw) {
  const value = String(raw ?? "");
  // Preserve numeric values, and keep spreadsheet formula-like text inert.
  const text = /^[\s\uFEFF]*[=+@＝＋＠－-]|^[\t\r\n]/.test(value) && parseNumber(value) === null ? "'" + value : value;
  return `"${text.replaceAll('"', '""')}"`;
}

function exportRows(data, rows, reviews) {
  const fields = data.fields.map(field => field.name);
  const reviewFields = ["row", "case_id", "status", "reason", "notes"];
  let prefix = "review_";
  while (reviewFields.some(field => fields.includes(prefix + field))) prefix = "_" + prefix;
  const lines = [[...reviewFields.map(field => prefix + field), ...fields]];
  for (const index of rows) {
    const {values, case_id: id, reviewable} = data.rows[index];
    const review = reviewable !== false ? reviews[id] : undefined;
    const activeFlag = review?.status === "Flagged";
    lines.push([index + 1, id, id ? reviewable === false ? "Inspection only" : review?.status || "Unreviewed" : "No linked case",
      activeFlag ? review.reason : "", activeFlag ? review.notes : "", ...fields.map(field => values[field])]);
  }
  const blob = new Blob([lines.map(row => row.map(csvCell).join(",")).join("\r\n") + "\r\n"], {type: "text/csv;charset=utf-8"});
  const url = URL.createObjectURL(blob);
  const link = Object.assign(document.createElement("a"), {href: url, download: "voxelqc_review_queue.csv"});
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function createGroupQueue(data, query, label, {onLaunch, onChange}) {
  const details = byId("review-queue");
  const form = byId("queue-filter");
  const controls = Object.fromEntries(fields.map(field => [field, byId("queue-" + field)]));
  const suggestions = byId("queue-values");
  const whitespaceHint = byId("queue-whitespace");
  const open = byId("queue-open"), download = byId("queue-export"), clear = byId("queue-clear");
  const summary = byId("queue-summary"), message = byId("queue-message");
  const columns = new Set(data.fields.map(field => field.name));
  const metrics = new Set(data.fields.filter(field => field.kind === "metric").map(field => field.name));
  const identifiers = new Set(data.fields.filter(field => field.kind === "identifier").map(field => field.name));
  const numeric = new Set(data.numeric_fields || metrics);
  const missingCells = new Set(data.missing_cells);
  const missing = (value, column) => categoryValue(value, metrics.has(column), missingCells, identifiers.has(column)) === null;
  const cellText = (value, column) => identifiers.has(column) ? (value ?? "") : (value ?? "").trim();
  const hasInspectionOnly = data.rows.some(row => row.case_id && row.reviewable === false);
  let filter, matches, entries = [], dirty = false, checking = false, stale = "";
  let filterVersion = 0;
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
        new Option(identifiers.has(column) ? identifierText(value) : value, value)));
      whitespaceHint.hidden = ![...values].some(value => value.includes("\\"));
    }
  }
  function updateActions() {
    open.disabled = dirty || checking || stale || !entries.length;
    download.disabled = dirty || checking || stale || !matches?.size;
    clear.disabled = !filter && !dirty;
  }
  function apply(next) {
    const {column, match, value, min, max} = next;
    if (!columns.has(column) || !["exact", "range", "missing"].includes(match)) throw new Error("Choose a column and match type.");
    if (match === "exact" && !value) throw new Error("Enter a value to match.");
    const lower = min ? parseNumber(min) : -Infinity;
    const upper = max ? parseNumber(max) : Infinity;
    if (match === "range" && (!numeric.has(column) || (!min && !max) || lower === null || upper === null || lower > upper)) {
      throw new Error("Enter a valid minimum, maximum, or both. Use a decimal point, for example 0.25.");
    }
    filter = {...blank, column, match, ...(match === "range" ? {min, max} : match === "exact" ? {value} : {})};
    matches = new Set();
    const byCase = new Map();
    for (const [index, row] of data.rows.entries()) {
      const cell = cellText(row.values[column], column);
      const measurement = match === "range" ? parseNumber(cell) : null;
      const included = match === "exact" ? cell === value : match === "missing" ? missing(cell, column) :
        measurement !== null && measurement >= lower && measurement <= upper;
      if (!included) continue;
      matches.add(index);
      if (row.case_id && row.reviewable !== false && row.row_key && !byCase.has(row.case_id)) {
        byCase.set(row.case_id, {id: row.case_id, key: row.row_key, row: index});
      }
    }
    entries = [...byCase.values()];
    dirty = false;
    summary.textContent = `${matches.size.toLocaleString()} matching rows · ${entries.length.toLocaleString()} ${hasInspectionOnly ? "reviewable" : "linked"} cases. Charts keep all rows for reference.`;
    updateActions();
  }

  if (query.has("queue_column")) {
    details.open = true;
    try {
      if (query.get("queue_table") !== data.table_key) throw new Error("This filter belongs to another table.");
      apply(Object.fromEntries(fields.map(field => [field, query.get("queue_" + field) ?? blank[field]])));
      for (const field of fields) controls[field].value = field === "value" ? displayValue(filter[field]) : filter[field];
    } catch (error) {
      setMessage(error.message);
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
      filterVersion++;
      setMessage("");
      onChange();
    } catch (error) {
      setMessage(error.message);
    }
  });
  clear.addEventListener("click", () => {
    filterVersion++;
    filter = undefined;
    matches = undefined;
    entries = [];
    dirty = false;
    for (const field of fields) controls[field].value = blank[field];
    updateControls();
    updateActions();
    setMessage("");
    summary.textContent = "Choose a column to select runs for review.";
    controls.column.focus();
    onChange();
  });
  async function checkQueue(includeReviews) {
    const params = new URLSearchParams({table_key:data.table_key, table_revision:data.table_revision});
    const task = query.get("task");
    if (task !== null) params.set("task", task);
    if (includeReviews) params.set("reviews", "1");
    return (await fetchOk("/api/group/queue?" + params, workspaceOptions(data.workspace_key,
      {signal:AbortSignal.timeout(30_000)}, data.workspace_instance))).json();
  }
  open.addEventListener("click", async () => {
    const version = filterVersion;
    checking = true;
    updateActions();
    try {
      await checkQueue(false);
      if (version !== filterVersion) return;
      const token = saveReviewQueue(data.workspace_key, entries);
      onLaunch(entries[0].row, token);
    } catch (error) {
      if (error.status === 409) stale = error.message;
      setMessage("Could not start the queue. " + error.message);
    } finally {
      checking = false;
      updateActions();
    }
  });
  download.addEventListener("click", async () => {
    const selected = [...matches];
    const version = filterVersion;
    checking = true;
    updateActions();
    try {
      const {reviews} = await checkQueue(true);
      if (version !== filterVersion) return;
      exportRows(data, selected, reviews);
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
    report() {
      if (filter) return {filter, matched: matches.size};
    },
    matches(index) {
      return matches?.has(index);
    },
    writeURL(params) {
      if (!filter) return;
      params.set("queue_table", data.table_key);
      for (const field of fields) if (filter[field]) params.set("queue_" + field, filter[field]);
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
