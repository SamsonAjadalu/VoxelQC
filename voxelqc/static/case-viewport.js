export function viewResizeHandle(label, axis, controls, className = "") {
  const handle = document.createElement("div");
  handle.className = `resize-handle resize-${axis} ${className}`.trim();
  handle.tabIndex = 0;
  handle.setAttribute("role", "separator");
  handle.setAttribute("aria-label", label);
  handle.setAttribute("aria-controls", controls);
  handle.setAttribute("aria-orientation", axis === "x" ? "vertical" : "horizontal");
  handle.title = "Drag to resize. Double-click to restore the default size.";
  return handle;
}

export function bindViewResize(handle, {axis, direction = 1, size, limits, apply, reset, finish, signal, observe = handle}) {
  const horizontal = axis === "x";
  const coordinate = horizontal ? "clientX" : "clientY";
  const backward = horizontal ? "ArrowLeft" : "ArrowUp";
  const forward = horizontal ? "ArrowRight" : "ArrowDown";
  const options = {signal};
  let drag;

  function report(value, bounds) {
    if (value === undefined && !handle.getClientRects().length) return;
    const [min, max] = bounds ?? limits();
    const pixels = Math.round(value ?? size());
    handle.setAttribute("aria-valuemin", Math.round(min));
    handle.setAttribute("aria-valuemax", Math.round(max));
    handle.setAttribute("aria-valuenow", pixels);
    handle.setAttribute("aria-valuetext", `${pixels} pixels`);
  }
  function resize(value, bounds = limits()) {
    const [min, max] = bounds;
    const next = Math.max(min, Math.min(max, value));
    apply(next);
    report(next, bounds);
  }

  handle.addEventListener("pointerdown", event => {
    if (!event.isPrimary || event.button !== 0) return;
    event.preventDefault();
    handle.focus({preventScroll:true});
    drag = {id:event.pointerId, start:event[coordinate], size:size()};
    handle.setAttribute("data-resizing", "");
    handle.setPointerCapture(event.pointerId);
  }, options);
  handle.addEventListener("pointermove", event => {
    if (drag?.id === event.pointerId && handle.getClientRects().length)
      resize(drag.size + direction * (event[coordinate] - drag.start));
  }, options);
  handle.addEventListener("lostpointercapture", event => {
    if (drag?.id !== event.pointerId) return;
    drag = undefined;
    handle.removeAttribute("data-resizing");
    finish?.();
  }, options);
  function restore() {
    reset();
    report();
    finish?.();
  }
  handle.addEventListener("dblclick", restore, options);
  handle.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
        ![backward, forward, "Home", "End", "Enter"].includes(event.key)) return;
    event.preventDefault();
    if (event.key === "Enter") {
      restore();
      return;
    }
    const bounds = limits();
    const current = size();
    const value = {[backward]:current - direction * 16, [forward]:current + direction * 16,
      Home:bounds[0], End:bounds[1]}[event.key];
    resize(value, bounds);
    finish?.();
  }, options);

  const observer = new ResizeObserver(() => report());
  observer.observe(observe);
  if (observe !== handle) observer.observe(handle);
  window.addEventListener("resize", () => report(), options);
  signal?.addEventListener("abort", () => observer.disconnect(), {once:true});
}

