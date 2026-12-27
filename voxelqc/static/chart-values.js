const numberFormat = new Intl.NumberFormat("en-US", {maximumSignificantDigits: 4, useGrouping: false});

export function formatNumber(value) {
  if (!Number.isFinite(value)) return "—";
  const magnitude = Math.abs(value);
  return magnitude && (magnitude < .001 || magnitude >= 1e6)
    ? value.toExponential(2) : numberFormat.format(value);
}

// Match group_table._CELL_PADDING without changing raw cells or identifiers.
const padding = /[\s\u0085\u001c-\u001f]/u;
export function trimCell(raw) {
  const text = String(raw ?? "");
  let start = 0, end = text.length;
  while (start < end && padding.test(text[start])) start++;
  while (end > start && padding.test(text[end - 1])) end--;
  return text.slice(start, end);
}

export const numericMarkers = field => field?.kind === "metric" ||
  (field?.kind === "category" && field.numeric_markers);

export function parseNumber(raw) {
  const value = trimCell(raw);
  if (!/^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(value)) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function categoryValue(raw, metric, missingCells, exact = false) {
  const text = String(raw ?? "");
  const value = exact ? text : trimCell(text);
  return !value || (metric && missingCells.has(value.toLowerCase())) ? null : value;
}

export function identifierText(raw) {
  const value = String(raw ?? "");
  // Visually equivalent Unicode forms and collapsed whitespace must remain
  // distinguishable in case selectors, chart legends and row details.
  if (value !== value.normalize("NFC") || / {2,}|[^\S ]/u.test(value))
    return JSON.stringify(value).replace(/[^\x20-\x7e]| {2,}/gu, text =>
      Array.from(text, character => `\\u{${character.codePointAt(0).toString(16)}}`).join(""));
  return value === value.trim() ? value : JSON.stringify(value);
}

export const mix = (lo, hi, t) => lo*(1-t) + hi*t;

export function interpolateValue(lo, hi, t) {
  if (lo === hi) return lo;
  // Work in units of the smallest value before rounding subnormal results.
  if (Math.max(Math.abs(lo), Math.abs(hi)) <= 2**-1022)
    return mix(lo/Number.MIN_VALUE, hi/Number.MIN_VALUE, t)*Number.MIN_VALUE;
  return mix(lo, hi, t);
}

export function fraction(value, [lo, hi]) {
  if (lo === hi) return .5;
  return Number.isFinite(hi-lo) ? (value-lo)/(hi-lo) : (value/2-lo/2)/(hi/2-lo/2);
}

export function axisTicks(domain, intervals) {
  const [lo, hi] = domain;
  const span = hi-lo;
  const ticks = values => [...new Set(Array.from({length:intervals+1}, (_, i) =>
    interpolateValue(...values, i/intervals)))];
  const absolute = ticks(domain);
  // Offsets keep a narrow range readable when rounded axis labels would repeat.
  if (span > 0 && Number.isFinite(span) &&
      (Math.abs(lo)/span > 1000 || new Set(absolute.map(formatNumber)).size < absolute.length))
    return {origin:lo, values:[0, span], ticks:ticks([0, span])};
  return {origin:null, values:domain, ticks:absolute};
}
