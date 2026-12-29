import { DRAG_MODE, Niivue, NVImage } from "@niivue/niivue";
import { fetchOk } from "./http.js";
import { signedPalettes } from "./signed-palette.js";

const NIFTI_UINT8 = 2, NIFTI_FLOAT32 = 16, NIFTI_INTENT_LABEL = 1002;
const scalarBits = new Map([[2, 8], [4, 16], [8, 32], [16, 32], [64, 64], [256, 8],
  [512, 16], [768, 32], [1024, 64], [1280, 64]]);
const palettes = new Map();
async function colormap(nv, name) {
  if (!palettes.has(name)) {
    palettes.set(name, fetchOk("/api/palette/" + encodeURIComponent(name)).then(response => response.json(), error => {
      palettes.delete(name);
      throw error;
    }));
  }
  const key = "mpl_" + name.toLowerCase();
  nv.addColormap(key, await palettes.get(name));
  return key;
}

function prepareNiftiPayload(bytes, name, textureLimit) {
  const view = new DataView(bytes);
  if (view.byteLength < 348) throw new Error(name + " has an incomplete NIfTI header.");
  const little = [348, 540].includes(view.getInt32(0, true));
  const header = view.getInt32(0, little);
  const nifti2 = header === 540;
  const minimum = header + 4;
  if (![348, 540].includes(header) || view.byteLength < minimum ||
      view.getUint8(nifti2 ? 4 : 344) !== 110 || view.getUint8(nifti2 ? 5 : 345) !== 43 ||
      view.getUint8(nifti2 ? 6 : 346) !== (nifti2 ? 50 : 49))
    throw new Error(name + " does not contain a complete single-file NIfTI header.");
  const dim = index => nifti2 ? Number(view.getBigInt64(16 + 8 * index, little))
    : view.getInt16(40 + 2 * index, little);
  const count = dim(0);
  if (count < 3 || count > 7) throw new Error(name + " does not specify a 3D volume.");
  const sizes = [dim(1), dim(2), dim(3)];
  if (sizes.some(size => !Number.isSafeInteger(size) || size < 1) ||
      Array.from({length:count - 3}, (_, i) => dim(i + 4)).some(size => size !== 1))
    throw new Error(name + " does not specify one valid 3D volume.");
  const offset = nifti2 ? Number(view.getBigInt64(168, little)) : view.getFloat32(108, little);
  const bits = view.getInt16(nifti2 ? 14 : 72, little);
  const datatype = view.getInt16(nifti2 ? 12 : 70, little);
  if (bits !== scalarBits.get(datatype)) throw new Error(name + " has an unsupported scalar data format.");
  const length = offset + sizes.reduce((product, size) => product * size, bits / 8);
  if (!Number.isSafeInteger(offset) || offset < minimum || !Number.isSafeInteger(length) || length > view.byteLength)
    throw new Error(name + " has an incomplete voxel payload.");
  if (sizes.some(size => size > textureLimit))
    throw new Error(`${name} exceeds this browser's 3D texture limit of ${textureLimit} voxels per axis.`);

  // NiBabel ignores both fields for a disabled slope. NiiVue would replace
  // only the slope, applying an invalid intercept to every sampled voxel.
  // Normalize the browser's decoded copy before loading any layer or mask.
  const slope = nifti2 ? view.getFloat64(176, little) : view.getFloat32(112, little);
  if (slope === 0 || !Number.isFinite(slope)) {
    if (nifti2) {
      view.setFloat64(176, 1, little);
      view.setFloat64(184, 0, little);
    } else {
      view.setFloat32(112, 1, little);
      view.setFloat32(116, 0, little);
    }
  }
}

async function readNiftiBuffer(response, name, signal, textureLimit) {
  // Read the response once. Keeping a network-backed Blob can retain several
  // old responses during playback on some browsers.
  let bytes = await response.arrayBuffer();
  signal.throwIfAborted();
  const signature = new Uint8Array(bytes, 0, Math.min(2, bytes.byteLength));
  if (signature[0] === 31 && signature[1] === 139) {
    try {
      const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"), {signal});
      bytes = await new Response(stream).arrayBuffer();
    } catch (error) {
      signal.throwIfAborted();
      throw new Error(name + " has an incomplete or invalid compressed volume.", {cause:error});
    }
  }
  signal.throwIfAborted();
  prepareNiftiPayload(bytes, name, textureLimit);
  return bytes;
}

function validateWindowPrecision(low, high, name) {
  if (high > low && (!Number.isFinite(Math.fround(low)) || !Number.isFinite(Math.fround(high)) ||
      Math.fround(low) === Math.fround(high)))
    throw new Error(name + " needs more intensity precision than Interactive can display.");
}

function displayLimits(window, automatic, name) {
  const explicitLow = window.low != null, explicitHigh = window.high != null;
  let low = explicitLow ? Number(window.low) : automatic[0];
  let high = explicitHigh ? Number(window.high) : automatic[1];
  // Match Mosaic when the supplied endpoint lies outside the automatic range.
  // Preserve an explicitly chosen limit and extend the unspecified endpoint.
  if (explicitLow && !explicitHigh && (!Number.isFinite(high) || high <= low))
    high = low + Math.max(Math.abs(low) * .01, 1);
  if (!explicitLow && explicitHigh && (!Number.isFinite(low) || low >= high))
    low = high - Math.max(Math.abs(high) * .01, 1);
  if ((explicitLow || explicitHigh) && (!Number.isFinite(low) || !Number.isFinite(high) || low >= high))
    throw new Error(name + " needs a finite, increasing intensity window.");
  validateWindowPrecision(low, high, name);
  return [low, high];
}

