const {test, expect} = require("@playwright/test");
const { openViewer, setCoordinates } = require("./viewer-controls.cjs");

async function openSeries(page, request) {
  const model = await (await request.get("/api/workspace")).json();
  const [{id}] = model.tasks.find(task => task.name === "Time series").cases;
  await request.put(`/api/review/${id}`, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
  await page.goto(`/?case=${id}`);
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
