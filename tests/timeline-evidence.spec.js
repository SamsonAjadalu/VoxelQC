const {test, expect} = require("@playwright/test");
const { openViewer, setCoordinates, enableClipboard } = require("./viewer-controls.cjs");

async function openCleanCase(page, request, name) {
  const model = await (await request.get("/api/workspace")).json();
  const [{id}] = model.tasks.find(task => task.name === name).cases;
  const url = "/api/review/" + id;
  const reset = async () => {
    const response = await request.put(url, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
    expect(response.ok()).toBe(true);
  };
  await reset();
  await page.goto(`/?case=${id}`);
  return {id, url, reset};
}

async function openSeries(page, request) {
  const {id} = await openCleanCase(page, request, "Time series");
  await page.getByRole("button", {name:"Interactive", exact:true}).click();
  return id;
}

test("a long voxel trace draws its line and cursor and keeps the last frame reachable", async ({page}) => {
  const frames = 160_000;
  await page.route("**/test-voxel/0/0/0", route => route.fulfill({
    json:{values:Array.from({length:frames}, (_, i) => i % 100)},
  }));
  await page.goto("/");
  await page.evaluate(async count => {
    const {mountVoxelTrace} = await import("/static/timeline.js");
    let current = 0;
    const trace = mountVoxelTrace("/test-voxel/", "Long series", count, current, () => current, frame => {
      current = frame;
      trace.setFrame(frame);
    }, () => [0, 0, 0], new AbortController().signal);
    trace.node.hidden = false;
    document.body.prepend(trace.node);
  }, frames);

  const plot = page.getByRole("slider", {name:"Long series voxel signal frame"});
  await expect(plot).toHaveAttribute("aria-valuetext", "Frame 1 · 0");
  await expect(plot.locator("path")).toHaveAttribute("d", /^M.+L/);
  await plot.press("End");
  await expect(plot).toHaveAttribute("aria-valuetext", "Frame 160000 · 99");
  await expect(plot.locator("line")).toHaveAttribute("x1", "599");
});

test("CSV/TSV traces target their own frame controls and flags reopen the evidence", async ({page, request}) => {
  await page.setViewportSize({width:390, height:844});
  await openSeries(page, request);
  await page.getByText("Raw timeline", {exact:true}).click();
  await page.getByText("Processed timeline", {exact:true}).click();
  const raw = page.getByRole("slider", {name:"Motion frame", exact:true});
  const processed = page.getByRole("slider", {name:"signal frame", exact:true});
  const bounds = await raw.boundingBox();
  await raw.click({position:{x:bounds.width * 2 / 3, y:10}});
  await expect(raw).toHaveAttribute("aria-valuenow", "3");
  await expect(raw).toHaveAttribute("aria-valuetext", "Frame 3 · 2 s · 1.7");
  await expect(processed).toHaveAttribute("aria-valuenow", "1");
  await processed.press("ArrowRight");
  await expect(processed).toHaveAttribute("aria-valuetext", "Frame 2 · 1 s · No value");
  const rawVoxel = page.getByRole("slider", {name:"Raw voxel signal frame"});
  const processedVoxel = page.getByRole("slider", {name:"Processed voxel signal frame"});
  await expect(processedVoxel).toBeVisible();
  await raw.focus();
  await expect(rawVoxel).toBeVisible();
  await expect(processedVoxel).toBeHidden();
  await raw.press("End");
  await expect(raw).toHaveAttribute("aria-valuetext", "Frame 4 · 3 s · No value");

  const rawPane = page.locator('.image-frame[data-role="underlay"]');
  await openViewer(page);
  await page.getByRole("button", {name:"Select Raw layer", exact:true}).click();
  await setCoordinates(page, [6, 7, 8]);
  const location = await rawPane.locator("figcaption.location").textContent();
  await page.getByRole("button", {name:"Flag", exact:true}).click();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  const open = page.getByRole("button", {name:"Open saved view", exact:true});
  await expect(open).toBeVisible();
  await expect(page.getByText("Saved view · Raw frame 4 · Processed frame 2")).toBeVisible();
  await page.reload();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await open.click();
  await expect(page.getByText("Saved view opened.")).toBeVisible();
  await expect(rawPane.locator("figcaption.location")).toHaveText(location);
  await expect(rawPane.getByRole("spinbutton", {name:"Raw frame"})).toHaveValue("4");
  await expect(page.getByRole("spinbutton", {name:"Processed frame"})).toHaveValue("2");

  await page.route("**/api/geometry/*?timeline_revisions=1", async route => {
    const response = await route.fetch();
    const geometry = await response.json();
    geometry.timeline_revisions.underlay = "0".repeat(64);
    await route.fulfill({response,json:geometry});
  });
  await open.click();
  await expect(page.getByText("Saved view opened. Timeline changed or is unavailable · Raw.")).toBeVisible();
  await expect(rawPane.getByRole("spinbutton", {name:"Raw frame"})).toHaveValue("4");

  await page.getByRole("button", {name:"Next case", exact:true}).click();
  await page.getByText("Raw timeline", {exact:true}).click();
  await expect(page.getByText(/Timeline unavailable.*2 rows for 4 frames/)).toBeVisible();
  await expect(rawPane.getByRole("spinbutton", {name:"Raw frame"})).toHaveValue("1");
});

test("timeline shortcuts accumulate while loading and flagging freezes the visible frame", async ({page, request}) => {
  const id = await openSeries(page, request);
  await page.getByText("Raw timeline", {exact:true}).click();
  await page.getByText("Processed timeline", {exact:true}).click();
  const raw = page.getByRole("slider", {name:"Motion frame", exact:true});
  const processed = page.getByRole("slider", {name:"signal frame", exact:true});
  await processed.focus();
  await page.keyboard.press("ArrowRight");
  await expect(processed).toHaveAttribute("aria-valuenow", "2");
  await expect(raw).toHaveAttribute("aria-valuenow", "1");

  let release;
  await page.route(`**/api/volume/${id}/underlay/frame/1.nii`, async route => {
    await new Promise(resolve => { release = resolve; });
    await route.continue();
  });
  await raw.press("ArrowRight");
  await expect.poll(() => typeof release).toBe("function");
  await raw.press("ArrowRight");
  try {
    await expect(raw).toHaveAttribute("aria-valuenow", "3");
  } finally {
    release();
  }

  release = undefined;
  await page.route(`**/api/volume/${id}/underlay/frame/3.nii`, async route => {
    await new Promise(resolve => { release = resolve; });
    await route.continue();
  });
  await raw.press("End");
  await expect.poll(() => typeof release).toBe("function");
  await page.getByRole("button", {name:"Flag", exact:true}).click();
  release();
  await expect(page.getByRole("spinbutton", {name:"Raw frame"})).toHaveValue("3");
  await expect.poll(async () => (await (await request.get("/api/workspace")).json()).reviews[id]?.evidence.frames)
    .toEqual({underlay:3, overlay:2});
});

test("a Mosaic flag reopens the same rendered frames, layout and pan after reload", async ({page, request}) => {
  await page.setViewportSize({width:1024,height:740});
  const id = await openSeries(page, request);
  const button = name => page.getByRole("button", {name, exact:true});
  for (const [name, frame] of [["Raw frame", "3"], ["Processed frame", "4"]]) {
    const input = page.getByRole("spinbutton", {name});
    await input.fill(frame);
    await input.press("Enter");
    await expect(input).toHaveValue(frame);
  }
  await button("Combined").click();
  await button("Mosaic").click();
  const image = page.locator("#viewer img");
  await expect(image).toBeVisible();
  await openViewer(page);
  await page.getByLabel("Axial slice count").fill("48");
  const loaded = page.waitForResponse(r => r.ok() && r.url().includes("combined.png") &&
    new URL(r.url()).searchParams.get("settings")?.includes('"48"'));
  await button("Apply settings").click();
  await loaded;
  await expect(button("Export image")).toBeVisible();
  await page.getByRole("slider", {name:"View zoom"}).fill("2");
  const pane = page.locator("#viewer .image-scroll");
  const pan = () => pane.evaluate(node => [node.scrollLeft / (node.scrollWidth - node.clientWidth),
    node.scrollTop / (node.scrollHeight - node.clientHeight)]);
  await pane.evaluate(node => node.scrollTo((node.scrollWidth - node.clientWidth) / 2, (node.scrollHeight - node.clientHeight) / 2));
  const originalPan = await pan();
  const png = () => image.evaluate(async node => {
    const pixels = await (await fetch(node.src)).arrayBuffer();
    return Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", pixels)));
  });
  const original = await png();
  await button("Flag").click();
  await expect.poll(async () => (await (await request.get("/api/workspace")).json()).reviews[id]?.evidence?.mode).toBe("mosaic");
  const saved = (await (await request.get("/api/workspace")).json()).reviews[id].evidence;
  expect(saved).toMatchObject({mode:"mosaic", display:"combined", zoom:2, frames:{underlay:3, overlay:4}});
  expect(saved.columns).toBeGreaterThan(1);
  await page.reload();
  await page.setViewportSize({width:900,height:700});
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await button("Open saved view").click();
  await expect(page.getByText("Saved view opened.")).toBeVisible();
  await expect(button("Mosaic")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByText(/Raw · Frame 3 · Processed · Frame 4/)).toBeVisible();
  await expect.poll(png).toEqual(original);
  await expect.poll(async () => (await pan()).map(value => Math.round(value * 10))).toEqual(originalPan.map(value => Math.round(value * 10)));
});


test("flagging again captures the newly loaded Interactive frame and restores it after reload", async ({page, request}) => {
  const id = await openSeries(page, request);
  const button = name => page.getByRole("button", {name, exact:true});
  const raw = page.getByRole("spinbutton", {name:"Raw frame", exact:true});
  async function flag() {
    const reply = page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith("/api/review/" + id));
    await button("Flag").click();
    const response = await reply;
    expect(response.ok()).toBe(true);
    return response.json();
  }
  await expect(button("Export image")).toBeVisible();
  expect((await flag()).evidence.frames.underlay).toBe(1);
  expect((await flag()).status).toBe("Unreviewed");
  await raw.fill("3");
  await raw.press("Enter");
  await expect(raw).toHaveValue("3");
  await expect(button("Export image")).toBeVisible();
  expect((await flag()).evidence.frames.underlay).toBe(3);

  // Finish loading between pointerdown and pointerup on the saved-view button.
  // The readiness notice must not move the button out from under the pointer.
  const loading = Promise.withResolvers();
  await page.route("**/api/mosaic/**", async route => {
    await loading.promise;
    await route.continue();
  });
  await page.reload();
  await expect(page.locator('#flag-settings [data-view-action="open"]')).toBeAttached();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await expect(page.locator("#review-readiness")).toBeVisible();
  const open = button("Open saved view");
  await open.hover();
  await page.mouse.down();
  loading.resolve();
  await expect(button("Export image")).toBeVisible();
  await expect(page.locator("#review-readiness")).toBeHidden();
  await page.mouse.up();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
  await expect(raw).toHaveValue("3");
});

