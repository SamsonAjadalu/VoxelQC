const { test, expect } = require("@playwright/test");
const { coordinate, setCoordinates, activateFocused } = require("./viewer-controls.cjs");

const button = (page, name) => page.getByRole("button", {name, exact: true});

async function openSettings(page) {
  await page.goto("/");
  await expect(page.locator("#viewer img")).toBeVisible();
  await button(page, "Viewer").click();
}

async function applyAndHold(page, pattern) {
  let hold;
  const request = new Promise(resolve => { hold = resolve; });
  await page.route(pattern, route => { hold(route); }, {times: 1});
  await button(page, "Apply settings").click();
  return request;
}

async function copiedSettings(page) {
  await page.evaluate(() => { window.copiedSettings = null; });
  await button(page, "Copy view settings").click();
  await page.waitForFunction(() => Boolean(window.copiedSettings));
  return page.evaluate(() => window.copiedSettings);
}
test.beforeEach(async ({page}) => {
  await page.addInitScript(() => Object.defineProperty(navigator, "clipboard", {
    value: {writeText: async text => { window.copiedSettings = JSON.parse(text); }},
  }));
});

test("applying settings with Enter keeps keyboard focus on the edited control", async ({page}) => {
  await openSettings(page);
  const count = page.getByLabel("Axial slice count", {exact:true});
  const image = page.locator("#viewer img");
  const original = await image.getAttribute("src");
  const identity = await page.locator("#identity").textContent();
  await count.fill("6");
  await count.press("Enter");
  await expect(image).not.toHaveAttribute("src", original);
  await expect(count).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#identity")).toHaveText(identity);
  await button(page, "Reset settings").focus();
  await page.keyboard.press("Enter");
  await expect(count).toHaveValue("7");
  await expect(button(page, "Reset settings")).toBeFocused();
});

test("a delayed Mosaic update preserves the next field the reviewer focused", async ({page}) => {
  await openSettings(page);
  const title = page.getByLabel("Mosaic title", {exact:true});
  const count = page.getByLabel("Axial slice count", {exact:true});
  await title.fill("Review slices");
  let hold;
  const pending = new Promise(resolve => { hold = resolve; });
  await page.route("**/api/mosaic/**", route => hold(route), {times:1});
  await title.press("Enter");
  const request = await pending;
  await count.focus();
  await request.continue();
  await expect(title).toHaveAttribute("data-initial", "Review slices");
  await expect(count).toBeFocused();
});

test("Mosaic contrast reset keeps the rendered slice choices and unapplied settings", async ({page}) => {
  await openSettings(page);
  const image = page.locator("#viewer img");
  const darkest = page.getByRole("spinbutton", {name:"Darkest", exact:true});
  const count = page.getByLabel("Axial slice count", {exact:true});
  const initialRange = await darkest.inputValue();
  const initialSrc = await image.getAttribute("src");
  await darkest.fill("10");
  await count.fill("6");
  await button(page, "Apply settings").click();
  await expect(image).not.toHaveAttribute("src", initialSrc);
  await page.getByText("Options", {exact:true}).click();
  await count.fill("8");
  await activateFocused(button(page, "Reset contrast"));
  await expect(darkest).toHaveValue(initialRange);
  await expect(count).toHaveValue("8");
  await expect(button(page, "Reset contrast")).toBeFocused();
  const applied = await copiedSettings(page);
  expect(applied.n_slices).toBe(6);
  expect(applied.underlay_vmin).toBeUndefined();
});

