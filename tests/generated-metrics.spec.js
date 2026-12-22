const {test, expect} = require("@playwright/test");
const {copyFileSync} = require("node:fs");
const {join} = require("node:path");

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

  // Replace one measured scan while the viewer and the chart are open.
  const chart = await page.context().newPage();
  const name = "Measure series · Generated QC metrics";
  await chart.goto("/group?" + new URLSearchParams({task:name}));
  await expect(chart.locator("#explorer")).toBeVisible();
  await page.locator("#sort").selectOption("Temporal / mean_tsnr");
  await page.getByRole("button", {name:"Previous case"}).click();
  await expect(page.locator("#identity")).toHaveText("001");
  const workspace = await (await request.get("/api/workspace")).json();
  copyFileSync(join(workspace.dataset_root, "series/002-named-processed.nii.gz"),
    join(workspace.dataset_root, "metrics-series/002-raw.nii.gz"));
  await page.getByRole("button", {name:"Next case"}).click();
  await expect(page.locator("#identity")).toHaveText("002");
  await expect(page.locator("#metadata")).toContainText("Generated QC metrics are outdated");
  await expect(page.locator("#metadata")).not.toContainText("Temporal / mean_tsnr");
  await expect(page.locator("#sort")).toHaveValue("");
  if (await chart.locator("#explorer").isVisible()) {
    await chart.locator("#row-select").selectOption("1");
    await chart.locator("#open-case").click();
  }
  await expect(chart.locator("#generated-status")).toContainText("The inputs changed");
  await expect(chart.locator("#explorer")).toBeHidden();
  await chart.getByRole("button", {name:"Compute metrics", exact:true}).click();
  await expect(chart.locator("#explorer")).toBeVisible();
  const updated = await (await request.get("/api/group/table?" + new URLSearchParams({task:name}))).json();
  expect(updated.table_revision).not.toBe(table.table_revision);
  await page.getByRole("button", {name:"Previous case"}).click();
  await expect(page.locator("#metadata")).toContainText("Temporal / mean_tsnr");
  await page.getByRole("button", {name:"Next case"}).click();
  await expect(page.locator("#metadata")).toContainText("Temporal / mean_tsnr");

  // A new table can also arrive while the previously measured image stays on screen.
  await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeEnabled();
  copyFileSync(join(workspace.dataset_root, "series/002-raw.nii.gz"),
    join(workspace.dataset_root, "metrics-series/002-raw.nii.gz"));
  await chart.locator("#generate-metrics").click();
  await expect.poll(async () => {
    const latest = await (await request.get("/api/group/table?" + new URLSearchParams({task:name}))).json();
    return latest.generated.state === "ready" && latest.table_revision !== updated.table_revision;
  }).toBe(true);
  await expect(chart.locator("#generated-status")).toContainText("Metrics available · 2 cases");
  await expect(chart.locator("#explorer")).toBeVisible();
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.locator("#metadata")).toContainText("The displayed scan changed on disk");
  await expect(page.locator("#metadata")).not.toContainText("Temporal / mean_tsnr");
  await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeDisabled();
  await expect(page.getByRole("button", {name:"Flag", exact:true})).toBeDisabled();
  await page.getByRole("button", {name:"Reload scan", exact:true}).click();
  await expect(page.locator("#metadata")).toContainText("Temporal / mean_tsnr");
  await expect(page.locator("#metadata")).not.toContainText("The displayed scan changed on disk");
  await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeEnabled();
  await chart.close();
});
