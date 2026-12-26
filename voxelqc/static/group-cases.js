import {identifierText} from "./chart-values.js";

// Single-task tables can supply just a direct link.
export function linkedCases(row) {
  if (Array.isArray(row.cases)) return row.cases;
  return row.case_id ? [{id:row.case_id, reviewable:row.reviewable}] : [];
}

// Standalone tables retain a primary ID for older clients, even when
// separate image columns have different review decisions.
export function directCase(row) {
  return row.cases?.length > 1 ? null : row.case_id;
}

export function caseLabel(item) {
  return [item.subject && identifierText(item.subject),
    item.session && `Visit ${identifierText(item.session)}`,
    item.run && `Run ${identifierText(item.run)}`].filter(Boolean).join(" · ");
}

export function linkMessage(row) {
  if (row.match_status === "Duplicate key") return "Duplicate key. Conflicting CSV values and scan links are withheld until the duplicate rows are resolved.";
  if (row.match_status === "Incomplete key") return "Incomplete key. A required identifier is missing.";
  if (row.match_status === "Scan missing") return "Scan missing. No scan matches these exact identifiers.";
  if (row.match_status === "No CSV match") return "No CSV match. You can still review this scan.";
  if (row.match_status) return row.match_status;
  if (row.reviewable === false && row.case_id) return "Inspection only.";
  if (row.cases?.length > 1) return `${row.cases.length.toLocaleString()} matching scans`;
  if (row.cases?.length === 1 && !row.case_id) return "Only a different task has a matching scan.";
  return row.case_id ? "" : "No linked case for this row.";
}

export function showCaseLinks(container, row, address) {
  container.replaceChildren();
  if (!row.cases?.length || directCase(row)) return;
  const sections = new Map();
  for (const item of row.cases) {
    if (!sections.has(item.task)) {
      const section = document.createElement("section");
      const title = document.createElement("h3");
      title.textContent = item.task;
      section.append(title);
      sections.set(item.task, section);
      container.append(section);
    }
    const link = document.createElement("a");
    link.dataset.case = item.id;
    link.href = address(item.id);
    link.textContent = caseLabel(item);
    link.setAttribute("aria-label", `${item.task} · ${link.textContent}`);
    sections.get(item.task).append(link);
  }
}