test("named Mosaic contrast reset preserves unrelated drafts and the applied slice count", async ({page}) => {
  await openSettings(page);
  await page.locator("#task").selectOption("Resampled layers");
  await page.getByLabel("Choose underlay", {exact:true}).click();
  await page.getByRole("radio", {name:"Base scan", exact:true}).click();
  const high = page.getByRole("spinbutton", {name:"Brightest", exact:true});
  const count = page.getByLabel("Axial slice count", {exact:true});
  const title = page.getByLabel("Mosaic title", {exact:true});
  await expect(high).toHaveValue("100");
  await high.fill("75");
  await count.fill("6");
  await button(page, "Apply settings").click();
  await expect(high).toHaveAttribute("data-initial", "75");
  const applied = await copiedSettings(page);
  expect(applied.layers.settings.anatomy.high).toBe(75);
  await page.getByText("Options", {exact:true}).click();
  await count.fill("8");
  await title.fill("Unsubmitted title");
  const reset = button(page, "Reset contrast");
  await activateFocused(reset);
  await expect(high).toHaveValue("100");
  await expect(count).toHaveValue("8");
  await expect(title).toHaveValue("Unsubmitted title");
  await expect(reset).toBeFocused();
  const rendered = await copiedSettings(page);
  expect(rendered.n_slices).toBe(6);
  expect(rendered.title).toBe(applied.title);
  expect(rendered.layers.settings.anatomy?.high).toBeUndefined();
});

test("named Interactive contrast reset keeps the current mask outline in place", async ({page}) => {
  await openSettings(page);
  await page.locator("#task").selectOption("Resampled layers");
  await page.getByLabel("Choose overlays", {exact:true}).click();
  const run = page.getByRole("checkbox", {name:"Show Coarse run", exact:true});
  await run.uncheck();
  await run.press("Escape");
  await page.getByLabel("Choose underlay", {exact:true}).click();
  await page.getByRole("radio", {name:"Base scan", exact:true}).click();
  await button(page, "Interactive").click();
  const high = page.getByRole("spinbutton", {name:"Brightest", exact:true});
  await expect(high).toHaveValue("100");
  await high.fill("75");
  await button(page, "Apply settings").click();
  await expect(high).toHaveAttribute("data-initial", "75");
  const outline = button(page, "Mask outline");
  await outline.click();
  await expect(outline).toHaveAttribute("aria-pressed", "true");
  const canvas = await page.locator("#scan-panes canvas").elementHandle();
  await page.getByText("Options", {exact:true}).click();
  await button(page, "Reset contrast").click();
  await expect(high).toHaveValue("100");
  await expect(outline).toHaveAttribute("aria-pressed", "true");
  expect(await canvas.evaluate(element => element.isConnected)).toBe(true);
  expect((await copiedSettings(page)).layers.settings.anatomy.high).toBe(100);
});

test("Interactive reports and resets a signed threshold that hides the whole overlay", async ({page}) => {
  await openSettings(page);
  await page.locator("#task").selectOption("Statistical map");
  await button(page, "Interactive").click();
  const location = page.locator("#viewer .location");
  await expect(location).toContainText("RAS");
  await setCoordinates(page, [-10, -4, 6]);
  const canvas = page.locator("#viewer canvas");
  const original = await canvas.elementHandle();
  const visibleOverlay = await canvas.screenshot();
  await page.getByText("Options", {exact:true}).click();
  const range = page.getByRole("group", {name:"Signed display range"});
  await expect(range).toHaveAccessibleDescription(/Both signs use the same range/);
  await range.getByLabel("Hide below magnitude").fill("50");
  await range.getByLabel("Full color at magnitude").fill("60");
  await button(page, "Apply settings").click();
  await expect(location).toContainText("No nonzero overlay values reach the signed threshold (50)");
  await expect(location).toContainText("Value 255 / 4");
  expect(await canvas.screenshot()).not.toEqual(visibleOverlay);
  await button(page, "Reset contrast").click();
  await expect(location).not.toContainText("No nonzero overlay values");
  await expect(location).toContainText("X -10.0 Y -4.0 Z 6.0 mm · Value 255 / 4");
  expect(await canvas.screenshot()).toEqual(visibleOverlay);
  expect(await original.evaluate(element => element.isConnected)).toBe(true);
});