test("switching displays cancels an in-flight saved view without leaving pending status", async ({page, request}) => {
  const id = await openSeries(page, request);
  const button = name => page.getByRole("button", {name, exact:true});
  await expect(button("Export image")).toBeVisible();
  await button("Flag").click();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  let release;
  await page.route(`**/api/geometry/${id}`, async route => {
    await new Promise(resolve => { release = resolve; });
    await route.continue().catch(() => {});
  }, {times:1});
  await button("Open saved view").click();
  await expect.poll(() => typeof release).toBe("function");
  const opening = page.getByText("Opening saved view…", {exact:true});
  await expect(opening).toBeVisible();
  await button("Combined").click();
  release();
  await expect(button("Combined")).toHaveAttribute("aria-pressed", "true");
  await expect(opening).toBeHidden();
  await button("Open saved view").click();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
  await expect(button("Side by side")).toHaveAttribute("aria-pressed", "true");
});


test("the voxel plot stops announcing the previous landmark value during a new read", async ({page, request}) => {
  const id = await openSeries(page, request);
  await openViewer(page);
  await page.getByRole("button", {name:"Select Raw layer", exact:true}).click();
  const plot = page.getByRole("slider", {name:"Raw voxel signal frame"});
  await plot.scrollIntoViewIfNeeded();
  await expect(plot).toHaveAttribute("aria-valuetext", "Frame 1 · 0 s · 20");
  const pending = Promise.withResolvers();
  await page.route(`**/api/volume/${id}/underlay/voxel/**`, route => pending.resolve(route), {times:1});
  await setCoordinates(page, [3,4,5]);
  await plot.scrollIntoViewIfNeeded();
  const route = await pending.promise;
  await expect(plot).toHaveAttribute("aria-valuetext", "Frame 1 · Reading voxel…");
  await route.fulfill({status:503, json:{error:"Voxel read failed."}});
  await expect(plot).toHaveAttribute("aria-valuetext", "Frame 1 · Voxel read failed.");
  await plot.press("ArrowRight");
  await expect(plot).toHaveAttribute("aria-valuetext", "Frame 2 · 1 s · 40");
});