// Keep space for the outgoing view while the new subject's geometry and images load.
// The old scan itself is removed as soon as the case identity changes.
export function holdCaseViewport(viewer, preferredPane) {
  const nav = document.getElementById("case-toolbar");
  const topEdge = Math.max(0, nav.getBoundingClientRect().bottom);
  const panes = [...viewer.querySelectorAll("figure[data-role]")];
  const visibleHeight = pane => {
    const rect = pane.getBoundingClientRect();
    return Math.min(innerHeight, rect.bottom) - Math.max(topEdge, rect.top);
  };
  const focused = document.activeElement.closest("figure[data-role]");
  const pane = focused && visibleHeight(focused) > 0 ? focused :
    panes.filter(p => visibleHeight(p) > 0).sort((a, b) => visibleHeight(b) - visibleHeight(a))[0];
  const startY = scrollY;
  const paneTop = pane?.getBoundingClientRect().top;
  const role = preferredPane || pane?.dataset.role;
  const refocus = document.activeElement.matches("#viewer canvas, #viewer .image-scroll");
  const slots = [...viewer.parentElement.children].filter(node => node.id && node.offsetHeight);
  const sizes = slots.map(node => node.getBoundingClientRect().height);
  slots.forEach((node, i) => node.style.setProperty("--case-height", sizes[i] + "px"));
  slots.forEach(node => node.classList.add("case-reserve"));
  document.documentElement.classList.add("changing-case");
  if (refocus) viewer.focus({preventScroll:true});
  return {
    role,
    release(restore) {
      // Use the reader's latest position if they scrolled during a slow request.
      const stillHere = Math.abs(scrollY - startY) < 2;
      const target = [...viewer.querySelectorAll("figure[data-role]")].find(p => p.dataset.role === role)
        || viewer.querySelector("figure[data-role]");
      slots.forEach(node => {
        node.classList.remove("case-reserve");
        node.style.removeProperty("--case-height");
      });
      // Preserve the control currently being pressed over the outgoing scan's position.
      if (nav.matches(":active") || document.querySelector("#flag-settings:active, #metadata:active"))
        restore = false;
      if (restore && startY > 0 && stillHere && paneTop !== undefined && target)
        window.scrollBy(0, target.getBoundingClientRect().top - paneTop);
      if (restore && refocus && document.activeElement === viewer)
        target?.querySelector("canvas, .image-scroll")?.focus({preventScroll:true});
      document.documentElement.classList.remove("changing-case");
    },
  };
}

const imageTrackers = new WeakMap();
export function fitImage(img, zoom) {
  const ratio = img.naturalWidth / img.naturalHeight;
  img.style.width = img.classList.contains("mosaic-raster")
    ? `${zoom * 100}%`
    : `min(${zoom * 100}%, calc(var(--image-pane-height, 62vh) * ${zoom * ratio}))`;
  img.classList.toggle("magnified", zoom > 1);
  imageTrackers.get(img)?.();
}

// Scroll offsets are CSS pixels. Keep the inspected point in image coordinates
// so a change of window size or pane width cannot move it to a different slice.
export function keepImageCenter(scroll, img, signal, onResize) {
  function measure() {
    return {
      width: scroll.clientWidth, height: scroll.clientHeight,
      imageWidth: img.clientWidth, imageHeight: img.clientHeight,
      zoomWidth: img.style.width,
    };
  }
  // During a two-column to stacked reflow WebKit briefly measures both
  // panes at half the new width. Keep their pan ranges until we can read
  // the original offsets, then let CSS size each image at its new width.
  function holdWidth() {
    if (img.classList.contains("magnified"))
      img.style.minWidth = Math.floor(img.getBoundingClientRect().width) + "px";
  }
  let size = measure();
  holdWidth();
  let left = scroll.scrollLeft, top = scroll.scrollTop;
  const center = (offset, viewport, image) =>
    image > viewport ? (offset + viewport / 2) / image : 0.5;
  let x = center(left, size.width, size.imageWidth);
  let y = center(top, size.height, size.imageHeight);

  function update() {
    const priorLeft = scroll.scrollLeft;
    const layout = size.zoomWidth !== img.style.width || size.width !== scroll.clientWidth ||
      size.height !== scroll.clientHeight;
    if (layout) img.style.minWidth = "";
    const next = measure();
    if (layout) holdWidth();
    if (!next.imageWidth || !next.imageHeight) return;
    if (next.zoomWidth !== size.zoomWidth) {
      // Magnification is an explicit action. Keep its normal starting position.
      x = center(scroll.scrollLeft, next.width, next.imageWidth);
      y = center(scroll.scrollTop, next.height, next.imageHeight);
    } else if (next.width !== size.width || next.height !== size.height ||
               next.imageWidth !== size.imageWidth || next.imageHeight !== size.imageHeight) {
      // A pan followed immediately by a resize can arrive in one paint. Ignore
      // offsets the browser merely clamped to the new scrollable area.
      if (priorLeft !== Math.min(left, Math.max(0, size.imageWidth - next.width)))
        x = center(priorLeft, size.width, size.imageWidth);
      if (scroll.scrollTop !== Math.min(top, scroll.scrollHeight - next.height))
        y = center(scroll.scrollTop, size.height, size.imageHeight);
      scroll.scrollTo(Math.round(x * next.imageWidth - next.width / 2),
        Math.round(y * next.imageHeight - next.height / 2));
    } else {
      // Preserve an axis's target if a narrow/short image temporarily clamps it.
      if (scroll.scrollLeft !== left) x = center(scroll.scrollLeft, next.width, next.imageWidth);
      if (scroll.scrollTop !== top) y = center(scroll.scrollTop, next.height, next.imageHeight);
    }
    size = next;
    onResize?.(next);
    left = scroll.scrollLeft;
    top = scroll.scrollTop;
  }
  const observer = new ResizeObserver(update);
  observer.observe(scroll);
  observer.observe(img);
  onResize?.(size);
  imageTrackers.set(img, update);
  scroll.addEventListener("scroll", update, {signal});
  signal.addEventListener("abort", () => observer.disconnect(), {once:true});
}

