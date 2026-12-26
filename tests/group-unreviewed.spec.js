const {test:base, expect} = require("@playwright/test");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {readFile, writeFile} = require("node:fs/promises");

const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAAAAACMmsGiAAAAEElEQVR4nGMsZWBgYGJAIQAJEwB9CmTLIgAAAABJRU5ErkJggg==", "base64");
const button = (page, name) => page.getByRole("button", {name, exact:true});
const back = page => page.getByRole("link", {name:"Back to Group QC"}).click();
const current = page => new URL(page.url()).searchParams.get("case");

// Each test can change ratings and decisions while another reviewer has a queue open.
const test = base.extend({
  workspace: async ({request}, use, testInfo) => {
    for (const name of ["001-raw", "001-mask", "002-raw", "002-mask", "003-raw"])
      await writeFile(testInfo.outputPath(name + ".png"), png);
    await writeFile(testInfo.outputPath("scores.csv"), "sid,quality\n001,1\n002,2\n003,3\n004,4\n");
    const yaml = testInfo.outputPath("workspace.yaml");
    await writeFile(yaml, `tasks:
  Raw:
    figures: [{path: "{subject}-raw.png"}]
    ratings: {motion: {choices: [0, 1]}}
  Mask:
    figures: [{path: "{subject}-mask.png"}]
metadata:
  Scores: {file: scores.csv, subject_column: sid}
`);
    const server = spawn(".venv/bin/python", ["-m", "voxelqc", yaml, "--port", "0",
      "--state", testInfo.outputPath("state"), "--cache", testInfo.outputPath("cache")],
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
      const {tasks} = await (await request.get(origin + "/api/workspace")).json();
      const ids = name => tasks.find(task => task.name === name).cases.map(c => c.id);
      async function review(id, data) {
        const url = origin + "/api/review/" + id;
        const {revision} = await (await request.get(url + "/context")).json();
        const saved = await request.put(url, {data:{...data, review_revision:revision}});
        expect(saved.ok()).toBe(true);
      }
      await use({table:origin + "/group?task=Scores", raw:ids("Raw"), mask:ids("Mask"), review});
    } finally {
      if (server.pid && server.exitCode === null && server.signalCode === null) {
        const closed = once(server, "exit");
        server.kill();
        await closed;
      }
    }
  },
});

async function filter(page, table) {
  await page.goto(table);
  await page.locator("#review-queue > summary").click();
  await page.locator("#queue-column").selectOption("quality");
  await page.locator("#queue-max").fill("2");
  await button(page, "Apply filter").click();
}

