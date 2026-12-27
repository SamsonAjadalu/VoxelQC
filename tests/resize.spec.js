const { test, expect } = require("@playwright/test");
const { openViewer } = require("./viewer-controls.cjs");

async function imageCenters(panes) {
  return panes.evaluateAll(nodes => nodes.map(node => {
    const img = node.querySelector("img").getBoundingClientRect();
    const box = node.getBoundingClientRect();
    return [(box.left + node.clientWidth / 2 - img.left) / img.width,
      (box.top + node.clientHeight / 2 - img.top) / img.height];
  }));
}

test("resizing a magnified comparison retains each pane's image location", async ({page}) => {
  await page.setViewportSize({width:1400, height:850});
  await page.goto("/");
  await page.locator("#task").selectOption("Different grids");
  const panes = page.locator("#viewer .image-scroll:has(img)");
  await expect(panes).toHaveCount(2);
  await openViewer(page);
  await page.getByLabel("View zoom").press("End");
  await panes.evaluateAll(nodes => nodes.forEach((node, i) => {
    const img = node.querySelector("img");
    node.scrollTo(img.clientWidth * (i ? 0.57 : 0.42) - node.clientWidth / 2,
      img.clientHeight * (i ? 0.45 : 0.55) - node.clientHeight / 2);
  }));
  const original = await imageCenters(panes);
  expect(Math.abs(original[0][0] - original[1][0])).toBeGreaterThan(0.1);
  for (const [width, height] of [[375,740], [740,375], [1400,850]]) {
    await page.setViewportSize({width,height});
    await expect.poll(async () => {
      const current = await imageCenters(panes);
      return Math.max(...current.flatMap((xy, i) => xy.map((v, axis) => Math.abs(v - original[i][axis]))));
    }).toBeLessThan(0.004);
  }
  await page.getByRole("button", {name:"Fit", exact:true}).click();
  for (const pane of await panes.all())
    await expect.poll(() => pane.evaluate(node => node.scrollWidth - node.clientWidth)).toBe(0);
});

test("the focused second scan stays visible when a comparison stacks", async ({page}) => {
  await page.setViewportSize({width:1400, height:850});
  await page.goto("/");
  await page.locator("#task").selectOption("Different grids");
  await page.getByRole("button", {name:"Interactive", exact:true}).click();
  const canvas = page.locator("#viewer canvas").nth(1);
  await expect(page.locator("#viewer .location").nth(1)).toContainText("RAS");
  await canvas.click();
  await expect(canvas).toBeFocused();
  await page.setViewportSize({width:375, height:600});
  await expect(canvas).toBeFocused();
  await expect(canvas).toBeInViewport({ratio:0.6});
  await expect.poll(() => canvas.evaluate(node => {
    const rect = node.getBoundingClientRect();
    const center = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
    return center === node;
  })).toBe(true);
  // A sliver of the scan can still be visible after the reader scrolls away.
  // The next resize should honor that scroll position.
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect(canvas).not.toBeInViewport({ratio:0.25});
  await page.evaluate(() => new Promise(requestAnimationFrame));
  await page.setViewportSize({width:390, height:590});
  await expect.poll(() => page.evaluate(() => scrollY)).toBe(0);
});

test("long session names fit the review column at every width", async ({page}) => {
  const session = "follow-up_" + "longitudinal_measurement_".repeat(7);
  await page.route("**/api/workspace", async route => {
    const response = await route.fetch();
    const model = await response.json();
    for (const task of model.tasks) {
      for (const item of task.cases) {
        if (item.key[1] === "visit-A") item.key[1] = session;
      }
    }
    await route.fulfill({response, json:model});
  });
  await page.goto("/");
  await page.getByLabel("Session", {exact:true}).selectOption(session);
  for (const width of [360, 768, 960, 1280]) {
    await page.setViewportSize({width,height:740});
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
    await expect(page.getByRole("button", {name:"Next case"})).toBeInViewport();
  }
  await page.setViewportSize({width:320,height:740});
  await page.addStyleTag({content:"html { font-size: 22.5px !important }"});
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  await expect(page.getByRole("button", {name:"Reset view"})).toBeInViewport({ratio:1});
});