// Both linked mosaics show the same slice rows. Preserve their relative
// scroll positions if window size or display scaling rounds them differently.
export function linkMosaicScroll(first, second, secondStart, signal) {
  const axes = [
    ["scrollLeft", "scrollWidth", "clientWidth"],
    ["scrollTop", "scrollHeight", "clientHeight"],
  ];
  function followAxis(source, target, [offset, extent, viewport]) {
    const from = source[extent] - source[viewport];
    const to = target[extent] - target[viewport];
    if (from <= 0 || to <= 0) return;
    const next = Math.round(source[offset] * to / from);
    if (Math.abs(target[offset] - next) > 1) target[offset] = next;
  }
  // The later pane can move after restoring its position but before the browser
  // dispatches its scroll event. Preserve that movement when the link starts.
  for (const axis of axes) {
    if (second[axis[0]] !== secondStart[axis[0]]) followAxis(second, first, axis);
    else followAxis(first, second, axis);
  }
  let startingPositions = new Map([first, second].map(pane => [
    pane, {scrollLeft:pane.scrollLeft, scrollTop:pane.scrollTop},
  ]));
  const firstPaint = requestAnimationFrame(() => { startingPositions = undefined; });
  signal.addEventListener("abort", () => cancelAnimationFrame(firstPaint), {once:true});
  function follow(source, target) {
    const sourcePosition = startingPositions?.get(source), targetPosition = startingPositions?.get(target);
    for (const axis of axes) {
      const [offset] = axis;
      // A still-queued restore or mirror event cannot become a new scroll.
      if (sourcePosition && source[offset] === sourcePosition[offset]) continue;
      if (sourcePosition) sourcePosition[offset] = source[offset];
      const before = target[offset];
      followAxis(source, target, axis);
      if (targetPosition && target[offset] !== before) targetPosition[offset] = target[offset];
    }
  }
  first.addEventListener("scroll", () => follow(first, second), {signal});
  second.addEventListener("scroll", () => follow(second, first), {signal});
}

// When side-by-side panes become stacked, the focused second scan can move
// below the screen even though the keyboard still controls it.
export function keepFocusedScanVisible(viewer, nav, sidebar) {
  let width = innerWidth, height = innerHeight, visibleScan;
  let scheduled = false;
  const activeScan = () => viewer.contains(document.activeElement) &&
    document.activeElement.matches("canvas, .image-scroll") ? document.activeElement : null;
  function visibleBottom() {
    const drawer = sidebar.getBoundingClientRect();
    return drawer.height && getComputedStyle(sidebar).position === "fixed" ? drawer.top : innerHeight;
  }
  function visible(scan) {
    const rect = scan.getBoundingClientRect();
    const top = Math.max(0, nav.getBoundingClientRect().bottom);
    const pixels = Math.min(visibleBottom(), rect.bottom) - Math.max(top, rect.top);
    return pixels > Math.min(48, rect.height / 2);
  }
  function remember() {
    if (scheduled || width !== innerWidth || height !== innerHeight) return;
    const scan = activeScan();
    visibleScan = scan && visible(scan) ? scan : undefined;
  }
  viewer.addEventListener("focusin", remember);
  window.addEventListener("scroll", remember, {passive:true});
  window.addEventListener("resize", () => {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      width = innerWidth;
      height = innerHeight;
      if (visibleScan && activeScan() === visibleScan && !visible(visibleScan)) {
        // Center inside the usable viewport. Native scrollIntoView may put
        // the scan behind the sticky toolbar when both scroll paddings apply.
        const rect = visibleScan.getBoundingClientRect();
        window.scrollBy(0, Math.round(rect.top + rect.height / 2 - (nav.offsetHeight + visibleBottom()) / 2));
      }
      scheduled = false;
      remember();
    });
  });
}
