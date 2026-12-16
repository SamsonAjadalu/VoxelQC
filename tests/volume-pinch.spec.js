const { test, expect } = require("@playwright/test");
const { openViewer } = require("./viewer-controls.cjs");
const { createHash } = require("node:crypto");
const { readFile } = require("node:fs/promises");

test("two-finger zoom preserves the linked landmark and matches sidebar magnification", async ({ page }) => {
  await page.setViewportSize({ width: 412, height: 915 });
  const session = await page.context().newCDPSession(page);
  await session.send("Emulation.setTouchEmulationEnabled", { enabled: true });
  const button = name => page.getByRole("button", { name, exact: true });
  await page.goto("/");
  await page.getByRole("combobox", { name: "QC task" }).selectOption("Statistical map");
  await button("Interactive").click();
  await button("Side by side").click();
  await expect(page.locator("#feedback")).toContainText("Linked");
  const locations = page.locator("#viewer .location");
  const landmark = await locations.allTextContents();
  const canvases = page.locator("#viewer canvas");
  const canvas = canvases.first();
  async function pixels() {
    if (await button("Viewer").getAttribute("aria-expanded") === "true") await button("Viewer").click();
    const download = page.waitForEvent("download");
    await button("Export image").click();
    const png = await readFile(await (await download).path());
    return createHash("sha256").update(png).digest("hex");
  }
  const fitted = await pixels();
  async function pinch(start, end) {
    await canvas.scrollIntoViewIfNeeded();
    const box = await canvas.boundingBox();
    const x = box.x + box.width * 0.26, y = box.y + box.height * 0.28;
    const points = radius => [{ x: x - radius, y, id: 1 }, { x: x + radius, y, id: 2 }];
    const touch = (type, touchPoints) => session.send("Input.dispatchTouchEvent", { type, touchPoints });
    await touch("touchStart", [points(start)[0]]);
    // Let the first touch reach the image before the second finger lands.
    await canvas.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    await touch("touchStart", points(start));
    await touch("touchMove", points((start + end) / 2));
    await touch("touchMove", points(end));
    await touch("touchEnd", []);
  }

  await pinch(12, 24);
  await openViewer(page);
  const zoom = page.getByRole("slider", { name: "View zoom" });
  await expect(zoom).toHaveValue("2");
  await expect(page.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "200%");
  expect(await locations.allTextContents()).toEqual(landmark);
  const magnified = await pixels();
  expect(magnified).not.toEqual(fitted);

  await openViewer(page);
  await button("Fit").click();
  expect(await pixels()).toEqual(fitted);
  await openViewer(page);
  await zoom.fill("2");
  expect(await pixels()).toEqual(magnified);
  await pinch(24, 6);
  await openViewer(page);
  await expect(zoom).toHaveValue("1");
  expect(await locations.allTextContents()).toEqual(landmark);
  expect(await pixels()).toEqual(fitted);
  await session.detach();
});

test("one finger still rotates a magnified 3D volume", async ({page}) => {
  await page.setViewportSize({width:780, height:420});
  const session = await page.context().newCDPSession(page);
  await session.send("Emulation.setTouchEmulationEnabled", {enabled:true});
  await page.goto("/");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Statistical map");
  await page.getByRole("button", {name:"Interactive", exact:true}).click();
  const canvas = page.locator("#viewer canvas");
  await expect(page.locator("#viewer .location")).toContainText("RAS");
  await canvas.focus();
  await page.keyboard.press("v");
  await openViewer(page);
  const before = await canvas.screenshot();
  await page.getByRole("slider", {name:"View zoom", exact:true}).fill("2.5");
  await expect(page.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "250%");
  await canvas.scrollIntoViewIfNeeded();
  const box = await canvas.boundingBox();
  const x = Math.round(box.x + box.width/2), y = Math.round(box.y + box.height/2);
  const touch = (type, touchPoints) => session.send("Input.dispatchTouchEvent", {type, touchPoints});
  await touch("touchStart", [{x, y, id:1}]);
  await touch("touchMove", [{x:x+24, y:y+10, id:1}]);
  await touch("touchMove", [{x:x+47, y:y+24, id:1}]);
  await touch("touchEnd", []);
  await expect(page.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "250%");
  await page.getByRole("button", {name:"Fit", exact:true}).click();
  expect((await canvas.screenshot()).equals(before)).toBe(false);
});
