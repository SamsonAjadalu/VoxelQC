const {test:base, expect} = require("@playwright/test");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {copyFile, mkdtemp, readFile, rm} = require("node:fs/promises");
const {tmpdir} = require("node:os");
const {join} = require("node:path");

const test = base.extend({
  workspace:async ({}, use) => {
    const directory = await mkdtemp(join(tmpdir(), "voxelqc-metadata-"));
    const server = spawn(".venv/bin/python", ["tests/serve_named_metadata.py", directory],
      {stdio:["ignore", "ignore", "pipe"]});
    try {
      const origin = await new Promise((resolve, reject) => {
        let log = "";
        server.once("error", reject);
        server.once("exit", () => reject(new Error(log)));
        server.stderr.on("data", chunk => {
          log += chunk;
          const match = log.match(/Running on (http:\/\/127\.0\.0\.1:\d+)/);
          if (match) resolve(match[1]);
        });
      });
      const table = task => origin + "/group?" + new URLSearchParams({task});
      await use({origin, directory, table});
    } finally {
      if (server.pid && server.exitCode === null && server.signalCode === null) {
        const closed = once(server, "exit");
        server.kill();
        await closed;
      }
      await rm(directory, {recursive:true, force:true});
    }
  },
});

const button = (page, name) => page.getByRole("button", {name, exact:true});
const task = (page, name) => page.locator("#queue-choices").getByRole("checkbox", {name, exact:true});
const chart = (page, mode) => page.locator(`#chart-modes [data-mode="${mode}"]`);
const headers = page => page.locator("#data-table th");
const back = page => page.getByRole("link", {name:"Back to Group QC"});

async function compute(page) {
  await page.locator("#generate-metrics").click();
  await expect(page.locator("#generated-status")).toContainText("Metrics available");
  await expect(page.locator("#explorer")).toBeVisible();
}

async function showOnly(page, field) {
  await page.locator("#column-control summary").click();
  await button(page, "Hide all").click();
  await page.locator(`#column-list input[value="${field}"]`).check();
  await page.locator("#column-control summary").click();
}

async function download(page, id) {
  const pending = page.waitForEvent("download");
  await page.locator(id).click();
  return readFile(await (await pending).path(), "utf8");
}

