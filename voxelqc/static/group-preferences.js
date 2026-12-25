// A shared chart link takes precedence for this visit. Only an explicit edit to a
// control changes that preference, including when another tab saved other choices.
export function groupPreferences(data) {
  const key = data.workspace_key && data.table_key &&
    `voxelqc.group.preferences.${data.workspace_key}.${data.table_key}`;
  function read() {
    try {
      const saved = key && JSON.parse(localStorage.getItem(key));
      if (saved && typeof saved === "object" && !Array.isArray(saved)) return saved;
    } catch { /* Browser storage can be restricted or contain an older format. */ }
    return {};
  }
  return {
    saved:read(),
    save(changes) {
      if (!key) return;
      try {
        localStorage.setItem(key, JSON.stringify({...read(), ...changes}));
      } catch { /* The controls still work for this page. */ }
    },
  };
}

export function chartChoices(data, numeric, query, saved, modes) {
  const defaults = data.defaults || {};
  const preferred = (defaults.metrics || []).filter(k => numeric.includes(k));
  const metrics = data.fields.filter(f => f.kind === "metric").map(f => f.name);
  const inferred = metrics.length ? metrics :
    data.fields.filter(f => f.kind === "category" && numeric.includes(f.name)).map(f => f.name);
  const automatic = preferred.length ? preferred : inferred.slice(0, 8);
  const choices = [...new Set([...automatic, ...inferred])];
  const valid = columns => [...new Set(columns.filter(k => numeric.includes(k)))];
  let selected = automatic;
  if (query.has("empty_metrics")) selected = [];
  else if (query.has("metric")) selected = valid(query.getAll("metric"));
  else if (Array.isArray(saved.metrics)) {
    const remaining = valid(saved.metrics);
    if (remaining.length || !saved.metrics.length) selected = remaining;
  }
  function axis(name, other) {
    const value = query.get(name) ?? saved[name];
    if (numeric.includes(value) || value === "") return value;
    if (query.has(name)) return ""; // A stale bookmark must never plot a substitute.
    // The only numeric field remains a valid distribution even when it
    // was also selected on the scatter plot's other axis.
    return choices.find(k => k !== other) || (name === "x" && choices[0]) || "";
  }
  const x = axis("x", query.get("y") ?? saved.y);
  const group = query.get("group") ?? saved.group ?? defaults.group_by;
  return {
    mode:[query.get("mode"), saved.mode, query.get("from_mode")].find(mode => modes.includes(mode)) || "distribution",
    x, y:axis("y", x), metrics:selected,
    group:data.fields.some(f => f.name === group) ? group : "",
  };
}
