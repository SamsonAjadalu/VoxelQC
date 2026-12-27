import {downloadCSV} from "./group-csv.js";

const byId = id => document.getElementById(id);
const pageSize = 50;

export function createDataTable(data, preferences, queue, {label, display, inspect}) {
  const panel = byId("table-panel"), table = byId("data-table");
  const chooser = byId("column-list"), controls = byId("column-control");
  const fields = data.fields.map(f => f.name);
  const identifiers = data.fields.filter(f => f.kind === "identifier").map(f => f.name);
  const automatic = [...new Set([...identifiers, ...(data.defaults?.metrics || []), ...fields])].slice(0, 10);
  const saved = preferences.saved.columns;
  const columns = Array.isArray(saved) ? saved.filter(k => fields.includes(k)) : [];
  let visible = new Set(columns.length || (Array.isArray(saved) && !saved.length) ? columns : automatic);
  const status = data.rows.some(row => row.match_status);
  let start = 0, current = -1;

  function revealCurrent() {
    if (!panel.open) return;
    const row = table.tBodies[0]?.rows[current - start];
    if (!row) return;
    const scroll = byId("data-scroll");
    const bounds = scroll.getBoundingClientRect(), target = row.getBoundingClientRect();
    const top = bounds.top + scroll.clientTop + table.tHead.offsetHeight;
    const bottom = bounds.top + scroll.clientTop + scroll.clientHeight;
    if (target.top < top) scroll.scrollTop -= top - target.top;
    else if (target.bottom > bottom) scroll.scrollTop += target.bottom - bottom;
  }

  function highlight() {
    if (!panel.open) return;
    for (const tr of table.querySelectorAll("tbody tr")) {
      const index = Number(tr.dataset.index);
      tr.setAttribute("aria-current", String(index === current));
      const selected = Boolean(queue.matches(index));
      tr.toggleAttribute("data-queue-match", selected);
      tr.querySelector("input").checked = selected;
    }
  }
  function render() {
    if (!panel.open) return;
    table.replaceChildren();
    const head = table.createTHead().insertRow();
    const shown = fields.filter(k => visible.has(k));
    function header(text, title) {
      const th = document.createElement("th");
      th.scope = "col";
      th.textContent = text;
      if (title) th.title = title;
      head.append(th);
    }
    header("Queue");
    header("Row");
    if (status) header("Match");
    for (const key of shown) header(label(key), key);
    const end = Math.min(start + pageSize, data.rows.length);
    const body = table.createTBody();
    for (let index = start; index < end; index++) {
      const row = data.rows[index], tr = body.insertRow();
      tr.dataset.index = String(index);
      const input = document.createElement("input");
      input.type = "checkbox";
      input.setAttribute("aria-label", `Select row ${index+1} for review`);
      tr.insertCell().append(input);
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = index + 1;
      button.setAttribute("aria-label", `Inspect row ${index+1}`);
      tr.insertCell().append(button);
      if (status) tr.insertCell().textContent = row.match_status || "Matched";
      for (const key of shown) tr.insertCell().textContent = display(row.values[key], key);
    }
    byId("data-pages").hidden = data.rows.length <= pageSize;
    byId("data-range").textContent = `Rows ${start+1}–${end} of ${data.rows.length}`;
    byId("data-previous").disabled = !start;
    byId("data-next").disabled = end === data.rows.length;
    highlight();
  }

  function changeColumns(next) {
    visible = new Set(next);
    preferences.save({columns:[...visible]});
    for (const input of chooser.querySelectorAll("input")) input.checked = visible.has(input.value);
    render();
  }
  controls.addEventListener("toggle", () => {
    if (!controls.open || chooser.childElementCount) return;
    for (const key of fields) {
      const item = document.createElement("label"), input = document.createElement("input");
      input.type = "checkbox";
      input.value = key;
      input.checked = visible.has(key);
      item.title = key;
      item.append(input, document.createTextNode(label(key)));
      chooser.append(item);
    }
  });
  chooser.addEventListener("change", () => changeColumns([...chooser.querySelectorAll("input:checked")].map(i => i.value)));
  byId("columns-all").onclick = () => changeColumns(fields);
  byId("columns-none").onclick = () => changeColumns([]);
  table.addEventListener("change", event => queue.toggleRow(Number(event.target.closest("tr").dataset.index)));
  table.addEventListener("click", event => {
    const tr = event.target.closest("tbody tr");
    if (tr && !event.target.matches("input")) inspect(Number(tr.dataset.index));
  });
  for (const [id, delta] of [["data-previous", -1], ["data-next", 1]]) {
    byId(id).onclick = () => {
      start += delta * pageSize;
      render();
      byId("data-scroll").scrollTop = 0;
    };
  }
  byId("table-export").onclick = async () => {
    const message = byId("table-export-status");
    message.textContent = "";
    byId("table-export").disabled = true;
    try {
      await queue.checkCurrent();
    } catch (error) {
      message.textContent = `Could not export this table. ${error.message}`;
      return;
    } finally {
      byId("table-export").disabled = false;
    }
    let heading = "match_status";
    while (fields.includes(heading)) heading = "_" + heading;
    const lines = [status ? [heading, ...fields] : fields];
    for (const row of data.rows) {
      const values = fields.map(key => row.values[key]);
      if (status) values.unshift(row.match_status);
      lines.push(values);
    }
    downloadCSV(lines, "voxelqc_table.csv", data);
  };
  panel.addEventListener("toggle", () => {
    render();
    revealCurrent();
  });
  panel.open = Boolean(data.row_unit);
  return {
    highlight,
    current(index) {
      if (index === current) return;
      current = index;
      if (index < start || index >= start + pageSize) {
        start = Math.floor(index / pageSize) * pageSize;
        render();
      } else if (panel.open) {
        table.querySelector('tr[aria-current="true"]')?.setAttribute("aria-current", "false");
        table.tBodies[0]?.rows[index - start]?.setAttribute("aria-current", "true");
      }
      revealCurrent();
    },
  };
}
