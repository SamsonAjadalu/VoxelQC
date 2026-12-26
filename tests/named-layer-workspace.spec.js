const {test, expect} = require("@playwright/test");
const {setCoordinates} = require("./viewer-controls.cjs");

for (const mode of ["Interactive", "Mosaic"]) {
  test(mode + " uses signed preferences only while the image is an overlay", async ({page}) => {
    const button = name => page.getByRole("button", {name, exact:true});
    const image = page.locator(mode === "Interactive" ? "#scan-panes canvas" : "#scan-panes img");
    const chooseUnderlay = async name => {
      await page.getByLabel("Choose underlay", {exact:true}).click();
      await page.getByRole("radio", {name, exact:true}).click();
      await expect(button("Export image")).toBeVisible();
    };
    await page.goto("/");
    await page.locator("#task").selectOption("Named role IDs");
    if (mode === "Mosaic") await button(mode).click();
    await button("Viewer").click();
    await chooseUnderlay("Functional");
    if (mode === "Interactive") {
      await setCoordinates(page, [-10, -4, 6]);
      await expect(page.locator("#scan-panes .location")).toContainText("Value 4");
    }
    const unsigned = await image.screenshot();

    // With no underlay, the first checked overlay supplies the grid but keeps
    // its overlay controls. Hide all its signal to distinguish the two roles.
    await chooseUnderlay("None");
    const signedRange = page.getByText("Signed range", {exact:true}).filter({visible:true});
    await signedRange.click();
    const signed = page.getByRole("checkbox", {name:"Signed overlay", exact:true});
    const threshold = page.getByRole("spinbutton", {name:"Hide below magnitude", exact:true});
    await signed.check();
    await threshold.fill("100");
    await button("Apply settings").click();
    await expect(button("Apply settings")).toBeEnabled();
    await expect(button("Export image")).toBeVisible();
    const suppressed = await image.screenshot();
    expect(suppressed.equals(unsigned)).toBe(false);

    await chooseUnderlay("Functional");
    expect((await image.screenshot()).equals(unsigned)).toBe(true);
    await chooseUnderlay("None");
    expect((await image.screenshot()).equals(suppressed)).toBe(true);
    await signedRange.click();
    await expect(signed).toBeChecked();
    await expect(threshold).toHaveValue("100");
  });
}

test("images named underlay and overlay have only their own display controls", async ({page}) => {
  await page.goto("/");
  const button = name => page.getByRole("button", {name, exact:true});
  await page.locator("#task").selectOption("Named role IDs");
  await button("Viewer").click();
  const darkest = page.getByRole("spinbutton", {name:"Darkest", exact:true});
  const palette = page.getByRole("combobox", {name:"Colormap", exact:true});
  const opacity = page.getByRole("slider", {name:"Overlay opacity", exact:true});
  await expect(darkest).toHaveCount(1);
  await expect(palette).toHaveCount(1);
  await expect(opacity).toHaveCount(1);
  await expect(palette).toHaveAttribute("name", "image.overlay.layer_cmap");
  await opacity.fill("0.75");
  const applying = page.waitForRequest("**/api/settings/*");
  await button("Apply settings").click();
  expect((await applying).postDataJSON()).toEqual({settings:{}, layers:{overlay:{opacity:.75}}});
  await expect(opacity).toHaveAttribute("data-initial", "0.75");
  await page.getByLabel("Choose underlay", {exact:true}).click();
  await page.getByRole("radio", {name:"Structural", exact:true}).click();
  await expect(darkest).toHaveCount(1);
  await expect(palette).toHaveCount(1);
  await expect(palette).toHaveAttribute("name", "image.underlay.layer_cmap");
  await button("Mosaic").click();
  await expect(page.locator("#scan-panes img")).toBeVisible();
  await expect(darkest).toHaveCount(1);
  await expect(palette).toHaveCount(1);
});

