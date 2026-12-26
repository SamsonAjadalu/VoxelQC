import {identifierText} from "./chart-values.js";

const byId = id => document.getElementById(id);

function element(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

function field(list, name, value) {
  list.append(element("dt", name), element("dd", value));
}

function describeFilter({filter, matched}, label) {
  if (!filter) return `${matched.toLocaleString()} manually selected rows.`;
  const {column, match, value, min, max} = filter;
  const rule = match === "missing" ? "is missing" : match === "exact" ? `= ${identifierText(value)}`
    : [min && `≥ ${min}`, max && `≤ ${max}`].filter(Boolean).join(" and ");
  return `${label(column)} ${rule} · ${matched.toLocaleString()} matching rows across the table.`;
}

function printHeatmap(report, grouped) {
  const legend = byId("heat-legend");
  if (!legend.hidden && byId("heat-color-band").style.backgroundImage) {
    const copy = legend.cloneNode(true);
    copy.removeAttribute("id");
    copy.firstElementChild.removeAttribute("id");
    copy.className = "report-heat-legend";
    report.append(copy);
  }
  const source = byId("heat-table");
  const keys = grouped ? 2 : 1;
  const columns = source.tHead.rows[0].cells.length;
  // Repeat the row headers so a wide heatmap can be read on standard paper.
  for (let start = keys; start < columns; start += 6) {
    const table = element("table");
    const head = table.createTHead();
    const body = table.createTBody();
    for (const row of source.rows) {
      const copy = (row.parentNode === source.tHead ? head : body).insertRow();
      if (row.hasAttribute("data-queue-match")) copy.setAttribute("data-queue-match", "");
      const cells = Array.from(row.cells);
      for (const cell of [...cells.slice(0, keys), ...cells.slice(start, start + 6)]) {
        copy.append(cell.cloneNode(true));
      }
    }
    report.append(table);
  }
}

export function bindGroupReport(snapshot) {
  const button = byId("print-report");
  const report = byId("group-report");
  button.addEventListener("click", () => window.print());
  window.addEventListener("beforeprint", () => {
    report.hidden = true;
    report.replaceChildren();
    if (button.disabled) return;
    const {metrics, group, queue, label, legend, source} = snapshot();
    report.append(element("h1", byId("table-name").textContent),
      element("h2", byId("chart-title").textContent));
    const summary = element("dl");
    if (source) field(summary, "Source table", source);
    field(summary, "Metrics", metrics.map(label).join(", "));
    field(summary, "Group by", group ? label(group) : "All rows");
    const plot = byId("plot");
    const heatmap = plot.hidden || plot.hasAttribute("hidden");
    if (queue) {
      field(summary, "Review filter", describeFilter(queue, label));
      const chart = heatmap ? byId("heat-table") : plot;
      const shown = new Set(Array.from(chart.querySelectorAll("[data-row][data-queue-match]"), node => node.dataset.row)).size;
      field(summary, "Matches shown", `${shown.toLocaleString()} of ${queue.matched.toLocaleString()} on this chart` +
        (byId("pages").hidden ? "." : " page."));
    }
    if (!byId("pages").hidden) field(summary, "Chart page", byId("page-label").textContent);
    report.append(summary, element("p", byId("chart-status").textContent));

    if (heatmap) printHeatmap(report, Boolean(group));
    else {
      const chart = plot.cloneNode(true);
      chart.removeAttribute("id");
      chart.removeAttribute("tabindex");
      chart.removeAttribute("aria-describedby");
      chart.classList.add("report-plot");
      chart.querySelector(".selected")?.remove();
      report.append(chart);
      if (legend.length) {
        const entries = element("div");
        entries.className = "report-legend";
        entries.append(...legend);
        report.append(entries);
      }
    }
    if (!byId("statistics").hidden) {
      const statistics = byId("statistics-body").cloneNode(true);
      statistics.removeAttribute("id");
      report.append(element("h3", byId("statistics-label").textContent), statistics);
    }
    report.hidden = false;
  });
  window.addEventListener("afterprint", () => {
    report.hidden = true;
    report.replaceChildren();
  });
}
