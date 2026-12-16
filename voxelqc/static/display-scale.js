import { formatNumber } from "./chart-values.js";
import { fetchOk } from "./http.js";

import { signedColors } from "./signed-palette.js";

function windowValues({low, high, signed}) {
  return signed ? [-high, -low, low, high] : [low, high];
}

export function drawSignedScale(ctx, x, y, width, window) {
  const half = width * .47;
  for (const [start, colors] of [[x, signedColors.negative], [x + width - half, signedColors.positive]]) {
    const gradient = ctx.createLinearGradient(start, y, start + half, y);
    colors.forEach((color, i) => gradient.addColorStop(i, color));
    ctx.fillStyle = gradient;
    ctx.fillRect(start, y, half, 8);
  }
  ctx.fillStyle = "white";
  ctx.font = "12px system-ui";
  const labels = windowValues(window).map(formatNumber);
  const positions = [x, x + half - ctx.measureText(labels[1]).width, x + width - half, x + width - ctx.measureText(labels[3]).width];
  labels.forEach((label, i) => ctx.fillText(label, positions[i], y + 22, half));
}

const palettes = new Map();

async function stops(name, signal) {
  if (palettes.has(name)) return palettes.get(name);
  const palette = await (await fetchOk("/api/palette/" + encodeURIComponent(name), {signal})).json();
  const colors = palette.I.map((_, i) => `rgb(${palette.R[i]} ${palette.G[i]} ${palette.B[i]})`);
  palettes.set(name, colors);
  return colors;
}

export function mountDisplayScale(title, getWindow, active, signal) {
  const node = document.createElement("div"), band = document.createElement("div");
  const labels = document.createElement("div");
  node.className = "display-scale";
  node.hidden = true;
  node.setAttribute("aria-label", title + " display scale");
  band.className = "scale-band";
  labels.className = "scale-values";
  node.append(band, labels);
  let last;
  async function sync() {
    const window = getWindow();
    node.hidden = !active() || window.empty || !(window.high > window.low);
    if (node.hidden) return;
    const key = JSON.stringify(window);
    if (key === last) return;
    last = key;
    const values = windowValues(window);
    labels.replaceChildren(...values.map(value => {
      const span = document.createElement("span");
      span.textContent = formatNumber(value);
      return span;
    }));
    try {
      const gradient = window.signed
        ? `linear-gradient(90deg, ${signedColors.negative[0]} 0%, ${signedColors.negative[1]} 47%, transparent 47% 53%, ${signedColors.positive[0]} 53%, ${signedColors.positive[1]} 100%)`
        : `linear-gradient(90deg, ${(await stops(window.palette, signal)).join(",")})`;
      if (!signal.aborted && key === last) band.style.background = gradient;
    } catch {
      if (!signal.aborted && key === last) {
        band.style.background = "";
        node.hidden = true;
        last = undefined;
      }
    }
  }
  return {node, sync:() => void sync()};
}
