const {readFile} = require("node:fs/promises");
const {test, expect} = require("@playwright/test");

const groupURL = "/group?task=Group+QC";
const button = (page, name) => page.getByRole("button", {name, exact: true});
const empty = {status: "Unreviewed", reason: "", notes: "", evidence: null};

test("exact identifier filters distinguish whitespace and inspection-only rows cannot launch reviews", async ({page, request}) => {
  const payload = await (await request.get("/api/group/table?task=Group+QC")).json();
  const column = "Exact identifier";
  payload.fields.push({name:column, kind:"identifier"});
  for (const [index, row] of payload.rows.entries()) row.values[column] = index === 0 ? "Study X" : index === 1 ? "Study X " : String(index);
  payload.rows[1].reviewable = false;
  await page.route("**/api/group/table?*", route => route.fulfill({json:payload}));
  await page.goto(groupURL);
  await page.getByLabel("Group by").selectOption(column);
  await expect(page.locator("#legend")).toContainText("Study X (1)");
  await expect(page.locator("#legend")).toContainText('"Study X " (1)');
  await page.getByText("Build a review queue", {exact:true}).click();
  await page.getByRole("combobox", {name:"Column", exact:true}).selectOption(column);
  await page.locator("#queue-value").fill("Study X ");
  await button(page, "Apply filter").click();
  await expect(page.locator("#queue-summary")).toContainText("1 matching rows · 0 reviewable cases");
  await expect(button(page, "Start all (0)")).toBeDisabled();
  await expect(button(page, "Start unreviewed (0)")).toBeDisabled();
  const download = page.waitForEvent("download");
  await button(page, "Export queue CSV").click();
  const csv = await readFile(await (await download).path(), "utf8");
  expect(csv).toContain('"Inspection only"');
  expect(csv).toContain('"Study X "');
  await page.locator("#queue-value").fill("Study X");
  await button(page, "Apply filter").click();
  await expect(page.locator("#queue-summary")).toContainText("1 matching rows · 1 reviewable cases");
  await expect(button(page, "Start all (1)")).toBeEnabled();
});

test("queue CSV escapes unpaired surrogates in old reviews without changing valid Unicode", async ({page, request}) => {
  const {rows} = await (await request.get("/api/group/table?task=Group+QC")).json();
  const first = rows[0];
  await page.route("**/api/group/queue?*", async route => {
    const response = await route.fetch();
    const payload = await response.json();
    // Old reviews can still contain escaped UTF-16 code units rejected by new saves.
    payload.reviews[first.case_id] = {status:"Flagged", reason:"🧠\udfff", notes:"=旧,\n\"é\"\ud800🧠"};
    await route.fulfill({response, json:payload});
  });
  await page.goto(groupURL);
  await page.getByText("Build a review queue", {exact:true}).click();
  await page.locator("#queue-column").selectOption("subject");
  await page.locator("#queue-value").fill(first.values.subject);
  await button(page, "Apply filter").click();
  const pending = page.waitForEvent("download");
  await button(page, "Export queue CSV").click();
  const csv = await readFile(await (await pending).path(), "utf8");
  expect(csv).toContain('"Flagged","🧠\\udfff","\'=旧,\n""é""\\ud800🧠"');
});