test("visit measurements stay separate, while motion and tSNR share one run table", async ({page, workspace}) => {
  const input = join(workspace.directory, "functional.tsv");
  const original = await readFile(input, "utf8");
  const config = await readFile(join(workspace.directory, "workspace.yaml"), "utf8");
  await page.goto(workspace.table("Anatomical QC"));
  const tables = page.locator("#table-select");
  await expect(tables.locator("option")).toHaveCount(4);
  expect((await tables.locator("option").allTextContents()).sort()).toEqual(
    ["Anatomical QC", "Anatomy", "Functional QC", "Participants"]);
  await expect(page.locator("#table-size")).toContainText("3 visits · 2 participants");
  await expect(page.locator("#plot .point")).toHaveCount(3);
  await page.locator("#row-select").selectOption("2");
  await expect(page.locator("#case-links a")).toHaveCount(2);
  await tables.selectOption("Anatomy");
  await compute(page);
  await expect(page.locator("#table-size")).toContainText("4 scans · 2 participants");
  await expect(headers(page)).toContainText(["Expert rating (visit)"]);
  await expect(page.locator("#data-table tbody td").filter({hasText:/^010$/})).toHaveCount(2);
  const rating = (await headers(page).allTextContents()).indexOf("Expert rating (visit)");
  await expect(page.locator(`#data-table tbody td:nth-child(${rating+1})`)).toHaveText(["2","3","4","4"]);
  await showOnly(page, "Brain mask / volume");
  await expect(headers(page)).toHaveText(["Queue", "Row", /Brain mask \/ volume/]);

  await tables.selectOption("Functional QC");
  await expect(page.locator("#table-size")).toContainText("7 runs · 3 participants");
  await expect(page.locator("#match-summary")).toContainText("4 of 7 rows matched · 1 unused · 2 duplicate");
  await expect(page.locator("#x-field")).toHaveValue("mean_fd");
  await expect(page.locator("#open-case")).toBeVisible();
  await expect(page.locator("#open-case")).not.toHaveAttribute("href", /metric_revision/);
  await compute(page);
  await chart(page, "scatter").click();
  await page.locator("#x-field").selectOption("mean_fd");
  await page.locator("#y-field").selectOption("Temporal / mean_tsnr");
  await page.locator("#group-field").selectOption("site");
  await expect(page.locator("#plot .point")).toHaveCount(4);
  await page.locator("#metric-help summary").click();
  await expect(page.locator("#metric-definitions")).toContainText("Mean motion (mm) · Functional QC");
  await expect(page.locator("#metric-definitions")).toContainText("Temporal / mean_tsnr · Generated");
  await showOnly(page, "Temporal / mean_tsnr");
  const columns = ["Queue", "Row", "Match", "Temporal / mean_tsnr"];
  await expect(headers(page)).toHaveText(columns);
  await expect(page.locator("#plot .point")).toHaveCount(4);
  const csv = await download(page, "#table-export");
  expect(csv).toContain('"mean_fd"');
  expect(csv).toContain('"Temporal / mean_tsnr"');
  expect(csv).toContain('"Scan missing"');
  expect(csv).toContain('"No CSV match"');
  await compute(page);
  await expect(headers(page)).toHaveText(columns);
  await expect(page.locator("#x-field")).toHaveValue("mean_fd");

  await page.locator("#row-select").selectOption("4");
  await expect(page.locator("#link-status")).toContainText("Scan missing");
  await expect(page.locator("#open-case")).toBeHidden();
  await page.locator("#row-select").selectOption("5");
  await expect(page.locator("#link-status")).toContainText("Conflicting CSV values and scan links are withheld");
  await expect(page.locator("#open-case")).toBeHidden();
  await expect(page.locator("#row-values")).toContainText("Mean motion (mm) = —");
  await expect(page.locator("#row-values")).toContainText(/Temporal \/ mean_tsnr = [0-9]/);
  await page.locator("#row-select").selectOption("6");
  await expect(page.locator("#link-status")).toContainText("No CSV match");
  await page.locator("#open-case").click();
  await expect(page.locator("#identity")).toHaveText("010 / 01 / 01");

  const reopened = await page.context().newPage();
  await page.close();
  await reopened.goto(workspace.table("Functional QC"));
  await expect(headers(reopened)).toHaveText(columns);
  await expect(chart(reopened, "scatter")).toHaveAttribute("aria-pressed", "true");
  await expect(reopened.locator("#x-field")).toHaveValue("mean_fd");
  await expect(reopened.locator("#y-field")).toHaveValue("Temporal / mean_tsnr");
  await expect(reopened.locator("#group-field")).toHaveValue("site");
  await reopened.locator("#table-select").selectOption("Anatomy");
  await expect(headers(reopened)).toHaveText(["Queue", "Row", /Brain mask \/ volume/]);
  await expect(reopened.locator("#group-field")).toHaveValue("");
  await reopened.close();
  expect(await readFile(input, "utf8")).toBe(original);
  expect(await readFile(join(workspace.directory, "workspace.yaml"), "utf8")).toBe(config);
});

