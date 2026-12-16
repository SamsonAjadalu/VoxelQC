const {test, expect} = require("@playwright/test");
const {readFile} = require("node:fs/promises");

test("PNG export wraps each pane caption and preserves native raster dimensions", async ({page}) => {
  const titles = ["Reference · T1w bias-corrected in standard anatomical space",
    "Comparison · T1w brain extraction after registration to template"];
  await page.route("**/api/workspace", async route => {
    const response = await route.fetch();
    const workspace = await response.json();
    const task = workspace.tasks.find(task => task.name === "Dense mosaics");
    task.options.underlay_name = titles[0];
    task.options.overlay_name = titles[1];
    await route.fulfill({response, json:workspace});
  });
  await page.addInitScript(() => {
    window.captions = [];
    const fill = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function(...args) {
      window.captions.push(args);
      return fill.apply(this, args);
    };
  });
  await page.goto("/");
  await page.locator("#task").selectOption("Dense mosaics");
  await page.getByRole("button", {name:"Side by side", exact:true}).click();
  const images = page.locator("#viewer img");
  await expect(images).toHaveCount(2);
  const original = await images.first().getAttribute("src");
  await page.getByRole("button", {name:"Viewer", exact:true}).click();
  await page.getByLabel("Axial slice count").fill("1");
  await page.getByRole("button", {name:"Apply settings", exact:true}).click();
  await expect(images.first()).not.toHaveAttribute("src", original);
  await expect(images).toHaveCount(2);
  const dimensions = await images.evaluateAll(nodes => nodes.map(img => [img.naturalWidth, img.naturalHeight]));
  const pending = page.waitForEvent("download");
  await page.getByRole("button", {name:"Export image", exact:true}).click();
  const png = await readFile(await (await pending).path());
  expect(png.readUInt32BE(16)).toBe(dimensions[0][0] + dimensions[1][0]);
  expect(png.readUInt32BE(20)).toBeGreaterThan(Math.max(...dimensions.map(([, height]) => height)) + 36);
  const drawn = await page.evaluate(() => window.captions);
  expect(drawn.filter(([, x]) => x < dimensions[0][0]).map(([line]) => line).join(" ")).toBe(titles[0]);
  expect(drawn.filter(([, x]) => x > dimensions[0][0]).map(([line]) => line).join(" ")).toBe(titles[1]);
  expect(drawn.every(([, , , width]) => width > 0 && width < dimensions[0][0])).toBe(true);
});

