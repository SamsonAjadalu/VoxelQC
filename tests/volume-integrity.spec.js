const {test, expect} = require("@playwright/test");
const {openViewer} = require("./viewer-controls.cjs");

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

test("a changed source revision blocks further reviews until the case is reloaded", async ({page}) => {
  const {reading, raw, frame} = await rawSeries(page);
  await page.route("**/underlay/frame/1.nii", route => {
    expect(route.request().headers()["x-voxelqc-review-revision"]).toMatch(/^[a-f0-9]{64}$/);
    return route.fulfill({status:409, json:{error:"The scan inputs changed. Reload this case to review the current images."}});
  }, {times:1});
  await raw.getByRole("button", {name:"Next frame"}).click();
  await expect(raw.getByRole("alert")).toContainText("The scan inputs changed");
  await expect(frame).toHaveValue("1");
  await expect(reading).toContainText("Value 20");
  await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeDisabled();
  await page.getByRole("button", {name:"Reload case", exact:true}).click();
  await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeEnabled();
  await raw.getByRole("button", {name:"Next frame"}).click();
  await expect(reading).toContainText("Value 40");
});

test("stored intensity scaling preserves the same Interactive pixels as physical values", async ({page, request}) => {
  const model = await (await request.get("/api/workspace")).json();
  const [first, second] = model.tasks.find(task => task.name === "Scaled intensity").cases;
  await page.goto("/?case=" + first.id);
  const canvas = page.locator("#viewer canvas");
  const reading = page.locator("#viewer .location");
  await expect(reading).toContainText("Value 13");
  await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeEnabled();
  const scaled = await canvas.screenshot();
  await page.getByRole("button", {name:"Next case", exact:true}).click();
  await expect(page.locator("#identity")).toHaveText(second.key[0]);
  await expect(reading).toContainText("Value 13");
  await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeEnabled();
  expect((await canvas.screenshot()).equals(scaled)).toBe(true);
});

test("automatic contrast ignores physical zero padding across storage encodings", async ({page, request}) => {
  const model = await (await request.get("/api/workspace")).json();
  const cases = model.tasks.find(task => task.name === "Automatic intensity").cases;
  await page.goto("/?case=" + cases[0].id);
  const canvas = page.locator("#viewer canvas");
  const reading = page.locator("#viewer .location");
  await expect(reading).toContainText("Value 44");
  await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeEnabled();
  const original = await canvas.screenshot();
  for (const next of cases.slice(1)) {
    await page.getByRole("button", {name:"Next case", exact:true}).click();
    await expect(page.locator("#identity")).toHaveText(next.key[0]);
    await expect(reading).toContainText("Value 44");
    await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeEnabled();
    expect((await canvas.screenshot()).equals(original)).toBe(true);
  }
});

test("an explicit one-sided intensity window records the effective limits", async ({page, request}) => {
  const model = await (await request.get("/api/workspace")).json();
  const cases = model.tasks.find(task => task.name === "Automatic intensity").cases;
  const button = name => page.getByRole("button", {name, exact:true});
  for (const [index, low, high, expected] of [[0, "100", "", {low:100, high:101}], [1, "", "5", {low:4, high:5}]]) {
    const id = cases[index].id;
    const url = `/api/review/${id}`;
    try {
      await request.put(url, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
      await page.goto("/?case=" + id);
      await expect(button("Pass")).toBeEnabled();
      await openViewer(page);
      await page.getByRole("spinbutton", {name:"Darkest", exact:true}).fill(low);
      await page.getByRole("spinbutton", {name:"Brightest", exact:true}).fill(high);
      await button("Apply settings").click();
      await expect(button("Apply settings")).toBeEnabled();
      await expect(button("Pass")).toBeEnabled();
      await button("Flag").click();
      await expect.poll(async () => {
        const data = await (await request.get(url + "/context")).json();
        return data.record?.evidence?.layers?.settings?.scan;
      }).toMatchObject(expected);
    } finally {
      await request.put(url, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
    }
  }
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