test("a numeric queue limits navigation and exports the selected reviews", async ({page, request}) => {
  await page.setViewportSize({width: 390, height: 760});
  const {rows} = await (await request.get("/api/group/table?task=Group+QC")).json();
  const {reviews} = await (await request.get("/api/workspace")).json();
  const reviewURL = "/api/review/" + rows[2].case_id;
  await request.put(reviewURL, {data: empty});
  try {
    await page.goto(groupURL);
    await page.getByText("Build a review queue", {exact: true}).click();
    await page.getByRole("combobox", {name: "Column", exact: true}).selectOption("displacement");
    await page.getByLabel("Minimum", {exact: true}).fill("0.55");
    await page.getByLabel("Maximum", {exact: true}).fill("0.95");
    await button(page, "Apply filter").click();
    await expect(page.locator("#queue-summary")).toContainText("2 matching rows · 2 linked cases");
    await expect(page.locator("#plot circle[data-row]")).toHaveCount(4);
    await expect(page.locator("#plot circle[data-queue-match]")).toHaveCount(2);
    const fits = await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth);
    expect(fits).toBeTruthy();

    await button(page, "Start all (2)").click();
    await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
    expect(new URL(page.url()).searchParams.get("case")).toBe(rows[1].case_id);
    await expect(button(page, "Previous case")).toBeDisabled();
    await button(page, "Next case").press("ArrowRight");
    await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
    expect(new URL(page.url()).searchParams.get("case")).toBe(rows[2].case_id);
    await expect(button(page, "Next case")).toBeDisabled();
    await page.reload();
    await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");

    await button(page, "Flag").click();
    await page.getByRole("link", {name: "Back to Group QC"}).click();
    await expect(page.locator("#row-select")).toHaveValue("2");
    await expect(page.getByLabel("Minimum", {exact: true})).toHaveValue("0.55");
    await expect(page.getByLabel("Maximum", {exact: true})).toHaveValue("0.95");
    const downloadPromise = page.waitForEvent("download");
    await button(page, "Export queue CSV").click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toBe("voxelqc_review_queue.csv");
    const csv = await readFile(await download.path(), "utf8");
    expect(csv.trimEnd().split("\r\n")).toHaveLength(3);
    expect(csv).toContain(`"${rows[1].case_id}","${reviews[rows[1].case_id]?.status || "Unreviewed"}"`);
    expect(csv).toContain(`"${rows[2].case_id}","Flagged"`);
    expect(csv).not.toContain(rows[0].case_id);
  } finally {
    await request.put(reviewURL, {data: reviews[rows[2].case_id] || empty});
  }
});

test("a categorical queue preserves case identity and reports a stale tab queue", async ({page, request}) => {
  const {rows} = await (await request.get("/api/group/table?task=Group+QC")).json();
  // Mixed-task queues use the named participant fixture. Here the source table
  // links only Motion QC scans, including the second matching row.
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const payload = await response.json();
    payload.rows[2].case_id = null;
    await route.fulfill({response, json: payload});
  });
  await page.goto(groupURL);
  await page.getByText("Build a review queue", {exact: true}).click();
  const column = page.getByRole("combobox", {name: "Column", exact: true});
  await column.selectOption("displacement");
  await page.getByLabel("Minimum", {exact: true}).fill("1");
  await page.getByLabel("Maximum", {exact: true}).fill("-1");
  await button(page, "Apply filter").click();
  await expect(page.locator("#queue-message")).toContainText("Enter a valid minimum");
  await expect(button(page, "Start all (0)")).toBeDisabled();

  await column.selectOption("subject");
  await page.getByLabel("Value", {exact: true}).fill("001");
  await button(page, "Apply filter").click();
  await expect(page.locator("#queue-summary")).toContainText("3 matching rows · 2 linked cases");
  await button(page, "Start all (2)").click();
  await expect(page.getByLabel("QC task", {exact: true})).toHaveValue("Motion QC");
  await button(page, "Next case").click();
  await expect(page.getByLabel("QC task", {exact: true})).toHaveValue("Motion QC");
  await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
  expect(new URL(page.url()).searchParams.get("case")).toBe(rows[1].case_id);
  await expect(button(page, "Next case")).toBeDisabled();
  await page.evaluate(() => sessionStorage.removeItem("voxelqc.reviewQueue"));
  await page.reload();
  await expect(page.locator("#queue-notice")).toContainText("This review queue is unavailable");
  await expect(page.getByLabel("QC task", {exact: true})).toHaveValue("Motion QC");
  expect(new URL(page.url()).searchParams.get("case")).toBe(rows[1].case_id);
  await page.getByRole("link", {name: "Back to Group QC"}).click();
  await expect(page.getByLabel("Value", {exact: true})).toHaveValue("001");
  await expect(page.locator("#row-select")).toHaveValue("1");
  await button(page, "Clear").click();
  await expect(page.locator("#queue-summary")).toHaveText("Choose a column to select runs for review.");
  await expect(page.locator("#plot")).not.toHaveAttribute("data-queue-filtered", "");
});