test("a superseded Copy request cannot overwrite the latest copy feedback", async ({page}) => {
  await openSettings(page);
  const image = page.locator("#viewer img");
  const original = await image.getAttribute("src");
  await page.getByLabel("Mosaic title", {exact:true}).fill("Selected slices");
  await button(page, "Apply settings").click();
  await expect(image).not.toHaveAttribute("src", original);
  const copy = button(page, "Copy view settings");
  let capture;
  const held = new Promise(resolve => { capture = resolve; });
  await page.route("**/api/settings/**", route => capture(route), {times:1});
  await copy.click();
  const first = await held;
  const canceled = page.waitForEvent("requestfailed", {predicate:r => r === first.request()});
  await copy.click();
  const status = page.getByRole("status", {name:"View settings status", exact:true});
  await expect(status).toHaveText("View settings copied.");
  await first.fulfill({status:503, json:{error:"Superseded copy failed"}});
  await canceled;
  await expect(status).toHaveText("View settings copied.");
  expect(await page.evaluate(() => window.copiedSettings.title)).toBe("Selected slices");
});

test("a delayed Copy keeps the named frame and its contrast together during playback", async ({page}) => {
  await openSettings(page);
  await page.locator("#task").selectOption("Flat opening frame");
  await button(page, "Mosaic").click();
  // A custom setting triggers the asynchronous settings check when copying.
  const title = page.getByLabel("Mosaic title", {exact:true});
  await title.fill("Signal");
  await title.press("Enter");
  await expect(title).toHaveAttribute("data-initial", "Signal");
  await button(page, "Interactive").click();
  const frame = page.getByRole("spinbutton", {name:"Signal frame", exact:true});
  await expect(frame).toHaveValue("1");
  const flat = await copiedSettings(page);
  expect(flat.frames.signal).toBe(1);
  const held = Promise.withResolvers();
  await page.route("**/api/settings/*", route => held.resolve(route), {times:1});
  const snapshot = copiedSettings(page);
  const request = await held.promise;
  try {
    await button(page, "Play").click();
    await expect(frame).toHaveValue("2");
  } finally {
    await request.continue();
  }
  expect(await snapshot).toEqual(flat);
  const next = await copiedSettings(page);
  expect(next.frames.signal).toBe(2);
  expect(next.layers.settings).not.toEqual(flat.layers.settings);
});

test("Copy is disabled during Apply and resumes with the rendered Mosaic settings", async ({page}) => {
  await openSettings(page);
  const title = page.getByLabel("Mosaic title", {exact:true});
  const copy = button(page, "Copy view settings");
  await title.fill("Selected slices");
  const request = await applyAndHold(page, "**/api/mosaic/**");
  try {
    await expect(button(page, "Applying…")).toBeDisabled();
    await expect(copy).toBeDisabled();
    await copy.evaluate(control => control.click());
    expect(await page.evaluate(() => window.copiedSettings)).toBeUndefined();
  } finally {
    await request.continue();
  }
  await expect(copy).toBeEnabled();
  expect((await copiedSettings(page)).title).toBe("Selected slices");

  await title.fill("Invalid");
  const rejected = await applyAndHold(page, "**/api/mosaic/**");
  await expect(copy).toBeDisabled();
  await rejected.fulfill({status:422, json:{error:"Invalid title"}});
  await expect(copy).toBeEnabled();
  expect((await copiedSettings(page)).title).toBe("Selected slices");

  await title.fill("Superseded");
  const editing = await applyAndHold(page, "**/api/mosaic/**");
  await expect(copy).toBeDisabled();
  const aborted = page.waitForEvent("requestfailed", {predicate:r => r === editing.request()});
  await title.fill("Unapplied draft");
  await editing.continue();
  await aborted;
  await expect(copy).toBeEnabled();
  expect((await copiedSettings(page)).title).toBe("Selected slices");
});

test("collapsing settings preserves drafts and a submitted mosaic finishes while hidden", async ({page}) => {
  await openSettings(page);
  const title = page.getByLabel("Mosaic title", {exact: true});
  const image = page.locator("#viewer img");
  const original = await image.getAttribute("src");
  const originalTitle = (await copiedSettings(page)).title;
  await title.fill("Landmark review");
  await button(page, "Viewer").click();
  await button(page, "Viewer").click();
  await expect(title).toHaveValue("Landmark review");
  expect((await copiedSettings(page)).title).toBe(originalTitle);
  const request = await applyAndHold(page, "**/api/mosaic/**");
  await button(page, "Viewer").click();
  await button(page, "Viewer").click();
  await expect(button(page, "Applying…")).toBeDisabled();
  await title.press("Enter");
  await expect(button(page, "Applying…")).toBeDisabled();
  await button(page, "Viewer").click();
  await request.continue();
  await expect(image).toBeVisible();
  await expect(image).not.toHaveAttribute("src", original);
  expect((await copiedSettings(page)).title).toBe("Landmark review");
  await button(page, "Viewer").click();
  await expect(title).toHaveValue("Landmark review");
});