function validateDisplayPrecision(image, name) {
  validateWindowPrecision(image.cal_min, image.cal_max, name);
  const {scl_slope:slope = 1, scl_inter:intercept = 0} = image.hdr;
  const scaledSlope = Math.fround(slope || 1);
  if (!Number.isFinite(scaledSlope) || scaledSlope === 0 || !Number.isFinite(Math.fround(intercept)))
    throw new Error(name + " needs more intensity precision than Interactive can display.");
  if (image.img instanceof Float64Array) {
    // WebGL uses a float32 texture. Catch a texture that would lose finite
    // voxels entirely or lose all contrast in the nonzero part of the image.
    let min = Infinity, max = -Infinity;
    for (const value of image.img) {
      if (!Number.isFinite(value) || value === 0) continue;
      if (!Number.isFinite(Math.fround(value)) || Math.fround(value) === 0)
        throw new Error(name + " needs more intensity precision than Interactive can display.");
      min = Math.min(min, value);
      max = Math.max(max, value);
    }
    if (min < max && Math.fround(min) === Math.fround(max))
      throw new Error(name + " needs more intensity precision than Interactive can display.");
  }
}

function physicalDisplay(image, name) {
  const slope = image.hdr.scl_slope || 1, intercept = image.hdr.scl_inter || 0;
  if (slope === 1 && intercept === 0) return image;
  const source = Object.assign(Object.create(image), {img:image.img, hdr:image.hdr});
  // Apply the NIfTI scaling in double precision before the GPU converts to
  // float32. Applying a large intercept after that conversion can erase real
  // contrast, even if the physical intensity range is small.
  const physical = new Float32Array(source.img.length);
  let min = Infinity, max = -Infinity;
  for (let i = 0; i < physical.length; i++) {
    const value = source.img[i] * slope + intercept;
    const displayed = Math.fround(value);
    if (Number.isFinite(value) && value !== 0) {
      if (!Number.isFinite(displayed) || displayed === 0)
        throw new Error(name + " needs more intensity precision than Interactive can display.");
      min = Math.min(min, value);
      max = Math.max(max, value);
    }
    physical[i] = displayed;
  }
  if (min < max && Math.fround(min) === Math.fround(max))
    throw new Error(name + " needs more intensity precision than Interactive can display.");
  image.img = physical;
  image.hdr = Object.assign(Object.create(source.hdr), {
    datatypeCode:NIFTI_FLOAT32, numBitsPerVoxel:32, scl_slope:1, scl_inter:0,
  });
  return source;
}

function calibratePhysicalWindow(image) {
  // NiiVue's integer calibration fast path counts zero padding despite
  // ignoreZeroVoxels. Use the same floating-point calibration population for
  // scalar integers, without replacing their actual native rendering data.
  const values = image.img;
  if (values instanceof Float32Array || values instanceof Float64Array) {
    image.calMinMax();
    return;
  }
  image.img = Float32Array.from(values);
  try {
    image.calMinMax();
  } finally {
    image.img = values;
  }
}

function exteriorPaddingMask(image, source) {
  // Classify the original physical samples against the displayed window.
  // A scaled voxel just below Darkest can round up to it in the GPU texture.
  const {dims, scl_slope:slope, scl_inter:intercept} = source.hdr;
  const [width, height, depth] = dims.slice(1, 4);
  const plane = width * height, length = plane * depth, values = source.img;
  if (values.length !== length) return null;
  // Acquisitions can have finite signal at the edge of the field of view.
  // A positive Darkest value already clips those colors to the palette's
  // bottom. Treat only the clipped component connected to the edge as padding.
  const minimum = image.cal_max > image.cal_min && image.cal_min > 0 ? image.cal_min : 0;
  let mask, queue, end = 0;
  function visit(index) {
    if (mask?.[index] === 0) return;
    const value = values[index] * slope + intercept;
    if (Number.isFinite(value) && value !== 0 && !(minimum && value < minimum)) return;
    mask ??= new Uint8Array(length).fill(1);
    queue ??= new Uint32Array(length);
    mask[index] = 0;
    queue[end++] = index;
  }
  if (depth > 1) for (let i = 0; i < plane; i++) {
    visit(i);
    visit(length - plane + i);
  }
  for (let z = 0; z < depth; z++) {
    const start = z * plane;
    if (height > 1) for (let x = 0; x < width; x++) {
      visit(start + x);
      visit(start + plane - width + x);
    }
    if (width > 1) for (let y = 0; y < height; y++) {
      visit(start + y * width);
      visit(start + (y + 1) * width - 1);
    }
  }
  for (let head = 0; head < end; head++) {
    const i = queue[head], x = i % width, y = Math.floor(i / width) % height;
    if (x > 0) visit(i - 1);
    if (x + 1 < width) visit(i + 1);
    if (y > 0) visit(i - width);
    if (y + 1 < height) visit(i + width);
    if (i >= plane) visit(i - plane);
    if (i + plane < length) visit(i + plane);
  }
  return mask;
}

function paddingMask(image, source) {
  let mask = exteriorPaddingMask(image, source);
  const {img, nVox3D} = image;
  // Enclosed nonfinite voxels are missing too. A NaN texture lookup can
  // otherwise select either end of the palette depending on the GPU.
  if (img.length === nVox3D && (img instanceof Float32Array || img instanceof Float64Array)) {
    for (let i = 0; i < img.length; i++) {
      if (Number.isFinite(img[i])) continue;
      mask ??= new Uint8Array(img.length).fill(1);
      mask[i] = 0;
    }
  }
  return mask;
}

function updatePadding(volumes, index, source, inRender) {
  const image = volumes[index];
  const mask = paddingMask(image, source);
  const existing = volumes[image.modulationImage];
  if (existing) {
    existing.img = mask ?? existing.img.fill(1);
    return;
  }
  if (!mask) return;
  // Modulate RGB for the base and opacity for an overlay, leaving sampled values intact.
  const modulation = Object.assign(Object.create(image), {
    id:crypto.randomUUID(), img:mask, opacity:0, cal_min:0, cal_max:1, colormapNegative:"", colorbarVisible:false,
    hdr:Object.assign(Object.create(image.hdr), {
      datatypeCode:NIFTI_UINT8, numBitsPerVoxel:8, scl_slope:1, scl_inter:0, intent_code:0,
    }),
  });
  image.modulationImage = volumes.length;
  image.modulateAlpha = index > 0 || inRender ? 1 : 0;
  volumes.push(modulation);
}

