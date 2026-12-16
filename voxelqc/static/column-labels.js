export function columnLabels(entries, reserved = []) {
  const labels = entries.map(([id, field, alias]) => [id, field, alias?.trim() || field]);
  const fields = new Set(labels.map(([, field]) => field));
  const assigned = new Set(reserved);
  const counts = new Map();
  for (const [, , label] of labels) counts.set(label, (counts.get(label) ?? 0) + 1);
  const occupied = new Set([...reserved, ...fields, ...counts.keys()]);
  return new Map(labels.map(([id, field, label]) => {
    let display = label;
    if (assigned.has(label) || (label !== field && (counts.get(label) > 1 || fields.has(label)))) {
      const expanded = `${label} (${field})`;
      display = occupied.has(expanded) ? field : expanded;
    }
    const base = display;
    for (let suffix = 2; assigned.has(display) || (display !== base && occupied.has(display)); suffix++) {
      display = `${base} (${suffix})`;
    }
    assigned.add(display);
    occupied.add(display);
    return [id, display];
  }));
}