test("participant links and review decisions follow the exact task and scan across queue resumes", async ({page, workspace}) => {
  const manifest = async () => (await page.request.get(workspace.origin + "/api/workspace")).json();
  const {tasks} = await manifest();
  const ids = name => tasks.find(item => item.name === name).cases.filter(c => c.key[0] === "001").map(c => c.id);
  const anatomy = ids("Anatomy"), functional = ids("Functional");
  await page.goto(workspace.table("Participants"));
  await expect(page.locator("#table-size")).toContainText("4 participants");
  await expect(page.locator("#open-case")).toBeHidden();
  const links = page.locator("#case-links");
  await expect(links.locator("h3")).toHaveText(["Anatomy", "Functional"]);
  await expect(links.locator("a")).toHaveCount(6);
  const last = links.getByRole("link", {name:"Functional · 001 · Visit 02 · Run 02"});
  await last.click();
  await expect(page.locator("#identity")).toHaveText("001 / 02 / 02");
  await expect(page.locator("#task")).toHaveValue("Functional");
  await button(page, "Pass").click();
  await back(page).click();
  await expect(last).toBeFocused();
  await page.locator("#review-queue summary").first().click();
  await page.locator("#queue-column").selectOption("participant_id");
  await page.locator("#queue-value").fill("001");
  await button(page, "Apply filter").click();
  await expect(page.locator("#queue-open")).toBeDisabled();
  await expect(task(page, "Anatomy (2)")).not.toBeChecked();
  await task(page, "Functional (4)").check();
  await expect(page.locator("#queue-preview")).toContainText("4 unique scans · 3 unreviewed · 1 passed");
  const selected = await download(page, "#queue-export");
  for (const id of functional) expect(selected).toContain(id);
  for (const id of anatomy) expect(selected).not.toContain(id);
  await page.locator("#queue-open").click();
  await expect(page.locator("#position")).toHaveText("1 of 4 in review queue");
  await expect(page.locator("#task")).toHaveValue("Functional");
  await back(page).click();
  await expect(task(page, "Functional (4)")).toBeChecked();
  await button(page, "Select all").click();
  await expect(page.locator("#queue-preview")).toContainText("6 unique scans");
  await page.locator("#queue-scans summary").click();
  await expect(page.locator("#queue-list li")).toHaveCount(6);
  await page.locator("#queue-open").click();
  await expect(page.locator("#position")).toHaveText("1 of 6 in review queue");
  await expect(page.locator("#task")).toHaveValue("Anatomy");
  for (const name of ["Anatomy", "Functional"])
    await expect(button(page, name + " · 001 / 01 / 01")).toBeVisible();
  await button(page, "Flag").click();
  await button(page, "Next case").click();
  await button(page, "Next case").click();
  await expect(page.locator("#position")).toHaveText("3 of 6 in review queue");
  await expect(page.locator("#task")).toHaveValue("Functional");
  await page.reload();
  await expect(page.locator("#position")).toHaveText("3 of 6 in review queue");
  await back(page).click();
  await expect(page.locator("#queue-preview")).toContainText("1 flagged");
  await button(page, "Resume review queue").click();
  await expect(page.locator("#position")).toHaveText("3 of 6 in review queue");
  expect(new URL(page.url()).searchParams.get("case")).toBe(functional[0]);
  const {reviews} = await manifest();
  expect(reviews[anatomy[0]].status).toBe("Flagged");
  expect(reviews[functional[3]].status).toBe("Passed");
  expect(reviews[functional[0]]).toBeUndefined();
  await page.evaluate(() => sessionStorage.removeItem("voxelqc.reviewQueue"));
  await page.reload();
  await expect(page.locator("#queue-notice")).toContainText("This review queue is unavailable");
  await expect(page.locator("#task")).toHaveValue("Functional");
  expect(new URL(page.url()).searchParams.get("case")).toBe(functional[0]);
  await back(page).click();
  await expect(page.locator("#row-select")).toHaveValue("0");
  await expect(page.locator("#queue-value")).toHaveValue("001");
  await expect(page.locator("#queue-resume")).toBeHidden();
});

test("an open queue blocks an in-place replacement on Next and keeps the other scans usable", async ({page, workspace}) => {
  await page.goto(workspace.table("Participants"));
  await page.getByRole("checkbox", {name:"Select row 1 for review"}).check();
  await page.locator("#queue-selection").click();
  await button(page, "Select all").click();
  await page.locator("#queue-open").click();
  await expect(button(page, "Pass")).toBeEnabled();
  const folder = join(workspace.directory, "001/02/anat/01");
  await copyFile(join(folder, "mask.nii.gz"), join(folder, "t1.nii.gz"));
  await button(page, "Next case").click();
  await expect(page.locator("#viewer")).toContainText("The queued scan or table changed");
  await expect(page.locator("#viewer img, #viewer canvas")).toHaveCount(0);
  await expect(button(page, "Pass")).toBeDisabled();
  await expect(button(page, "Flag")).toBeDisabled();
  await button(page, "Next case").click();
  await expect(page.locator("#task")).toHaveValue("Functional");
  await expect(button(page, "Pass")).toBeEnabled();
  await button(page, "Pass").click();
  await back(page).click();
  await expect(page.locator("#queue-message")).toContainText("selection is unavailable");
  await expect(page.locator("#queue-resume")).toBeHidden();
});