test("settings validation errors received while closed stay available when reopened", async ({page}) => {
  await openSettings(page);
  const title = page.getByLabel("Mosaic title", {exact: true});
  await title.fill("Pending correction");
  const request = await applyAndHold(page, "**/api/mosaic/**");
  await activateFocused(button(page, "Viewer"));
  await request.fulfill({status: 422, json: {error: "Invalid title"}});
  await expect(page.locator("#settings-error")).toHaveText("Invalid title");
  await expect(button(page, "Viewer")).toBeFocused();
  await button(page, "Viewer").click();
  await expect(page.locator("#settings-error")).toBeVisible();
  await expect(title).toHaveValue("Pending correction");
  await expect(title).toHaveAttribute("aria-invalid", "true");
  await title.fill("Corrected");
  await button(page, "Apply settings").click();
  await expect(page.locator("#settings-error")).toBeEmpty();
  await expect.poll(async () => (await copiedSettings(page)).title).toBe("Corrected");
});

test("navigating away cancels pending settings and keeps the new case's configuration", async ({page}) => {
  await openSettings(page);
  const title = page.getByLabel("Mosaic title", {exact: true});
  const previousCase = await page.locator("#identity").textContent();
  await title.fill("Outgoing case");
  const request = await applyAndHold(page, "**/api/mosaic/**");
  const canceled = page.waitForEvent("requestfailed", {
    predicate: candidate => candidate === request.request(),
  });
  await button(page, "Next case").click();
  await request.continue();
  await canceled;
  await expect(page.locator("#identity")).not.toHaveText(previousCase);
  await expect(page.locator("#viewer img")).toBeVisible();
  await expect(title).not.toHaveValue("Outgoing case");
  expect((await copiedSettings(page)).title).not.toBe("Outgoing case");
});

test("moving a live volume slice preserves a pending change to its colormap", async ({page}) => {
  await openSettings(page);
  await button(page, "Interactive").click();
  const slice = coordinate(page, "Z");
  await expect(slice).toBeVisible();
  const colormap = page.locator('#controls [name="underlay_cmap"]');
  const copy = button(page, "Copy view settings");
  const original = await copy.elementHandle();
  const jet = Promise.withResolvers(), hot = Promise.withResolvers();
  await page.route("**/api/palette/*", async route => {
    const name = route.request().url().split("/").pop();
    if (name === "jet") await jet.promise;
    if (name === "hot") await hot.promise;
    await route.continue();
  });
  const earlier = page.waitForRequest("**/api/palette/jet");
  await colormap.selectOption("jet");
  await button(page, "Apply settings").click();
  await earlier;
  await expect(copy).toBeDisabled();
  const latest = page.waitForRequest("**/api/palette/hot");
  await colormap.selectOption("hot");
  await button(page, "Apply settings").click();
  await latest;
  const superseded = page.waitForResponse("**/api/palette/jet");
  jet.resolve();
  await (await superseded).finished();
  const originalPosition = await slice.inputValue();
  await button(page, "Move superior").click();
  const newPosition = await slice.inputValue();
  expect(newPosition).not.toBe(originalPosition);
  await expect(button(page, "Applying…")).toBeDisabled();
  await expect(copy).toBeDisabled();
  hot.resolve();
  await expect(copy).toBeEnabled();
  expect(await original.evaluate(element => element.isConnected)).toBe(true);
  expect((await copiedSettings(page)).underlay_cmap).toBe("hot");
  await expect(slice).toHaveValue(newPosition);
});