test("dense mosaic Fit fills each pane and matching grids scroll together", async ({page}) => {
  await page.setViewportSize({width:1440, height:750});
  await page.goto("/");
  await page.locator("#task").selectOption("Dense mosaics");
  const toolbar = name => page.getByRole("button", {name, exact:true});
  const images = page.locator("#viewer img");
  await expect(images).toHaveCount(1);

  await toolbar("Side by side").click();
  await expect(images).toHaveCount(2);
  await toolbar("Viewer").click();
  await page.getByLabel("Axial slice count").fill("50");
  const request = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname.endsWith("/overlay.png") && url.searchParams.get("pair") === "1" &&
      JSON.parse(url.searchParams.get("settings")).n_slices === "50" && response.ok();
  });
  await toolbar("Apply settings").click();
  await request;
  await expect(page.locator("#viewer img.mosaic-raster")).toHaveCount(2);
  await toolbar("Fit").click();
  await expect(page.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "100%");
  await expect(page.locator("#feedback")).toContainText("same slice positions");

  const inspect = () => page.locator("#viewer .image-scroll").evaluateAll(panes => panes.map(pane => {
    const image = pane.querySelector("img");
    const box = image.getBoundingClientRect();
    return {
      diff: Math.abs(pane.clientWidth - box.width),
      aspectError: Math.abs(box.height - box.width * image.naturalHeight / image.naturalWidth),
      background: getComputedStyle(pane).backgroundColor,
    };
  }));
  const expectFill = async () => {
    const dimensions = await inspect();
    expect(dimensions).toHaveLength(2);
    for (const pane of dimensions) {
      expect(pane.diff).toBeLessThanOrEqual(1);
      expect(pane.aspectError).toBeLessThanOrEqual(1);
      expect(pane.background).toBe("rgb(0, 0, 0)");
    }
  };
  await expectFill();
  await expect(page.locator(".panes.comparison")).toHaveCSS("background-color", "rgb(0, 0, 0)");

  await page.getByLabel("View zoom").press("End");
  const panes = page.locator("#viewer .image-scroll");
  await panes.first().evaluate(pane => pane.scrollTo(120, 130));
  await expect.poll(() => panes.nth(1).evaluate(pane => [pane.scrollLeft,pane.scrollTop])).toEqual([120,130]);

  await toolbar("Fit").click();
  const previousWidth = await images.first().evaluate(image => image.naturalWidth);
  await page.getByLabel("Axial slice count").fill("40");
  const narrowRequest = page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.pathname.endsWith("/overlay.png") && url.searchParams.get("columns") === "3" &&
      JSON.parse(url.searchParams.get("settings")).n_slices === "50" && response.ok();
  });
  await page.setViewportSize({width:390, height:735});
  await narrowRequest;
  await expect.poll(() => images.first().evaluate(image => image.naturalWidth)).toBeLessThan(previousWidth);
  await expect(images).toHaveCount(2);
  await expect(page.getByLabel("Axial slice count")).toHaveValue("40");
  await expectFill();
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);

  await panes.first().evaluate(pane => { pane.scrollTop = 250; });
  await expect.poll(() => panes.nth(1).evaluate(pane => pane.scrollTop)).toBe(250);
  await page.getByLabel("Axial slice count").fill("50");
  await page.getByRole("group", {name:"Active layer"}).getByRole("button", {name:/Overlay/}).click();
  await page.locator('#controls [name="overlay_cmap"]').selectOption("viridis");
  const previousImage = await images.nth(1).getAttribute("src");
  await toolbar("Apply settings").click();
  await expect(images.nth(1)).toBeVisible();
  await expect(images.nth(1)).not.toHaveAttribute("src", previousImage);
  for (const pane of await panes.all())
    await expect.poll(() => pane.evaluate(element => element.scrollTop)).toBe(250);

  const zoom = page.getByLabel("View zoom", {exact:true});
  const narrowWidth = await images.first().evaluate(image => image.naturalWidth);
  await zoom.focus();
  await page.setViewportSize({width:1440, height:750});
  await expect.poll(() => images.first().evaluate(image => image.naturalWidth)).toBeGreaterThan(narrowWidth);
  await expect(zoom).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(page.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "125%");

  await zoom.press("End");
  const first = panes.first();
  await first.evaluate(pane => pane.scrollTo(460, 1200));
  const center = () => first.evaluate(pane => {
    const image = pane.querySelector("img");
    return {
      x:(pane.scrollLeft + pane.clientWidth / 2) / image.clientWidth,
      y:(pane.scrollTop + pane.clientHeight / 2) / image.clientHeight,
      width:image.naturalWidth,
    };
  });
  const before = await center();
  await page.setViewportSize({width:390, height:735});
  await expect.poll(async () => Math.abs((await center()).x - before.x)).toBeLessThan(0.01);
  await expect.poll(async () => Math.abs((await center()).y - before.y)).toBeLessThan(0.01);
  expect((await center()).width).toBe(before.width);
  await toolbar("Fit").click();
  await expect.poll(() => images.first().evaluate(image => image.naturalWidth)).toBeLessThan(before.width);
});

test("mixed orientations reflow in a narrow pane even below twenty slices", async ({page}) => {
  await page.setViewportSize({width:390, height:844});
  await page.goto("/");
  await page.locator("#task").selectOption("Dense mosaics");
  const button = name => page.getByRole("button", {name, exact:true});
  await expect(page.locator("#viewer img")).toHaveCount(1);
  await button("Viewer").click();
  await page.getByLabel("Slice selection", {exact:true}).selectOption("manual");
  await page.getByLabel("sagittal positions (mm)").fill("0 3 6 9 12 15 18");
  await page.getByLabel("coronal positions (mm)").fill("0 2 4 6 8 10");
  await page.getByLabel("axial positions (mm)").fill("0 2 4 6 8 10");
  await button("Apply settings").click();
  const image = page.locator("#viewer img.mosaic-raster");
  await expect(image).toBeVisible();
  expect(await image.evaluate(img => img.clientWidth)).toBe(await image.evaluate(img => img.parentElement.clientWidth));
});

test("an aligned mosaic catches up when its peer was scrolled before loading finished", async ({page}) => {
  await page.setViewportSize({width:1440, height:750});
  await page.goto("/");
  await page.locator("#task").selectOption("Dense mosaics");
  const button = name => page.getByRole("button", {name, exact:true});
  await expect(page.locator("#viewer img")).toHaveCount(1);
  await button("Viewer").click();
  await page.getByLabel("Axial slice count").fill("50");
  await button("Apply settings").click();
  await expect(page.locator("#viewer img.mosaic-raster")).toHaveCount(1);

  let release;
  const delayed = new Promise(resolve => { release = resolve; });
  await page.route("**/api/mosaic/*/underlay.png?*", async route => {
    await delayed;
    await route.continue();
  });
  const pane = role => page.locator(`#viewer [data-role="${role}"] .image-scroll`);
  try {
    await button("Side by side").click();
    await expect(pane("overlay").locator("img")).toBeVisible();
    await expect(pane("underlay").getByText("Loading image…")).toBeVisible();
    await pane("overlay").evaluate(element => { element.scrollTop = 350; });
    expect(await pane("overlay").evaluate(element => element.scrollTop)).toBe(350);
  } finally {
    release();
  }

  await expect(page.locator("#feedback")).toContainText("linked scrolling");
  for (const role of ["underlay", "overlay"])
    await expect.poll(() => pane(role).evaluate(element => element.scrollTop)).toBe(350);
});