test("saving a later 4D frame preserves the displayed contrast across a cold reopen", async ({page, request, context}) => {
  await enableClipboard(context);
  const {url, reset} = await openCleanCase(page, request, "Time series with missing voxels");
  const button = name => page.getByRole("button", {name, exact:true});
  const frame = page.getByRole("spinbutton", {name:"Underlay frame", exact:true});
  const canvas = page.getByLabel("Underlay orthogonal views");
  // The first finite frame defines the contrast. Frame 4 has twice its intensity.
  for (const n of ["2", "4"]) {
    await frame.fill(n);
    await frame.press("Enter");
    await expect(frame).toHaveValue(n);
  }
  await button("Copy view settings").click();
  await expect(page.getByText("View settings copied.", {exact:true})).toBeVisible();
  const copied = await page.evaluate(async () => JSON.parse(await navigator.clipboard.readText()));
  const save = page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith(url));
  await button("Flag").click();
  const {evidence} = await (await save).json();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await expect(button("Open saved view")).toBeVisible();
  const before = await canvas.screenshot();
  expect(copied.underlay_vmax).toBeLessThanOrEqual(100);
  expect(copied.underlay_vmin).toBeLessThan(copied.underlay_vmax);
  expect(evidence.settings).toMatchObject({underlay_vmin:copied.underlay_vmin, underlay_vmax:copied.underlay_vmax});
  await page.reload();
  await expect(frame).toHaveValue("1");
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await button("Open saved view").click();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
  await expect(frame).toHaveValue("4");
  expect(await canvas.screenshot()).toEqual(before);
  await reset();
});

