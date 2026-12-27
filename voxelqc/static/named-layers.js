export function initialLayerChoices(task) {
  const underlay = task.options.default_underlay;
  const overlays = new Set(task.options.default_overlays);
  const comparison = task.images.find(image => overlays.has(image.id))?.id ??
    task.images.find(image => image.id !== underlay)?.id;
  // An explicit underlay view starts with no overlays checked. Keep the
  // configured comparison available for a subsequent manual selection.
  if (underlay != null && task.options.default_display === "underlay") overlays.clear();
  return {underlay, overlays, comparison};
}

export function resolveNamedLayers(images, geometry, choices) {
  const readable = images.map(image => image.id).filter(id => Object.hasOwn(geometry.headers, id));
  const underlay = choices.underlay === null ? null
    : readable.includes(choices.underlay) ? choices.underlay : readable[0] ?? null;
  const selected = readable.filter(id => id !== underlay && choices.overlays.has(id));
  if (underlay !== null) selected.unshift(underlay);
  const base = selected[0] ?? null;
  const aligned = new Set(base === null ? [] : geometry.alignment[base] ?? []);
  const stackable = new Set(base === null ? [] : geometry.stackable[base] ?? []);
  const overlays = selected.slice(1).filter(id => stackable.has(id));
  const peers = readable.filter(id => id !== base);
  const comparison = peers.includes(choices.comparison) ? choices.comparison :
    peers.find(id => choices.overlays.has(id)) ?? peers[0] ?? null;
  return {underlay, base, aligned, stackable, overlays, comparison, selected};
}

export function namedPaneLayers(resolved, pane) {
  if (pane === "overlay") return resolved.comparison === null ? [] : [resolved.comparison];
  if (resolved.base === null) return [];
  return pane === "combined" ? [resolved.base, ...resolved.overlays] : [resolved.base];
}

export function chooseBase(choices, id) {
  const previous = choices.underlay;
  choices.underlay = id;
  if (choices.comparison === id) choices.comparison = previous;
  choices.selected = id;
}