test("named overlay choices survive unavailable layers and redraw when re-enabled", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Named layers");
  const stack = page.locator("#scan-panes img");
  const overlays = page.getByLabel("Choose overlays", {exact:true});
  const underlays = page.getByLabel("Choose underlay", {exact:true});
  const coverage = page.getByRole("checkbox", {name:"Show Run coverage", exact:true});
  const processed = page.getByRole("checkbox", {name:"Show Processed series", exact:true});
  const underlay = name => page.locator("#display-options-underlay").getByRole("radio", {name, exact:true});

  await expect(stack).toHaveAttribute("alt", "Combined");
  await overlays.click();
  await expect(page.getByRole("checkbox", {name:"Show Raw series", exact:true})).toHaveCount(0);
  await processed.uncheck();
  await coverage.uncheck();
  await expect(coverage).toBeFocused();
  await expect(stack).toHaveAttribute("alt", "Raw series");
  await expect(page.getByRole("button", {name:"View separately", exact:true})).toBeDisabled();
  await coverage.check();
  await expect(stack).toHaveAttribute("alt", "Combined");
  await coverage.press("Escape");
  await expect(overlays).toBeFocused();
  await expect(coverage).toBeHidden();

  await underlays.click();
  await underlay("Run coverage").click();
  await page.getByRole("button", {name:"Next case", exact:true}).click();
  await expect(page.locator("#identity")).toHaveText("002");
  await expect(page.locator("#view-notice")).toContainText("Unavailable for this case · Run coverage");
  await underlays.click();
  await expect(underlay("Raw series")).toBeChecked();
  await overlays.click();
  await expect(coverage).toBeDisabled();
  await expect(coverage).toBeChecked();

  await page.getByRole("button", {name:"Previous case", exact:true}).click();
  await expect(page.locator("#view-notice")).not.toContainText("Unavailable for this case");
  await underlays.click();
  await expect(underlay("Run coverage")).toBeChecked();
  await overlays.click();
  await expect(coverage).toHaveCount(0);
  await underlays.click();
  await underlay("Raw series").click();
  await overlays.click();
  await expect(coverage).toBeEnabled();
  await expect(coverage).toBeChecked();
  await expect(stack).toHaveAttribute("alt", "Combined");
});

test("fixed MRI tasks open directly on a narrow screen", async ({page}) => {
  await page.setViewportSize({width:320,height:570});
  await page.goto("/");
  await page.locator("#task").selectOption("Fixed MRI files");
  const mosaic = page.locator("#scan-panes img");
  await expect(mosaic).toBeVisible();
  await expect(page.locator("#scan-panes")).toContainText("Analysis image");
  await expect(page.getByRole("button", {name:"Next case", exact:true})).toBeHidden();
  await expect(page.getByRole("button", {name:"Flag", exact:true})).toBeHidden();
  await page.getByRole("button", {name:"Viewer", exact:true}).click();
  const chooser = page.getByLabel("Choose overlays", {exact:true});
  await chooser.click();
  const coverage = page.getByRole("checkbox", {name:"Show Coverage map", exact:true});
  await expect(coverage).toBeVisible();
  await expect(coverage).not.toBeChecked();
  await coverage.check();
  await expect(coverage).toBeChecked();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320);
  await chooser.press("Escape");
  await expect(mosaic).toBeVisible();
});

test("an optional underlay and overlay-only selection update the stack immediately", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Named layers");
  const image = page.locator("#scan-panes img");
  await page.getByLabel("Choose underlay", {exact:true}).click();
  await page.getByRole("radio", {name:"None", exact:true}).click();
  await expect(image).toHaveAttribute("alt", "Combined");
  const overlays = page.getByLabel("Choose overlays", {exact:true});
  await overlays.click();
  const coverage = page.getByRole("checkbox", {name:"Show Run coverage", exact:true});
  const processed = page.getByRole("checkbox", {name:"Show Processed series", exact:true});
  await coverage.uncheck();
  await expect(image).toHaveAttribute("alt", "Processed series");
  await processed.uncheck();
  await expect(page.locator("#viewer")).toContainText("Choose an underlay or an overlay.");
  await expect(image).toHaveCount(0);
  await coverage.check();
  await expect(image).toHaveAttribute("alt", "Run coverage");
  await overlays.press("Escape");
  await page.getByRole("button", {name:"Next case", exact:true}).click();
  await expect(page.locator("#identity")).toHaveText("002");
  await expect(page.locator("#viewer")).toContainText("Choose an underlay or an overlay.");
  await page.getByLabel("Choose underlay", {exact:true}).click();
  await expect(page.getByRole("radio", {name:"None", exact:true})).toBeChecked();
  await page.getByRole("button", {name:"Previous case", exact:true}).click();
  await expect(image).toHaveAttribute("alt", "Run coverage");
});

