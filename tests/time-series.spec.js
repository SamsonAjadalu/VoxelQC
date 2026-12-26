const { test, expect } = require("@playwright/test");

async function enterFrame(field, frame) {
  await field.fill(String(frame));
  await field.press("Enter");
}

test("Frame controls and the voxel graph choose each run's Mosaic frame", async ({page, context}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.setViewportSize({width:430, height:820});
  await page.goto("/");
  const button = name => page.getByRole("button", {name, exact:true});
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Time series");
  // Wait for the new task's two panes before clicking the narrow toolbar.
  await expect(page.getByText("Frame 1 · switch to Interactive to browse frames", {exact:true})).toHaveCount(2);
  await expect(button("Pass")).toBeEnabled();
  await button("Interactive").click();
  await expect(button("Interactive")).toHaveAttribute("aria-pressed", "true");
  const raw = page.getByRole("group", {name:"Raw frames", exact:true});
  const processed = page.getByRole("group", {name:"Processed frames", exact:true});
  const rawFrame = raw.getByRole("spinbutton"), processedFrame = processed.getByRole("spinbutton");
  await expect(rawFrame).toHaveValue("1");
  await expect(processedFrame).toHaveValue("1");
  await expect(page.locator('.frame-controls input[type="range"]')).toHaveCount(0);
  const caseLabel = page.locator("#identity");
  const initialCase = await caseLabel.textContent();
  await rawFrame.press("ArrowUp");
  await expect(rawFrame).toHaveValue("2");
  await expect(processedFrame).toHaveValue("1");
  await processedFrame.press("ArrowUp");
  await expect(processedFrame).toHaveValue("2");
  const graph = page.getByRole("slider", {name:"Processed voxel signal frame"});
  const graphBox = await graph.boundingBox();
  await graph.click({position:{x:graphBox.width * 2 / 3, y:10}});
  await expect(processedFrame).toHaveValue("3");
  await expect(rawFrame).toHaveValue("2");
  await expect(caseLabel).toHaveText(initialCase);

  const requests = Promise.all([
    page.waitForResponse(r => r.ok() && r.url().includes("underlay.png") &&
      new URL(r.url()).searchParams.get("underlay_frame") === "2"),
    page.waitForResponse(r => r.ok() && r.url().includes("overlay.png") &&
      new URL(r.url()).searchParams.get("overlay_frame") === "3" &&
      new URL(r.url()).searchParams.get("underlay_frame") === "2"),
  ]);
  await button("Mosaic").click();
  await requests;
  await expect(page.getByText("Frame 2 · switch to Interactive to browse frames", {exact:true})).toBeVisible();
  await expect(page.getByText("Frame 3 · switch to Interactive to browse frames", {exact:true})).toBeVisible();
  await button("Combined").click();
  await expect(page.getByText(/Raw · Frame 2 · Processed · Frame 3/)).toBeVisible();
  await button("Copy view settings").click();
  await expect(page.getByText("View settings copied.", {exact:true})).toBeVisible();
  const snapshot = await page.evaluate(async () => JSON.parse(await navigator.clipboard.readText()));
  expect(snapshot.frames).toEqual({underlay:2, overlay:3});
  await button("Interactive").click();
  await expect(rawFrame).toHaveValue("2");
  await expect(processedFrame).toHaveValue("3");
  await button("Next case").press("ArrowRight");
  await expect(caseLabel).not.toHaveText(initialCase);
  await expect(rawFrame).toHaveValue("1");
  await expect(processedFrame).toHaveValue("1");
  await button("Mosaic").click();
  await expect(page.getByText(/Raw · Frame 1 · Processed · Frame 1/)).toBeVisible();
});

