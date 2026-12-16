const {test, expect} = require("@playwright/test");

const button = (page, name) => page.getByRole("button", {name, exact:true});
const separator = (page, name) => page.getByRole("separator", {name, exact:true});
const dimension = (locator, axis) => locator.evaluate((node, axis) => node.getBoundingClientRect()[axis], axis);

async function drag(page, handle, dx, dy) {
  await handle.scrollIntoViewIfNeeded();
  const {x, y, width, height} = await handle.boundingBox();
  const point = {x:x+width/2, y:y+height/2};
  await page.mouse.move(point.x, point.y);
  await page.mouse.down();
  await page.mouse.move(point.x+dx, point.y+dy, {steps:5});
  await page.mouse.up();
}

async function openSeries(page) {
  await page.setViewportSize({width:1440,height:1000});
  await page.goto("/");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Time series");
  await button(page, "Interactive").click();
  const raw = page.getByLabel("Raw orthogonal views");
  await expect(raw).toBeVisible();
  return raw;
}

test("the comparison splitter and scan edge resize independently without changing frames", async ({page}) => {
  const raw = await openSeries(page);
  const processed = page.getByLabel("Processed orthogonal views");
  const rawFrame = page.getByRole("spinbutton", {name:"Raw frame"});
  const processedFrame = page.getByRole("spinbutton", {name:"Processed frame"});
  await rawFrame.fill("3");
  await rawFrame.press("Enter");
  await expect(rawFrame).toHaveValue("3");

  const splitter = separator(page, "Resize comparison panes");
  await expect(splitter).toBeVisible();
  const rawWidth = await dimension(raw, "width");
  const processedWidth = await dimension(processed, "width");
  await drag(page, splitter, 70, 0);
  await expect.poll(() => dimension(raw, "width")).toBeGreaterThan(rawWidth + 20);
  await expect.poll(() => dimension(processed, "width")).toBeLessThan(processedWidth - 20);
  await drag(page, splitter, -120, 0);
  await expect.poll(() => dimension(raw, "width")).toBeLessThan(rawWidth - 20);
  await expect.poll(() => dimension(processed, "width")).toBeGreaterThan(processedWidth + 20);
  await splitter.press("Enter");
  await expect.poll(async () => Math.abs(await dimension(raw, "width") - rawWidth)).toBeLessThan(2);

  const scanEdge = separator(page, "Resize scan");
  const scanHeight = await dimension(raw, "height");
  await scanEdge.press("End");
  await expect.poll(() => dimension(raw, "height")).toBeGreaterThan(scanHeight);
  await expect.poll(() => dimension(processed, "height")).toBeGreaterThan(scanHeight);
  await scanEdge.press("Home");
  await expect.poll(() => dimension(raw, "height")).toBeLessThan(scanHeight);
  await scanEdge.press("Enter");
  await expect.poll(async () => Math.abs(await dimension(raw, "height") - scanHeight)).toBeLessThan(2);

  await page.setViewportSize({width:700,height:900});
  await expect(splitter).toBeHidden();
  await expect.poll(async () => (await processed.boundingBox()).y > (await raw.boundingBox()).y).toBe(true);
  await expect(rawFrame).toHaveValue("3");
  await expect(processedFrame).toHaveValue("1");
});

