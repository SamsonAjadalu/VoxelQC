const {test, expect} = require("@playwright/test");

async function pixelColors(page, canvas) {
  const png = await canvas.screenshot();
  return page.evaluate(async uri => {
    const bitmap = await createImageBitmap(await (await fetch(uri)).blob());
    const surface = new OffscreenCanvas(bitmap.width, bitmap.height);
    const drawing = surface.getContext("2d");
    drawing.drawImage(bitmap, 0, 0);
    const {data} = drawing.getImageData(0, 0, bitmap.width, bitmap.height);
    const counts = {black:0, gray:0, autumn:0, winter:0};
    for (let i = 0; i < data.length; i += 4) {
      const [r, g, b] = data.subarray(i, i + 3);
      if (r === 0 && g === 0 && b === 0) counts.black++;
      if (r > 70 && r < 170 && r === g && r === b) counts.gray++;
      if (r > 225 && g > 210 && b < 30) counts.autumn++;
      if (r < 20 && g > 210 && b > 105 && b < 155) counts.winter++;
    }
    return counts;
  }, `data:image/png;base64,${png.toString("base64")}`);
}

test("three named layers draw in order and only the chosen layer's opacity changes", async ({page}) => {
  await page.route("**/renderer-test", route => route.fulfill({contentType:"text/html", body:
    '<!doctype html><canvas style="width:900px;height:500px"></canvas><div id="reading"></div>'}));
  await page.goto("/renderer-test");
  await page.evaluate(async () => {
    const model = await (await fetch("/api/workspace", {headers:{"X-VoxelQC-Bootstrap":"1"}})).json();
    const {assets} = model.tasks.find(task => task.name === "Combined padding").cases[0];
    const {mountVolume} = await import("/static/volume.bundle.js");
    const {fetchOk, workspaceOptions} = await import("/static/http.js");
    const fetchVolume = (url, options) => fetchOk(url, workspaceOptions(model.workspace_key, options));
    const layer = (id, role, cmap) => {
      const asset = assets[role];
      const name = model.filenames[asset];
      return {id, role, name, title:id, url:`/api/assets/${asset}/${encodeURIComponent(name)}`,
        settings:{cmap, low:0, high:100, opacity:1}};
    };
    const layers = [layer("base", "underlay", "gray"), layer("lower", "overlay", "autumn"), layer("top", "overlay", "winter")];
    const controller = new AbortController();
    const volume = await mountVolume(document.querySelector("canvas"), document.getElementById("reading"),
      layers, {}, controller.signal, "Test stack", undefined, new Map(), fetchVolume);
    volume.go([5, 8, 8]);
    window.renderTest = {volume, controller, layers};
  });
  await expect(page.locator("#reading")).toContainText("Value 50 / 95 / 95");
  const canvas = page.locator("canvas");
  const before = await pixelColors(page, canvas);
  expect(before.black).toBeGreaterThan(70_000);
  expect(before.gray).toBeGreaterThan(500);
  expect(before.winter).toBeGreaterThan(500);
  expect(before.autumn).toBeLessThan(10);

  await page.evaluate(async () => {
    const {volume, layers} = window.renderTest;
    const next = Object.fromEntries(layers.map(({id, settings}) => [id, settings]));
    next.top = {...next.top, opacity:0};
    const validate = await volume.prepareDisplay({}, "top", next);
    const apply = validate();
    apply();
  });
  const after = await pixelColors(page, canvas);
  expect(after.black).toBeGreaterThan(70_000);
  expect(after.gray).toBeGreaterThan(500);
  expect(after.autumn).toBeGreaterThan(500);
  expect(after.winter).toBeLessThan(10);
  await page.evaluate(() => window.renderTest.controller.abort());
});
