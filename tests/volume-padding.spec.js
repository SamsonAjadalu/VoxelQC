const {test, expect} = require("@playwright/test");
const { openViewer, setCoordinates } = require("./viewer-controls.cjs");
const {readFile} = require("node:fs/promises");

async function canvasColors(page, canvas) {
  const png = await canvas.screenshot();
  return page.evaluate(async uri => {
    const bitmap = await createImageBitmap(await (await fetch(uri)).blob());
    const raster = new OffscreenCanvas(bitmap.width, bitmap.height);
    const context = raster.getContext("2d");
    context.drawImage(bitmap, 0, 0);
    const {data} = context.getImageData(0, 0, raster.width, raster.height);
    let black = 0, gray = 0, red = 0, blue = 0, backdrop = 0;
    for (let i = 0; i < data.length; i += 4) {
      const r = data[i], g = data[i+1], b = data[i+2];
      if (r === g && r === b) {
        if (r === 0) black++;
        else if (r > 25) gray++;
      }
      if (r > g + 25 && r > b + 25) red++;
      if (b > r + 20) blue++;
      if (r === 5 && g === 5 && b === 6) backdrop++;
    }
    return {black, gray, red, blue, backdrop, count:data.length/4};
  }, `data:image/png;base64,${png.toString("base64")}`);
}

test("Interactive keeps exterior zeros black and preserves enclosed zeros across palettes", async ({page}) => {
  const button = name => page.getByRole("button", {name, exact:true});
  await page.setViewportSize({width:1100, height:790});
  await page.goto("/");
  await page.locator("#task").selectOption("Interactive padding");
  const location = page.locator("#viewer .location");
  await expect(location).toContainText("Value 0");
  await setCoordinates(page, [5, 10, 8]);
  await expect(location).toContainText("Value 50");

  async function colors(palette) {
    const lut = await (await page.request.get(`/api/palette/${palette}`)).json();
    const color = [lut.R[0], lut.G[0], lut.B[0]];
    const download = page.waitForEvent("download");
    await button("Export image").click();
    const png = await readFile(await (await download).path());
    return page.evaluate(async ({uri, color}) => {
      const image = new Image();
      image.src = uri;
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
      const context = canvas.getContext("2d");
      context.drawImage(image, 0, 0);
      const {data} = context.getImageData(0, 36, canvas.width, canvas.height - 36);
      let black = 0, low = 0;
      for (let index = 0; index < data.length; index += 4) {
        if (data[index] === 0 && data[index+1] === 0 && data[index+2] === 0) black++;
        if (data[index] === color[0] && data[index+1] === color[1] && data[index+2] === color[2]) low++;
      }
      return {black, low, pixels:data.length/4};
    }, {uri:`data:image/png;base64,${png.toString("base64")}`, color});
  }

  for (const palette of ["jet", "viridis"]) {
    if (palette !== "jet") {
      await page.locator('#controls [name="underlay_cmap"]').selectOption(palette);
      const loaded = page.waitForResponse(response => response.url().endsWith(`/api/palette/${palette}`) && response.ok());
      await button("Apply settings").click();
      await loaded;
      await expect(location).toContainText("Value 50");
    }
    const pixels = await colors(palette);
    expect(pixels.black).toBeGreaterThan(pixels.pixels * .35);
    expect(pixels.low).toBeGreaterThan(0);
    expect(pixels.low).toBeLessThan(pixels.pixels * .05);
  }
});

test("a combined overlay leaves the image background black and the exposed underlay visible", async ({page}) => {
  await page.setViewportSize({width:1100, height:790});
  await page.goto("/");
  await page.locator("#task").selectOption("Combined padding");
  await expect(page.getByRole("button", {name:"Combined", exact:true})).toHaveAttribute("aria-pressed", "true");
  const location = page.locator("#viewer .location");
  await expect(location).toContainText("Value");
  await setCoordinates(page, [5, 8, 8]);
  await expect(location).toContainText("Value 50 / 95");
  const pixels = await canvasColors(page, page.locator("#viewer canvas"));
  expect(pixels.red / pixels.count).toBeLessThan(.16);
  expect(pixels.black / pixels.count).toBeGreaterThan(.35);
  expect(pixels.gray / pixels.count).toBeGreaterThan(.03);
  expect(pixels.blue / pixels.count).toBeGreaterThan(.015);
  expect(pixels.backdrop / pixels.count).toBeLessThan(.01);
});

test("finite background follows Darkest without hiding enclosed samples or changing voxel values", async ({page}) => {
  await page.setViewportSize({width:1200, height:850});
  await page.goto("/");
  await page.locator("#task").selectOption("Acquired background");
  await openViewer(page);
  await setCoordinates(page, [8, 8, 8]);
  const reading = page.locator("#viewer .location");
  await expect(reading).toContainText("Value 0 / 2");
  const canvas = page.locator("#viewer canvas");
  const clipped = await canvasColors(page, canvas);
  expect(clipped.blue).toBeGreaterThan(100);
  expect(clipped.blue / clipped.count).toBeLessThan(.08);

  await page.locator('#controls [name="vmin"]').fill("0");
  await page.getByRole("button", {name:"Apply settings", exact:true}).click();
  await expect(page.locator("#viewer .scale-values span").first()).toHaveText("0");
  const visible = await canvasColors(page, canvas);
  expect(visible.blue).toBeGreaterThan(clipped.blue * 3);
  await expect(reading).toContainText("Value 0 / 2");
});

test("the standalone and side-by-side overlays have a black Interactive backdrop", async ({page}) => {
  await page.setViewportSize({width:1200, height:850});
  await page.goto("/");
  await page.locator("#task").selectOption("Combined padding");
  for (const display of ["Overlay only", "Side by side"]) {
    if (display === "Overlay only") await page.getByLabel("Choose comparison image", {exact:true}).click();
    await page.getByRole("button", {name:display, exact:true}).click();
    const pane = page.locator('#viewer figure[data-role="overlay"]');
    await expect(pane.locator(".location")).toContainText("Value");
    const canvas = pane.locator("canvas");
    const pixels = await canvasColors(page, canvas);
    expect(pixels.black / pixels.count).toBeGreaterThan(.35);
    expect(pixels.backdrop / pixels.count).toBeLessThan(.01);
    if (display === "Overlay only") {
      await canvas.press("v");
      await expect(canvas).toHaveAttribute("aria-label", /3D volume/);
      const rendered = await canvasColors(page, canvas);
      expect(rendered.black / rendered.count).toBeGreaterThan(.35);
      expect(rendered.blue / rendered.count).toBeGreaterThan(.01);
      await openViewer(page);
      await page.getByRole("button", {name:"3D view", exact:true}).click();
      await expect(canvas).toHaveAttribute("aria-label", /orthogonal views/);
    }
  }
});
