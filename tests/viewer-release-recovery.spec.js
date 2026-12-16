const {test, expect} = require("@playwright/test");

const button = (page, name) => page.getByRole("button", {name, exact:true});
const choose = (page, name) => page.locator("#task").selectOption(name);

test("the explicitly selected MRI mode carries across tasks and a figure-only visit", async ({page}) => {
  await page.goto("/");
  await button(page, "Interactive").click();
  await expect(page.locator("#viewer canvas")).toBeVisible();
  await choose(page, "Group figure");
  await expect(page.locator("#viewer img")).toBeVisible();
  await choose(page, "Statistical map");
  await expect(button(page, "Interactive")).toHaveAttribute("aria-pressed", "true");
  await button(page, "Next case").click();
  await expect(page.locator("#viewer canvas")).toBeVisible();
  await button(page, "Mosaic").click();
  await choose(page, "Binary mask overlay");
  await expect(page.locator("#viewer img")).toBeVisible();
  await expect(button(page, "Mosaic")).toHaveAttribute("aria-pressed", "true");
  await button(page, "Reset view").click();
  await expect(button(page, "Interactive")).toHaveAttribute("aria-pressed", "true");
});

test("legacy Combined and Side by side panes can recover a lost WebGL context", async ({page}) => {
  await page.goto("/");
  await choose(page, "Statistical map");
  await button(page, "Interactive").click();
  const lose = canvas => canvas.evaluate(element => element.getContext("webgl2").getExtension("WEBGL_lose_context").loseContext());
  const viewer = page.locator("#viewer");
  const ready = button(page, "Export image");
  await expect(ready).toBeVisible();
  await lose(viewer.locator("canvas"));
  await expect(viewer.locator(".location")).toHaveCount(0);
  await button(page, "Retry Combined").click();
  await expect(viewer.locator(".location")).toContainText("RAS");
  await expect(ready).toBeVisible();

  await button(page, "Side by side").click();
  await expect(ready).toBeVisible();
  const healthy = viewer.locator('figure[data-role="overlay"] canvas');
  const other = viewer.locator('figure[data-role="underlay"] canvas');
  await healthy.evaluate(element => element.dataset.healthy = "original");
  await lose(other);
  await button(page, "Retry T1 anatomy").click();
  await expect(other).toBeVisible();
  await expect(healthy).toHaveAttribute("data-healthy", "original");
  await expect(ready).toBeVisible();
});

test("a mismatched legacy mask leaves Combined readable in both modes", async ({page}) => {
  await page.route("**/api/geometry/*", async route => {
    const response = await route.fetch();
    const data = await response.json();
    if (data.combined && data.headers.mask) data.mask = data.overlay_mask = false;
    await route.fulfill({response, json:data});
  });
  await page.goto("/");
  await choose(page, "Statistical map");
  const notice = page.locator("#view-notice");
  await expect(notice).toContainText("Showing Combined without the mask");
  await expect(page.locator("#viewer img")).toBeVisible();
  await button(page, "Interactive").click();
  await expect(notice).toContainText("Showing Combined without the mask");
  await expect(page.locator("#viewer .location")).toContainText("RAS");
});

test("retrying a saved view clears its temporary failure message", async ({page, request}) => {
  const model = await (await request.get("/api/workspace")).json();
  const [scan] = model.tasks.find(task => task.name === "Statistical map").cases;
  await request.put(`/api/review/${scan.id}`, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
  await page.goto(`/?case=${scan.id}`);
  await button(page, "Interactive").click();
  await expect(button(page, "Export image")).toBeVisible();
  const saved = page.waitForResponse(response => response.request().method() === "PUT" &&
    response.url().endsWith(`/api/review/${scan.id}`));
  await button(page, "Flag").click();
  expect((await saved).ok()).toBe(true);

  await page.reload();
  await expect(page.locator("#viewer img")).toBeVisible();
  const open = button(page, "Open saved view");
  if (!await open.isVisible()) await page.getByText("Flag details (optional)", {exact:true}).click();
  await page.route("**/api/assets/*/anat.nii.gz", route => route.fulfill({status:503}), {times:1});
  await open.click();
  await expect(page.getByText("Could not display the saved view.", {exact:true})).toBeVisible();
  await button(page, "Retry Combined").click();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
  await expect(page.locator("#viewer .location")).toContainText("RAS");
});

test("an oversized canvas export gives a recovery option", async ({page}) => {
  await page.goto("/");
  await choose(page, "Statistical map");
  await button(page, "Side by side").click();
  await expect(page.locator("#viewer img")).toHaveCount(2);
  await page.evaluate(() => { HTMLCanvasElement.prototype.toBlob = callback => callback(null); });
  await button(page, "Export image").click();
  await expect(page.getByText(/combined image exceeds .*export limits/i)).toContainText("export it separately");
});

test("named 4D series retain pending manual frames when the active graph changes", async ({page}) => {
  await page.goto("/");
  await choose(page, "Named layers");
  await button(page, "Interactive").click();
  await button(page, "View separately").click();
  await button(page, "Compare signals").click();
  const raw = page.getByRole("slider", {name:"Raw series voxel signal frame", exact:true});
  const processed = page.getByRole("slider", {name:"Processed series voxel signal frame", exact:true});
  await expect(raw).toHaveAttribute("aria-valuenow", "1");
  await expect(processed).toHaveAttribute("aria-valuenow", "1");
  const pendingFrame = "**/api/volume/*/image/raw/frame/1.nii";
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await page.route(pendingFrame, async route => {
    await gate;
    await route.continue();
  });
  try {
    const arrival = page.waitForRequest(pendingFrame);
    await raw.press("ArrowRight");
    await arrival;
    await raw.press("ArrowRight");
    await raw.press("ArrowRight");
    await processed.press("ArrowRight");
    await processed.press("ArrowRight");
    await expect(processed).toHaveAttribute("aria-valuenow", "3");
  } finally {
    release();
  }
  await expect(raw).toHaveAttribute("aria-valuenow", "4");
});
