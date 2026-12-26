const { test, expect } = require("@playwright/test");
const { openViewer, setCoordinates } = require("./viewer-controls.cjs");
const { createHash } = require("node:crypto");
const { readFile } = require("node:fs/promises");

const button = (page, name) => page.getByRole("button", { name, exact: true });

async function exportedPixels(page) {
  const download = page.waitForEvent("download");
  await button(page, "Export image").click();
  const file = await (await download).path();
  return createHash("sha256").update(await readFile(file)).digest("hex");
}

test("3-D wheel and sidebar zoom change the export and Fit restores it", async ({ page }) => {
  await page.goto("/");
  await button(page, "Interactive").click();
  const canvas = page.locator("#viewer canvas");
  await expect(button(page, "Export image")).toBeVisible();
  await canvas.click({ position: { x: 90, y: 65 } });
  const slices = await canvas.screenshot();
  await canvas.press("v");
  expect(await canvas.screenshot()).not.toEqual(slices);
  await expect(canvas).toHaveAttribute("aria-label", /3D volume/);

  await openViewer(page);
  const render = button(page, "3D view");
  await expect(render).toHaveAttribute("aria-pressed", "true");
  await render.click();
  await expect(canvas).toHaveAttribute("aria-label", /orthogonal views/);
  await render.click();
  await expect(render).toHaveAttribute("aria-pressed", "true");
  const fitted = await exportedPixels(page);
  const landmark = await page.locator("#viewer .location").textContent();
  await canvas.press("ArrowRight");
  expect(await exportedPixels(page)).not.toBe(fitted);
  await expect(page.locator("#viewer .location")).toHaveText(landmark);
  await canvas.press("ArrowLeft");
  expect(await exportedPixels(page)).toBe(fitted);
  const zoom = page.getByRole("slider", { name: "View zoom" });
  await zoom.fill("1.25");
  const magnified = await exportedPixels(page);
  expect(magnified).not.toBe(fitted);
  await zoom.press("End");
  await expect(zoom).toHaveValue("4");
  expect(await exportedPixels(page)).not.toBe(magnified);
  await button(page, "Fit").click();
  expect(await exportedPixels(page)).toBe(fitted);

  await canvas.hover({ position: { x: 90, y: 65 } });
  await page.mouse.wheel(0, -100);
  await expect(zoom).toHaveValue("1.25");
  await expect(page.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "125%");
  expect(await exportedPixels(page)).toBe(magnified);
  await button(page, "Fit").click();
  expect(await exportedPixels(page)).toBe(fitted);

  await canvas.hover({ position: { x: 90, y: 65 } });
  await page.mouse.wheel(0, -100);
  await expect(zoom).toHaveValue("1.25");
  const box = await canvas.boundingBox();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2 + 50, box.y + box.height / 2 + 20, {steps:4});
  await page.mouse.up();
  expect(await exportedPixels(page)).not.toBe(magnified);
  await expect(page.locator("#viewer .location")).toHaveText(landmark);
  await expect(zoom).toHaveValue("1.25");
});

test("linked panes restore their individual cameras across display and settings changes", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("combobox", { name: "QC task" }).selectOption("Statistical map");
  await button(page, "Interactive").click();
  await button(page, "Side by side").click();
  await expect(page.locator("#feedback")).toContainText("Linked");
  await openViewer(page);
  await page.getByRole("slider", {name:"View zoom"}).fill("1.25");
  const reference = page.locator('figure[data-role="underlay"] canvas');
  const overlay = page.getByLabel("Signed response orthogonal views");
  await reference.click({ position: { x: 90, y: 65 } });
  const defaultReference = await reference.screenshot();
  const defaultOverlay = await overlay.screenshot();
  await reference.click({ position: { x: 90, y: 65 } });
  await reference.press("v");
  const chosenReference = await reference.screenshot();
  expect(chosenReference).not.toEqual(defaultReference);
  expect(await overlay.screenshot()).toEqual(defaultOverlay);

  await button(page, "Combined").click();
  await button(page, "Side by side").click();
  await expect(page.locator("#feedback")).toContainText("Linked");
  expect(await reference.screenshot()).toEqual(chosenReference);
  expect(await overlay.screenshot()).toEqual(defaultOverlay);

  // Sample tissue in the overlay before changing its signed display window.
  const overlayPanel = page.locator('figure[data-role="overlay"]');
  await openViewer(page);
  await button(page, "Select Signed response layer").click();
  await setCoordinates(page, [-10, -4, 6]);
  await expect(overlayPanel.locator(".location")).toContainText("Value 4");
  const referenceWithSettings = await reference.screenshot();
  const overlayWithSettings = await overlay.screenshot();
  await page.getByText("Options", {exact:true}).click();
  await page.getByRole("group", {name:"Signed display range"}).getByLabel("Full color at magnitude").fill("8");
  const oldCanvas = await overlay.elementHandle();
  await button(page, "Apply settings").click();
  await expect.poll(() => overlay.screenshot()).not.toEqual(overlayWithSettings);
  expect(await oldCanvas.evaluate(element => element.isConnected)).toBe(true);
  await expect(page.locator("#feedback")).toContainText("Linked");
  expect(await reference.screenshot()).toEqual(referenceWithSettings);
  expect(await overlay.screenshot()).not.toEqual(overlayWithSettings);
});


