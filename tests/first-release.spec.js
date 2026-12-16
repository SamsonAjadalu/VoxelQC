const {test, expect} = require("@playwright/test");
const {setCoordinates} = require("./viewer-controls.cjs");

const button = (page, name) => page.getByRole("button", {name, exact:true});

async function coloredSlicePixels(page, canvas) {
  const screenshot = await canvas.screenshot();
  return page.evaluate(async (png) => {
    const image = await createImageBitmap(await (await fetch("data:image/png;base64," + png)).blob());
    const snapshot = new OffscreenCanvas(image.width, image.height);
    const context = snapshot.getContext("2d", {willReadFrequently:true});
    context.drawImage(image, 0, 0);
    const {data} = context.getImageData(0, 0, image.width, image.height);
    let colored = 0;
    for (let i = 0; i < data.length; i += 4) {
      // The synthetic negative signal is blue/green. The red crosshair is not.
      if (Math.max(data[i + 1], data[i + 2]) > 65 && Math.max(data[i + 1], data[i + 2]) > data[i] + 25) colored++;
    }
    return colored;
  }, screenshot.toString("base64"));
}

test("a delayed first workspace request reports progress and a failed request can be retried", async ({page}) => {
  let release;
  const blocked = new Promise(resolve => { release = resolve; });
  await page.route("**/api/workspace", async route => {
    await blocked;
    await route.fulfill({status:503, body:"Temporary workspace failure"});
  }, {times:1});
  try {
    await page.goto("/", {waitUntil:"domcontentloaded"});
    await expect(page.getByText("Opening workspace…", {exact:true})).toBeVisible();
    await expect(page.getByRole("combobox", {name:"QC task"})).toBeHidden();
  } finally {
    release();
  }
  await expect(page.getByRole("alert")).toContainText("Could not open the workspace");
  await button(page, "Retry workspace").click();
  await expect(page.getByRole("combobox", {name:"QC task"})).toBeVisible();
  await expect(page.getByText("Opening workspace…", {exact:true})).toBeHidden();
});

test("Config shows the required image coverage for the current review task", async ({page}) => {
  await page.goto("/");
  const config = page.locator("#workspace-source");
  await config.locator("summary").click();
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Named layers");
  await expect(config.locator("#source-task")).toHaveText("Named layers · MRI case review");
  await expect(config.locator("#source-review-roles")).toHaveText("Raw series");
  await expect(config.locator("#source-review-count")).toHaveText("2 of 2 discovered at startup");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Fixed MRI files");
  await expect(config.locator("#source-task")).toHaveText("Fixed MRI files · MRI inspection");
  await expect(config.locator("#source-review-coverage")).toBeHidden();
});

test("an isolated signed overlay cannot reveal voxels excluded from Combined", async ({page}) => {
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.goto("/");
  await page.locator("#task").selectOption("Statistical map");
  await button(page, "Interactive").click();
  const canvas = page.locator("#viewer canvas");
  await expect(page.locator("#viewer .location")).toContainText("RAS");
  await setCoordinates(page, [10, 4, -6]);
  await expect(page.locator("#viewer .location")).toContainText("/ -3");
  expect(await coloredSlicePixels(page, canvas)).toBeGreaterThan(100);
  await page.getByText("Options", {exact:true}).click();
  const range = page.getByRole("group", {name:"Signed display range"});
  await range.getByLabel("Hide below magnitude").fill("50");
  await range.getByLabel("Full color at magnitude").fill("60");
  await button(page, "Apply settings").click();
  await expect(page.locator("#viewer .location")).toContainText("No nonzero overlay values");
  await button(page, "A/B comparison").click();
  await button(page, "Switch image").click();
  await expect(page.getByText("B · Signed response", {exact:true})).toBeVisible();
  expect(await coloredSlicePixels(page, canvas)).toBe(0);
  await page.evaluate(() => {
    window.exportText = [];
    const fill = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function(text, ...args) {
      window.exportText.push(text);
      return fill.call(this, text, ...args);
    };
  });
  const [png] = await Promise.all([page.waitForEvent("download"), button(page, "Export image").click()]);
  expect(png.suggestedFilename()).toBe("voxelqc-view.png");
  const caption = await page.evaluate(() => window.exportText);
  expect(caption).toContain("B · Signed response");
  expect(caption).not.toContain("Combined");
});

