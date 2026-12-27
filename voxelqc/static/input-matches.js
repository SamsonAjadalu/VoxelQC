import {identifierText} from "./chart-values.js";

function node(tag, text) {
  const element = document.createElement(tag);
  element.textContent = text;
  return element;
}

const count = (number, noun) => `${number.toLocaleString()} ${noun}${number === 1 ? "" : "s"}`;

export function identity(key, flag = false) {
  const labels = ["Subject", "Session", "Run"];
  const fields = key.map((value, index) => {
    if (!value && !flag) return "";
    const text = value === "(any)" ? '"(any)"' : identifierText(value);
    return `${labels[index]} ${text || "(any)"}`;
  });
  return fields.filter(Boolean).join(" · ") || "Fixed set";
}

// Both screens describe the same discovery snapshot, independent of active review filters.
export function showInputMatches(container, matches, task, preview = false) {
  const summary = matches && Object.hasOwn(matches, task.name) && matches[task.name];
  container.hidden = !summary;
  container.replaceChildren();
  if (!summary) return;
  const {flags, reports = []} = summary;
  const examples = [];
  container.append(node("strong", preview ? "Input matches in preview" : "Input matches at startup"));
  if (flags) {
    container.append(node("p", [
      "Pipeline flags", identifierText(flags.source),
      `${flags.matched.toLocaleString()} of ${count(flags.total, "row")} matched`,
      `${flags.unmatched.toLocaleString()} unmatched`,
      `${flags.multiple.toLocaleString()} covering multiple cases`, count(flags.linked, "distinct case"),
    ].join(" · ")));
    for (const example of flags.examples)
      examples.push(`Flag row ${example.row} · ${identity(example.key, true)} · ${example.cases ? count(example.cases, "case") : "Unmatched"}`);
  }
  const unit = task.scope === "case" ? "case" : "fixed set";
  for (const report of reports) {
    const kind = report.kind === "timeline" ? "Timeline" : "Figure";
    const name = identifierText(report.name);
    const duplicate = reports.some(other => other !== report && other.kind === report.kind && other.name === report.name);
    const label = `${kind} · ${name}` + (duplicate ? ` (${identifierText(report.role)})` : "");
    const fields = [label, `${report.matched.toLocaleString()} of ${count(report.matched + report.missing, unit)} linked`,
      `${report.missing.toLocaleString()} missing`];
    if (report.without_image) fields.push(`including ${report.without_image.toLocaleString()} without the image`);
    fields.push(count(report.linked, "linked file"));
    if (report.shared) fields.push(`${report.shared.toLocaleString()} shared`);
    fields.push(report.unlinked === null ? "Unlinked count unavailable (ambiguous paths)" : count(report.unlinked, "unlinked file"));
    container.append(node("p", fields.join(" · ")));
    for (const key of report.missing_examples) examples.push(`${label} · Missing link · ${identity(key)}`);
    for (const path of report.unlinked_examples) examples.push(`${label} · Unlinked file · ${identifierText(path)}`);
  }
  if (!examples.length) return;
  const toggle = node("button", "Show examples");
  const list = document.createElement("ul");
  list.id = "input-match-examples";
  list.hidden = true;
  for (const example of examples) list.append(node("li", example));
  toggle.type = "button";
  toggle.setAttribute("aria-controls", list.id);
  toggle.setAttribute("aria-expanded", "false");
  toggle.onclick = () => {
    list.hidden = !list.hidden;
    toggle.textContent = list.hidden ? "Show examples" : "Hide examples";
    toggle.setAttribute("aria-expanded", String(!list.hidden));
  };
  container.append(toggle, list);
}
