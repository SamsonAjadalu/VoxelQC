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
      if (nav.matches(":active") ||
          document.querySelector("#flag-settings:active, #metadata:active, #supporting-figures:active"))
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

// Save the same image-space target used during a live resize. In a linked
// pair the narrower pane may be temporarily unable to center that point.
export function captureImageCenter(scroll) {
  const tracker = imageTrackers.get(scroll.querySelector("img"));
  tracker.update();
  const fraction = axis => Math.max(0, Math.min(1, tracker.center(axis)));
  return {x:fraction("scrollLeft"), y:fraction("scrollTop")};
}

export function restoreImageCenter(scroll, center) {
  const tracker = imageTrackers.get(scroll.querySelector("img"));
  tracker.align("scrollLeft", center.x);
  tracker.align("scrollTop", center.y);
}

export function fitImage(img, zoom) {
  const ratio = img.naturalWidth / img.naturalHeight;
  img.style.width = img.classList.contains("mosaic-raster")
    ? `${zoom * 100}%`
    : `min(${zoom * 100}%, calc(var(--image-pane-height, 62vh) * ${zoom * ratio}))`;
  img.classList.toggle("magnified", zoom > 1);
  imageTrackers.get(img)?.update();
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
  const synced = {scrollLeft:left, scrollTop:top};
  const tracker = {update, synced, align, center:axis => axis === "scrollLeft" ? x : y};

  // Keep the requested image location even when the current pane is too
  // small to center it. A later resize can make the position reachable.
  function align(axis, position) {
    if (axis === "scrollLeft") {
      x = position;
      scroll.scrollLeft = Math.round(x * size.imageWidth - size.width / 2);
      left = scroll.scrollLeft;
    } else {
      y = position;
      scroll.scrollTop = Math.round(y * size.imageHeight - size.height / 2);
      top = scroll.scrollTop;
    }
    synced[axis] = scroll[axis];
  }

  function update() {
    // Removing the width hold can shrink both dimensions and clamp a
    // brand-new pan before its scroll event is delivered.
    const priorLeft = scroll.scrollLeft, priorTop = scroll.scrollTop;
    const layout = size.zoomWidth !== img.style.width || size.width !== scroll.clientWidth ||
      size.height !== scroll.clientHeight;
    if (layout) img.style.minWidth = "";
    const next = measure();
    if (layout) holdWidth();
    if (!next.imageWidth || !next.imageHeight) return;
    // Zoom normally keeps pixel offsets. Unequal linked panes can clamp
    // different edges, so treat their zoom as a resize of the shared view.
    const peer = tracker.peer;
    if (next.zoomWidth !== size.zoomWidth && (!peer ||
        (peer.clientWidth === next.width && peer.clientHeight === next.height))) {
      x = center(scroll.scrollLeft, next.width, next.imageWidth);
      y = center(scroll.scrollTop, next.height, next.imageHeight);
    } else if (next.width !== size.width || next.height !== size.height ||
               next.imageWidth !== size.imageWidth || next.imageHeight !== size.imageHeight) {
      // A pan followed immediately by a resize can arrive in one paint. Ignore
      // offsets the browser merely clamped to the new scrollable area.
      if (priorLeft !== Math.min(left, Math.max(0, size.imageWidth - next.width)))
        x = center(priorLeft, size.width, size.imageWidth);
      if (priorTop !== Math.min(top, Math.max(0, size.imageHeight - next.height)))
        y = center(priorTop, size.height, size.imageHeight);
      scroll.scrollTo(Math.round(x * next.imageWidth - next.width / 2),
        Math.round(y * next.imageHeight - next.height / 2));
    } else {
      // Preserve an axis's target if a narrow/short image temporarily clamps it.
      if (scroll.scrollLeft !== left) x = center(scroll.scrollLeft, next.width, next.imageWidth);
      if (scroll.scrollTop !== top) y = center(scroll.scrollTop, next.height, next.imageHeight);
    }
    // A resize can queue scroll events on both panes. If an axis had no
    // pending pan, its recentered offset isn't input to mirror to the peer.
    if (synced.scrollLeft === priorLeft) synced.scrollLeft = scroll.scrollLeft;
    if (synced.scrollTop === priorTop) synced.scrollTop = scroll.scrollTop;
    size = next;
    onResize?.(next);
    left = scroll.scrollLeft;
    top = scroll.scrollTop;
  }
  const observer = new ResizeObserver(update);
  observer.observe(scroll);
  observer.observe(img);
  onResize?.(size);
  imageTrackers.set(img, tracker);
  scroll.addEventListener("scroll", update, {signal});
  signal.addEventListener("abort", () => observer.disconnect(), {once:true});
}

// The same position in a scroll range can correspond to different slices
// when panes have different widths. Link their centers in image coordinates.
export function linkMosaicScroll(first, second, secondStart, signal) {
  const axes = ["scrollLeft", "scrollTop"];
  const a = imageTrackers.get(first.querySelector("img"));
  const b = imageTrackers.get(second.querySelector("img"));
  a.peer = second;
  b.peer = first;
  a.update();
  b.update();
  // A pan on the last pane to load may precede its first scroll event.
  for (const axis of axes) {
    if (second[axis] !== secondStart[axis]) a.align(axis, b.center(axis));
    else b.align(axis, a.center(axis));
    a.synced[axis] = first[axis];
    b.synced[axis] = second[axis];
  }
  function follow(pane, source, target) {
    // The peer's ResizeObserver may still be pending.
    target.update();
    for (const axis of axes) {
      if (pane[axis] === source.synced[axis]) continue;
      source.synced[axis] = pane[axis];
      target.align(axis, source.center(axis));
    }
  }
  first.addEventListener("scroll", () => follow(first, a, b), {signal});
  second.addEventListener("scroll", () => follow(second, b, a), {signal});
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
