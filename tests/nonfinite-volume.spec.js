const { test, expect } = require("@playwright/test");
const { setCoordinates } = require("./viewer-controls.cjs");

test("scalar MRI distinguishes measured zero, missing values and infinities at their coordinates", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Scalar coverage");
  await page.locator("#query").fill("partial");
  const pane = page.locator("#viewer");
  await expect(pane.locator("img")).toBeVisible();
  await page.getByRole("button", {name:"Interactive", exact:true}).click();
  await expect(pane.locator(".location")).toContainText("RAS");
  for (const [point, reading] of [
    ["0 0 0", "Missing (NaN)"],
    ["1 1 1", "0"],
    ["2 2 2", "31"],
    ["6 6 6", "Invalid (+Infinity)"],
    ["7 7 7", "Invalid (-Infinity)"],
  ]) {
    await setCoordinates(page, point.split(" "));
    await expect(pane.locator(".location")).toContainText("Value " + reading);
  }

  await page.getByRole("button", {name:"Cases", exact:true}).click();
  await page.locator("#query").fill("entirely-missing");
  await expect(pane).toContainText("contains no finite voxels");
  await page.getByRole("button", {name:"Mosaic", exact:true}).click();
  await expect(pane).toContainText("contains no finite voxels");
  await expect(pane.locator("img,canvas")).toHaveCount(0);
});