test("switching a signed overlay exposes the matching draft fields before Apply", async ({page}) => {
  await openSettings(page);
  await page.locator("#task").selectOption("Statistical map");
  const signed = page.getByLabel("Signed overlay", {exact: true});
  const low = page.locator('#controls [name="vmin"]');
  const high = page.locator('#controls [name="vmax"]');
  const range = page.getByRole("group", {name:"Signed display range"});
  const maximum = page.getByLabel("Full color at magnitude", {exact: true});
  const threshold = page.getByLabel("Hide below magnitude", {exact: true});
  await expect(signed).toBeChecked();
  await expect(range).toBeVisible();
  await signed.uncheck();
  await expect(low).toBeVisible();
  await expect(range).toBeHidden();
  await expect(maximum).toBeHidden();
  await low.fill("1");
  await signed.check();
  await expect(low).toBeHidden();
  await threshold.fill("3");
  await maximum.fill("2");
  await signed.uncheck();
  await expect(low).toHaveValue("1");
  await button(page, "Apply settings").click();
  await expect(high).toHaveAttribute("aria-invalid", "true");
  await expect(high).toBeFocused();
  await signed.check();
  await expect(maximum).toHaveValue("2");
  await button(page, "Apply settings").click();
  await expect(maximum).toHaveAttribute("aria-invalid", "true");
  await expect(maximum).toBeFocused();
  await maximum.fill("5");
  await button(page, "Apply settings").click();
  await expect.poll(async () => (await copiedSettings(page)).signed_max).toBe(5);
  const settings = await copiedSettings(page);
  expect(settings).toMatchObject({signed_overlay: true, signed_threshold: 3});
  expect(settings).not.toHaveProperty("vmin");
  expect(settings).not.toHaveProperty("vmax");
});

test("mask and slice controls copy only the settings used by the rendered mosaic", async ({page}) => {
  await openSettings(page);
  await page.locator("#task").selectOption("Statistical map");
  const selection = page.getByLabel("Slice selection", {exact: true});
  const mask = page.getByLabel("Use mask", {exact: true});
  const voxels = page.getByLabel("Minimum mask voxels", {exact: true});
  const count = page.getByLabel("Axial slice count", {exact: true});
  await selection.selectOption("auto");
  await count.fill("2");
  await voxels.fill("1");
  await button(page, "Apply settings").click();
  await expect.poll(async () => (await copiedSettings(page)).min_active_voxels).toBe(1);
  await mask.uncheck();
  await expect(voxels).toBeHidden();
  await expect(voxels).toBeDisabled();
  await expect(page.getByLabel("Minimum activity (%)", {exact: true})).toBeVisible();
  await button(page, "Apply settings").click();
  await expect.poll(async () => (await copiedSettings(page)).mask).toBe(false);
  expect(await copiedSettings(page)).not.toHaveProperty("min_active_voxels");
  await mask.check();
  await expect(voxels).toHaveValue("1");
  await selection.selectOption("manual");
  await page.getByLabel("axial positions (mm)").fill("0");
  await button(page, "Apply settings").click();
  await expect(button(page, "Copy view settings")).toBeEnabled();
  const manual = await copiedSettings(page);
  expect(manual.axial_mm).toEqual([0]);
  expect(manual.mask).toBe(true);
  for (const key of ["n_slices", "min_active_percent", "min_active_voxels"]) expect(manual).not.toHaveProperty(key);
});

test("paired manual slice validation identifies the image that rejected a position", async ({page}) => {
  await openSettings(page);
  await page.locator("#task").selectOption("Statistical map");
  await button(page, "Side by side").click();
  const images = page.locator("#viewer img");
  await expect(images).toHaveCount(2);
  const sources = () => images.evaluateAll(nodes => nodes.map(img => img.src));
  const original = await sources();
  const axial = page.getByLabel("axial positions (mm)");
  await axial.fill("0");
  await page.route("**/api/mosaic/*/overlay.png?*", route => route.fulfill({
    status: 422, json: {error: "A coordinate 0 mm is outside the z-range [1, 10] mm"},
  }), {times: 1});
  await button(page, "Apply settings").click();
  await expect(page.locator("#settings-error")).toContainText("Signed response: A coordinate");
  await expect(axial).toBeFocused();
  expect(await sources()).toEqual(original);
});