test("4D review steps, scrubs and plays while preserving the case and the linked landmark", async ({page}) => {
  const button = name => page.getByRole("button", {name, exact:true});
  await page.setViewportSize({width:390, height:820});
  await page.goto("/");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Time series");
  await expect(page.getByText("Frame 1 · switch to Interactive to browse frames", {exact:true})).toHaveCount(2);
  await expect(page.getByRole("region", {name:"Raw image"}).getByRole("img")).toBeVisible();
  await button("Interactive").click();
  const raw = page.getByRole("group", {name:"Raw frames"});
  const processed = page.getByRole("group", {name:"Processed frames"});
  const readings = page.locator("#viewer .location");
  const identity = await page.locator("#identity").textContent();
  const coordinates = () => readings.first().textContent().then(text => text.split(" · Value")[0]);
  await expect(readings.first()).toContainText("Value 20");
  await expect(readings.last()).toContainText("Value 25");
  const start = await coordinates();
  const canvas = page.getByLabel("Raw orthogonal views");
  const firstImage = await canvas.screenshot();

  await raw.getByRole("button", {name:"Next frame"}).click();
  await expect(readings.first()).toContainText("Value 40");
  await expect(readings.last()).toContainText("Value 25");
  expect(await coordinates()).toBe(start);
  expect(await canvas.screenshot()).not.toEqual(firstImage);
  const processedFrame = processed.getByRole("spinbutton");
  await enterFrame(processedFrame, 4);
  await expect(readings.last()).toContainText("Value 85");
  await expect(processedFrame).toHaveValue("4");
  const playBox = await processed.getByRole("button", {name:"Play", exact:true}).boundingBox();
  const frameBox = await processedFrame.boundingBox();
  expect(Math.abs(playBox.y - frameBox.y)).toBeLessThan(2);
  await expect(page.locator("#identity")).toHaveText(identity);

  await raw.getByRole("button", {name:"Play", exact:true}).click();
  await expect(raw.getByRole("spinbutton")).toHaveValue("4");
  await expect(raw.getByRole("button", {name:"Play", exact:true})).toBeEnabled();
  await button("Combined").click();
  await expect(readings).toContainText("Value 80 / 85");
  await page.getByRole("group", {name:"Processed frames"}).getByRole("button", {name:"Previous frame"}).click();
  await expect(readings).toContainText("Value 80 / 65");
  await page.getByRole("button", {name:"Next case"}).click();
  await expect(page.locator("#identity")).not.toHaveText(identity);
  await expect(readings).toContainText("Value 20 / 25");
});

test("frame boundaries retain keyboard control and flagging freezes the image being reviewed", async ({page}) => {
  await page.setViewportSize({width:430, height:820});
  await page.goto("/");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Time series");
  await page.getByRole("button", {name:"Interactive", exact:true}).click();
  const raw = page.getByRole("group", {name:"Raw frames"});
  const frame = raw.getByRole("spinbutton");
  const progress = raw.locator("output");
  const next = raw.getByRole("button", {name:"Next frame"});
  const previous = raw.getByRole("button", {name:"Previous frame"});
  await enterFrame(frame, 4);
  await expect(next).toBeDisabled();
  await frame.press("ArrowDown");
  await next.press("Space");
  await expect(frame).toBeFocused();
  await frame.press("ArrowDown");
  await expect(frame).toHaveValue("3");
  await enterFrame(frame, 2);
  await previous.press("Space");
  await expect(frame).toBeFocused();
  await frame.press("ArrowUp");
  await expect(frame).toHaveValue("2");

  const current = page.locator("#viewer .location").first();
  await expect(current).toContainText("Value 40");
  for (const value of ["0", "5", "1.5", ""]) {
    await enterFrame(frame, value);
    await expect(frame).toHaveAttribute("aria-invalid", "true");
    await expect(raw.getByRole("alert")).toHaveText("Enter a whole frame number from 1 to 4.");
    await expect(current).toContainText("Value 40");
  }
  await frame.press("Escape");
  await expect(frame).toHaveValue("2");
  await expect(raw.locator('[role="alert"]')).toBeEmpty();
  await frame.fill("4");
  await frame.press("Tab");
  await expect(frame).toHaveValue("2");

  let release;
  const blocked = new Promise(resolve => { release = resolve; });
  await page.route("**/underlay/frame/2.nii", async route => {
    await blocked;
    await route.continue();
  });
  const canvas = page.getByLabel("Raw orthogonal views");
  const canvasOffset = () => canvas.evaluate(n => n.getBoundingClientRect().top -
    n.closest("figure").getBoundingClientRect().top);
  const heightBefore = await canvasOffset();
  try {
    await raw.getByRole("button", {name:"Play", exact:true}).click();
    await expect(progress).toHaveAttribute("aria-label", "Loading frame 3…");
    await expect(frame).toHaveValue("2");
    expect(await canvasOffset()).toBe(heightBefore);
    await page.getByRole("button", {name:"Flag", exact:true}).click();
    await expect(raw.getByRole("button", {name:"Play", exact:true})).toBeVisible();
    await expect(frame).toHaveValue("2");
  } finally {
    release();
  }
  await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
  await expect(frame).toHaveValue("2");
  await expect(page.locator("#viewer .location").first()).toContainText("Value 40");
});