function binaryMask(image) {
  if (image.img.length !== image.nVox3D) return false;
  const {scl_slope: slope, scl_inter: intercept} = image.hdr;
  let active = false;
  for (const value of image.img) {
    const scaled = value * slope + intercept;
    if (scaled === 1) active = true;
    else if (scaled !== 0) return false;
  }
  return active;
}

function nativeVoxel(source, mm) {
  const [x, y, z] = source.mm2vox(mm, true);
  const matrix = source.toRASvox;
  const native = source.permRAS.every((value, axis) => value === axis + 1) ? [x, y, z] :
    [0, 1, 2].map(i => matrix[i]*x + matrix[4+i]*y + matrix[8+i]*z + matrix[12+i]);
  // mm2vox and the renderer both transform in float32. Allow eight
  // float32 epsilons across the texture for exact native half-voxel ties.
  for (const [axis, value] of native.entries()) {
    const half = Math.floor(value) + .5;
    if (Math.abs(value - half) <= source.hdr.dims[axis + 1] * 2**-20) native[axis] = half;
  }
  if (native.some((value, axis) => !Number.isFinite(value) || value < -.5 || value > source.hdr.dims[axis + 1] - .5))
    return null;
  return native.map((value, axis) => Math.min(Math.floor(value + .5), source.hdr.dims[axis + 1] - 1));
}

function outlineLayer(nv, mask) {
  const [width, height, depth] = mask.hdr.dims.slice(1, 4);
  const plane = width * height;
  const edge = new Uint8Array(mask.nVox3D);
  const {scl_slope: slope, scl_inter: intercept} = mask.hdr;
  const inside = index => mask.img[index] * slope + intercept === 1;
  for (let z = 0; z < depth; z++) {
    for (let y = 0; y < height; y++) {
      for (let x = 0; x < width; x++) {
        const index = z * plane + y * width + x;
        if (!inside(index)) continue;
        if (x === 0 || x === width - 1 || y === 0 || y === height - 1 || z === 0 || z === depth - 1 ||
            !inside(index - 1) || !inside(index + 1) || !inside(index - width) || !inside(index + width) ||
            !inside(index - plane) || !inside(index + plane)) edge[index] = 1;
      }
    }
  }
  nv.addColormap("qc_mask_outline", {I:[0, 255], R:[0, 62], G:[0, 246], B:[0, 239], A:[0, 255]});
  return Object.assign(Object.create(mask), {
    id:crypto.randomUUID(), img:edge, opacity:0, cal_min:0, cal_max:1,
    // Only edge pixels should be opaque. The filled mask's modulation
    // texture would override the outline palette's transparent interior.
    modulationImage:null, modulateAlpha:0,
    colormap:"qc_mask_outline", colormapNegative:"", colormapLabel:null,
    hdr:Object.assign(Object.create(mask.hdr), {
      datatypeCode:NIFTI_UINT8, numBitsPerVoxel:8, scl_slope:1, scl_inter:0, intent_code:0,
    }),
  });
}

class ReviewVolume extends Niivue {
  canvasKeys = new Set();

  // NiiVue checks pointer bounds for canvas keyboard events. Each review pane
  // has its own focusable canvas, including after Go and keyboard navigation.
  cursorInBounds() {
    return document.activeElement === this.canvas || super.cursorInBounds();
  }

  keyDownListener(event) {
    if (!event.repeat) this.canvasKeys.delete(event.code);
    // NiiVue's modified frame shortcuts assume the first volume already exists.
    if (!this.volumes.length || event.metaKey || event.altKey) return;
    if (event.ctrlKey) {
      // NiiVue assigns Ctrl+U/D to axial steps. On Windows and Linux those
      // combinations are browser shortcuts for View Source and Bookmark.
      const apple = /Mac|iPad|iPhone|iPod/.test(navigator.platform);
      if (!apple || event.shiftKey || !["KeyU", "KeyD"].includes(event.code)) return;
    }
    if (event.repeat && !this.canvasKeys.has(event.code)) return;
    this.canvasKeys.add(event.code);
    super.keyDownListener(event);
  }

  keyUpListener(event) {
    // A modifier may be released first. Only finish shortcuts that started
    // on this canvas without a browser modifier.
    if (this.canvasKeys.delete(event.code) && !event.metaKey && !event.altKey && !event.ctrlKey)
      super.keyUpListener(event);
  }

  sliceScroll3D(direction = 0) {
    const clipPlane = this.scene.clipPlaneDepthAziElevs[this.uiData.activeClipPlaneIndex];
    // NiiVue uses a depth below 1.8 for an active volume clipping plane.
    if (!this.requestZoom || (this.volumes.length && clipPlane[0] < 1.8))
      return super.sliceScroll3D(direction);
    if (direction) this.requestZoom(this.scene.volScaleMultiplier + Math.sign(direction) * 0.25);
  }

  resetBriCon(event) {
    if (!this.fixedIntensityWindow) super.resetBriCon(event);
  }

  touchPoint(touch) {
    const box = this.canvas.getBoundingClientRect();
    return [(touch.clientX - box.left) * this.uiData.dpr, (touch.clientY - box.top) * this.uiData.dpr];
  }

