import {parseNumber} from "./chart-values.js";

function csvCell(raw) {
  const value = String(raw ?? "");
  // Preserve numeric values, and keep spreadsheet formula-like text inert.
  const text = /^[\s\uFEFF]*[=+@＝＋＠－-]|^[\t\r\n]/.test(value) && parseNumber(value) === null ? "'" + value : value;
  return `"${text.replaceAll('"', '""')}"`;
}

export function downloadCSV(lines, filename) {
  const blob = new Blob([lines.map(row => row.map(csvCell).join(",")).join("\r\n") + "\r\n"], {type: "text/csv;charset=utf-8"});
  const url = URL.createObjectURL(blob);
  const link = Object.assign(document.createElement("a"), {href: url, download:filename});
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