test("missing frames can be traversed but not passed, and reopening preserves contrast", async ({page, context}) => {
  await context.grantPermissions(["clipboard-read", "clipboard-write"]);
  await page.goto("/");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Time series with missing voxels");
  const frame = page.getByRole("spinbutton", {name:"Underlay frame", exact:true});
  const pass = page.getByRole("button", {name:"Pass", exact:true});
  const reading = page.locator("#viewer .location");
  await expect(reading).toContainText("Missing (NaN) · Underlay frame 1 contains no finite voxels.");
  await expect(pass).toBeDisabled();
  await frame.press("ArrowUp");
  await expect(frame).toHaveValue("2");
  await expect(reading).not.toContainText("no finite voxels");
  await expect(pass).toBeEnabled();
  await frame.press("ArrowUp");
  await expect(reading).toContainText("Missing (NaN) · Underlay frame 3 contains no finite voxels.");
  await expect(pass).toBeDisabled();
  await enterFrame(frame, 4);
  await expect(frame).toHaveValue("4");
  const canvas = page.getByLabel("Underlay orthogonal views");
  const before = await canvas.screenshot();
  await page.getByRole("button", {name:"Copy view settings"}).click();
  await expect(page.getByText("View settings copied.", {exact:true})).toBeVisible();
  const snapshot = await page.evaluate(async () => JSON.parse(await navigator.clipboard.readText()));
  expect(snapshot.frames).toEqual({underlay:4});
  await page.getByRole("button", {name:"Mosaic", exact:true}).click();
  await page.getByRole("button", {name:"Interactive", exact:true}).click();
  await expect(frame).toHaveValue("4");
  expect(await canvas.screenshot()).toEqual(before);
});

test("a superseded frame cannot set the run contrast", async ({page}) => {
  await page.goto("/");
  const task = page.getByRole("combobox", {name:"QC task"});
  const button = name => page.getByRole("button", {name, exact:true});
  await task.selectOption("Time series with missing voxels");
  const frame = page.getByRole("spinbutton", {name:"Underlay frame", exact:true});
  const canvas = page.getByLabel("Underlay orthogonal views");
  await enterFrame(frame, 4);
  await expect(frame).toHaveValue("4");
  const direct = await canvas.screenshot();
  await button("Reset view").click();
  await expect(frame).toHaveValue("1");
  let release;
  const blocked = new Promise(resolve => { release = resolve; });
  await page.route("**/underlay/frame/1.nii", async route => {
    await blocked;
    await route.continue();
  });
  const requested = page.waitForRequest(request => request.url().endsWith("/underlay/frame/1.nii"));
  try {
    await frame.press("ArrowUp");
    await requested;
    await enterFrame(frame, 4);
  } finally {
    release();
  }
  await expect(frame).toHaveValue("4");
  expect(await canvas.screenshot()).toEqual(direct);
});
