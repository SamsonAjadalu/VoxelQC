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

async function openLinkedMosaics(page, slices) {
  await page.goto("/");
  await page.locator("#task").selectOption("Dense mosaics");
  await page.getByRole("button", {name:"Side by side", exact:true}).click();
  await openViewer(page);
  await page.getByLabel("Axial slice count").fill(slices);
  const rendered = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname.endsWith("/overlay.png") && url.searchParams.get("pair") === "1" &&
      JSON.parse(url.searchParams.get("settings")).n_slices === slices && response.ok();
  });
  await page.getByRole("button", {name:"Apply settings", exact:true}).click();
  await rendered;
  const panes = page.locator("#viewer .image-scroll:has(img.mosaic-raster)");
  await expect(panes).toHaveCount(2);
  await expect(page.locator("#feedback")).toContainText("linked scrolling");
  return panes;
}

test("a pan just before both linked Mosaic panes shrink retains the inspected slice", async ({page}) => {
  await page.setViewportSize({width:1440, height:750});
  const panes = await openLinkedMosaics(page, "50");
  await page.getByLabel("View zoom").press("End");
  for (const [index, y] of [[0, .82], [1, .74]]) {
    const checkCenter = () => expect.poll(async () => {
      const centers = await imageCenters(panes);
      return Math.max(...centers.map(([u, v]) => Math.max(Math.abs(u - .41), Math.abs(v - y))));
    }).toBeLessThan(.004);
    // Force the pan and the change in layout into one paint. A delayed
    // Playwright resize can otherwise allow the scroll event to run first.
    await panes.evaluateAll((nodes, {index, y}) => {
      const pane = nodes[index], image = pane.querySelector("img");
      pane.scrollTo(.41 * image.clientWidth - pane.clientWidth / 2,
        y * image.clientHeight - pane.clientHeight / 2);
      for (const node of nodes) node.style.width = "65%";
    }, {index, y});
    await checkCenter();
    await panes.evaluateAll(nodes => nodes.forEach(node => node.style.width = ""));
    await checkCenter();
  }

  // A new pan on the right can arrive between the resize callbacks and
  // the scroll events generated by recentering the left pane.
  await panes.evaluateAll(nodes => new Promise(resolve => {
    const [left, right] = nodes;
    const observer = new ResizeObserver(() => {
      observer.disconnect();
      right.scrollTop = .66 * right.querySelector("img").clientHeight - right.clientHeight / 2;
      resolve();
    });
    observer.observe(left);
    for (const node of nodes) node.style.width = "75%";
  }));
  await expect.poll(async () => {
    const centers = await imageCenters(panes);
    return Math.max(...centers.map(([, y]) => Math.abs(y - .66)));
  }).toBeLessThan(.004);
});

test("linked Mosaic scroll preserves one slice position across unequal widths and Fit", async ({page}) => {
  await page.setViewportSize({width:1440, height:900});
  const panes = await openLinkedMosaics(page, "60");
  const divider = page.getByRole("separator", {name:"Resize comparison panes"});
  const separated = async () => {
    const [a, b] = await imageCenters(panes);
    return Math.abs(a[1] - b[1]);
  };
  await page.getByLabel("View zoom").press("End");
  await divider.press("Home");
  await expect.poll(() => panes.evaluateAll(([a, b]) => b.clientWidth / a.clientWidth)).toBeGreaterThan(1.5);
  await panes.last().evaluate(pane => { pane.scrollTop = 1450; });
  await expect.poll(() => panes.first().evaluate(pane => pane.scrollTop)).toBeGreaterThan(0);
  await expect.poll(separated).toBeLessThan(.001);
  const y = (await imageCenters(panes))[1][1];
  await divider.press("Enter");
  await expect.poll(() => panes.evaluateAll(([a, b]) => Math.abs(a.clientWidth - b.clientWidth))).toBeLessThan(2);
  await expect.poll(async () => Math.max(...(await imageCenters(panes)).map(([, cy]) => Math.abs(cy - y)))).toBeLessThan(.001);
  await page.getByRole("button", {name:"Fit", exact:true}).click();
  await expect(page.locator("#feedback")).toContainText("linked scrolling");
  await expect.poll(separated).toBeLessThan(.001);
});

test("zooming with one linked Mosaic clamped at the top keeps the same slices after reset", async ({page}) => {
  await page.setViewportSize({width:1580, height:820});
  const panes = await openLinkedMosaics(page, "60");
  const divider = page.getByRole("separator", {name:"Resize comparison panes"});
  const zoom = page.getByLabel("View zoom");
  await zoom.fill("1.25");
  await divider.press("Home");
  await expect.poll(() => panes.evaluateAll(([a, b]) => b.clientWidth / a.clientWidth)).toBeGreaterThan(1.5);
  await zoom.fill("1.75");
  await divider.press("Enter");
  await expect.poll(() => panes.evaluateAll(([a, b]) => Math.abs(a.clientWidth - b.clientWidth))).toBeLessThan(2);
  await expect.poll(async () => {
    const [a, b] = await imageCenters(panes);
    return Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]));
  }).toBeLessThan(.001);
});