test("launch rechecks decisions, retains ratings-only scans and freezes the exact queue on return", async ({page, workspace}) => {
  const {table, raw, mask, review} = workspace;
  const launches = [];
  page.on("request", request => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/group/saved-queue")
      launches.push(request.postDataJSON());
  });
  await review(raw[0], {status:"Passed"});
  await review(mask[1], {status:"Flagged"});
  await review(raw[1], {ratings:{motion:{score:0}}});
  await filter(page, table);
  await expect(button(page, "Start unreviewed (0)")).toBeDisabled();
  await page.locator("#queue-choices input[value=Raw]").check();
  await expect(button(page, "Start unreviewed (1)")).toBeEnabled();
  await expect(button(page, "Start all (2)")).toBeEnabled();
  await button(page, "Select all").click();
  await expect(button(page, "Start unreviewed (2)")).toBeEnabled();
  await expect(button(page, "Start all (4)")).toBeEnabled();
  expect(launches).toHaveLength(0);

  // Another reviewer changes which two scans are unreviewed after the preview.
  await review(raw[0], {status:"Unreviewed"});
  await review(mask[0], {status:"Flagged"});
  await button(page, "Start unreviewed (2)").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
  expect(current(page)).toBe(raw[0]);
  expect(launches).toHaveLength(1);
  expect(launches[0].unreviewed_only).toBe(true);
  expect(launches[0].entries.map(entry => entry.id)).toEqual(raw.slice(0, 2));
  await button(page, "Next case").click();
  await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
  expect(current(page)).toBe(raw[1]);
  await button(page, "Pass").click();
  await back(page);
  await expect(button(page, "Start unreviewed (1)")).toBeEnabled();
  await button(page, "Resume review queue").click();
  await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
  expect(current(page)).toBe(raw[1]);
  await back(page);
  const original = page.url();
  // Expanding the filter or dropping a task still covers both raw scans,
  // but neither describes the original selection.
  const changed = new URL(original);
  changed.searchParams.set("queue_max", "3");
  await page.goto(changed.href);
  await expect(button(page, "Start all (5)")).toBeEnabled();
  await expect(page.locator("#queue-resume")).toBeHidden();
  const changedTasks = new URL(original);
  changedTasks.searchParams.set("queue_for", "Raw");
  await page.goto(changedTasks.href);
  await expect(button(page, "Start all (2)")).toBeEnabled();
  await expect(page.locator("#queue-resume")).toBeHidden();
  await page.goto(original);
  await expect(button(page, "Resume review queue")).toBeEnabled();
  const download = page.waitForEvent("download");
  await button(page, "Export queue CSV").click();
  const csv = await readFile(await (await download).path(), "utf8");
  expect(csv.trimEnd().split("\r\n")).toHaveLength(5);
  for (const id of [raw[0], raw[1], ...mask]) expect(csv).toContain(id);
  expect(launches).toHaveLength(1);
  await button(page, "Start all (4)").click();
  await expect(page.locator("#position")).toHaveText("1 of 4 in review queue");
  expect(launches).toHaveLength(2);
  expect(launches[1].unreviewed_only).toBe(false);
  expect(launches[1].entries.map(entry => entry.id)).toEqual([raw[0], mask[0], raw[1], mask[1]]);
});

test("a manual queue can empty before launch and keeps pick order on retry", async ({page, workspace}) => {
  const {table, raw, review} = workspace;
  await page.goto(table);
  for (const row of [2, 1, 3, 4]) await page.getByRole("checkbox", {name:`Select row ${row} for review`}).check();
  await page.locator("#queue-selection").click();
  await page.locator("#queue-choices input[value=Raw]").check();
  await expect(page.locator("#queue-preview")).toContainText("1 unresolved row skipped");
  await expect(button(page, "Start unreviewed (3)")).toBeEnabled();
  for (const id of raw) await review(id, {status:"Flagged"});
  await button(page, "Start unreviewed (3)").click();
  await expect(page.locator("#queue-message")).toContainText("No unreviewed scans");
  await expect(button(page, "Start unreviewed (0)")).toBeDisabled();
  await expect(button(page, "Start all (3)")).toBeEnabled();
  await expect(page.locator("#saved-queue")).toBeHidden();
  for (const id of raw.slice(0, 2)) await review(id, {status:"Unreviewed"});
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await button(page, "Start unreviewed (2)").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
  expect(current(page)).toBe(raw[1]);
  await button(page, "Next case").click();
  await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
  expect(current(page)).toBe(raw[0]);
  await back(page);
  await button(page, "Resume review queue").click();
  await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
  expect(current(page)).toBe(raw[0]);
});