test("a multiline exact-value choice opens its own case and exports the original value", async ({page, request}) => {
  const {rows} = await (await request.get("/api/group/table?task=Group+QC")).json();
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const payload = await response.json();
    payload.fields.push({name:"notes", kind:"category"});
    payload.rows[0].values.notes = "Motion\nReview";
    payload.rows[1].values.notes = "Motion Review";
    await route.fulfill({response, json:payload});
  });
  await page.goto(groupURL);
  await page.getByText("Build a review queue", {exact:true}).click();
  await page.getByRole("combobox", {name:"Column", exact:true}).selectOption("notes");
  await expect(page.locator("#queue-values option")).toHaveCount(2);
  await expect(page.locator("#queue-values option").first()).toHaveAttribute("value", "Motion Review");
  await expect(page.locator("#queue-values option").last()).toHaveAttribute("value", "Motion\\nReview");
  await page.getByLabel("Value", {exact:true}).fill("Motion\\nReview");
  await button(page, "Apply filter").click();
  await expect(page.locator("#queue-summary")).toContainText("1 matching rows · 1 linked cases");
  const pending = page.waitForEvent("download");
  await button(page, "Export queue CSV").click();
  const file = await pending;
  const csv = await readFile(await file.path(), "utf8");
  expect(csv).toContain('"Motion\nReview"');
  expect(csv).not.toContain('"Motion Review"');
  await button(page, "Start all (1)").click();
  await expect(page.locator("#position")).toHaveText("1 of 1 in review queue");
  expect(new URL(page.url()).searchParams.get("case")).toBe(rows[0].case_id);
});


test("returning from a queue reveals its active row within the heatmap", async ({page}) => {
  await page.setViewportSize({width:390, height:844});
  await page.route("**/static/group.css", async route => {
    const response = await route.fetch();
    const style = await response.text();
    await route.fulfill({response, body:style + "\n#heat-scroll { max-height: 110px; }"});
  });
  await page.goto(groupURL + "&mode=heatmap");
  await page.getByText("Build a review queue", {exact:true}).click();
  await page.getByRole("combobox", {name:"Column", exact:true}).selectOption("displacement");
  await page.getByLabel("Minimum", {exact:true}).fill("0.8");
  await button(page, "Apply filter").click();
  await button(page, "Start all (2)").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");

  const url = new URL(page.url());
  const back = new URL(url.searchParams.get("from_group"), url);
  // Simulate returning with an offset recorded before a scroll or window resize.
  back.searchParams.set("top", "0");
  await page.goto(back.href);
  const selected = page.locator('#heat-table tr[aria-current="true"]');
  await expect(selected).toHaveAttribute("data-row", "2");
  await expect.poll(() => selected.evaluate(row => {
    const scroll = row.closest("#heat-scroll");
    const bounds = scroll.getBoundingClientRect();
    const target = row.getBoundingClientRect();
    return scroll.scrollTop > 0 && target.bottom <= bounds.bottom + 1;
  })).toBe(true);
});


test("returning after a pending write uses the latest case in the queue", async ({page, request}) => {
  const {rows} = await (await request.get("/api/group/table?task=Group+QC")).json();
  const reviewURL = "/api/review/" + rows[1].case_id;
  const {reviews} = await (await request.get("/api/workspace")).json();
  const pending = Promise.withResolvers();
  const release = Promise.withResolvers();
  try {
    await request.put(reviewURL, {data:empty});
    await page.route("**" + reviewURL, async route => {
      pending.resolve();
      await release.promise;
      await route.continue();
    }, {times:1});
    await page.goto(groupURL);
    await page.getByText("Build a review queue", {exact:true}).click();
    await page.getByRole("combobox", {name:"Column", exact:true}).selectOption("displacement");
    await page.getByLabel("Minimum", {exact:true}).fill("0.55");
    await page.getByLabel("Maximum", {exact:true}).fill("0.95");
    await button(page, "Apply filter").click();
    await button(page, "Start all (2)").click();
    await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");

    await button(page, "Flag").click();
    await pending.promise;
    await page.getByRole("link", {name:"Back to Group QC"}).click();
    await expect(page.locator("#group-navigation-status")).toContainText("Saving reviews");
    await button(page, "Next case").click();
    await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
    release.resolve();
    await expect(page.locator("#row-select")).toHaveValue("2");
  } finally {
    release.resolve();
    await request.put(reviewURL, {data:reviews[rows[1].case_id] || empty});
  }
});