for (const mode of ["Interactive", "Mosaic"]) for (const enable of [true, false]) {
  test(mode + " flags reopen after turning signed overlays " + (enable ? "on" : "off"), async ({page, request}) => {
    const {url, reset} = await openCleanCase(page, request, enable ? "Time series" : "Statistical map");
    const button = name => page.getByRole("button", {name, exact:true});
    await button("Combined").click();
    if (mode === "Interactive") await button(mode).click();
    await expect(button("Export image")).toBeVisible();
    await openViewer(page);
    if (mode === "Interactive") await page.getByText("Options", {exact:true}).click();
    const signed = page.getByLabel("Signed overlay", {exact:true});
    await signed.setChecked(enable);
    const applied = page.waitForResponse(r => r.url().includes(mode === "Interactive" ? "/api/settings/" : "/api/mosaic/"));
    await button("Apply settings").click();
    expect((await applied).ok()).toBe(true);
    await expect(button("Apply settings")).toBeEnabled();
    await expect(button("Export image")).toBeVisible();
    const save = page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith(url));
    await button("Flag").click();
    const response = await save;
    expect(response.ok()).toBe(true);
    expect((await response.json()).evidence.settings.signed_overlay).toBe(enable);
    await page.reload();
    await expect(button("Export image")).toBeVisible();
    await page.getByText("Flag details (optional)", {exact:true}).click();
    await button("Open saved view").click();
    await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
    await expect(button(mode)).toHaveAttribute("aria-pressed", "true");
    await openViewer(page);
    await expect(signed).toBeChecked({checked:enable});
    await reset();
  });
}