test("a saved queue never substitutes a remaining task when a selected task disappears", async ({page, workspace}) => {
  await page.goto(workspace.table("Participants"));
  await page.locator("#review-queue summary").first().click();
  await page.locator("#queue-column").selectOption("participant_id");
  await page.locator("#queue-value").fill("001");
  await button(page, "Apply filter").click();
  await task(page, "Functional (4)").check();
  await expect(page.locator("#queue-open")).toBeEnabled();
  await expect(page).toHaveURL(/queue_for=Functional/);
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const data = await response.json();
    data.rows[0].cases = data.rows[0].cases.filter(c => c.task === "Anatomy");
    await route.fulfill({response, json:data});
  });
  await page.reload();
  await expect(page.locator("#queue-message")).toContainText("A selected task no longer matches");
  await expect(page.locator("#queue-open")).toBeDisabled();
  await expect(page.locator("#queue-export")).toBeDisabled();
  await button(page, "Apply filter").click();
  await expect(page.locator("#queue-preview")).toContainText("2 unique scans");
  await expect(page.locator("#queue-open")).toBeEnabled();
  await expect(page).toHaveURL(/queue_for=Anatomy/);
  // Editing the same selection by hand must not auto-switch the task either.
  await page.locator("#queue-clear").click();
  const pick = n => page.getByRole("checkbox", {name:`Select row ${n} for review`});
  await pick(1).check();
  await pick(2).check();
  await task(page, "Functional (1)").check();
  await pick(2).uncheck();
  await expect(task(page, "Anatomy (2)")).not.toBeChecked();
  await expect(page.locator("#queue-open")).toBeDisabled();
  await page.reload();
  await expect(page.locator("#queue-open")).toBeDisabled();
  await pick(3).check();
  await expect(page.locator("#queue-open")).toBeDisabled();
  await task(page, "Anatomy (2)").check();
  await expect(page.locator("#queue-open")).toBeEnabled();
});

test("a saved scatter axis cannot hide the only distribution metric", async ({page, workspace}) => {
  await page.goto(workspace.table("Participants"));
  await expect(page.locator("#x-field")).toHaveValue("age");
  await chart(page, "scatter").click();
  await page.locator("#y-field").selectOption("age");
  await chart(page, "distribution").click();
  await page.locator("#table-select").selectOption("Anatomical QC");
  await expect(page.locator("#table-size")).toContainText("3 visits");
  await page.locator("#table-select").selectOption("Participants");
  await expect(page.locator("#x-field")).toHaveValue("age");
  await expect(page.locator("#plot .point")).toHaveCount(3);
});

test("opening a closed preview checks decisions saved in another tab", async ({page, workspace}) => {
  await page.goto(workspace.table("Anatomical QC"));
  await page.getByRole("checkbox", {name:"Select row 1 for review"}).check();
  await expect(page.locator("#queue-preview")).toContainText("1 unreviewed");
  const reviewer = await page.context().newPage();
  await reviewer.goto(await page.locator("#open-case").evaluate(link => link.href));
  const saved = reviewer.waitForResponse(r => r.request().method() === "PUT" && r.url().includes("/api/review/"));
  await button(reviewer, "Pass").click();
  expect((await saved).ok()).toBeTruthy();
  await reviewer.close();
  let resume;
  const waiting = new Promise(resolve => { resume = resolve; });
  await page.route("**/api/group/queue?*reviews=1", async route => {
    await waiting;
    await route.continue();
  });
  await page.locator("#queue-selection").click();
  await expect(page.locator("#queue-preview")).toContainText("Checking saved decisions");
  await expect(page.locator("#queue-export")).toBeDisabled();
  resume();
  await expect(page.locator("#queue-preview")).toContainText("1 passed");
  await expect(page.locator("#queue-export")).toBeEnabled();
});