test("opening a saved Interactive view restores its zoom and 3-D camera after reload", async ({ page, request }) => {
  const {tasks, reviews} = await (await request.get("/api/workspace")).json();
  const {id} = tasks.find(task => task.name === "Anatomy").cases[0];
  const review = "/api/review/" + id;
  const empty = {status:"Unreviewed", reason:"", notes:"", evidence:null};
  try {
    const clear = await page.request.put(review, {
      data: empty
    });
    expect(clear.ok()).toBe(true);
    await page.goto("/?case=" + id);
    await button(page, "Interactive").click();
    const canvas = page.locator("#viewer canvas");
    await expect(button(page, "Export image")).toBeVisible();
    await openViewer(page);
    const zoom = page.getByRole("slider", { name: "View zoom" });
    await zoom.fill("1.75");
    await canvas.focus();
    await canvas.press("v");
    const savedImage = await exportedPixels(page);

    const saved = page.waitForResponse(response =>
      response.url().endsWith(review) && response.request().method() === "PUT");
    await button(page, "Flag").click();
    expect((await saved).ok()).toBe(true);
    await page.reload();

    await page.getByText("Flag details (optional)", { exact: true }).click();
    await button(page, "Open saved view").click();
    await expect(page.getByText("Saved view opened.", { exact: true })).toBeVisible();
    await openViewer(page);
    await expect(zoom).toHaveValue("1.75");
    expect(await exportedPixels(page)).toBe(savedImage);
  } finally {
    await request.put(review, {data:{...empty, ...reviews[id]}});
  }
});

test("a saved 3-D clipping plane reopens with the same cut through the volume", async ({page, request}) => {
  const {tasks, reviews} = await (await request.get("/api/workspace")).json();
  const {id} = tasks.find(task => task.name === "Anatomy").cases[0];
  const review = "/api/review/" + id;
  const empty = {status:"Unreviewed", reason:"", notes:"", evidence:null};
  try {
    expect((await request.put(review, {data:empty})).ok()).toBe(true);
    await page.goto("/?case=" + id);
    await button(page, "Interactive").click();
    await openViewer(page);
    await button(page, "3D view").click();
    const canvas = page.locator("#viewer canvas");
    const uncut = await exportedPixels(page);
    await canvas.press("c");
    const clipped = await exportedPixels(page);
    expect(clipped).not.toBe(uncut);
    await canvas.hover({position:{x:90,y:65}});
    await page.mouse.wheel(0, -100);
    await expect.poll(() => exportedPixels(page)).not.toBe(clipped);
    const adjusted = await exportedPixels(page);
    const saved = page.waitForResponse(response =>
      response.url().endsWith(review) && response.request().method() === "PUT");
    await button(page, "Flag").click();
    expect((await saved).ok()).toBe(true);
    await page.reload();
    await page.getByText("Flag details (optional)", {exact:true}).click();
    await button(page, "Open saved view").click();
    await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
    await openViewer(page);
    expect(await exportedPixels(page)).toBe(adjusted);
    // C advances to the next preset after a restore, just as it would before a reload.
    await canvas.press("c");
    expect(await exportedPixels(page)).not.toBe(clipped);
  } finally {
    await request.put(review, {data:{...empty, ...reviews[id]}});
  }
});

test("a clipping shortcut leaves wheel zoom enabled on a fresh task", async ({page}) => {
  await page.goto("/");
  await button(page, "Interactive").click();
  await openViewer(page);
  const canvas = page.locator("#viewer canvas");
  await button(page, "3D view").click();
  await canvas.press("c");
  await page.locator("#task").selectOption("Statistical map");
  await button(page, "3D view").click();
  await expect(canvas).toHaveAttribute("aria-label", /3D volume/);
  await canvas.hover({position:{x:90,y:65}});
  await page.mouse.wheel(0, -100);
  await expect(page.getByRole("slider", {name:"View zoom"})).toHaveValue("1.25");
});
