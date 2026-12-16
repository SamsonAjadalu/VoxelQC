const {test, expect} = require("@playwright/test");

// Surround one of the demo's linked runs with overlapping, unlinked observations.
async function denseChart(page, count) {
  const target = Math.floor(count / 2);
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const table = await response.json();
    const linked = table.rows[1];
    table.rows = Array.from({length:count}, (_, i) => ({
      case_id: i === target ? linked.case_id : null,
      row_key: "sample-" + i,
      values: {
        ...linked.values,
        subject: i === target ? linked.values.subject : "sample-" + i,
        mean_signal: "10",
        displacement: i % 5 === 0 ? "" : "2",
      },
    }));
    await route.fulfill({response, json:table});
  });
  await page.goto("/group?task=Group+QC&mode=scatter");
  const dot = page.locator(`#plot circle[data-row="${target}"]`);
  await dot.scrollIntoViewIfNeeded();
  return {target, point:await dot.boundingBox()};
}

test("keyboard navigation skips missing coordinates in a crowded scatterplot", async ({page}) => {
  await denseChart(page, 303);
  const plot = page.locator("#plot");
  await expect(plot.locator("circle[data-row]")).toHaveCount(242);
  await plot.press("Home");
  await expect(page.locator("#row-select")).toHaveValue("1");
  await plot.press("End");
  await expect(page.locator("#row-select")).toHaveValue("302");
  await plot.press("ArrowLeft");
  await expect(page.locator("#row-select")).toHaveValue("301");
  await plot.press("ArrowLeft");
  await expect(page.locator("#row-select")).toHaveValue("299");
});

test("overlapping rows can open the exact linked run on a narrow screen", async ({page}) => {
  await page.setViewportSize({width:390, height:844});
  const {target, point} = await denseChart(page, 983);
  await page.mouse.click(point.x + point.width / 2, point.y + point.height / 2);
  const choices = page.locator("#overlap-select");
  await expect(choices).toBeFocused();
  await expect(choices.locator(`option[value="${target}"]`)).toContainText("001 · visit-A · 02");
  await choices.selectOption(String(target));
  await page.getByRole("button", {name:"Open selected row"}).click();
  await expect(page.locator("#identity")).toHaveText("001 / visit-A / 02");
  await page.getByRole("link", {name:"Back to Group QC"}).click();
  await expect(page.locator("#row-select")).toHaveValue(String(target));
});