test("a delayed 4D frame uses the signed threshold applied while it was loading", async ({page, request}) => {
  const {url, reset} = await openCleanCase(page, request, "Time series");
  const button = name => page.getByRole("button", {name, exact:true});
  await button("Combined").click();
  await button("Interactive").click();
  await expect(button("Export image")).toBeVisible();
  await openViewer(page);
  await page.getByText("Options", {exact:true}).click();
  await page.getByLabel("Signed overlay", {exact:true}).check();
  await button("Apply settings").click();
  await expect(button("Apply settings")).toBeEnabled();
  await expect(button("Export image")).toBeVisible();

  const frame = page.getByRole("spinbutton", {name:"Processed frame", exact:true});
  const reading = page.locator("#viewer .location");
  const scale = page.getByLabel("Processed display scale", {exact:true});
  const warning = "No nonzero overlay values reach the signed threshold (95)";
  await expect(scale).toBeVisible();
  const held = Promise.withResolvers();
  await page.route("**/overlay/frame/1.nii", route => held.resolve(route), {times:1});
  await frame.press("ArrowUp");
  const route = await held.promise;
  try {
    await page.getByLabel("Hide below magnitude", {exact:true}).fill("95");
    await page.getByLabel("Full color at magnitude", {exact:true}).fill("100");
    await button("Apply settings").click();
    await expect(reading).toContainText(warning);
    await expect(scale).toBeHidden();
  } finally {
    await route.continue();
  }
  await expect(frame).toHaveValue("2");
  await expect(reading).toContainText("Value 20 / 45");
  await expect(reading).toContainText(warning);
  await expect(scale).toBeHidden();

  const save = page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith(url));
  await button("Flag").click();
  const {evidence} = await (await save).json();
  expect(evidence.frames.overlay).toBe(2);
  expect(Number(evidence.settings.signed_threshold)).toBe(95);
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await button("Open saved view").click();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
  await expect(reading).toContainText(warning);
  await expect(scale).toBeHidden();
  await reset();
});

test("reopening a saved flat frame discards a later frame's automatic contrast", async ({page, request}) => {
  const {url, reset} = await openCleanCase(page, request, "Flat opening frame");
  const button = name => page.getByRole("button", {name, exact:true});
  const frame = page.getByRole("spinbutton", {name:"Signal frame", exact:true});
  const canvas = page.getByLabel("Signal orthogonal views", {exact:true});
  await expect(page.locator("#viewer .location")).toContainText("Value 40");
  const save = page.waitForResponse(r => r.request().method() === "PUT" && r.url().endsWith(url));
  await button("Flag").click();
  const {evidence} = await (await save).json();
  expect(evidence.frames.signal).toBe(1);
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await expect(button("Open saved view")).toBeVisible();
  const flat = await canvas.screenshot();
  await frame.press("ArrowUp");
  await expect(frame).toHaveValue("2");
  expect(await canvas.screenshot()).not.toEqual(flat);
  await button("Open saved view").click();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
  await expect(frame).toHaveValue("1");
  expect(await canvas.screenshot()).toEqual(flat);
  await reset();
});