test("signed named images keep their scale when viewed separately", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Signed named comparison");
  await expect(page.locator("#viewer .location")).toContainText("RAS");
  await setCoordinates(page, [10, 4, -6]);
  await expect(page.locator("#viewer .location")).toContainText("/ -3");
  expect(await coloredSlicePixels(page, page.locator("#viewer canvas"))).toBeGreaterThan(100);
  await button(page, "View separately").click();
  const signedPane = page.locator('.image-frame[data-role="image:map"]');
  await expect(signedPane.locator(".location")).toContainText("RAS");
  const scale = signedPane.locator(".display-scale");
  await signedPane.getByRole("button", {name:"Inspect Named statistic"}).click();
  await setCoordinates(page, [10, 4, -6]);
  await expect(signedPane.locator(".location")).toContainText("Value -3");
  expect(await coloredSlicePixels(page, signedPane.locator("canvas"))).toBeGreaterThan(100);
  await expect(scale).toBeVisible();
  await expect(scale.locator(".scale-values")).toContainText("-4");
  await expect(scale.locator(".scale-band")).toHaveCSS("background-image", /rgb\(0, 0, 255\).*rgb\(0, 255, 0\)/);
  await button(page, "Mosaic").click();
  const overlay = signedPane.locator("img");
  await expect.poll(() => overlay.evaluate(image => image.complete && image.naturalWidth > 0)).toBeTruthy();
});

test("a resized narrow drawer cannot hide an actionable Pass button", async ({page}) => {
  await page.setViewportSize({width:320,height:416});
  await page.goto("/");
  const pass = button(page, "Pass");
  await expect(pass).toBeEnabled();
  await button(page, "Cases").click();
  const handle = page.getByRole("separator", {name:"Resize drawer"});
  await handle.press("End");
  const sidebar = page.locator("#case-sidebar");
  await expect.poll(async () => (await sidebar.boundingBox()).height).toBeGreaterThan(240);
  await expect.poll(() => pass.evaluate(element => {
    const at = element.getBoundingClientRect();
    return Boolean(document.elementFromPoint(at.x + at.width / 2, at.y + at.height / 2)?.closest("#case-sidebar"));
  })).toBeTruthy();
  await pass.evaluate(element => element.focus({preventScroll:true}));
  await expect(sidebar).toBeHidden();
  await expect(pass).toBeFocused();
  await expect(pass).toBeInViewport();
  await button(page, "Cases").click();
  await page.getByRole("searchbox", {name:"Find case"}).focus();
  await page.keyboard.press("Escape");
  await expect(sidebar).toBeHidden();
});

test("literal categories remain exact choices and print distinguishes undrawn matches", async ({page}) => {
  await page.addInitScript(() => window.print = () => window.dispatchEvent(new Event("beforeprint")));
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const table = await response.json();
    table.fields.push({name:"region", kind:"category"});
    table.rows.forEach(({values}, index) => { values.region = ["NA", "", "None", "West"][index]; });
    table.rows[1].values.mean_signal = "";
    await route.fulfill({response, json:table});
  });
  await page.goto("/group?task=Group+QC&mode=scatter&group=region");
  await expect(page.locator("#chart-status")).toContainText("3 of 4 rows plotted");
  await page.getByText("Build a review queue", {exact:true}).click();
  await page.locator("#queue-column").selectOption("region");
  await expect(page.locator('#queue-values option[value="NA"]')).toHaveCount(1);
  await expect(page.locator('#queue-values option[value="None"]')).toHaveCount(1);
  await page.locator("#queue-match").selectOption("missing");
  await button(page, "Apply filter").click();
  await expect(page.locator("#queue-summary")).toContainText("1 matching rows");
  await button(page, "Print report").click();
  await page.emulateMedia({media:"print"});
  await expect(page.locator("#group-report")).toContainText("0 of 1 on this chart");
  await expect(page.locator("#group-report")).toContainText("Source table");
});
