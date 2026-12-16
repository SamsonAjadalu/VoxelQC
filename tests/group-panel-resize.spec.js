const {test, expect} = require("@playwright/test");

const group = "/group?task=Group+QC";
const chartHandle = page => page.getByRole("separator", {name:"Resize chart", exact:true});
const detailsHandle = page => page.getByRole("separator", {name:"Resize row details", exact:true});
const size = (locator, axis) => locator.evaluate((node, dimension) => node.getBoundingClientRect()[dimension], axis);

async function drag(page, handle, dx, dy) {
  await handle.scrollIntoViewIfNeeded();
  const {x, y, width, height} = await handle.boundingBox();
  const startX = x+width/2, startY = y+height/2;
  await page.mouse.move(startX, startY);
  await page.mouse.down();
  await page.mouse.move(startX+dx, startY+dy, {steps:8});
  await page.mouse.up();
}

test("Group QC width and height handles drag both ways and reset", async ({page}) => {
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(group);
  const split = detailsHandle(page), heightHandle = chartHandle(page);
  await expect(split).toHaveAttribute("aria-orientation", "vertical");
  await expect(heightHandle).toHaveAttribute("aria-orientation", "horizontal");
  const aside = page.locator("#row-inspector"), chart = page.locator("#chart-area");
  const initialWidth = await size(aside, "width"), initialHeight = await size(chart, "height");

  await drag(page, split, -85, 0);
  await expect.poll(() => size(aside, "width")).toBeGreaterThan(initialWidth+50);
  await drag(page, split, 120, 0);
  await expect.poll(() => size(aside, "width")).toBeLessThan(initialWidth);
  await split.press("Home");
  await expect.poll(async () => Math.round(await size(aside, "width"))).toBe(Number(await split.getAttribute("aria-valuemin")));
  await split.press("End");
  await expect.poll(async () => Math.round(await size(aside, "width"))).toBe(Number(await split.getAttribute("aria-valuemax")));
  await split.dblclick();
  await expect.poll(() => size(aside, "width")).toBeCloseTo(initialWidth, 0);

  await drag(page, heightHandle, 0, 75);
  await expect.poll(() => size(chart, "height")).toBeGreaterThan(initialHeight+50);
  await drag(page, heightHandle, 0, -110);
  await expect.poll(() => size(chart, "height")).toBeLessThan(initialHeight);
  await heightHandle.press("Home");
  await expect.poll(async () => Math.round(await size(chart, "height"))).toBe(Number(await heightHandle.getAttribute("aria-valuemin")));
  await heightHandle.press("End");
  await expect.poll(async () => Math.round(await size(chart, "height"))).toBe(Number(await heightHandle.getAttribute("aria-valuemax")));
  await heightHandle.press("Enter");
  await expect.poll(() => size(chart, "height")).toBeCloseTo(initialHeight, 0);

  await page.setViewportSize({width:390,height:844});
  await expect(split).toBeHidden();
  await expect(heightHandle).toBeVisible();
  const narrowHeight = await size(chart, "height");
  await heightHandle.press("ArrowDown");
  await expect.poll(() => size(chart, "height")).toBeGreaterThan(narrowHeight);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);

  const detailsToggle = page.getByRole("button", {name:"Row details", exact:true});
  await detailsToggle.click();
  await expect(aside).toBeVisible();
  await page.setViewportSize({width:1440,height:1000});
  await split.focus();
  await expect(split).toBeFocused();
  await page.setViewportSize({width:390,height:844});
  await expect(aside).toBeVisible();
  await expect(detailsToggle).toBeFocused();
});

test("resizing Group QC keeps the exact row selected in the overlap chooser", async ({page}) => {
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch(), table = await response.json();
    for (const row of table.rows.slice(0, 2)) {
      row.values.mean_signal = "10";
      row.values.displacement = "2";
    }
    await route.fulfill({response, json:table});
  });
  await page.goto(group+"&mode=scatter&x=mean_signal&y=displacement");
  const point = page.locator('#plot circle[data-row="0"]');
  await point.scrollIntoViewIfNeeded();
  const {x, y, width, height} = await point.boundingBox();
  await page.mouse.click(x+width/2, y+height/2);
  const choices = page.locator("#overlap-select");
  await expect(choices).toBeFocused();
  await choices.selectOption("1");
  const chart = page.locator("#chart-area");
  const beforeWidth = await size(chart, "width"), beforeHeight = await size(chart, "height");
  await detailsHandle(page).press("ArrowLeft");
  await chartHandle(page).press("ArrowDown");
  await expect.poll(() => size(chart, "width")).toBeLessThan(beforeWidth);
  await expect.poll(() => size(chart, "height")).toBeGreaterThan(beforeHeight);
  await expect(choices).toBeVisible();
  await expect(choices).toHaveValue("1");
  await expect(page.locator("#row-select")).toHaveValue("1");
});

