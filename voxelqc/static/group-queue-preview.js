import {caseLabel, linkedCases, linkMessage} from "./group-cases.js";
import {downloadCSV} from "./group-csv.js";

const byId = id => document.getElementById(id);

export function queueCandidates(data, matches) {
  const cases = new Map(), tasks = new Map(), unresolved = [];
  for (const index of matches) {
    const row = data.rows[index];
    const scans = row.row_key ? linkedCases(row).filter(item => item.reviewable !== false) : [];
    if (!scans.length) unresolved.push(index);
    for (const scan of scans) {
      if (cases.has(scan.id)) continue;
      cases.set(scan.id, {...scan, key:row.row_key, row:index});
      if (scan.task) tasks.set(scan.task, (tasks.get(scan.task) || 0) + 1);
    }
  }
  return {entries:[...cases.values()], tasks, unresolved};
}

export function showTasks(tasks, selected, confirm = false) {
  const hidden = !tasks.size || (tasks.size === 1 && !confirm);
  byId("queue-tasks").hidden = hidden;
  const choices = byId("queue-choices");
  choices.replaceChildren();
  if (hidden) return;
  for (const [task, count] of tasks) {
    const label = document.createElement("label"), input = document.createElement("input");
    input.type = "checkbox";
    input.value = task;
    input.checked = selected.has(task);
    label.append(input, document.createTextNode(`${task} (${count.toLocaleString()})`));
    choices.append(label);
  }
}

export function showPreview(data, entries, unresolved, reviews, needsChoice) {
  const preview = byId("queue-preview"), scans = byId("queue-scans"), list = byId("queue-list");
  const summary = [];
  if (needsChoice) summary.push("Choose at least one task before starting.");
  else if (entries.length) {
    const counts = new Map();
    for (const {id} of entries) {
      const status = reviews?.[id]?.status || "Unreviewed";
      counts.set(status, (counts.get(status) || 0) + 1);
    }
    summary.push(`${entries.length.toLocaleString()} unique scan${entries.length === 1 ? "" : "s"}`);
    if (!reviews) summary.push("Checking saved decisions…");
    else for (const [status, count] of counts) summary.push(`${count.toLocaleString()} ${status.toLowerCase()}`);
  }
  if (unresolved.length) summary.push(`${unresolved.length.toLocaleString()} unresolved row${unresolved.length === 1 ? "" : "s"} skipped`);
  preview.textContent = summary.join(" · ");
  preview.hidden = !summary.length;
  scans.hidden = !(entries.length || unresolved.length);
  list.replaceChildren();
  if (!scans.open || scans.hidden) return;
  function add(text) {
    const item = document.createElement("li");
    item.textContent = text;
    list.append(item);
  }
  const labels = entries.map(entry => [entry.task, caseLabel(entry)].filter(Boolean).join(" · "));
  const frequency = new Map();
  for (const label of labels) frequency.set(label, (frequency.get(label) ?? 0) + 1);
  for (const [index, entry] of entries.entries()) {
    const status = reviews ? reviews[entry.id]?.status || "Unreviewed" : "Checking decision…";
    const label = labels[index];
    const row = !label || frequency.get(label) > 1 ? `Row ${entry.row+1}` : "";
    add([label, row, status].filter(Boolean).join(" · "));
  }
  for (const index of unresolved) add(`Row ${index+1} · ${linkMessage(data.rows[index]) || "No unique match"}`);
}

export function exportQueue(data, entries, unresolved, reviews) {
  const fields = data.fields.map(field => field.name);
  const reviewFields = ["row", "case_id", "status", "reason", "notes"];
  const includeCase = data.row_unit || data.shared_tasks;
  if (includeCase) reviewFields.push("task", "subject", "session", "run", "match");
  let prefix = "review_";
  while (reviewFields.some(field => fields.includes(prefix + field))) prefix = "_" + prefix;
  const lines = [[...reviewFields.map(field => prefix + field), ...fields]];
  function add(index, scan) {
    const row = data.rows[index];
    const review = scan ? reviews[scan.id] : undefined;
    const status = scan ? review?.status || "Unreviewed" : row.case_id ? "Inspection only" : "No linked case";
    const activeFlag = status === "Flagged";
    const line = [index + 1, scan?.id || row.case_id, status, activeFlag ? review.reason : "", activeFlag ? review.notes : ""];
    if (includeCase) line.push(scan?.task, scan?.subject, scan?.session, scan?.run, row.match_status);
    lines.push([...line, ...fields.map(field => row.values[field])]);
  }
  for (const entry of entries) add(entry.row, entry);
  for (const index of unresolved) add(index);
  downloadCSV(lines, "voxelqc_review_queue.csv", data);
}
