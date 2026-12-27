import {numericMarkers, parseNumber, trimCell} from "./chart-values.js";

function csvCell(raw, headers) {
  const value = String(raw ?? "");
  // Preserve numeric values, and keep spreadsheet formula-like text inert.
  let text = value;
  if (/^[\s\u0085\u001c-\u001f]*[=+@＝＋＠－-]|^[\t\r\n]/.test(value) && parseNumber(value) === null) {
    // The source may already contain the escaped header, e.g. both =Site and '=Site.
    do { text = "'" + text; } while (headers?.has(text));
  }
  return `"${text.replaceAll('"', '""')}"`;
}

export function downloadCSV(lines, filename, data) {
  const headers = new Set(lines[0]);
  const measured = new Set(data.fields.filter(numericMarkers).map(field => field.name));
  const signedMissing = new Set(data.missing_cells.filter(value => /^[+-]/.test(value)));
  const rows = lines.map((row, i) => row.map((value, index) => {
    if (i && measured.has(lines[0][index]) && signedMissing.has(trimCell(value).toLowerCase())) value = "NA";
    return csvCell(value, i === 0 ? headers : null);
  }).join(","));
  // Match the server's review CSV before Blob replaces unpaired surrogates
  // in legacy notes with U+FFFD. Unicode mode leaves valid pairs intact.
  const csv = (rows.join("\r\n") + "\r\n").replace(/[\uD800-\uDFFF]/gu,
    unit => "\\u" + unit.charCodeAt(0).toString(16));
  const blob = new Blob([csv], {type: "text/csv;charset=utf-8"});
  const url = URL.createObjectURL(blob);
  const link = Object.assign(document.createElement("a"), {href: url, download:filename});
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
