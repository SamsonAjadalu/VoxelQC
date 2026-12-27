const { test, expect } = require("@playwright/test");

function workspace(page) {
  const button = (name) => page.getByRole("button", { name, exact:true });
  return {button, choose: task => page.locator("#task").selectOption(task),
    canvas: page.locator("#viewer canvas").first()};
}

async function image(canvas) {
  return (await canvas.screenshot()).toString("base64");
}

async function outlinePixels(page, before, after) {
  return page.evaluate(async (images) => {
    async function rgba(data) {
      const image = new Image();
      image.src = "data:image/png;base64," + data;
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = image.width;
      canvas.height = image.height;
      const context = canvas.getContext("2d");
      context.drawImage(image, 0, 0);
      return context.getImageData(0, 0, canvas.width, canvas.height).data;
    }
    const [a, b] = await Promise.all(images.map(rgba));
    let cyan = 0, colorOverlay = 0, unchangedTissue = 0, unchangedOverlay = 0;
    for (let pixel = 0; pixel < a.length; pixel += 4) {
      if (b[pixel + 1] > 130 && b[pixel + 2] > 130 && b[pixel + 1] > b[pixel] + 50) cyan++;
      if (Math.max(b[pixel + 1], b[pixel + 2]) > b[pixel] + 60) colorOverlay++;
      if (a[pixel] > 45 && a[pixel] === a[pixel + 1] && a[pixel] === a[pixel + 2] &&
          b[pixel] === a[pixel] && b[pixel + 1] === a[pixel + 1] && b[pixel + 2] === a[pixel + 2]) unchangedTissue++;
      if (a[pixel] > 120 && a[pixel] - Math.max(a[pixel + 1], a[pixel + 2]) > 55 &&
          b[pixel] === a[pixel] && b[pixel + 1] === a[pixel + 1] && b[pixel + 2] === a[pixel + 2]) unchangedOverlay++;
    }
    return {cyan, colorOverlay, unchangedTissue, unchangedOverlay};
  }, [before, after]);
}

test("configured masks outline the anatomy without covering its interior", async ({page}) => {
  const {button, choose, canvas} = workspace(page);
  await page.goto("/");
  await choose("Statistical map");
  await button("Interactive").click();
  await button("T1 anatomy").click();
  const outline = button("Mask outline");
  await expect(outline).toHaveAttribute("aria-pressed", "false");
  const before = await image(canvas);
  await outline.click();
  await expect(outline).toHaveAttribute("aria-pressed", "true");
  const result = await outlinePixels(page, before, await image(canvas));
  expect(result.cyan).toBeGreaterThan(100);
  expect(result.unchangedTissue).toBeGreaterThan(1000);
  await outline.click();
  await expect(outline).toHaveAttribute("aria-pressed", "false");
  await expect.poll(() => image(canvas)).toBe(before);
});

test("a binary overlay can switch between fill and outline", async ({page}) => {
  const {button, choose, canvas} = workspace(page);
  await page.goto("/");
  await choose("Binary mask overlay");
  const outline = button("Mask outline");
  await expect(outline).toBeVisible();
  const filled = await image(canvas);
  await outline.click();
  await expect(outline).toHaveAttribute("aria-pressed", "true");
  const result = await outlinePixels(page, filled, await image(canvas));
  expect(result.cyan).toBeGreaterThan(100);
  await button("Mosaic").click();
  await expect(outline).toHaveCount(0);
  await button("Interactive").click();
  await expect(outline).toHaveAttribute("aria-pressed", "false");
});

test("registration comparison displays both aligned images and respects reduced motion", async ({page}) => {
  const {button, choose, canvas} = workspace(page);
  await page.setViewportSize({width:390, height:800});
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.goto("/");
  await choose("Dense mosaics");
  await button("Interactive").click();
  const blink = button("A/B comparison");
  await expect(blink).toHaveAttribute("aria-pressed", "false");
  const scale = page.getByLabel("Overlay display scale", {exact:true});
  await expect(scale).toBeVisible();
  const combined = await image(canvas);
  await blink.click();
  const controls = page.locator(".image-comparison");
  await expect(controls).toContainText("A · Underlay");
  await expect(scale).toBeHidden();
  const first = await image(canvas);
  expect(first).not.toBe(combined);
  await button("Switch image").click();
  await expect(controls).toContainText("B · Overlay");
  await expect(scale).toBeVisible();
  const second = await image(canvas);
  expect(second).not.toBe(first);
  expect(second).not.toBe(combined);
  expect((await outlinePixels(page, first, second)).colorOverlay).toBeGreaterThan(500);
  await blink.click();
  await expect(blink).toHaveAttribute("aria-pressed", "false");
  await expect.poll(() => image(canvas)).toBe(combined);
  await page.setViewportSize({width:1200, height:900});
  await choose("Different grids");
  await button("Interactive").click();
  await expect(blink).toHaveCount(0);
});

test("a configured outline preserves a different binary overlay", async ({page}) => {
  const {button, choose, canvas} = workspace(page);
  await page.goto("/");
  await choose("Separate mask and overlay");
  const outline = button("Mask outline");
  await expect(outline).toBeVisible();
  const filled = await image(canvas);
  await outline.click();
  await expect(outline).toHaveAttribute("aria-pressed", "true");
  const pixels = await outlinePixels(page, filled, await image(canvas));
  expect(pixels.cyan).toBeGreaterThan(100);
  expect(pixels.unchangedOverlay).toBeGreaterThan(100);
});