test("a delayed palette does not restore an empty window over the first finite frame", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Time series with missing voxels");
  const button = name => page.getByRole("button", {name, exact:true});
  const frame = page.getByRole("spinbutton", {name:"Underlay frame", exact:true});
  const canvas = page.getByLabel("Underlay orthogonal views");
  const palette = page.locator('#controls [name="underlay_cmap"]');
  await expect(page.locator("#viewer .location")).toContainText("no finite voxels");
  await openViewer(page);
  const held = Promise.withResolvers();
  await page.route("**/api/palette/hot", route => held.resolve(route), {times:1});
  await palette.selectOption("hot");
  await button("Apply settings").click();
  const route = await held.promise;
  try {
    await frame.press("ArrowUp");
    await expect(frame).toHaveValue("2");
  } finally {
    await route.continue();
  }
  await expect(palette).toHaveAttribute("data-initial", "hot");
  const delayed = await canvas.screenshot();

  // Applying the same palette after the frame has loaded should give identical pixels.
  for (const name of ["gray", "hot"]) {
    await palette.selectOption(name);
    await button("Apply settings").click();
    await expect(palette).toHaveAttribute("data-initial", name);
  }
  expect((await canvas.screenshot()).equals(delayed)).toBe(true);
});

for (const [paletteLayer, other, field] of [
  ["Processed", "Raw", "overlay_cmap"], ["Raw", "Processed", "underlay_cmap"],
]) {
  test("a delayed " + paletteLayer + " palette preserves the other pane's first usable frame", async ({page, request}) => {
    await openCleanCase(page, request, "Paired opening frames");
    const button = name => page.getByRole("button", {name, exact:true});
    await openViewer(page);
    await expect(button("Export image")).toBeVisible();
    const frame = page.getByRole("spinbutton", {name:other + " frame", exact:true});
    const canvas = page.getByLabel(other + " orthogonal views", {exact:true});
    const palette = page.locator('#controls [name="' + field + '"]');
    await button("Select " + paletteLayer + " layer").click();
    const held = Promise.withResolvers();
    await page.route("**/api/palette/hot", route => held.resolve(route), {times:1});
    await palette.selectOption("hot");
    await button("Apply settings").click();
    const route = await held.promise;
    let visible;
    try {
      await frame.press("ArrowUp");
      await expect(frame).toHaveValue("2");
      visible = await canvas.screenshot();
    } finally {
      await route.continue();
    }
    await expect(palette).toHaveAttribute("data-initial", "hot");
    await expect(frame).toHaveValue("2");
    expect((await canvas.screenshot()).equals(visible)).toBe(true);
  });
}

test("a rejected second pane's range leaves the first pane untouched", async ({page, request}) => {
  await openSeries(page, request);
  const button = name => page.getByRole("button", {name, exact:true});
  await openViewer(page);
  await expect(button("Export image")).toBeVisible();
  const raw = page.getByLabel("Raw orthogonal views", {exact:true});
  await button("Select Raw layer").click();
  const high = page.locator('#controls [name="underlay_vmax"]');
  await high.fill("40");
  await button("Select Processed layer").click();
  await page.locator('#controls [name="vmin"]').fill("1");
  await page.locator('#controls [name="vmax"]').fill("1.000000001");
  const before = await raw.screenshot();
  await button("Apply settings").click();
  await expect(page.locator("#settings-error")).toContainText("needs more intensity precision");
  await expect(high).toHaveAttribute("data-initial", "100");
  expect((await raw.screenshot()).equals(before)).toBe(true);
});

