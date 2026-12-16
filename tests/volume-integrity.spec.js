const {test, expect} = require("@playwright/test");

async function rawSeries(page) {
  await page.goto("/");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Time series");
  await page.getByRole("button", {name:"Interactive", exact:true}).click();
  const reading = page.locator("#viewer .location").first();
  const raw = page.getByRole("group", {name:"Raw frames", exact:true});
  await expect(reading).toContainText("Value 20");
  return {reading, raw, frame:raw.getByRole("spinbutton")};
}

test("a short response leaves a real last frame visible and permits retry", async ({page}) => {
  const {reading, raw, frame} = await rawSeries(page);
  await page.route("**/underlay/frame/1.nii", async route => {
    const response = await route.fetch();
    const payload = await response.body();
    expect(payload.length).toBeGreaterThan(1024);
    await route.fulfill({status:200, contentType:"application/octet-stream", body:payload.subarray(0, -512)});
  }, {times:1});
  const next = raw.getByRole("button", {name:"Next frame"});
  await next.click();
  await expect(raw.getByRole("alert")).toContainText("incomplete voxel payload");
  await expect(frame).toHaveValue("1");
  await expect(reading).toContainText("Value 20");
  await next.click();
  await expect(frame).toHaveValue("2");
  await expect(reading).toContainText("Value 40");
});

test("a held obsolete frame cannot block the latest frame", async ({page}) => {
  const {reading, raw, frame} = await rawSeries(page);
  let release;
  const blocked = new Promise(resolve => { release = resolve; });
  await page.route("**/underlay/frame/1.nii", async route => {
    await blocked;
    await route.continue().catch(() => {});
  });
  try {
    const started = page.waitForRequest("**/underlay/frame/1.nii");
    await raw.getByRole("button", {name:"Next frame"}).click();
    await started;
    await frame.fill("4");
    await frame.press("Enter");
    await expect(frame).toHaveValue("4");
    await expect(reading).toContainText("Value 80");
  } finally {
    release();
  }
});

test("an unsupported WebGL texture size offers a readable Mosaic fallback", async ({page}) => {
  await page.addInitScript(() => {
    const getParameter = WebGL2RenderingContext.prototype.getParameter;
    WebGL2RenderingContext.prototype.getParameter = function (code) {
      return code === this.MAX_3D_TEXTURE_SIZE ? 8 : getParameter.call(this, code);
    };
  });
  await page.goto("/");
  await page.getByRole("button", {name:"Interactive", exact:true}).click();
  await expect(page.getByRole("alert")).toContainText("3D texture limit");
  await expect(page.getByRole("button", {name:"Export image", exact:true})).toHaveCount(0);
  await page.getByRole("button", {name:"Switch to Mosaic", exact:true}).click();
  await expect(page.locator("#viewer img")).toBeVisible();
  await expect(page.getByRole("button", {name:"Export image", exact:true})).toBeVisible();
});
