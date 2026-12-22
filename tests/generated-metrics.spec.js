const {test, expect} = require("@playwright/test");

test("compute a cohort from MRI images, export measurements and return to the exact scan", async ({page, request}) => {
  await page.goto("/");
  await page.locator("#task").selectOption("Measure series");
  await expect(page.locator("#identity")).toHaveText("001");
  await expect(page.getByRole("button", {name:"Flag", exact:true})).toBeEnabled();
  const started = Promise.withResolvers();
  await page.route("**/api/review/*", route => {
    if (route.request().method() === "PUT") started.resolve(route);
    else return route.continue();
  });
  await page.getByRole("button", {name:"Flag", exact:true}).click();
  const pending = await started.promise;
  const link = page.getByRole("link", {name:"Generated QC metrics"});
  await link.click();
  await expect(page.locator("#group-navigation-status")).toHaveText("Saving reviews before opening Group QC…");
  await pending.continue();
  const button = page.getByRole("button", {name:"Compute metrics", exact:true});
  await expect(button).toBeVisible();
  await expect(page.locator("#explorer")).toBeHidden();
  await button.click();
  await expect(page.locator("#generated-status")).toContainText("Metrics available · 2 cases");
  await expect(page.locator("#explorer")).toBeVisible();
  await page.locator("#x-field").selectOption("Temporal / mean_tsnr");
  await expect(page.locator("#chart-title")).toContainText("mean_tsnr");
  const download = page.getByRole("link", {name:"Export metrics CSV"});
  const csv = await request.get(await download.getAttribute("href"));
  expect(csv.ok()).toBe(true);
  expect(await csv.text()).toContain("Temporal / mean_dvars");
  const table = await (await request.get("/api/group/table?" + new URLSearchParams({
    task:"Measure series · Generated QC metrics"
  }))).json();
  expect(table.rows.map(row => row.values.subject)).toEqual(["001","002"]);
  await page.locator("#row-select").selectOption("1");
  await page.locator("#open-case").click();
  await expect(page.locator("#identity")).toHaveText("002");
  await expect(page.locator("#metadata")).toContainText("Temporal / mean_tsnr");
});
