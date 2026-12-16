const { test, expect } = require("@playwright/test");
const { coordinate, openViewer, setCoordinates } = require("./viewer-controls.cjs");

const failure = { status: 503, json: { error: "Temporary read failure" } };
const button = (page, name) => page.getByRole("button", { name, exact: true });

test("geometry retry restores the same case, applied zoom and keyboard focus", async ({page}) => {
  await page.goto("/");
  await expect(page.locator("#viewer img")).toBeVisible();
  await openViewer(page);
  await page.getByRole("slider", {name:"View zoom"}).press("End");
  await page.route("**/api/geometry/*", route => route.fulfill({
    status: 503, contentType: "text/html", body: "<title>Service unavailable</title>",
  }), { times: 1 });
  await button(page, "Next case").click();
  const retry = button(page, "Retry view");
  await expect(retry).toBeVisible();
  const caseId = await page.locator("#identity").textContent();
  await expect(page.locator("#controls")).toContainText("HTTP 503");
  await expect(page.locator("#viewer")).toContainText("HTTP 503");
  await retry.press("Enter");
  await expect(page.locator("#viewer img")).toBeVisible();
  await expect(page.locator("#viewer .image-scroll")).toBeFocused();
  await expect(page.locator("#identity")).toHaveText(caseId);
  await expect(page.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "400%");
  await expect(page.locator("#controls")).toContainText("Mosaic settings");
});

test("retrying a mosaic pane leaves the healthy image mounted", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Statistical map");
  await expect(page.locator("#viewer img")).toBeVisible();
  await page.route("**/api/mosaic/*/underlay.png?*", route => route.fulfill(failure), { times: 1 });
  await button(page, "Side by side").click();
  const retry = button(page, "Retry T1 anatomy");
  await expect(retry).toBeVisible();
  const healthy = page.locator('figure[data-role="overlay"] img');
  await expect(healthy).toBeVisible();
  const original = await healthy.getAttribute("src");
  await expect(button(page, "Export image")).toHaveCount(0);
  await retry.press("Enter");
  await expect(button(page, "Export image")).toBeVisible();
  await expect(page.locator("#viewer img")).toHaveCount(2);
  await expect(healthy).toHaveAttribute("src", original);
  await expect(page.locator('figure[data-role="underlay"] .image-scroll')).toBeFocused();
});

test("recovered interactive companion links to the healthy pane's current landmark", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Statistical map");
  await button(page, "Side by side").click();
  await expect(page.locator("#viewer img")).toHaveCount(2);
  await button(page, "Viewer").click();
  await page.route("**/api/assets/*/anat.nii.gz", route => route.fulfill({
    status: 503, contentType: "text/plain", body: "backend unavailable",
  }), { times: 1 });
  await button(page, "Interactive").click();
  const healthy = page.locator('figure[data-role="overlay"]');
  const retry = button(page, "Retry T1 anatomy");
  await expect(retry).toBeVisible();
  await expect(page.locator("#viewer")).toContainText("HTTP 503");
  await expect(healthy.locator(".location")).toContainText("RAS");
  await expect(page.locator("#feedback")).not.toContainText("Linked");
  await expect(button(page, "Export image")).toHaveCount(0);
  await button(page, "Select Signed response layer").click();
  await setCoordinates(page, [-10, -4, 6]);
  await retry.press("Enter");
  await expect(page.locator("#feedback")).toContainText("Linked");
  const recovered = page.locator('figure[data-role="underlay"]');
  await expect(recovered.locator(".location")).toContainText("X -10.0 Y -4.0 Z 6.0 mm");
  await expect(recovered.locator("canvas")).toBeFocused();
  await expect(button(page, "Export image")).toBeVisible();
  await expect(page.locator(".slice-directions button")).toHaveCount(6);
  await expect(coordinate(page, "X")).toHaveValue("-10");
});