test("saved Mosaic grid restores each inspected point after a viewport change", async ({page, request}) => {
  const {tasks} = await (await request.get("/api/workspace")).json();
  const {id} = tasks.find(task => task.name === "Named role IDs").cases[0];
  const review = "/api/review/" + id;
  const reset = async () => expect((await request.put(review,
    {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}})).ok()).toBe(true);
  const button = name => page.getByRole("button", {name, exact:true});
  const panes = page.locator("#viewer .image-scroll:has(img.mosaic-raster)");
  await reset();
  try {
    await page.setViewportSize({width:1120, height:1250});
    await page.goto("/?case=" + id);
    await button("Mosaic").click();
    await button("View separately").click();
    await openViewer(page);
    await page.getByLabel("Slice selection", {exact:true}).selectOption("manual");
    for (const axis of ["sagittal", "coronal", "axial"])
      await page.getByLabel(axis + " positions (mm)").fill(Array.from({length:17}, (_, i) => 2*i-16).join(" "));
    await button("Apply settings").click();
    await expect(panes).toHaveCount(2);
    await expect(button("Export image")).toBeVisible();
    await page.getByLabel("View zoom").fill("1.5");
    await panes.evaluateAll(nodes => nodes.forEach((node, i) => {
      const image = node.querySelector("img");
      node.scrollTo(image.clientWidth * (i ? .58 : .42) - node.clientWidth / 2,
        image.clientHeight * (i ? .8 : .2) - node.clientHeight / 2);
    }));
    const before = await imageCenters(panes);
    expect(before[1][1] - before[0][1]).toBeGreaterThan(.5);
    const sizes = () => panes.evaluateAll(nodes => nodes.map(node => {
      const image = node.querySelector("img");
      return [image.naturalWidth, image.naturalHeight];
    }));
    const original = await sizes();
    const saved = page.waitForResponse(r => r.url().endsWith(review) && r.request().method() === "PUT");
    await button("Flag").click();
    expect((await saved).ok()).toBe(true);

    // Same slice raster, different scroll ranges. A centered pan of .5 would
    // have the same center in both coordinate systems and conceal the bug.
    const check = async () => {
      await expect.poll(sizes).toEqual(original);
      await expect.poll(async () => Math.max(...(await imageCenters(panes)).flatMap(
        (xy, i) => xy.map((v, axis) => Math.abs(v - before[i][axis])))), {timeout:3000}).toBeLessThan(.004);
    };
    await page.setViewportSize({width:1900, height:720});
    await check();
    const reopen = async () => {
      await page.reload();
      await expect(button("Export image")).toBeVisible();
      await page.getByText("Flag details (optional)", {exact:true}).click();
      await button("Open saved view").click();
      await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
    };
    await reopen();
    await check();

    // Older bookmarks lack viewport information. Keep their scroll fractions.
    const {record:legacy} = await (await request.get(review + "/context")).json();
    delete legacy.evidence.centers;
    expect((await request.put(review, {data:legacy})).ok()).toBe(true);
    await reopen();
    await expect.poll(async () => panes.evaluateAll((nodes, offsets) => Math.max(...nodes.map(node => {
      const {x, y} = offsets[node.closest("figure").dataset.role];
      return Math.max(Math.abs(node.scrollLeft / (node.scrollWidth - node.clientWidth) - x),
        Math.abs(node.scrollTop / (node.scrollHeight - node.clientHeight) - y));
    })), legacy.evidence.offsets)).toBeLessThan(.004);
  } finally {
    await reset();
  }
});

test("a saved linked Mosaic keeps the shared target when only the wider pane can center it", async ({page, request}) => {
  await page.setViewportSize({width:1580, height:820});
  const panes = await openLinkedMosaics(page, "60");
  const review = "/api/review/" + new URL(page.url()).searchParams.get("case");
  const button = name => page.getByRole("button", {name, exact:true});
  await page.getByLabel("View zoom").fill("2");
  await page.getByRole("separator", {name:"Resize comparison panes"}).press("Home");
  await expect.poll(() => panes.evaluateAll(([a, b]) => b.clientWidth / a.clientWidth)).toBeGreaterThan(1.5);
  // Measure after the resize observer releases the previous width of the
  // narrow image. Its pane can already be at the new size one paint earlier.
  await expect.poll(() => panes.evaluateAll(nodes => nodes.every(node =>
    Math.abs(node.querySelector("img").clientWidth - 2 * node.clientWidth) <= 1))).toBe(true);
  const target = await panes.evaluateAll(([narrow, wide]) => {
    const edge = node => node.clientHeight / (2 * node.querySelector("img").clientHeight);
    const y = .8 * edge(narrow) + .2 * edge(wide);
    wide.scrollTop = y * wide.querySelector("img").clientHeight - wide.clientHeight / 2;
    return y;
  });
  await expect.poll(async () => Math.abs((await imageCenters(panes))[1][1] - target)).toBeLessThan(.001);
  expect((await imageCenters(panes))[0][1]).toBeGreaterThan(target + .001);
  try {
    const saved = page.waitForResponse(r => r.url().endsWith(review) && r.request().method() === "PUT");
    await button("Flag").click();
    const {evidence} = await (await saved).json();
    for (const role of ["underlay", "overlay"])
      expect(Math.abs(evidence.centers[role].y - target)).toBeLessThan(.001);
    await page.reload();
    await expect(button("Export image")).toBeVisible();
    await page.getByText("Flag details (optional)", {exact:true}).click();
    await button("Open saved view").click();
    await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
    await expect.poll(async () => Math.max(...(await imageCenters(panes)).map(([, y]) => Math.abs(y - target))))
      .toBeLessThan(.001);
  } finally {
    expect((await request.put(review, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}})).ok()).toBe(true);
  }
});