test("View separately includes the checked mismatched grid and keeps selections on return", async ({page}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Named layers");
  const button = name => page.getByRole("button", {name, exact:true});
  const overlays = page.getByLabel("Choose overlays", {exact:true});
  const shifted = page.getByRole("checkbox", {name:"Show Shifted reference", exact:true});
  const panes = page.locator("#scan-panes figure");
  await overlays.click();
  await shifted.check();
  await expect(panes).toHaveCount(1);
  await expect(page.locator("#view-notice")).toContainText("View separately only · Shifted reference");
  await button("View separately").click();
  await expect(panes).toHaveCount(4);
  await expect(page.locator("#scan-panes img")).toHaveCount(4);
  await expect(panes.locator("figcaption")).toHaveText([
    "Raw series Frame 1 · switch to Interactive to browse frames",
    "Processed series Frame 1 · switch to Interactive to browse frames",
    "Run coverage",
    "Shifted reference",
  ].map(caption => new RegExp(caption.split(" Frame")[0])));
  const [first, second] = await panes.evaluateAll(nodes =>
    nodes.slice(0, 2).map(node => node.getBoundingClientRect().top));
  expect(first).toBeCloseTo(second, 0);

  await page.setViewportSize({width:390,height:740});
  await expect.poll(() => panes.evaluateAll(nodes => {
    const [first, second] = nodes;
    return second.getBoundingClientRect().top > first.getBoundingClientRect().bottom;
  })).toBe(true);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await button("Back to stack").click();
  await expect(button("View separately")).toBeFocused();
  await expect(panes).toHaveCount(1);
  await overlays.click();
  await expect(shifted).toBeChecked();
  await expect(page.getByRole("checkbox", {name:"Show Run coverage", exact:true})).toBeChecked();
  await expect(page.getByRole("checkbox", {name:"Show Processed series", exact:true})).toBeChecked();
});

test("a saved named 4D view keeps its first-frame contrast on a cold reopen", async ({page}) => {
  await page.goto("/");
  const button = name => page.getByRole("button", {name, exact:true});
  await page.locator("#task").selectOption("Named layers");
  await page.locator("#scan-panes img").waitFor();
  await button("Interactive").click();
  const chooser = page.getByLabel("Choose overlays", {exact:true});
  await chooser.click();
  await button("Select Processed series layer").click();
  await chooser.press("Escape");
  const scale = page.getByLabel("Processed series display scale", {exact:true});
  await expect(scale).toBeVisible();
  const initial = await scale.locator(".scale-values span").allTextContents();
  expect(initial).toHaveLength(2);
  const controls = page.getByRole("group", {name:"Processed series frames", exact:true});
  await controls.getByRole("button", {name:"Next frame", exact:true}).click();
  await expect(controls.getByRole("spinbutton")).toHaveValue("2");
  await expect(scale.locator(".scale-values span")).toHaveText(initial);

  const save = page.waitForResponse(response => response.request().method() === "PUT" && response.url().includes("/api/review/"));
  await button("Flag").click();
  const {evidence} = await (await save).json();
  expect(evidence.frames.processed).toBe(2);
  expect(evidence.layers.settings.processed).toMatchObject({low:Number(initial[0]), high:Number(initial[1])});

  await page.reload();
  await expect(page.locator("#scan-panes img")).toBeVisible();
  const open = button("Open saved view");
  if (!await open.isVisible()) await page.getByText("Flag details (optional)", {exact:true}).click();
  await open.click();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
  await expect(controls.getByRole("spinbutton")).toHaveValue("2");
  await expect(scale.locator(".scale-values span")).toHaveText(initial);
});