  touchStartListener(event) {
    this.touchPan = null;
    this.rotatingTouch = false;
    const touches = event.targetTouches;
    if (!this.volumes.length || (!this.requestZoom && touches.length > 1))
      return super.touchStartListener(event);
    if (touches.length === 2 && this.requestZoom) {
      event.preventDefault();
      this.canvas.focus({preventScroll:true});
      this.pinch = {distance:this.touchDistance(touches), zoom:this.scene.pan2Dxyzmm[3]};
      // Cancel NiiVue's delayed tap and long-press contrast reset when a
      // second finger joins. A stationary first touch may already have sampled.
      this.uiData.touchdown = false;
      clearTimeout(this.uiData.touchTimer);
      this.uiData.touchTimer = null;
      if (this.pendingLandmark) {
        this.scene.crosshairPos = this.pendingLandmark.position;
        this.createOnLocationChange();
        this.drawScene();
        this.sync();
      }
      this.pendingLandmark = null;
      return;
    }
    if (this.pinch || touches.length !== 1) return;
    const [x, y] = this.touchPoint(touches[0]);
    if (this.opts.sliceType === this.sliceTypeRender) {
      event.preventDefault();
      this.canvas.focus({preventScroll:true});
      this.rotatingTouch = true;
      this.mouseDown(x / this.uiData.dpr, y / this.uiData.dpr);
      return;
    }
    if (this.scene.pan2Dxyzmm[3] <= 1) {
      this.pendingLandmark = {x, y, position:Array.from(this.scene.crosshairPos)};
      return super.touchStartListener(event);
    }
    event.preventDefault();
    this.touchPan = {x, y, tile:this.tileIndex(x, y), moved:false};
    this.uiData.pan2DxyzmmAtMouseDown = Array.from(this.scene.pan2Dxyzmm);
    this.canvas.focus({preventScroll:true});
  }

  touchDistance([first, second]) {
    return Math.hypot(first.clientX - second.clientX, first.clientY - second.clientY);
  }

  touchMoveListener(event) {
    if (this.pinch) {
      event.preventDefault();
      if (event.targetTouches.length === 2) {
        const distance = this.touchDistance(event.targetTouches);
        if (!this.pinch.distance) this.pinch.distance = distance;
        if (this.pinch.distance) {
          // Match the slider's quarter-step zoom. Using total displacement
          // makes the gesture independent of touch event frequency.
          const factor = Math.round(4 * this.pinch.zoom * distance / this.pinch.distance) / 4;
          if (factor !== this.scene.pan2Dxyzmm[3]) this.requestZoom(factor);
        }
      }
      return;
    }
    if (this.rotatingTouch && event.targetTouches.length === 1) {
      event.preventDefault();
      const [x, y] = this.touchPoint(event.targetTouches[0]);
      this.mouseMove(x / this.uiData.dpr, y / this.uiData.dpr);
      return;
    }
    if (this.pendingLandmark && event.targetTouches.length === 1) {
      const [x, y] = this.touchPoint(event.targetTouches[0]);
      if (Math.hypot(x - this.pendingLandmark.x, y - this.pendingLandmark.y) >= 4 * this.uiData.dpr)
        this.pendingLandmark = null;
    }
    if (!this.touchPan) return super.touchMoveListener(event);
    event.preventDefault();
    const start = this.touchPan;
    const [x, y] = this.touchPoint(event.targetTouches[0]);
    // A steady tap selects a landmark on release. A drag keeps it fixed.
    if (!start.moved && Math.hypot(x - start.x, y - start.y) < 4 * this.uiData.dpr) return;
    start.moved = true;
    if (start.tile < 0 || this.tileIndex(x, y) !== start.tile) return;
    this.dragForPanZoom([start.x, start.y, x, y]);
    this.drawScene();
  }

  touchEndListener(event) {
    this.pendingLandmark = null;
    if (this.pinch) {
      event.preventDefault();
      if (event.targetTouches.length) return;
      this.pinch = null;
      return super.touchEndListener(event);
    }
    if (this.rotatingTouch) {
      this.rotatingTouch = false;
      event.preventDefault();
      return;
    }
    if (!this.touchPan) return super.touchEndListener(event);
    event.preventDefault();
    const {x, y, moved} = this.touchPan;
    this.touchPan = null;
    if (!moved) this.mouseClick(x / this.uiData.dpr, y / this.uiData.dpr);
  }

  // Wheel and canvas keyboard navigation both enter through this NiiVue method.
  // Snap only axes that move; the other axes can hold a subvoxel RAS landmark.
  moveCrosshairInVox(...steps) {
    if (!this.volumes.length) return;
    const current = this.scene.crosshairPos;
    const voxel = this.frac2vox(current);
    const initialZ = voxel[2];
    const dims = this.volumes[0].dimsRAS;
    for (let axis = 0; axis < 3; axis++)
      voxel[axis] = Math.max(0, Math.min(dims[axis + 1] - 1, voxel[axis] + steps[axis]));
    const snapped = this.vox2frac(voxel);
    this.scene.crosshairPos = current.map((value, axis) => steps[axis] ? snapped[axis] : value);
    this.createOnLocationChange();
    if (this.opts.is2DSliceShader && initialZ !== voxel[2]) {
      this.updateGLVolume();
      this.refreshDrawing(false);
    }
    this.drawScene();
  }
}