test("timeline height resets and the voxel divider can resize in both drag directions", async ({page}) => {
  const raw = await openSeries(page);
  await page.getByText("Raw timeline", {exact:true}).click();
  const motion = page.getByRole("slider", {name:"Motion frame", exact:true});
  await expect(motion).toBeVisible();
  const timelineEdge = separator(page, "Resize timeline");
  const initialTimelineHeight = await dimension(motion, "height");
  await timelineEdge.press("End");
  await expect.poll(() => dimension(motion, "height")).toBeGreaterThan(initialTimelineHeight);
  await timelineEdge.press("Enter");
  await expect.poll(async () => Math.abs(await dimension(motion, "height") - initialTimelineHeight)).toBeLessThan(2);
  await motion.press("ArrowRight");
  await expect(motion).toHaveAttribute("aria-valuenow", "2");
  await page.getByText("Raw timeline", {exact:true}).click();

  const voxelEdge = separator(page, "Resize voxel signal");
  const voxel = page.getByRole("slider", {name:"Raw voxel signal frame"});
  const voxelHeight = await dimension(voxel, "height");
  const scanHeight = await dimension(raw, "height");
  await drag(page, voxelEdge, 0, -50);
  await expect.poll(() => dimension(voxel, "height")).toBeGreaterThan(voxelHeight + 20);
  await expect.poll(() => dimension(raw, "height")).toBeLessThan(scanHeight - 20);
  const largerVoxelHeight = await dimension(voxel, "height");
  const reducedScanHeight = await dimension(raw, "height");
  const scanEdge = separator(page, "Resize scan");
  await scanEdge.press("ArrowDown");
  await expect.poll(() => dimension(raw, "height")).toBeGreaterThan(reducedScanHeight + 10);
  await expect.poll(async () => Math.abs(await dimension(voxel, "height") - largerVoxelHeight)).toBeLessThan(2);
  await drag(page, voxelEdge, 0, 100);
  await expect.poll(() => dimension(voxel, "height")).toBeLessThan(voxelHeight);
  await expect.poll(() => dimension(raw, "height")).toBeGreaterThan(scanHeight);
  await expect(voxel).toHaveAttribute("aria-valuenow", "2");
  await voxelEdge.press("Enter");
  await expect.poll(async () => Math.abs(await dimension(voxel, "height") - voxelHeight)).toBeLessThan(2);
  await scanEdge.press("Enter");
  await expect.poll(async () => Math.abs(await dimension(raw, "height") - scanHeight)).toBeLessThan(2);
});

test("the image edge expands Mosaic and saved figure viewports and restores their defaults", async ({page}) => {
  await page.setViewportSize({width:1440,height:1000});
  await page.goto("/");
  const task = page.getByRole("combobox", {name:"QC task"});
  await task.selectOption("Different grids");
  const frames = page.locator("#viewer .image-scroll");
  await expect(frames).toHaveCount(2);
  await expect(button(page, "Export image")).toBeVisible();
  await frames.locator("img").evaluateAll(async images => {
    await Promise.all(images.map(image => image.decode()));
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  });
  const edge = separator(page, "Resize images");
  const initial = await Promise.all([dimension(frames.nth(0), "height"), dimension(frames.nth(1), "height")]);
  await edge.press("End");
  for (const [index, height] of initial.entries())
    await expect.poll(() => dimension(frames.nth(index), "height")).toBeGreaterThan(height);
  await edge.press("Enter");
  for (const [index, height] of initial.entries())
    await expect.poll(async () => Math.abs(await dimension(frames.nth(index), "height") - height)).toBeLessThan(2);

  await task.selectOption("Saved mosaics");
  const figure = frames.first();
  await expect(figure.locator("img")).toBeVisible();
  const figureHeight = await dimension(figure, "height");
  await edge.press("End");
  await expect.poll(() => dimension(figure, "height")).toBeGreaterThan(figureHeight);
  await edge.press("Enter");
  await expect.poll(async () => Math.abs(await dimension(figure, "height") - figureHeight)).toBeLessThan(2);
});

test("the case list and narrow drawer can grow and restore independently", async ({page}) => {
  await page.goto("/");
  const list = page.locator("#cases");
  const listEdge = separator(page, "Resize case list");
  const initialList = await dimension(list, "height");
  await listEdge.press("End");
  await expect.poll(() => dimension(list, "height")).toBeGreaterThan(initialList);
  await listEdge.press("Enter");
  await expect.poll(async () => Math.abs(await dimension(list, "height") - initialList)).toBeLessThan(2);

  await page.setViewportSize({width:390,height:844});
  await page.reload();
  await button(page, "Cases").click();
  const drawer = page.locator("#case-sidebar");
  const drawerEdge = separator(page, "Resize drawer");
  const initialDrawer = await dimension(drawer, "height");
  await expect(listEdge).toBeHidden();
  await drag(page, drawerEdge, 0, -60);
  await expect.poll(() => dimension(drawer, "height")).toBeGreaterThan(initialDrawer);
  await drag(page, drawerEdge, 0, 100);
  await expect.poll(() => dimension(drawer, "height")).toBeLessThan(initialDrawer);
  await drawerEdge.press("Enter");
  await expect.poll(async () => Math.abs(await dimension(drawer, "height") - initialDrawer)).toBeLessThan(2);
  await expect(button(page, "Close drawer")).toBeInViewport();
});
