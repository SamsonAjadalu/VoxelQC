const {test, expect} = require("@playwright/test");
const {setCoordinates} = require("./viewer-controls.cjs");

const button = (page, name) => page.getByRole("button", {name, exact:true});

test("a mixed stack explains excluded and empty overlays and keeps healthy layers in both modes", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Stack visibility");
  const viewer = page.locator("#viewer");
  const notice = page.locator("#view-notice");
  const status = viewer.locator(".location");
  await expect(viewer.locator("img")).toHaveAttribute("alt", "Combined");
  await expect(status).toContainText("Empty overlay contains no nonzero finite voxels");
  await expect(status).toContainText("Nonfinite overlay contains no finite voxels");
  await expect(notice).toContainText("Far overlay (Fields of view do not overlap)");
  await expect(notice).toContainText("Template overlay (Different coded coordinate spaces)");
  await expect(notice).toContainText("Missing overlay (Image missing)");
  await expect(button(page, "Pass")).toBeEnabled();
  await button(page, "Interactive").click();
  await expect(status).toContainText("RAS");
  await setCoordinates(page, [12, 12, 12]);
  await expect(status).toContainText("Value 50 / 25 / 0 / Missing (NaN)");
  await expect(status).toContainText("Empty overlay contains no nonzero finite voxels");
  await expect(status).toContainText("Nonfinite overlay contains no finite voxels");
  const chooser = page.getByLabel("Choose overlays", {exact:true});
  await chooser.click();
  for (const name of ["Healthy overlay", "Empty overlay", "Nonfinite overlay", "Far overlay", "Template overlay", "Missing overlay"])
    await expect(page.getByRole("checkbox", {name:"Show " + name, exact:true})).toBeChecked();
  await expect(page.getByRole("checkbox", {name:"Show Missing overlay", exact:true})).toBeDisabled();
  await expect(page.locator("#display-options-overlays")).toContainText("Fields of view do not overlap");
  await chooser.press("Escape");
  await button(page, "Next case").click();
  await expect(page.locator("#identity")).toHaveText("002");
  await expect(status).toContainText("Value");
  await expect(status).not.toContainText("Nonfinite overlay contains no finite voxels");
  await expect(notice).not.toContainText("Missing overlay (Image missing)");
  await button(page, "Previous case").click();
  await expect(status).toContainText("Nonfinite overlay contains no finite voxels");
  await button(page, "Mosaic").click();
  await expect(viewer.locator("img")).toHaveAttribute("alt", "Combined");
  await expect(status).toContainText("Nonfinite overlay contains no finite voxels");
  await page.setViewportSize({width:390, height:740});
  await chooser.click();
  await expect(page.locator("#display-options-overlays")).toContainText("Different coded coordinate spaces");
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
});

test("a required nonfinite image can be flagged alongside a healthy underlay but cannot pass", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Required overlay");
  await expect(page.locator("#viewer")).toContainText("contains no finite voxels");
  await page.getByLabel("Choose underlay", {exact:true}).click();
  await page.getByRole("radio", {name:"Reference", exact:true}).click();
  const chooser = page.getByLabel("Choose overlays", {exact:true});
  await chooser.click();
  await page.getByRole("checkbox", {name:"Show Required scan", exact:true}).check();
  await chooser.press("Escape");
  const viewer = page.locator("#viewer");
  await expect(viewer.locator("img")).toHaveAttribute("alt", "Combined");
  await expect(viewer.locator(".location")).toContainText("Required scan contains no finite voxels");
  await expect(button(page, "Pass")).toBeDisabled();
  await expect(button(page, "Flag")).toBeEnabled();
  await button(page, "Interactive").click();
  await expect(viewer.locator(".location")).toContainText("Required scan contains no finite voxels");
  await expect(viewer.locator("canvas")).toBeVisible();
  await expect(button(page, "Pass")).toBeDisabled();
  await expect(button(page, "A/B blink")).toHaveCount(0);
  await expect(button(page, "Flag")).toBeEnabled();
});