for (const failure of ["network", "conflict"]) {
  test(`Open saved view ignores a replacement rejected by ${failure}`, async ({page, request, context}) => {
    const {id, url, reset} = await openCleanCase(page, request, "Time series");
    const button = (tab, name) => tab.getByRole("button", {name, exact:true});
    const raw = tab => tab.getByRole("spinbutton", {name:"Raw frame", exact:true});
    const reading = tab => tab.locator('#viewer [data-role="underlay"] .location');
    const change = async (tab, frame) => {
      await raw(tab).fill(String(frame));
      await raw(tab).press("Enter");
      await expect(reading(tab)).toContainText("Value " + 20 * frame);
    };
    const expected = failure === "network" ? 1 : 2;
    try {
      await button(page, "Interactive").click();
      await expect(reading(page)).toContainText("Value 20");
      await button(page, "Flag").click();
      await page.locator("#flag-settings summary").click();
      await expect(button(page, "Replace saved view")).toBeVisible();
      if (failure === "conflict") {
        const other = await context.newPage();
        await other.goto("/?case=" + id);
        await button(other, "Interactive").click();
        await change(other, 2);
        await other.locator("#flag-settings summary").click();
        await button(other, "Replace saved view").click();
        await expect(other.locator(".flag-evidence")).toContainText("Raw frame 2");
        await other.close();
      } else {
        await page.route("**" + url, route => route.abort("connectionreset"), {times:1});
      }
      await change(page, failure === "network" ? 4 : 3);
      await button(page, "Replace saved view").click();
      const resolve = button(page, failure === "network" ? "Dismiss" : "Use saved review");
      await expect(resolve).toBeVisible();
      await button(page, "Next case").click();
      await expect(button(page, "Pass")).toBeEnabled();
      await button(page, "Previous case").click();
      await expect(button(page, "Pass")).toBeEnabled();
      await page.locator("#flag-settings summary").click();
      await button(page, "Open saved view").click();
      await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
      const record = (await (await request.get(url + "/context")).json()).record;
      expect(record.evidence.frames.underlay).toBe(expected);
      const csv = await (await request.get("/api/export.csv")).text();
      const row = csv.split("\r\n").find(line => line.includes(",Time series,001,"));
      expect(row).toMatch(new RegExp('""frames"": \\{[^}]*""underlay"": ' + expected));
      expect.soft(await raw(page).inputValue()).toBe(String(expected));
      expect.soft(await reading(page).innerText()).toContain("Value " + 20 * expected);
      await resolve.click();
      expect(await page.locator(".flag-evidence").innerText()).toContain("Raw frame " + expected);
      expect(await raw(page).inputValue()).toBe(String(expected));
    } finally {
      await reset();
    }
  });
}

test("a held Flag click survives viewport restoration from the preceding flagged scan", async ({page, request}) => {
  await page.setViewportSize({width:815, height:730});
  const model = await (await request.get("/api/workspace")).json();
  const [first, second] = model.tasks.find(task => task.name === "Time series").cases;
  const button = name => page.getByRole("button", {name, exact:true});
  const review = scan => "/api/review/" + scan.id;
  const reset = async () => {
    for (const scan of [first, second]) {
      const response = await request.put(review(scan), {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
      expect(response.ok()).toBe(true);
    }
  };
  await reset();
  try {
    await page.goto("/?case=" + first.id);
    await button("Interactive").click();
    await button("Combined").click();
    await expect(button("Export image")).toBeVisible();
    await button("Flag").click();
    await expect(page.locator('#flag-settings [data-view-action="open"]')).toBeAttached();
    // Preserve part of the previous scan above the viewport. Its collapsed flag
    // details occupy a reserved row until the next scan finishes loading.
    await page.evaluate(() => window.scrollTo(0, 68));
    await expect.poll(() => page.evaluate(() => scrollY)).toBe(68);
    const held = Promise.withResolvers();
    await page.route("**/api/volume/" + second.id + "/overlay/frame/0.nii", route => held.resolve(route), {times:1});
    await button("Next case").click();
    const route = await held.promise;
    await expect(button("Pass")).toBeDisabled();
    await button("Flag").hover();
    await page.mouse.down();
    try {
      await route.continue();
      await expect(button("Pass")).toBeEnabled();
      await expect(page.locator("html")).not.toHaveClass(/changing-case/);
    } finally {
      await page.mouse.up();
    }
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    const record = async scan => (await (await request.get(review(scan) + "/context")).json()).record;
    await expect.poll(() => record(second)).toMatchObject({
      status:"Flagged", evidence:{frames:{underlay:1, overlay:1}},
    });
    expect((await record(first)).status).toBe("Flagged");
  } finally {
    await reset();
  }
});