test("A/B blink alternates automatically and stops when leaving the comparison", async ({page}) => {
  const {button, choose} = workspace(page);
  await page.goto("/");
  await choose("Binary mask overlay");
  const blink = button("A/B blink");
  await blink.click();
  const controls = page.locator(".image-comparison");
  await expect(controls).toContainText("B · Overlay");
  await expect(controls).toContainText("A · Underlay");
  await button("Mosaic").click();
  await expect(controls).toHaveCount(0);
  await button("Interactive").click();
  await expect(blink).toHaveAttribute("aria-pressed", "false");
  await expect(button("Switch image")).toBeHidden();
});

test("opening flag evidence restores a mask outline and a pinned comparison side", async ({page, request}) => {
  const {button} = workspace(page);
  const model = await (await request.get("/api/workspace")).json();
  const [{id}] = model.tasks.find(task => task.name === "Binary mask overlay").cases;
  await request.put(`/api/review/${id}`, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.goto(`/?case=${id}`);
  async function expandFlagDetails() {
    await expect(button("Export image")).toBeVisible();
    await expect(page.locator('#flag-settings [data-view-action="open"]')).toBeAttached();
    if (!await page.locator("#flag-settings details").evaluate(node => node.open))
      await page.getByText("Flag details (optional)", {exact:true}).click();
  }
  const outline = button("Mask outline");
  await outline.click();
  await expect(outline).toHaveAttribute("aria-pressed", "true");
  const flag = page.waitForResponse(r => r.url().endsWith(`/api/review/${id}`) && r.ok());
  await button("Flag").click();
  expect(await (await flag).json()).toMatchObject({status:"Flagged", evidence:{appearance:{combined:"overlay-outline"}}});
  await page.reload();
  await expandFlagDetails();
  const replace = button("Replace saved view");
  await expect(button("Save details")).toBeVisible();
  await expect(replace).toBeVisible();
  await button("Open saved view").click();
  await expect(outline).toHaveAttribute("aria-pressed", "true");

  await button("A/B comparison").click();
  await button("Switch image").click();
  await expect(page.locator(".image-comparison")).toContainText("B · Overlay");
  const saved = page.waitForResponse(r => r.url().endsWith(`/api/review/${id}`) && r.ok());
  await replace.press("Enter");
  await saved;
  await expect(replace).toBeFocused();
  await page.reload();
  await expandFlagDetails();
  await button("Open saved view").click();
  await expect(page.locator(".image-comparison")).toContainText("B · Overlay");
});

test("blink evidence distinguishes images when both are overlays", async ({page}) => {
  await page.goto("/");
  const restored = await page.evaluate(async () => {
    const {addImageComparison} = await import("/static/image-comparison.js");
    const controller = new AbortController();
    const frame = document.createElement("figure");
    const canvas = document.createElement("canvas");
    frame.append(canvas);
    let active;
    const volume = {hasBinaryOverlay: () => false, hasFiniteVoxels: () => true, showComparison: id => { active = id; }};
    const layers = [
      {id:"first", role:"overlay", title:"First image"},
      {id:"second", role:"overlay", title:"Second image"},
    ];
    const comparison = addImageComparison(frame, canvas, volume, layers, null, controller.signal);
    const results = [];
    for (const side of ["underlay", "overlay"]) {
      await comparison.restore(side);
      results.push([active, comparison.capture()]);
    }
    controller.abort();
    return results;
  });
  expect(restored).toEqual([["first", "underlay"], ["second", "overlay"]]);
});

test("blink keeps Pass stable only for the current comparison after the required image is seen", async ({page}) => {
  const {button, choose} = workspace(page);
  await page.goto("/");
  await choose("Signed named comparison");
  const controls = page.locator(".image-comparison");
  const notice = page.locator("#review-readiness");
  const pass = button("Pass");
  const blink = button("A/B blink");
  await expect(pass).toBeEnabled();
  await blink.click();
  await expect(controls).toContainText("B · Named statistic");
  await expect(pass).toBeEnabled();
  await expect(notice).toBeHidden();
  await expect(controls).toContainText("A · T1 anatomy");
  await expect(pass).toBeEnabled();
  await button("Switch image").click();
  await expect(controls).toContainText("B · Named statistic");
  await expect(pass).toBeEnabled();
  await blink.click();
  await expect(pass).toBeEnabled();
  await page.getByLabel("Choose underlay", {exact:true}).click();
  await page.getByRole("radio", {name:"Named statistic", exact:true}).click();
  const chooser = page.getByLabel("Choose overlays", {exact:true});
  await chooser.click();
  await page.getByRole("checkbox", {name:"Show T1 anatomy", exact:true}).uncheck();
  await chooser.press("Escape");
  await expect(pass).toBeDisabled();
  await expect(notice).toBeVisible();
  await expect(button("Flag")).toBeEnabled();
  await expect(blink).toHaveCount(0);
  await page.emulateMedia({reducedMotion:"reduce"});
  await chooser.click();
  await page.getByRole("checkbox", {name:"Show T1 anatomy", exact:true}).check();
  await chooser.press("Escape");
  await button("A/B comparison").click();
  await expect(controls).toContainText("A · Named statistic");
  await expect(pass).toBeDisabled();
  await button("Switch image").click();
  await expect(pass).toBeEnabled();
  await button("Switch image").click();
  await expect(pass).toBeEnabled();
});