test("resizing a scrolled Heatmap preserves its offset and selected row", async ({page}) => {
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch(), table = await response.json();
    const columns = Array.from({length:16}, (_, i) => `Inspection measurement ${i+1}`);
    table.fields = [{name:"subject", kind:"identifier"}, ...columns.map(name => ({name, kind:"metric"}))];
    table.defaults = {metrics:columns};
    table.numeric_fields = columns;
    table.rows = Array.from({length:24}, (_, i) => ({
      case_id:null, row_key:`test-${i}`,
      values:{subject:`test-${i}`, ...Object.fromEntries(columns.map((name, j) => [name, String(i+j)]))},
    }));
    await route.fulfill({response, json:table});
  });
  await page.goto(group+"&mode=heatmap");
  const heat = page.locator("#heat-scroll");
  await page.locator("#row-select").selectOption("22");
  const before = await heat.evaluate(pane => {
    pane.scrollLeft = 125;
    return {top:pane.scrollTop, left:pane.scrollLeft};
  });
  expect(before.top).toBeGreaterThan(0);
  expect(before.left).toBeGreaterThan(0);
  await detailsHandle(page).press("ArrowLeft");
  await chartHandle(page).press("ArrowUp");
  await expect(page.locator("#row-select")).toHaveValue("22");
  await expect(page.locator('#heat-table tr[aria-current="true"]')).toHaveAttribute("data-row", "22");
  await expect.poll(() => heat.evaluate(pane => ({top:pane.scrollTop, left:pane.scrollLeft}))).toEqual(before);
});

test("a short Heatmap does not grow on ArrowUp and reclamps after the window shrinks", async ({page}) => {
  await page.setViewportSize({width:1440,height:1000});
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch(), table = await response.json();
    table.rows = table.rows.slice(0,1);
    await route.fulfill({response, json:table});
  });
  await page.goto(group+"&mode=heatmap");
  const handle = chartHandle(page), heat = page.locator("#heat-scroll");
  await expect(handle).toBeVisible();
  const natural = await size(heat, "height");
  expect(natural).toBeLessThan(110);
  await expect(handle).toHaveAttribute("aria-valuemin", String(Math.round(natural)));
  await handle.press("ArrowUp");
  await expect.poll(() => size(heat, "height")).toBeCloseTo(natural, 0);

  await handle.press("End");
  const expanded = await size(heat, "height");
  expect(expanded).toBeGreaterThan(natural);
  await page.setViewportSize({width:1024,height:540});
  await expect.poll(() => size(heat, "height")).toBeLessThan(expanded);
  await expect(handle).toHaveAttribute("aria-valuenow", await handle.getAttribute("aria-valuemax"));
  await handle.press("Enter");
  await expect.poll(() => size(heat, "height")).toBeCloseTo(natural, 0);
});

test("a pending PCA has no empty chart grip and ignores a late result after resizing", async ({page}) => {
  let release, finish;
  const delayed = new Promise(resolve => { release = resolve; });
  const finished = new Promise(resolve => { finish = resolve; });
  let requests = 0;
  await page.route("**/api/group/pca?*", async route => {
    requests++;
    await delayed;
    try {
      await route.fulfill({json:{
        points:[{row:0,x:1,y:2},{row:1,x:0,y:-1},{row:2,x:-1,y:0}],
        variance:[70,30], loadings:[], excluded:0, dropped:[],
      }});
    } catch { /* Switching modes may cancel the request. */ }
    finally { finish(); }
  });
  await page.goto(group);
  const pcaRequest = page.waitForRequest("**/api/group/pca?*");
  try {
    await page.getByRole("button", {name:"PCA", exact:true}).click();
    await pcaRequest;
    await expect(page.locator("#chart-status")).toHaveText("Calculating principal components…");
    await expect(chartHandle(page)).toBeHidden();
    await detailsHandle(page).press("ArrowLeft");
    await page.getByRole("button", {name:"Heatmap", exact:true}).click();
    await expect(chartHandle(page)).toBeVisible();
  } finally {
    release();
  }
  await finished;
  await expect(page.locator("#chart-title")).toHaveText("Metric heatmap");
  await expect(page.locator("#plot")).toBeHidden();
  expect(requests).toBe(1);
});