test("manual chart picks preserve selection order, and a hidden motion filter queues only matching runs", async ({page, workspace}) => {
  await page.goto(workspace.table("Functional QC"));
  await compute(page);
  await chart(page, "scatter").click();
  await page.locator("#x-field").selectOption("mean_fd");
  await page.locator("#y-field").selectOption("Temporal / mean_tsnr");
  await button(page, "Select rows").click();
  for (const i of [3,1]) await page.locator(`#plot circle[data-row="${i}"]`).click();
  await expect(page.locator("#plot [data-queue-match]")).toHaveCount(2);
  await page.locator("#queue-selection").click();
  await page.locator("#queue-open").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
  await expect(page.locator("#identity")).toHaveText("001 / 02 / 02");
  await button(page, "Next case").click();
  await expect(page.locator("#identity")).toHaveText("001 / 01 / 02");
  await back(page).click();
  await expect(page.locator("#plot [data-queue-match]")).toHaveCount(2);
  await page.locator("#queue-clear").click();
  await showOnly(page, "Temporal / mean_tsnr");
  await page.locator("#queue-column").selectOption("mean_fd");
  await page.locator("#queue-min").fill("0.6");
  await button(page, "Apply filter").click();
  await expect(page.locator("#queue-preview")).toContainText("2 unique scans");
  await expect(page.locator("#queue-tasks")).toBeHidden();
  await page.locator("#queue-open").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
  await expect(page.locator("#identity")).toHaveText("001 / 01 / 02");
  await button(page, "Next case").click();
  await expect(page.locator("#identity")).toHaveText("001 / 02 / 02");
  await expect(button(page, "Next case")).toBeDisabled();
});

test("shared links, a different workspace and a removed column preserve the remaining preferences", async ({page, browser, workspace}) => {
  const url = workspace.table("Functional QC");
  let otherWorkspace = false, remove = false;
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const data = await response.json();
    // Keep the origin and table key unchanged to exercise independent workspace scoping.
    if (otherWorkspace) data.workspace_key = "a".repeat(24);
    if (remove) {
      data.fields = data.fields.filter(field => field.name !== "age");
      data.numeric_fields = data.numeric_fields.filter(name => name !== "age");
      for (const row of data.rows) delete row.values.age;
    }
    await route.fulfill({response, json:data});
  });
  await page.goto(url);
  await page.locator("#group-field").selectOption("site");
  await chart(page, "heatmap").click();
  await page.locator("#metric-control summary").click();
  await page.locator('#metric-list input[value="run"]').check();
  await page.locator('#metric-list input[value="mean_fd"]').uncheck();
  await showOnly(page, "age");
  await page.locator("#column-control summary").click();
  await page.locator('#column-list input[value="mean_fd"]').check();
  await page.goto(url + "&mode=scatter&x=age&y=mean_fd&group=run&metric=mean_fd");
  await expect(page.locator("#x-field")).toHaveValue("age");
  await expect(page.locator("#group-field")).toHaveValue("run");
  await page.locator("#row-select").selectOption("1");
  await page.locator("#open-case").click();
  await back(page).click();
  await expect(page.locator("#x-field")).toHaveValue("age");
  await page.goto(url);
  await expect(chart(page, "heatmap")).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator("#group-field")).toHaveValue("site");
  await expect(page.locator("#heat-table th").first()).toBeVisible();
  await expect(page.locator("#heat-table thead th")).toHaveText(["Row", "site (participant)", "run", "age (participant)"]);
  await expect(headers(page)).toHaveText(["Queue", "Row", "Match", "Mean motion (mm)", "age (participant)"]);

  const fresh = await browser.newPage();
  try {
    await fresh.goto(url);
    await expect(fresh.locator("#group-field")).toHaveValue("");
    await expect(chart(fresh, "distribution")).toHaveAttribute("aria-pressed", "true");
    await expect(headers(fresh)).toContainText(["participant_id", "visit", "run"]);
  } finally {
    await fresh.close();
  }
  otherWorkspace = true;
  await page.goto(url);
  await expect(chart(page, "distribution")).toHaveAttribute("aria-pressed", "true");
  await expect(headers(page)).toContainText(["participant_id", "visit", "run"]);
  otherWorkspace = false;
  remove = true;
  await page.goto(url);
  await expect(headers(page)).toHaveText(["Queue", "Row", "Match", "Mean motion (mm)"]);
  await expect(page.locator("#heat-table thead th")).toHaveText(["Row", "site (participant)", "run"]);
  await expect(page.locator("#group-field")).toHaveValue("site");
});

