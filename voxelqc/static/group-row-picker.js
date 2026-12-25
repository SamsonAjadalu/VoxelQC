const maxChoices = 1000;
const linkedRow = row => Boolean(row.case_id || row.cases?.length);

// Search changes the choices in the inspector. The charts still use the full table.
export function createRowPicker(data, label, address, initialRow) {
  const select = document.getElementById("row-select");
  const search = document.getElementById("row-search");
  const linked = document.getElementById("linked-only");
  const details = document.getElementById("row-search-tools");
  const feedback = document.getElementById("row-matches");
  const range = document.getElementById("row-picker-range");
  const categoryNames = data.fields.filter(f => f.kind === "category").map(f => f.name);
  const linkedCount = data.rows.filter(linkedRow).length;
  document.getElementById("linked-filter").hidden = linkedCount === 0 || linkedCount === data.rows.length;
  let currentRow = -1;
  let searchIndex;
  let matches, shownRows, extraChoice;

  function showRow(index) {
    currentRow = index;
    const value = matches.has(index) ? String(index) : "";
    if (extraChoice && extraChoice.value !== value) {
      extraChoice.remove();
      extraChoice = undefined;
    }
    if (value && !shownRows.has(index) && !extraChoice) {
      extraChoice = new Option(label(index), value);
      select.add(extraChoice);
    }
    select.value = value;
  }

  function refresh() {
    const term = search.value.trim().toLowerCase();
    const rowNumber = /^#\d+$/.test(term) ? Number(term.slice(1)) : null;
    const words = term.split(/\s+/).filter(Boolean);
    if (words.length && rowNumber === null && !searchIndex) {
      searchIndex = data.rows.map(({values}, i) =>
        [label(i), ...categoryNames.map(key => values[key])].join(" ").toLowerCase());
    }
    matches = new Set();
    shownRows = new Set();
    extraChoice = undefined;
    const options = document.createDocumentFragment();
    for (const [index, row] of data.rows.entries()) {
      if (linked.checked && !linkedRow(row)) continue;
      if (rowNumber !== null && index + 1 !== rowNumber) continue;
      if (rowNumber === null && words.some(word => !searchIndex[index].includes(word))) continue;
      matches.add(index);
      if (shownRows.size < maxChoices) {
        shownRows.add(index);
        options.append(new Option(label(index), String(index)));
      }
    }
    if (term || linked.checked || !matches.size) {
      const prompt = new Option(matches.size ? "Choose a matching row" : "No matching rows", "");
      prompt.disabled = true;
      options.prepend(prompt);
    }
    select.replaceChildren(options);
    select.disabled = !matches.size;
    showRow(currentRow);
    feedback.textContent = `${matches.size.toLocaleString()} of ${data.rows.length.toLocaleString()} rows`;
    range.hidden = matches.size <= maxChoices;
    range.textContent = range.hidden ? "" : `Showing the first ${maxChoices.toLocaleString()} matches. Use Find a row to select any observation.`;
  }

  search.addEventListener("input", refresh);
  linked.addEventListener("change", refresh);
  search.addEventListener("keydown", event => {
    if (event.key !== "Enter" || !matches.size) return;
    event.preventDefault();
    if (matches.size === 1) {
      select.value = String(matches.values().next().value);
      select.dispatchEvent(new Event("change"));
    }
    select.focus();
  });
  // Keep finder text out of copied links while restoring it after case review.
  const storageKey = "voxelqc.rowFinder";
  const table = data.table_key ?? data.name;
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey));
    if (saved?.url === address() && saved.table === table) {
      const oldPosition = /^#\d+$/.test(saved.search) && Number(saved.search.slice(1));
      const moved = oldPosition && initialRow >= 0 && oldPosition === saved.row + 1 && initialRow !== saved.row;
      search.value = moved ? "#" + (initialRow + 1) : saved.search;
      linked.checked = saved.linked && !document.getElementById("linked-filter").hidden;
      details.open = saved.open;
    }
    window.addEventListener("pagehide", () => {
      try {
        sessionStorage.setItem(storageKey, JSON.stringify({
          url: address(), table, row:currentRow, search: search.value, linked: linked.checked, open: details.open,
        }));
      } catch { /* Browsers can disable session storage. */ }
    });
  } catch { /* The picker also works without saved state. */ }
  refresh();
  return {showRow, linkedCount};
}