test("an early scroll in the last mosaic to load wins over the restored position", async ({page}) => {
  await page.setViewportSize({width:1440, height:750});
  await page.goto("/");
  await page.locator("#task").selectOption("Dense mosaics");
  const button = name => page.getByRole("button", {name, exact:true});
  const pane = role => page.locator(`#viewer [data-role="${role}"] .image-scroll`);
  await expect(page.locator("#viewer img")).toHaveCount(1);
  await button("Side by side").click();
  await button("Viewer").click();
  await page.getByLabel("Axial slice count").fill("50");
  await button("Apply settings").click();
  await expect(page.locator("#feedback")).toContainText("linked scrolling");
  await expect(page.locator("#viewer img.mosaic-raster")).toHaveCount(2);
  await pane("underlay").evaluate(element => { element.scrollTop = 130; });
  await expect.poll(() => pane("overlay").evaluate(element => element.scrollTop)).toBe(130);
  const wideWidth = await pane("underlay").locator("img").evaluate(image => image.naturalWidth);

  await page.route("**/api/mosaic/*/underlay.png?*", async route => {
    if (new URL(route.request().url()).searchParams.get("columns") === "3")
      await expect(pane("overlay").locator("img")).toBeVisible();
    await route.continue();
  });
  await page.evaluate(width => {
    const scrollTo = Element.prototype.scrollTo;
    Element.prototype.scrollTo = function (...args) {
      scrollTo.apply(this, args);
      if (innerWidth !== 390 || !this.matches('#viewer [data-role="underlay"] .image-scroll') ||
          !(this.querySelector("img")?.naturalWidth < width)) return;
      Element.prototype.scrollTo = scrollTo;
      // Deliver input after the second pane restores its position, before the browser
      // can dispatch its scroll event and before the pair finishes linking.
      queueMicrotask(() => {
        this.dataset.scrollBeforeLink = String(this.scrollTop);
        this.scrollTop = 250;
        queueMicrotask(() => {
          const overlay = document.querySelector('#viewer [data-role="overlay"] .image-scroll');
          this.dataset.scrollAfterLink = `${this.scrollTop},${overlay.scrollTop}`;
          // Queue a peer event with an unchanged final offset before the next input.
          overlay.scrollTop = 251;
          overlay.scrollTop = 250;
          this.scrollTop = 300;
        });
      });
    };
  }, wideWidth);
  await page.setViewportSize({width:390, height:735});
  await expect(pane("underlay")).toHaveAttribute("data-scroll-before-link", /^[1-9]\d*$/);
  await expect(pane("underlay")).not.toHaveAttribute("data-scroll-before-link", "250");
  await expect(pane("underlay")).toHaveAttribute("data-scroll-after-link", "250,250");
  await expect(page.locator("#feedback")).toContainText("linked scrolling");
  for (const role of ["underlay", "overlay"])
    await expect.poll(() => pane(role).evaluate(element => element.scrollTop)).toBe(300);
});


test("a saved figure collection compares and exports any two figures", async ({page}) => {
  await page.setViewportSize({width:390, height:844});
  await page.route("**/api/workspace", async route => {
    const response = await route.fetch();
    const data = await response.json();
    const motion = data.tasks.find(task => task.name === "Motion QC");
    const [first, second, third] = motion.cases;
    motion.options.figure_2_name = "Movement";
    motion.options.figure_3_name = "Summary";
    first.assets.figure_2 = second.assets.figure_1;
    first.assets.figure_3 = third.assets.figure_1;
    second.assets.figure_2 = second.assets.figure_1;
    second.assets.figure_3 = third.assets.figure_1;
    delete second.assets.figure_1;
    await route.fulfill({response, json:data});
  });
  await page.goto("/");
  await page.locator("#task").selectOption("Motion QC");
  const button = name => page.getByRole("button", {name, exact:true});
  await button("Summary").click();
  await button("Side by side").click();
  const first = page.getByRole("combobox", {name:"First figure", exact:true});
  const second = page.getByRole("combobox", {name:"Second figure", exact:true});
  await expect(first).toHaveValue("figure_3");
  await expect(second).toHaveValue("figure_1");
  await second.focus();
  await second.selectOption("figure_2");
  await expect(second).toBeFocused();
  await expect(page.locator("#viewer img")).toHaveCount(2);
  const images = page.locator("#viewer img");
  await expect(images.nth(0)).toHaveAttribute("alt", "Summary");
  await expect(images.nth(1)).toHaveAttribute("alt", "Movement");
  const pending = page.waitForEvent("download");
  await button("Export image").click();
  const png = await readFile(await (await pending).path());
  expect(png.readUInt32BE(16)).toBe(384);
  const fits = await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
  expect(fits).toBe(true);

  await button("Next case").click();
  await expect(second).toHaveCount(0);
  await expect(images.nth(0)).toHaveAttribute("alt", "Summary");
  await expect(images.nth(1)).toHaveAttribute("alt", "Movement");
});
