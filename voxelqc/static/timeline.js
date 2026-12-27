import {formatNumber, fraction} from "./chart-values.js";
import {fetchOk} from "./http.js";
import {bindViewResize, viewResizeHandle} from "./case-viewport.js";

const plotWidth = 600;
const plotHeight = 44;

function svg(tag, attributes) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  return element;
}

// Reserve a unit at each end for stroke width. Drawing, cursor placement
// and pointer selection must use the same frame domain on long runs.
function frameScale(frames) {
  const span = plotWidth - 2;
  const end = frames - 1;
  const x = i => end ? 1 + i * span / end : plotWidth / 2;
  function pick(event) {
    const box = event.currentTarget.getBoundingClientRect();
    const position = (event.clientX - box.left) * plotWidth / box.width;
    return Math.max(0, Math.min(end, Math.round((position - 1) * end / span)));
  }
  return {x, pick};
}

function pathFor(trace, x) {
  if (trace.kind === "marker") {
    return trace.values.map((value, i) => value ? `M${x(i)},5V39` : "").join("");
  }
  let low = Infinity, high = -Infinity;
  for (const value of trace.values) {
    if (value === null) continue;
    low = Math.min(low, value);
    high = Math.max(high, value);
  }
  if (low === Infinity) return "";
  let previous = false;
  return trace.values.map((value, i) => {
    if (value === null) {
      previous = false;
      return "";
    }
    const point = `${previous ? "L" : "M"}${x(i)},${high === low ? 22 : 39 - 34 * fraction(value, [low, high])}`;
    // A zero-length segment with round caps draws an isolated measurement
    // at a consistent screen size without connecting it across either gap.
    const sample = !previous && trace.values[i + 1] == null ? point + "h0" : point;
    previous = true;
    return sample;
  }).join("");
}

export function mountVoxelTrace(url, title, frames, frame, target, select, voxel, signal, fetchData = fetchOk) {
  const node = document.createElement("section");
  node.className = "voxel-trace";
  node.hidden = true;
  const heading = document.createElement("div"), label = document.createElement("strong"), readout = document.createElement("output");
  heading.className = "timeline-label";
  label.textContent = `${title} · Voxel signal`;
  heading.append(label, readout);
  const plot = svg("svg", {viewBox:"0 0 600 44", preserveAspectRatio:"none", role:"slider", tabindex:"0",
    "aria-label":title + " voxel signal frame", "aria-valuemin":1, "aria-valuemax":frames});
  const trace = svg("path", {class:"timeline-trace"});
  const cursor = svg("line", {class:"timeline-cursor", y1:0, y2:44});
  plot.append(trace, cursor);
  node.append(heading, plot);
  let data, visible = false, last, timer, request;
  const {x, pick} = frameScale(frames);
  function update() {
    plot.setAttribute("aria-valuenow", frame + 1);
    if (!data) {
      const status = readout.textContent;
      plot.setAttribute("aria-valuetext", "Frame " + (frame + 1) + (status ? " · " + status : ""));
      return;
    }
    const value = data.values[frame];
    const time = data.seconds_per_frame ? " · " + formatNumber(frame * data.seconds_per_frame) + " s" : "";
    const text = "Frame " + (frame + 1) + time + " · " + (value === null ? "No value" : formatNumber(value));
    readout.textContent = text;
    plot.setAttribute("aria-valuetext", text);
    for (const attr of ["x1","x2"]) cursor.setAttribute(attr, x(frame));
  }
  plot.onclick = event => select(pick(event));
  plot.onkeydown = event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const pending = target();
    const next = {ArrowLeft:pending - 1, ArrowDown:pending - 1, ArrowRight:pending + 1,
      ArrowUp:pending + 1, Home:0, End:frames - 1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    event.stopPropagation();
    select(next);
  };
  function sample() {
    if (!visible || node.hidden || signal.aborted) return;
    const key = voxel()?.join("/") ?? null;
    if (key === last) return;
    last = key;
    clearTimeout(timer);
    request?.abort();
    data = undefined;
    trace.removeAttribute("d");
    cursor.setAttribute("visibility", "hidden");
    if (key === null) {
      readout.textContent = "Outside image field of view";
      update();
      return;
    }
    readout.textContent = "Reading voxel…";
    update();
    request = new AbortController();
    const readSignal = AbortSignal.any([request.signal, signal]);
    timer = setTimeout(async () => {
      try {
        const result = await (await fetchData(url + key, {signal:readSignal})).json();
        readSignal.throwIfAborted();
        trace.setAttribute("d", pathFor(result, x));
        data = result;
        cursor.removeAttribute("visibility");
        update();
      } catch (error) {
        if (!readSignal.aborted) {
          last = undefined;
          readout.textContent = error.message;
          update();
        }
      }
    }, 140);
  }
  const observer = new IntersectionObserver(([entry]) => {
    visible = entry.isIntersecting;
    if (visible) sample();
  });
  observer.observe(node);
  signal.addEventListener("abort", () => {
    observer.disconnect();
    clearTimeout(timer);
    request?.abort();
  }, {once:true});
  update();
  return {node, sample, setFrame(value) { frame = value; update(); }};
}