test("missing and duplicate IDs cannot launch a case, repeated links are queued once, and stale selections are rejected", async ({page, workspace}) => {
  let changed = false;
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const data = await response.json();
    // Exercise deduplication independently of the server's unique case index.
    data.rows[0].cases.push(...data.rows[0].cases);
    if (changed) data.table_revision = "b".repeat(24);
    await route.fulfill({response, json:data});
  });
  await page.setViewportSize({width:360,height:690});
  await page.goto(workspace.table("Participants"));
  await button(page, "Inspect row 3").click();
  await expect(page.locator("#link-status")).toContainText("Duplicate key");
  await expect(page.locator("#open-case")).toBeHidden();
  await expect(page.locator("#case-links a")).toHaveCount(0);
  await page.getByRole("checkbox", {name:"Select row 3 for review"}).check();
  await button(page, "Inspect row 4").click();
  await expect(page.locator("#link-status")).toContainText("Scan missing");
  await expect(page.locator("#case-links a")).toHaveCount(0);
  await page.getByRole("checkbox", {name:"Select row 4 for review"}).check();
  await page.locator("#queue-selection").click();
  await expect(page.locator("#queue-preview")).toContainText("2 unresolved rows skipped");
  await expect(page.locator("#queue-open")).toBeDisabled();
  await page.getByRole("checkbox", {name:"Select row 1 for review"}).check();
  await button(page, "Select all").click();
  await expect(page.locator("#queue-preview")).toContainText("6 unique scans · 6 unreviewed · 2 unresolved rows skipped");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  await page.locator("#queue-open").click();
  await expect(page.locator("#position")).toHaveText("1 of 6 in review queue");
  changed = true;
  await back(page).click();
  await expect(page.locator("#queue-message")).toContainText("selection is unavailable");
  await expect(page.locator("#queue-open")).toBeDisabled();
  await expect(page.locator("#queue-resume")).toBeHidden();
});

test("a saved participant queue restores its tasks and returns to its own table", async ({page, workspace}) => {
  await page.goto(workspace.table("Participants"));
  await page.getByRole("checkbox", {name:"Select row 1 for review"}).check();
  await page.locator("#queue-selection").click();
  await button(page, "Select all").click();
  await page.locator("#queue-open").click();
  await expect(page.locator("#position")).toHaveText("1 of 6 in review queue");
  await button(page, "Flag").click();
  await button(page, "Next case").click();
  await button(page, "Pass").click();
  await back(page).click();
  await expect(page.locator("#queue-preview")).toContainText("1 passed");
  await page.evaluate(() => sessionStorage.clear());
  // The starting table here has no metrics yet. The saved queue came from Participants.
  await page.goto(workspace.table("Anatomy"));
  await expect(page.locator("#saved-progress")).toContainText("Participants · 6 scans · 2 reviewed · 4 remaining");
  await page.locator("#saved-continue").click();
  await expect(page.locator("#task")).toHaveValue("Functional");
  await expect(page.locator("#position")).toHaveText("3 of 6 in review queue");
  await expect(page.locator("#identity")).toHaveText("001 / 01 / 01");
  await button(page, "Previous case").click();
  await expect(page.locator("#task")).toHaveValue("Anatomy");
  await expect(page.locator("#identity")).toHaveText("001 / 02 / 01");
  await back(page).click();
  await expect(page.locator("#table-select")).toHaveValue("Participants");
  await expect(page.locator("#row-select")).toHaveValue("0");
  // Same-tab return must keep the current position even if it was already reviewed.
  await expect(page.locator("#queue-resume")).toBeVisible({timeout:3000});
  await page.locator("#queue-resume").click();
  await expect(page.locator("#position")).toHaveText("2 of 6 in review queue");
  await expect(page.locator("#identity")).toHaveText("001 / 02 / 01");
});

test("a dropped save response is recoverable without starting a different queue", async ({page, workspace}) => {
  await page.goto(workspace.table("Anatomical QC"));
  await page.getByRole("checkbox", {name:"Select row 3 for review"}).check();
  await page.locator("#queue-selection").click();
  await expect(page.locator("#queue-open")).toBeEnabled();
  await page.route("**/api/group/saved-queue?*", async route => {
    await route.fetch();
    await route.abort();
  }, {times:1});
  await page.locator("#queue-open").click();
  await expect(page.locator("#queue-message")).toContainText("Could not start the queue");
  await page.locator("#saved-retry").click();
  await expect(page.locator("#saved-progress")).toContainText("Anatomical QC · 2 scans");
  await page.locator("#saved-continue").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
  await expect(page.locator("#identity")).toHaveText("010 / 01 / 01");
});