test("a pending launch cannot switch to changed tasks or use stale decisions after a failed recheck", async ({page, workspace}) => {
  await filter(page, workspace.table);
  await button(page, "Select all").click();
  await expect(button(page, "Start unreviewed (4)")).toBeEnabled();
  const pending = Promise.withResolvers(), release = Promise.withResolvers();
  await page.route("**/api/group/queue?*", async route => {
    pending.resolve();
    await release.promise;
    await route.continue();
  }, {times:1});
  try {
    await button(page, "Start unreviewed (4)").click();
    await pending.promise;
    await expect(button(page, "Start unreviewed (4)")).toBeDisabled();
    await expect(button(page, "Start all (4)")).toBeDisabled();
    await page.locator("#queue-choices input[value=Mask]").uncheck();
  } finally {
    release.resolve();
  }
  await expect(button(page, "Start unreviewed (2)")).toBeEnabled();
  await page.route("**/api/group/queue?*", route => route.fulfill({status:503, json:{error:"Decisions unavailable"}}), {times:1});
  await button(page, "Start unreviewed (2)").click();
  await expect(page.locator("#queue-message")).toContainText("Decisions unavailable");
  await page.route("**/api/group/queue?*", route => route.fulfill({json:{reviews:null}}), {times:1});
  await button(page, "Start unreviewed (2)").click();
  await expect(page.locator("#queue-message")).toContainText("Saved decisions are unavailable");
  await expect(page.locator("#saved-queue")).toBeHidden();
  await button(page, "Start unreviewed (2)").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
  expect(current(page)).toBe(workspace.raw[0]);
});

test("a concurrent Pass during queue creation refreshes the count and preserves the previous queue", async ({page, workspace}) => {
  const {table, raw, review} = workspace;
  await filter(page, table);
  await page.locator("#queue-choices input[value=Raw]").check();
  await button(page, "Start all (2)").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
  await page.goto(table);
  await expect(page.locator("#saved-progress")).toContainText("2 scans · 0 reviewed");
  await page.locator("#review-queue > summary").click();
  await page.locator("#queue-column").selectOption("quality");
  await page.locator("#queue-max").fill("3");
  await button(page, "Apply filter").click();
  await page.locator("#queue-choices input[value=Raw]").check();
  await page.route("**/api/group/saved-queue?*", async route => {
    await review(raw[0], {status:"Passed"});
    await route.continue();
  }, {times:1});
  await button(page, "Start unreviewed (3)").click();
  await expect(page.locator("#queue-message")).toContainText("just reviewed");
  await expect(button(page, "Start unreviewed (2)")).toBeEnabled();
  await expect(page.locator("#saved-progress")).toContainText("2 scans · 1 reviewed · 1 remaining", {timeout:3000});
  await page.locator("#saved-continue").click();
  await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
  expect(current(page)).toBe(raw[1]);
});

test("a full browser store cannot replace the last successful queue", async ({page, workspace}) => {
  await filter(page, workspace.table);
  await page.locator("#queue-choices input[value=Mask]").check();
  await button(page, "Start all (2)").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
  await back(page);
  await button(page, "Select all").click();
  await expect(page.locator("#saved-progress")).toContainText("2 scans");
  const previous = await page.evaluate(() => {
    const original = Storage.prototype.setItem;
    Storage.prototype.setItem = function(key, value) {
      if (key === "voxelqc.reviewQueue") throw new DOMException("No space", "QuotaExceededError");
      return original.call(this, key, value);
    };
    return sessionStorage.getItem("voxelqc.reviewQueue");
  });
  await button(page, "Start unreviewed (4)").click();
  await expect(page.locator("#queue-message")).toContainText("Could not start");
  await page.reload();
  await expect(page.locator("#saved-progress")).toContainText("2 scans", {timeout:3000});
  expect(await page.evaluate(() => sessionStorage.getItem("voxelqc.reviewQueue"))).toEqual(previous);
});

test("task choices stay frozen while the confirmed queue is saved", async ({page, workspace}) => {
  await filter(page, workspace.table);
  await button(page, "Select all").click();
  const pending = Promise.withResolvers(), release = Promise.withResolvers();
  await page.route("**/api/group/saved-queue?*", async route => {
    pending.resolve();
    await release.promise;
    await route.continue();
  }, {times:1});
  try {
    await button(page, "Start unreviewed (4)").click();
    await pending.promise;
    const checkbox = page.locator("#queue-choices input[value=Mask]");
    const box = await checkbox.boundingBox();
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
    expect(await checkbox.isChecked()).toBe(true);
  } finally {
    release.resolve();
  }
  await expect(page.locator("#position")).toHaveText("1 of 4 in review queue");
});