export function mountTimeline(url, title, frame, targetFrame, select, signal, fetchData = fetchOk) {
  const node = document.createElement("details");
  node.className = "run-timeline panel";
  const summary = document.createElement("summary"), body = document.createElement("div");
  summary.textContent = `${title} timeline`;
  body.id = `timeline-plots-${url.split("/").at(-1)}`;
  node.append(summary, body);
  let update = () => {}, revision, loading = false;

  async function load() {
    if (loading || signal.aborted) return;
    loading = true;
    revision = undefined;
    update = () => {};
    const progress = document.createElement("p");
    progress.setAttribute("role", "status");
    progress.textContent = "Loading timeline…";
    body.replaceChildren(progress);
    try {
      const data = await (await fetchData(url, {signal})).json();
      signal.throwIfAborted();
      const {x, pick} = frameScale(data.frames);
      const source = document.createElement("p");
      source.className = "muted";
      source.textContent = data.source;
      progress.replaceWith(source);
      const plots = data.traces.map(trace => {
        const label = trace.name ?? trace.column;
        const heading = document.createElement("span");
        heading.textContent = trace.units ? `${label} (${trace.units})` : label;
        const readout = document.createElement("span"), header = document.createElement("div");
        header.className = "timeline-label";
        header.append(heading, readout);
        const plot = svg("svg", {viewBox:`0 0 ${plotWidth} ${plotHeight}`, preserveAspectRatio:"none",
          role:"slider", tabindex:"0", "aria-label":`${label} frame`, "aria-valuemin":1, "aria-valuemax":data.frames});
        const line = svg("path", {d:pathFor(trace, x), class:trace.kind === "marker" ? "timeline-markers" : "timeline-trace"});
        const cursor = svg("line", {y1:0, y2:plotHeight, class:"timeline-cursor"});
        plot.append(line, cursor);
        plot.addEventListener("click", event => select(pick(event)));
        plot.addEventListener("keydown", event => {
          if (event.altKey || event.ctrlKey || event.metaKey) return;
          const pending = targetFrame();
          const target = {ArrowLeft:pending - 1, ArrowDown:pending - 1, ArrowRight:pending + 1,
            ArrowUp:pending + 1, Home:0, End:data.frames - 1}[event.key];
          if (target === undefined) return;
          event.preventDefault();
          event.stopPropagation();
          select(target);
        });
        body.append(header, plot);
        return {trace, plot, cursor, readout};
      });
      const handle = viewResizeHandle("Resize timeline", "y", body.id);
      body.append(handle);
      bindViewResize(handle, {
        axis:"y", observe:body, signal,
        size:() => plots[0].plot.getBoundingClientRect().height,
        limits:() => [24, 360],
        apply:height => body.style.setProperty("--timeline-height", `${height}px`),
        reset:() => body.style.removeProperty("--timeline-height"),
      });
      update = () => {
        const time = data.seconds_per_frame ? ` · ${formatNumber(frame * data.seconds_per_frame)} s` : "";
        for (const {trace, plot, cursor, readout} of plots) {
          const value = trace.values[frame];
          const sample = value === null ? "No value" : formatNumber(value);
          const caption = `Frame ${frame + 1}${time} · ${sample}`;
          readout.textContent = caption;
          plot.setAttribute("aria-valuenow", frame + 1);
          plot.setAttribute("aria-valuetext", caption);
          for (const attr of ["x1", "x2"]) cursor.setAttribute(attr, x(frame));
        }
      };
      update();
      revision = data.revision;
    } catch (error) {
      if (signal.aborted) return;
      progress.textContent = `Timeline unavailable. ${error.message}`;
      const retry = document.createElement("button");
      retry.textContent = "Retry timeline";
      retry.onclick = load;
      body.replaceChildren(progress, retry);
    } finally {
      loading = false;
    }
  }
  const open = () => {
    if (!node.open || signal.aborted) return;
    node.removeEventListener("toggle", open);
    void load();
  };
  node.addEventListener("toggle", open);
  return {node, revision:() => revision, loading:() => loading, reload() {
    node.removeEventListener("toggle", open);
    node.open = true;
    void load();
  }, setFrame(value) { frame = value; update(); }};
}