export async function mountVolume(canvas, location, layers, settings, signal, title, requestZoom, frameWindows, fetchData = fetchOk) {
  settings = {...settings};
  const layerKey = layer => layer.id ?? layer.role;
  let layerSettings = Object.fromEntries(layers.filter(layer => layer.id).map(layer => [layer.id, layer.settings ?? {}]));

  function windowFor(layer, index, defaults = settings, overrides = layerSettings) {
    const overlay = layer.role === "overlay";
    const custom = Object.hasOwn(overrides, layer.id) ? overrides[layer.id] : {};
    return {
      cmap: custom.cmap ?? (overlay ? defaults.overlay_cmap || "jet" : defaults.underlay_cmap || "gray"),
      low: custom.low ?? (overlay ? defaults.vmin : defaults.underlay_vmin),
      high: custom.high ?? (overlay ? defaults.vmax : defaults.underlay_vmax),
      opacity: custom.opacity ?? (index ? Number(defaults.overlay_alpha ?? .5) : 1),
      signed: overlay && Boolean(custom.signed ?? defaults.signed_overlay),
      signed_threshold: custom.signed_threshold ?? defaults.signed_threshold,
      signed_max: custom.signed_max ?? defaults.signed_max,
    };
  }
  const nv = new ReviewVolume({
    isRadiologicalConvention: false,
    isSliceMM: true,
    yoke3Dto2DZoom: true,
    multiplanarShowRender: 0,
    dragAndDropEnabled: false,
    dragMode: DRAG_MODE.pan,
    isOrientCube: false,
    show3Dcrosshair: false,
    backColor: [0, 0, 0, 1],
  });
  // NiiVue shallow-copies its default scene. Its C shortcut writes into
  // the depth array before calling setClipPlane, so each pane needs its own.
  nv.scene.clipPlaneDepthAziElevs = nv.scene.clipPlaneDepthAziElevs.map(plane => [...plane]);
  nv.scene.clipPlanes = nv.scene.clipPlanes.map(plane => [...plane]);
  nv.setMouseEventConfig({leftButton: {primary: DRAG_MODE.crosshair, withShift: DRAG_MODE.pan}});
  nv.requestZoom = requestZoom;
  let linkedViewer;
  const release = () => {
    nv.broadcastTo([]);
    nv.cleanup();
    nv.volumes = [];
    canvas
      .getContext("webgl2")
      ?.getExtension("WEBGL_lose_context")
      ?.loseContext();
  };
  signal.throwIfAborted();
  signal.addEventListener("abort", release, { once: true });
  await nv.attachToCanvas(canvas);
  const textureLimit = nv.gl.getParameter(nv.gl.MAX_3D_TEXTURE_SIZE);
  const planes = ["Axial", "Coronal", "Sagittal"];
  let plane = 0;
  const plainArrows = ["ArrowLeft", "ArrowRight"];
  const cameraSteps = {ArrowLeft:[-5,0], ArrowRight:[5,0], ArrowUp:[0,5], ArrowDown:[0,-5]};
  const is3D = () => nv.opts.sliceType === nv.sliceTypeRender;
  function describeCanvas() {
    const type = nv.opts.sliceType;
    const view = is3D() ? "3D volume" : planes[type] ? planes[type].toLowerCase() + " slice" : "orthogonal views";
    canvas.setAttribute("aria-label", title + " " + view);
    canvas.setAttribute("aria-description", is3D() ? "Drag or use the arrow keys to rotate. Scroll to zoom."
      : (planes[type] || planes[plane]) + " · Left and Right step slices. Drag to move the crosshair. Shift-drag to pan.");
  }
  function selectPlane(event) {
    const box = canvas.getBoundingClientRect();
    const x = (event.clientX - box.left) * canvas.width / box.width;
    const y = (event.clientY - box.top) * canvas.height / box.height;
    const tile = nv.screenSlices.find(({leftTopWidthHeight:[l,t,w,h]}) =>
      x >= l && y >= t && x < l + w && y < t + h);
    if (tile?.axCorSag >= 0 && tile.axCorSag <= 2) plane = tile.axCorSag;
    describeCanvas();
    canvas.dataset.plane = planes[plane];
  }
  canvas.dataset.plane = "Axial";
  // NiiVue cancels native mouse focus in some tiles, including empty space.
  canvas.addEventListener("pointerdown", (event) => {
    if (event.isPrimary && event.button === 0) {
      selectPlane(event);
      canvas.focus({preventScroll:true});
    }
  }, {capture:true, signal});
  canvas.addEventListener("keydown", event => {
    if (event.shiftKey || event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return;
    const rotation = is3D() && cameraSteps[event.key];
    if (!rotation && !plainArrows.includes(event.key)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (rotation) {
      nv.setRenderAzimuthElevation(nv.scene.renderAzimuth + rotation[0], nv.scene.renderElevation + rotation[1]);
      return;
    }
    const steps = [0, 0, 0];
    const currentPlane = planes[nv.opts.sliceType] ? nv.opts.sliceType : plane;
    steps[2 - currentPlane] = event.key === "ArrowRight" ? 1 : -1;
    nv.moveCrosshairInVox(...steps);
    nv.sync();
  }, {capture:true, signal});
  canvas.addEventListener("blur", () => nv.canvasKeys.clear(), {signal});
  canvas.addEventListener("touchcancel", () => {
    nv.pinch = null;
    nv.touchPan = null;
    nv.pendingLandmark = null;
    nv.rotatingTouch = false;
  }, {signal});
  nv.setSliceType(nv.sliceTypeMultiplanar);
  describeCanvas();
  // NiiVue normally zooms the wheel in pan mode. Keep independent controls
  // for magnification and route the wheel to the anatomical tile under the pointer.
  canvas.addEventListener(
    "wheel",
    (event) => {
      if (!nv.volumes.length || !event.deltaY) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      selectPlane(event);
      canvas.focus({ preventScroll: true });
      const box = canvas.getBoundingClientRect();
      nv.mouseClick(
        event.clientX - box.left,
        event.clientY - box.top,
        -Math.sign(event.deltaY),
        true,
      );
    },
    { capture: true, passive: false, signal },
  );
  // NiiVue handles NaN in its contrast calculation, but infinities distort it.
  // Keep the unmodified voxel array for sampling when a display copy is needed.
  const sourceVolumes = [];
  const layerNotices = [];
  const unavailableFrames = [];
  const emptyFrames = [];
  const layerOpacity = [];
  const automaticWindows = [];
  const listeners = new Set();
  let maskOutline, outlineVisible = false, outlineReplacesOverlay = false, comparisonRole = null;
  const position = () => Array.from(nv.frac2mm(nv.scene.crosshairPos)).slice(0, 3);
  const describe = () => {
    if (!nv.volumes.length || signal.aborted) return;
    const mm = position();
    const values = sourceVolumes.map((v) => {
      const voxel = nativeVoxel(v, mm);
      if (!voxel) return "Outside image";
      const [x, y, z] = voxel;
      const [, width, height] = v.hdr.dims;
      const raw = v.img[x + width * (y + height * z)];
      const value = (v.hdr.scl_slope || 1) * raw + (v.hdr.scl_inter || 0);
      if (Number.isNaN(value)) return "Missing (NaN)";
      if (!Number.isFinite(value)) return value > 0 ? "Invalid (+Infinity)" : "Invalid (-Infinity)";
      return Number.isSafeInteger(value) ? value : Number(value.toPrecision(12));
    });
    location.textContent =
      "RAS · " +
      mm.map((x, i) => "XYZ"[i] + " " + x.toFixed(1)).join("   ") +
      " mm · Value " +
      values.join(" / ") + layerNotices.join("") + (outlineVisible ? " · Mask outline" : "");
    for (const listener of listeners) listener();
  };
  nv.onLocationChange = describe;
  nv.onSliceTypeChange = () => {
    const base = nv.volumes[0];
    const modulateAlpha = is3D() ? 1 : 0;
    if (base?.modulationImage != null && base.modulateAlpha !== modulateAlpha) {
      // In a volume render, opaque padding would block the view of the anatomy.
      base.modulateAlpha = modulateAlpha;
      nv.updateGLVolume();
    }
    describeCanvas();
    describe();
  };
  function signedWindow(image, source, window, title) {
    const threshold = Number(window.signed_threshold || 0);
    const {scl_slope: slope, scl_inter: intercept} = source.hdr;
    const visible = new Float32Array(source.img.length);
    let peak = 0;
    for (const raw of source.img) {
      const magnitude = Math.abs(raw * slope + intercept);
      if (Number.isFinite(magnitude) && magnitude >= threshold) peak = Math.max(peak, magnitude);
    }
    const limit = Math.max(window.signed_max ?? peak, threshold + Math.max(threshold * 2**-22, 2**-149));
    if (peak > 0) {
      for (let i = 0; i < visible.length; i++) {
        const value = source.img[i] * slope + intercept;
        const magnitude = Math.abs(value);
        if (Number.isFinite(value) && magnitude >= threshold && magnitude > 0) {
          // Reserve zero for hidden voxels and normalize colors independently of signal units.
          visible[i] = Math.sign(value) * (1 + Math.min(1, (magnitude - threshold) / (limit - threshold)));
        }
      }
    }
    image.img = visible;
    image.hdr = Object.assign(Object.create(source.hdr), {
      datatypeCode:NIFTI_FLOAT32, numBitsPerVoxel:32, scl_slope:1, scl_inter:0,
    });
    nv.addColormap("qcplus", signedPalettes.positive);
    nv.addColormap("qcminus", signedPalettes.negative);
    image.colormap = "qcplus";
    image.colormapNegative = "qcminus";
    // Keep the low end of the chosen palette opaque at the exact threshold.
    image.cal_min = 1 - 2/256;
    image.cal_max = 2;
    image.cal_minNeg = -2;
    image.cal_maxNeg = -image.cal_min;
    image.colormapType = 0;
    image.signedDisplay = {low:threshold, high:limit, empty:peak === 0};
    return peak ? "" : ` · ${title} · No nonzero overlay values reach the signed threshold (${threshold}).`;
  }
  function displayOpacity(index, window, notice, unavailable, empty) {
    return (index > 0 && (unavailable || empty)) || (window.signed && notice) ? 0 : window.opacity;
  }
  async function readLayer(layer, index, frame, readSignal = signal) {
    const url = layer.frameUrl ? layer.frameUrl + frame + ".nii" : layer.url;
    const requested = windowFor(layer, index);
    const [response, cmap] = await Promise.all([fetchData(url, {signal:readSignal}), colormap(nv, requested.cmap)]);
    const bytes = await readNiftiBuffer(response, layer.title, readSignal, textureLimit);
    const image = await NVImage.loadFromFile({
      file: new File([bytes], layer.name),
      name: layer.name,
      colormap: cmap,
      opacity: requested.opacity,
      ignoreZeroVoxels: true,
    });
    readSignal.throwIfAborted();
    if (!image.img?.length) throw new Error("Empty or unreadable NIfTI image");
    // Contrast may have changed while this frame was fetched and decoded.
    const window = windowFor(layer, index);
    let source = window.signed ? image : physicalDisplay(image, layer.title);
    let recalibrate = source !== image;
    let unavailable = false;
    if (image.img instanceof Float32Array || image.img instanceof Float64Array) {
      unavailable = !image.img.some(Number.isFinite);
      if (unavailable && index === 0 && !layer.frameUrl) throw new Error(layer.name + " contains no finite voxels");
      if (unavailable || image.img.some(value => value === Infinity || value === -Infinity)) {
        if (source === image) source = Object.assign(Object.create(image), {img:image.img, hdr:image.hdr});
        image.img = unavailable ? new image.img.constructor(image.img.length)
          : image.img.map(value => Number.isFinite(value) ? value : NaN);
        recalibrate = true;
      }
    }
    // Automatic windows use physical zero as the background for scaled
    // images, just as they do for the equivalent unscaled floating array.
    if (recalibrate || (!window.signed && !(image.img instanceof Float32Array || image.img instanceof Float64Array)))
      calibratePhysicalWindow(image);
    validateDisplayPrecision(image, layer.title);
    const {low, high, signed} = window;
    const {scl_slope:slope, scl_inter:intercept} = source.hdr;
    const empty = !unavailable && (index > 0 || layer.role === "overlay") && !source.img.some(raw => {
      const value = raw * (slope || 1) + (intercept || 0);
      return Number.isFinite(value) && value !== 0;
    });
    const frameTitle = layer.title + (layer.frameUrl ? ` frame ${frame + 1}` : "");
    let notice = unavailable ? ` · ${frameTitle} contains no finite voxels.` :
      empty ? ` · ${frameTitle} contains no nonzero finite voxels.` : "";
    const automaticRange = !signed && !unavailable ? [image.cal_min, image.cal_max] : null;
    if (index === 0) nv.fixedIntensityWindow = signed || low !== undefined || high !== undefined;
    if (!signed) [image.cal_min, image.cal_max] = displayLimits(window, [image.cal_min, image.cal_max], layer.title);
    if (signed) {
      // Keep the complete voxel values even when the display threshold hides all of them.
      source = Object.assign(Object.create(image), {img:source.img, hdr:source.hdr});
      const signedNotice = signedWindow(image, source, window, frameTitle);
      notice ||= signedNotice;
    }
    if (image.hdr.intent_code === NIFTI_INTENT_LABEL) {
      // Our colormaps describe a numeric window, not an atlas lookup by ID.
      // The scalar orientation shader uses nearest native texels and clips
      // outside the source extent. Keep the original header for sampling.
      if (source === image) source = Object.assign(Object.create(image), {img:image.img, hdr:image.hdr});
      image.hdr = Object.assign(Object.create(image.hdr), {intent_code:0});
    }
    image.opacity = displayOpacity(index, window, notice, unavailable, empty);
    return {image, source, notice, unavailable, empty, automaticRange};
  }
  function keepFrameWindow(layer, index, decoded) {
    const {image, automaticRange} = decoded;
    if (!layer.frameUrl || !automaticRange) return;
    // Only a displayed frame may set the baseline for a run. A pane
    // rebuild can start at a late frame, so preserve the baseline there.
    const key = layerKey(layer);
    const previous = frameWindows.get(key);
    if (previous) {
      [image.cal_min, image.cal_max] = displayLimits(windowFor(layer, index), previous, layer.title);
    } else if (automaticRange[1] > automaticRange[0]) {
      frameWindows.set(key, automaticRange);
    }
  }
  const shownFrames = layers.map(layer => layer.frame ?? 0);
  const displayVolumes = [];
  const decodedLayers = await Promise.all(layers.map((layer, index) => readLayer(layer, index, shownFrames[index])));
  for (const [index, decoded] of decodedLayers.entries()) {
    const {image, source, notice, unavailable, empty} = decoded;
    keepFrameWindow(layers[index], index, decoded);
    sourceVolumes.push(source);
    layerNotices.push(notice);
    unavailableFrames.push(unavailable);
    emptyFrames.push(empty);
    automaticWindows.push(decoded.automaticRange);
    layerOpacity.push(image.opacity);
    displayVolumes.push(image);
  }
  // Signed maps already control transparency through their threshold and palette.
  layers.forEach((layer, index) => {
    if (!windowFor(layer, index).signed) updatePadding(displayVolumes, index, sourceVolumes[index], false);
  });
  // Install the complete list once so each padding volume does not trigger a full render.
  nv.volumes = displayVolumes;
  nv.setVolume(displayVolumes[0], 0);
  nv.onIntensityChange = image => {
    const index = nv.volumes.indexOf(image);
    if (index < 0 || index >= layers.length || windowFor(layers[index], index).signed) return;
    updatePadding(nv.volumes, index, sourceVolumes[index], is3D());
    describe();
  };
  function updateLayers() {
    layers.forEach((layer, index) => {
      const hidden = (comparisonRole && comparisonRole !== layerKey(layer)) ||
        (index === 1 && outlineVisible && outlineReplacesOverlay);
      const isolated = index > 0 && comparisonRole === layerKey(layer);
      nv.volumes[index].opacity = hidden ? 0 : isolated && layerOpacity[index] > 0 ? 1 : layerOpacity[index];
    });
    if (maskOutline) maskOutline.opacity = outlineVisible ? 0.9 : 0;
    nv.updateGLVolume();
    describe();
  }
  describe();
  function camera() {
    const plane = nv.scene.clipPlaneDepthAziElevs[nv.uiData.activeClipPlaneIndex];
    return {
      pan: Array.from(nv.scene.pan2Dxyzmm).slice(0, 3),
      sliceType: nv.opts.sliceType,
      azimuth: nv.scene.renderAzimuth,
      elevation: nv.scene.renderElevation,
      ...(plane[0] < 1.8 ? {clip:{plane:[...plane], preset:nv.currentClipPlaneIndex}} : {}),
    };
  }
  function syncPosition() {
    // The linked viewer still needs an update when the dock owns focus.
    if (linkedViewer) {
      nv.doSyncCrosshair(linkedViewer);
      linkedViewer.drawScene();
      linkedViewer.createOnLocationChange();
    }
  }
  return {
    camera,
    is3D,
    set3D(enabled) {
      nv.setSliceType(enabled ? nv.sliceTypeRender : nv.sliceTypeMultiplanar);
    },
    onChange(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    hasFiniteVoxels(index) {
      return !unavailableFrames[index];
    },
    layerEnabled(index) {
      return windowFor(layers[index], index).opacity > 0;
    },
    voxel(index) {
      return nativeVoxel(sourceVolumes[index], position());
    },
    displayWindow(index) {
      const image = nv.volumes[index];
      const {signed, cmap:palette} = windowFor(layers[index], index);
      return signed ? {...image.signedDisplay, signed, palette} : {low:image.cal_min, high:image.cal_max, signed, palette};
    },
    isBinary(index) {
      return !layers[index].frameUrl && binaryMask(sourceVolumes[index]);
    },
    async prepareDisplay(next, contrastRole, nextLayers = layerSettings) {
      const updates = layers.map((layer, index) => {
        if (contrastRole && layerKey(layer) !== contrastRole) return null;
        const before = windowFor(layer, index);
        const after = windowFor(layer, index, next, nextLayers);
        return {before, after};
      });
      if (updates.some(update => update && update.before.signed !== update.after.signed)) return;
      const maps = await Promise.all(updates.map(update => update && !update.after.signed ? colormap(nv, update.after.cmap) : null));
      // A series can acquire its first usable range while another pane loads.
      // Resolve ranges only once the caller has all palettes, before any pane changes.
      return function validate() {
        const limits = updates.map((update, index) => {
          if (!update || update.after.signed) return null;
          const image = nv.volumes[index];
          const range = frameWindows.get(layerKey(layers[index])) || automaticWindows[index] || [image.cal_min, image.cal_max];
          return displayLimits(update.after, range, layers[index].title);
        });
        return () => apply(limits);
      };
      function apply(limits) {
        settings = {...next};
        layerSettings = nextLayers;
        layers.forEach((layer, index) => {
          if (!updates[index]) return;
          const {before, after} = updates[index];
          const image = nv.volumes[index];
          if (after.signed && !unavailableFrames[index] &&
              (before.signed_threshold !== after.signed_threshold || before.signed_max !== after.signed_max)) {
            const notice = signedWindow(image, sourceVolumes[index], after, layers[index].title);
            if (!emptyFrames[index]) layerNotices[index] = notice;
          }
          if (maps[index]) {
            const previouslyDarkest = image.cal_min;
            const previousBrightest = image.cal_max;
            if (image.colormap !== maps[index]) {
              image.colormap = maps[index];
              if (!(image.img instanceof Float32Array || image.img instanceof Float64Array)) calibratePhysicalWindow(image);
            }
            [image.cal_min, image.cal_max] = limits[index];
            if (previouslyDarkest !== image.cal_min || previousBrightest !== image.cal_max)
              updatePadding(nv.volumes, index, sourceVolumes[index], is3D());
          }
          if (!index) nv.fixedIntensityWindow = after.signed || after.low !== undefined || after.high !== undefined;
          layerOpacity[index] = displayOpacity(index, after, layerNotices[index], unavailableFrames[index], emptyFrames[index]);
        });
        updateLayers();
      }
    },
    hasBinaryOverlay() {
      return layers.length === 2 && !layers[1].frameUrl && binaryMask(sourceVolumes[1]);
    },
    async setMaskOutline(visible, asset) {
      if (visible && !maskOutline) {
        let mask = sourceVolumes[1];
        if (asset) {
          const response = await fetchData(asset.url, {signal});
          const bytes = await readNiftiBuffer(response, "Mask", signal, textureLimit);
          mask = await NVImage.loadFromFile({file:new File([bytes], asset.name)});
        }
        signal.throwIfAborted();
        if (!mask?.img || !binaryMask(mask)) throw new Error("Expected a nonempty binary mask with values 0 or 1.");
        maskOutline = outlineLayer(nv, mask);
        outlineReplacesOverlay = !asset;
        nv.addVolume(maskOutline);
      }
      outlineVisible = visible;
      if (visible) comparisonRole = null;
      updateLayers();
    },
    showComparison(role) {
      if (role) outlineVisible = false;
      comparisonRole = role;
      updateLayers();
    },
    async showFrame(index, frame, readSignal) {
      const layer = layers[index];
      const decoded = await readLayer(layer, index, frame, readSignal);
      if (readSignal.aborted) return false;
      const {image, source, notice, unavailable, empty} = decoded;
      const current = nv.volumes[index];
      const window = windowFor(layer, index);
      if (!window.signed && image.colormap !== current.colormap)
        image.colormap = current.colormap;
      keepFrameWindow(layer, index, decoded);
      if (decoded.automaticRange) automaticWindows[index] = decoded.automaticRange;
      if (!unavailableFrames[index] && !window.signed && current.cal_max > current.cal_min) {
        // Keep brightness comparable across the run and retain user adjustments.
        image.cal_min = current.cal_min;
        image.cal_max = current.cal_max;
      }
      const {id, modulationImage, modulateAlpha} = current;
      Object.assign(current, image, {id, modulationImage, modulateAlpha});
      if (!window.signed) updatePadding(nv.volumes, index, source, is3D());
      sourceVolumes[index] = source;
      layerNotices[index] = notice;
      unavailableFrames[index] = unavailable;
      emptyFrames[index] = empty;
      layerOpacity[index] = displayOpacity(index, window, notice, unavailable, empty);
      shownFrames[index] = frame;
      updateLayers();
      return true;
    },
    frameCaption() {
      const frames = layers.flatMap((layer, index) => layer.frameUrl
        ? [`${layers.length > 1 ? layer.title + " " : ""}frame ${shownFrames[index] + 1}/${layer.frames}`]
        : []);
      if (outlineVisible) frames.push("Mask outline");
      return frames.join(" · ");
    },
    frameSettings() {
      return Object.fromEntries(layers.flatMap((layer, index) => layer.frameUrl
        ? [[layerKey(layer), shownFrames[index] + 1]] : []));
    },
    position,
    moveSlice(axis, step) {
      const delta = [0, 0, 0];
      delta[axis] = step;
      nv.moveCrosshairInVox(...delta);
      syncPosition();
    },
    zoom(factor) {
      const xyz =
        factor === 1 ? [0, 0, 0] : Array.from(nv.scene.pan2Dxyzmm).slice(0, 3);
      nv.setPan2Dxyzmm([...xyz, factor]);
    },
    pose() {
      return {
        crosshair: Array.from(nv.scene.crosshairPos),
        camera: camera(),
      };
    },
    restore(pose, factor) {
      if (pose.crosshair) nv.scene.crosshairPos = [...pose.crosshair];
      if (pose.camera) {
        const {pan, sliceType, azimuth, elevation, clip} = pose.camera;
        if (nv.opts.sliceType !== sliceType) nv.setSliceType(sliceType);
        if (clip) {
          nv.currentClipPlaneIndex = clip.preset;
          nv.setClipPlane(clip.plane);
        }
        if (nv.scene.renderAzimuth !== azimuth || nv.scene.renderElevation !== elevation)
          nv.setRenderAzimuthElevation(azimuth, elevation);
        nv.setPan2Dxyzmm([...pan, factor]);
      } else nv.drawScene();
      describe();
    },
    viewer: nv,
    link(other) {
      linkedViewer = other?.viewer;
      nv.broadcastTo(linkedViewer ?? [], { crosshair: true, zoomPan: true });
    },
    go(mm) {
      const frac = nv.mm2frac(mm);
      if (!frac.every((x) => Number.isFinite(x) && x >= 0 && x <= 1))
        throw new Error("Position is outside the image");
      nv.scene.crosshairPos = frac;
      nv.drawScene();
      syncPosition();
      describe();
    },
    snapshot: () => {
      nv.drawScene();
      return canvas;
    },
  };
}
