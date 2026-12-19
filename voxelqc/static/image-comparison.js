// Keep the existing saved tokens for A and B independently of their palette roles.
const BLINK_STATES = ["underlay", "overlay"];

export function addImageComparison(frame, canvas, volume, layers, mask, signal) {
  const canOutline = Boolean(mask) || volume.hasBinaryOverlay();
  const canBlink = layers.length === 2 && layers.every((layer, index) => !layer.frameUrl && volume.hasFiniteVoxels(index));
  if (!canOutline && !canBlink) return;

  const controls = document.createElement("div");
  controls.className = "image-comparison";
  const label = document.createElement("small");
  const message = document.createElement("small");
  message.setAttribute("role", "status");
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  let timer, side, manual = false, outlined = false, loading = false;

  function toggle(name, onClick) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = name;
    button.setAttribute("aria-pressed", "false");
    button.onclick = onClick;
    controls.append(button);
    return button;
  }

  function clearBlink() {
    clearInterval(timer);
    timer = undefined;
  }

  function scheduleBlink() {
    clearBlink();
    if (side !== undefined && !manual && !reducedMotion.matches && !document.hidden)
      timer = setInterval(() => showSide(1 - side), 750);
  }

  function showSide(index) {
    side = index;
    const layer = layers[index];
    volume.showComparison(layer?.id ?? layer?.role ?? null);
    label.textContent = layer ? `${index === 0 ? "A" : "B"} · ${layer.title}` : "";
    blink?.setAttribute("aria-pressed", String(index !== undefined));
    switchSide.hidden = index === undefined;
  }

  async function showOutline(visible) {
    loading = true;
    if (side !== undefined) {
      clearBlink();
      showSide(undefined);
    }
    outline.setAttribute("aria-busy", "true");
    message.textContent = visible ? "Preparing mask outline…" : "";
    try {
      await volume.setMaskOutline(visible, mask);
      if (signal.aborted) return;
      outlined = visible;
      outline.setAttribute("aria-pressed", String(outlined));
      message.textContent = "";
    } finally {
      loading = false;
      outline.removeAttribute("aria-busy");
    }
  }

  const outline = canOutline ? toggle("Mask outline", async () => {
    if (loading) return;
    try {
      await showOutline(!outlined);
    } catch (error) {
      if (!signal.aborted) message.textContent = "Could not show mask outline. " + error.message;
    }
  }) : null;

  const blink = canBlink ? toggle(reducedMotion.matches ? "A/B comparison" : "A/B blink", () => {
    if (loading) return;
    if (side !== undefined) {
      clearBlink();
      showSide(undefined);
      return;
    }
    if (outlined) {
      outlined = false;
      outline.setAttribute("aria-pressed", "false");
    }
    manual = false;
    showSide(0);
    scheduleBlink();
  }) : null;

  const switchSide = document.createElement("button");
  switchSide.type = "button";
  switchSide.textContent = "Switch image";
  switchSide.hidden = true;
  switchSide.onclick = () => {
    manual = true;
    clearBlink();
    showSide(1 - side);
  };
  controls.append(switchSide, label, message);
  signal.addEventListener("abort", clearBlink, {once:true});
  document.addEventListener("visibilitychange", scheduleBlink, {signal});
  reducedMotion.addEventListener("change", () => {
    scheduleBlink();
    if (blink) blink.textContent = reducedMotion.matches ? "A/B comparison" : "A/B blink";
  }, {signal});
  frame.insertBefore(controls, canvas);
  return {
    caption() {
      return label.textContent;
    },
    visibleLayer() {
      const layer = layers[side];
      return layer?.id ?? layer?.role;
    },
    capture() {
      if (side !== undefined) {
        manual = true;
        clearBlink();
        return BLINK_STATES[side];
      }
      if (outlined) return mask ? "mask-outline" : "overlay-outline";
    },
    async restore(state) {
      if ((state === "mask-outline" && mask) || (state === "overlay-outline" && !mask && canOutline)) {
        await showOutline(true);
      } else if (canBlink && BLINK_STATES.includes(state)) {
        manual = true;
        showSide(BLINK_STATES.indexOf(state));
      } else {
        throw new Error("Saved comparison is unavailable");
      }
    },
  };
}
