const {test, expect} = require("@playwright/test");
const {spawn} = require("node:child_process");
const {mkdtempSync, rmSync, readFileSync, realpathSync, writeFileSync} = require("node:fs");
const {tmpdir} = require("node:os");
const {join} = require("node:path");
const {once} = require("node:events");

const raw = "sub-{subject}/ses-{session}/anat/sub-{subject}_ses-{session}_T1w.nii.gz";
const mask = "sub-{subject}/ses-{session}/anat/sub-{subject}_ses-{session}_mask.nii.gz";
const figure = "sub-{subject}/ses-{session}/qc.png";

function builderServer() {
  let server;
  function start(args) {
    server = spawn(".venv/bin/python", args, {stdio:["ignore", "ignore", "pipe"]});
    return new Promise((resolve, reject) => {
      let log = "";
      const timeout = setTimeout(() => reject(new Error("Builder startup timed out: " + log)), 15000);
      server.stderr.on("data", chunk => {
        log += chunk;
        const match = log.match(/Running on (http:\/\/127\.0\.0\.1:\d+)/);
        if (match) {clearTimeout(timeout); resolve(match[1]);}
      });
      server.once("error", error => {clearTimeout(timeout); reject(error);});
      server.once("exit", () => {clearTimeout(timeout); reject(new Error(log));});
    });
  }
  async function stop() {
    if (server && server.exitCode === null && server.signalCode === null) {
      const exited = once(server, "exit");
      server.kill("SIGTERM");
      await exited;
    }
  }
  return {start, stop};
}

test("the no-config CLI discovers files, previews missing layers, and opens the saved workspace", async ({page}) => {
  const root = mkdtempSync(join(tmpdir(), "voxelqc-builder-test-"));
  const {start, stop} = builderServer();
  try {
    const url = await start(["tests/serve_builder.py", root]);
    await page.goto(url);
    await expect(page.getByRole("heading", {name:"New workspace"})).toBeVisible();
    const folder = page.getByLabel("Local folder");
    const subfolders = page.getByLabel("Subfolders").locator("option");
    await expect(subfolders).toHaveText(["sub-001", "sub-010"]);
    const dataset = await folder.inputValue();
    const browse = page.getByRole("button", {name:"Browse", exact:true});
    async function checkBrowseRace(slow, latest, names) {
      const arrived = Promise.withResolvers(), release = Promise.withResolvers();
      const pattern = "**/api/builder/folders?*";
      const handler = async route => {
        if (new URL(route.request().url()).searchParams.get("path") === slow) {
          arrived.resolve();
          await release.promise;
        }
        await route.continue();
      };
      await page.route(pattern, handler);
      try {
        await folder.fill(slow);
        await browse.click();
        await arrived.promise;
        await folder.fill(latest);
        await browse.click();
        await expect(subfolders).toHaveText(names);
        await expect(folder).toHaveValue(latest);
        const response = page.waitForResponse(r => new URL(r.url()).searchParams.get("path") === slow);
        release.resolve();
        await (await response).finished();
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        await expect(folder).toHaveValue(latest);
        await expect(subfolders).toHaveText(names);
        await expect(page.locator("#folder-status")).toBeEmpty();
      } finally {
        release.resolve();
        await page.unroute(pattern, handler);
      }
    }
    await checkBrowseRace(dataset, join(dataset, "sub-001"), ["ses-A", "ses-B"]);
    await checkBrowseRace(join(dataset, "unavailable"), dataset, ["sub-001", "sub-010"]);
    const find = page.getByRole("button", {name:"Use this folder and find files"});
    const arrived = Promise.withResolvers(), release = Promise.withResolvers();
    let held = false;
    const discoveryPattern = "**/api/builder/discovery";
    const holdDiscovery = async route => {
      if (route.request().method() !== "GET" || held) return route.continue();
      const response = await route.fetch();
      if ((await response.json()).state === "done") {
        held = true;
        arrived.resolve();
        await release.promise;
      }
      await route.fulfill({response});
    };
    await page.route(discoveryPattern, holdDiscovery);
    try {
      await find.click();
      await arrived.promise;
      await page.getByRole("button", {name:"Cancel discovery"}).click();
      await expect(find).toBeEnabled();
      await folder.fill(join(dataset, "sub-001"));
      await find.click();
      await expect(page.locator("#scan-status")).toContainText("5 supported files");
      await expect(page.locator("#selected-root")).toHaveText(join(dataset, "sub-001"));
      const oldResponse = page.waitForResponse(response => response.url().endsWith("/api/builder/discovery") &&
        response.request().method() === "GET");
      release.resolve();
      await (await oldResponse).finished();
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      await expect(page.locator("#selected-root")).toHaveText(join(dataset, "sub-001"));
      await expect(page.locator("#scan-status")).toContainText("5 supported files");
    } finally {
      release.resolve();
      await page.unroute(discoveryPattern, holdDiscovery);
    }
    await folder.fill(dataset);
    await find.click();
    await expect(page.locator("#scan-status")).toContainText("7 supported files");
    await page.getByLabel("Task name").fill("Anatomy QC");
    for (const path of [raw, mask, figure]) {
      await page.getByLabel("Path suggestions").selectOption(path);
      await page.getByRole("button", {name:"Add to task"}).click();
    }
    await page.getByLabel("MRI 1 name").fill("Raw T1");
    await page.getByLabel("MRI 2 name").fill("Brain mask");
    await page.getByLabel("Figure 3 name").fill("QC figure");
    await page.getByRole("combobox", {name:"Mode", exact:true}).selectOption("interactive");
    await page.getByRole("button", {name:"Preview matches"}).click();
    await expect(page.locator("#preview-counts")).toContainText("3 cases");
    await expect(page.locator("#preview-counts")).toContainText("Brain mask 2/3 found");
    const rows = page.locator("#preview-table tbody tr");
    await expect(rows).toHaveCount(3);
    await expect(rows.nth(1)).toContainText("Missing");
    await expect(rows.nth(2)).toContainText("sub-010_ses-A_T1w.nii.gz");
    await expect(rows.nth(2)).toContainText("Missing");
    await page.setViewportSize({width:390, height:844});
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.setViewportSize({width:1280, height:900});
    const destination = join(root, "workspace.yaml");
    await page.getByLabel("Save YAML to").fill(destination);
    await page.getByRole("button", {name:"Save and open workspace"}).click();
    await expect(page.locator("#task")).toHaveValue("Anatomy QC");
    await expect(page.locator("#identity")).toContainText("001");
    await expect(page.getByRole("button", {name:"Interactive", exact:true})).toHaveAttribute("aria-pressed","true");
    expect(readFileSync(destination, "utf8")).toContain("default_underlay: raw_t1");
    await expect(page.locator("#scan-panes canvas")).toHaveCount(2);
    await page.getByRole("button", {name:"Next case", exact:true}).click();
    await expect(page.locator("#identity")).toContainText("B");
    await page.getByRole("button", {name:"Next case", exact:true}).click();
    await expect(page.locator("#identity")).toContainText("010");
    await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeEnabled();
    await page.getByRole("button", {name:"Pass", exact:true}).click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
    await stop();
    const reopened = await start(["-m", "voxelqc", destination, "--state", join(root, "state"),
      "--cache", join(root, "cache"), "--port", "0"]);
    await page.goto(reopened);
    await expect(page.locator("#task")).toHaveValue("Anatomy QC");
    await page.getByRole("button", {name:"Next case", exact:true}).click();
    await page.getByRole("button", {name:"Next case", exact:true}).click();
    await expect(page.locator("#identity")).toContainText("010");
    await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
  } finally {
    await stop();
    rmSync(root, {recursive:true, force:true});
  }
});

test("the editor cannot start a blank workspace while loading or after a failed draft", async ({page}) => {
  const root = mkdtempSync(join(tmpdir(), "voxelqc-draft-test-"));
  const {start, stop} = builderServer();
  const arrived = Promise.withResolvers(), release = Promise.withResolvers();
  const find = page.locator("#find-files");
  const pattern = "**/api/builder/draft";
  try {
    const url = await start(["tests/serve_builder.py", root, "existing"]);
    const config = join(root, "workspace.yaml");
    const original = readFileSync(config, "utf8");
    await page.route(pattern, async route => {
      arrived.resolve();
      await release.promise;
      await route.abort();
    });
    await page.goto(url + "/workspace/edit", {waitUntil:"commit"});
    await arrived.promise;
    await expect(find).toBeDisabled({timeout:1000});
    await find.evaluate(button => {button.click(); button.click();});
    release.resolve();
    await expect(page.locator("#edit-status")).toContainText("Reload");
    await expect(find).toBeDisabled();
    await expect(page.locator("#task-setup")).toBeHidden();
    await expect(page.locator("#cancel-edit")).toBeEnabled();
    await page.unroute(pattern);
    await page.reload();
    await expect(page.locator("#task-name")).toHaveValue("Anatomy QC");
    await expect(find).toBeEnabled();
    await page.locator("#preview-workspace").click();
    await page.locator("#save-workspace").click();
    await expect(page.locator("#task")).toHaveValue("Anatomy QC");
    expect(readFileSync(config, "utf8")).toBe(original);
  } finally {
    release.resolve();
    await stop();
    rmSync(root, {recursive:true, force:true});
  }
});

test("edit a running YAML workspace, cancel or save, retain reviews and reject stale tabs", async ({page}) => {
  test.setTimeout(90000);
  const root = mkdtempSync(join(tmpdir(), "voxelqc-editor-test-"));
  const {start, stop} = builderServer();
  let stale;
  async function edit() {
    await page.locator("#workspace-source summary").click();
    await page.getByRole("button", {name:"Edit workspace", exact:true}).click();
    await expect(page.getByRole("heading", {name:"Edit workspace"})).toBeVisible();
    await expect(page.getByLabel("Task name")).toHaveValue("Anatomy QC");
  }
  try {
    const url = await start(["tests/serve_builder.py", root, "existing"]);
    await page.goto(url);
    const config = join(root, "workspace.yaml");
    const before = readFileSync(config, "utf8");
    await expect(page.locator("#task")).toHaveValue("Anatomy QC");
    await page.getByRole("button", {name:"Next case", exact:true}).click();
    await expect(page.locator("#identity")).toContainText("B");
    await expect(page.getByRole("button", {name:"Pass", exact:true})).toBeEnabled();
    await page.getByRole("button", {name:"Pass", exact:true}).click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
    const originalCase = new URL(page.url()).searchParams.get("case");

    await edit();
    await expect(page.getByLabel("MRI 1 path")).toHaveValue(raw + "\nother/{subject}/{session}/scan.nii.gz");
    await expect(page.getByLabel("MRI 1 name")).toHaveValue("Raw T1");
    await expect(page.getByRole("combobox", {name:"Mode",exact:true})).toHaveValue("interactive");
    await page.getByLabel("MRI 1 name").fill("Unsaved name");
    await page.getByRole("button", {name:"Add MRI path"}).click();
    await page.getByRole("button", {name:"Cancel", exact:true}).click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
    expect(new URL(page.url()).searchParams.get("case")).toBe(originalCase);
    expect(readFileSync(config, "utf8")).toBe(before);

    stale = await page.context().newPage();
    await stale.goto(page.url());
    await expect(stale.locator("#reviewbar strong")).toHaveText("Passed");
    const old = await (await stale.request.get(url + "/api/workspace")).json();

    await edit();
    await page.setViewportSize({width:390, height:844});
    await page.getByLabel("MRI 1 name").fill("Renamed raw T1");
    await page.getByRole("button", {name:"Preview matches"}).click();
    await expect(page.locator("#preview-counts")).toContainText("3 cases");
    await expect(page.locator("#preview-counts")).toContainText("Brain mask 2/3 found");
    await expect(page.locator("#preview-table tbody tr").nth(2)).toContainText("Missing");
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await expect(page.getByLabel("Save changes to")).toHaveAttribute("readonly", "");
    await page.getByRole("button", {name:"Save changes"}).click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
    expect(new URL(page.url()).searchParams.get("case")).toBe(originalCase);
    const after = readFileSync(config, "utf8");
    expect(after).toContain("name: Renamed raw T1");
    expect(after).toContain("ratings:");
    expect(after).toContain("group_qc:");
    expect(after).toContain("root: dataset");
    const staleRead = await stale.evaluate(async old => {
      const response = await fetch("/api/workspace", {headers:{
        "X-VoxelQC-Workspace":old.workspace_key, "X-VoxelQC-Workspace-Instance":old.workspace_instance
      }});
      return {status:response.status, error:(await response.json()).error};
    }, old);
    expect(staleRead.status).toBe(409);
    expect(staleRead.error).toContain("workspace was edited");

    await page.setViewportSize({width:1280, height:900});
    await page.getByRole("link", {name:"Group QC", exact:true}).click();
    await expect(page.locator("#table-size")).toContainText("3");
    await expect(page.locator("#open-case")).toBeVisible();
    // The chart link may be in flight while a different tab saves changed definitions.
    await stale.goto(url);
    await expect(stale.locator("#task")).toHaveValue("Anatomy QC");
    const arrived = Promise.withResolvers(), release = Promise.withResolvers();
    const bootstrap = url => url.pathname === "/api/workspace" && url.searchParams.has("workspace_instance");
    await page.route(bootstrap, async route => {
      arrived.resolve();
      await release.promise;
      await route.continue();
    });
    const opening = page.locator("#open-case").click();
    try {
      await arrived.promise;
      await stale.locator("#workspace-source summary").click();
      await stale.getByRole("button", {name:"Edit workspace",exact:true}).click();
      await stale.getByLabel("Task name").fill("Anatomy revised");
      await stale.getByRole("button", {name:"Preview matches"}).click();
      await stale.getByRole("button", {name:"Save changes"}).click();
      await expect(stale.locator("#task")).toHaveValue("Anatomy revised");
      await expect(stale.getByRole("link", {name:"Review history",exact:true})).toBeVisible();
    } finally {
      release.resolve();
      await opening;
      await page.unroute(bootstrap);
    }
    await expect(page.locator("#workspace-load")).toContainText("workspace was edited");
    await page.goto(url + "/group?task=Quality");
    await expect(page.locator("#open-case")).toBeVisible();
    await page.locator("#open-case").click();
    await expect(page.locator("#task")).toHaveValue("Anatomy revised");
    expect(new URL(page.url()).searchParams.has("workspace_instance")).toBe(false);
  } finally {
    await stale?.close();
    await stop();
    rmSync(root, {recursive:true, force:true});
  }
});

test("rating names are distinct and a text rating called Unscored is separate from clearing", async ({page}) => {
  const root = mkdtempSync(join(tmpdir(), "voxelqc-rating-labels-"));
  const {start, stop} = builderServer();
  const button = name => page.getByRole("button", {name, exact:true});
  try {
    const url = await start(["tests/serve_builder.py", root]);
    await page.goto(url);
    await button("Use this folder and find files").click();
    await expect(page.locator("#scan-status")).toContainText("7 supported files");
    await page.getByLabel("Path suggestions").selectOption(figure);
    await button("Add to task").click();
    await page.locator("#task-ratings summary").click();
    for (let i = 0; i < 2; i++) {
      await button("Add criterion").click();
      const criterion = page.locator("#rating-criteria .builder-block").last();
      await criterion.getByLabel("Criterion name").fill("Confidence");
      await criterion.getByLabel("Label 1").fill("Unscored");
      await criterion.getByLabel("Label 2").fill("High");
    }
    await button("Preview matches").click();
    await expect(page.locator("#preview-status")).toContainText("Duplicate rating criterion name");
    await page.getByLabel("Criterion name").last().fill("Quality");
    await button("Preview matches").click();
    await button("Save and open workspace").click();
    await page.locator("#rating-settings summary").click();
    const field = page.getByLabel("Confidence", {exact:true});
    await expect(field.locator("option")).toHaveText(["Unscored (clear rating)", "Unscored", "High"]);
    const choose = async label => {
      const saved = page.waitForResponse(r => r.request().method() === "PUT" && r.url().includes("/api/review/"));
      await field.selectOption({label});
      return (await saved).json();
    };
    expect((await choose("Unscored")).ratings.confidence).toEqual({label:"Unscored"});
    await page.reload();
    await page.locator("#rating-settings summary").click();
    await expect(field.locator("option:checked")).toHaveText("Unscored");
    expect((await choose("Unscored (clear rating)")).ratings).toBeUndefined();
    expect((await choose("High")).ratings.confidence.label).toBe("High");
    const second = await page.context().newPage();
    await second.goto(page.url());
    await second.locator("#rating-settings summary").click();
    const sent = second.waitForResponse(r => r.request().method() === "PUT" && r.url().includes("/api/review/"));
    await second.getByLabel("Confidence", {exact:true}).selectOption({label:"Unscored"});
    expect((await sent).status()).toBe(200);
    const conflict = await choose("Unscored (clear rating)");
    expect(conflict.current.ratings.confidence.label).toBe("Unscored");
    const comparisons = page.locator("#review-errors dl > div");
    await expect(comparisons).toHaveCount(2);
    expect(await comparisons.first().innerText()).toContain("Confidence · Unscored");
    expect(await comparisons.last().innerText()).toContain("Confidence · Unscored (clear rating)");
    await button("Use saved review").click();
    await expect(field.locator("option:checked")).toHaveText("Unscored");
    await second.close();
  } finally {
    await stop();
    rmSync(root, {recursive:true, force:true});
  }
});

test("build named metadata, ratings and MRI measurements, then edit without changing a saved rating", async ({page}) => {
  test.setTimeout(90000);
  page.setDefaultTimeout(10000);
  const root = mkdtempSync(join(tmpdir(), "voxelqc-builder-options-"));
  const {start, stop} = builderServer();
  const button = name => page.getByRole("button", {name, exact:true});
  const field = name => page.getByRole("textbox", {name, exact:true}).or(page.getByRole("combobox", {name, exact:true}));
  const tables = page.locator("#metadata-tables .builder-block");
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  try {
    const url = await start(["tests/serve_builder.py", root]);
    writeFileSync(join(root, "dataset", "participants.csv"), "participant_id,site\n001,A\n1,B\n010,C\n010,D\n");
    writeFileSync(join(root, "dataset", "visits.tsv"), "code\tvisit\tscore\n001\tA\t3\n010\tA\t5\n");
    await page.goto(url);
    await button("Use this folder and find files").click();
    await expect(page.locator("#scan-status")).toContainText("7 supported files");
    await field("Task name").fill("Anatomy");
    for (const path of [raw, mask]) {
      await field("Path suggestions").selectOption(path);
      await button("Add to task").click();
    }
    await field("MRI 2 name").fill("Brain mask");
    await page.locator("#task-ratings summary").click();
    await button("Add criterion").click();
    await field("Criterion name").fill("Head motion");
    await field("Choice type").selectOption("pair");
    await field("Label 1").fill("None");
    await field("Label 2").fill("Visible");
    await field("Score 1").fill("0");
    await field("Score 2").fill("2");
    await page.locator("#task-metrics summary").click();
    await button("Add measurement").click();
    await field("Measurement name").fill("Brain volume");
    await field("Measurement type").selectOption("mask");
    await field("Mask").selectOption({label:"2 · Brain mask"});
    await page.locator("#workspace-metadata summary").click();
    for (const filename of ["participants.csv", "visits.tsv"]) {
      await field("Discovered CSV or TSV").selectOption(filename);
      await button("Add table").click();
      await expect(tables.last().getByLabel("CSV or TSV path")).toHaveValue(filename);
    }
    await expect(tables.first().getByLabel("Subject column")).toHaveValue("participant_id");
    await expect(tables.last().getByLabel("Session column")).toHaveValue("visit");
    await expect(tables.last().getByLabel("Subject column")).toHaveValue("");
    await tables.last().getByLabel("Subject column").selectOption("code");
    await tables.last().getByLabel("Apply table to").selectOption("some");
    await expect(tables.last().getByLabel("Anatomy")).toBeChecked();
    await tables.last().getByRole("button", {name:"Add metric details"}).click();
    await field("Metric column").selectOption("score");
    await field("Metric label").fill("Visit score");
    await field("Unit").fill("points");
    await field("Description").fill("Rating for this visit");
    await button("Add task").click();
    await field("Task name").fill("Figures");
    await field("Path suggestions").selectOption(figure);
    await button("Add to task").click();
    await expect(tables.last().getByLabel("Figures")).not.toBeChecked();
    await expect(page.locator("#metric-definitions .builder-block")).toHaveCount(0);
    await expect(page.locator("#rating-criteria .builder-block")).toHaveCount(0);
    await field("Task").selectOption({label:"Anatomy"});
    await expect(field("Criterion name")).toHaveValue("Head motion");
    await button("Preview matches").click();
    const summary = page.locator("#metadata-summary tbody tr");
    await expect(summary.first().locator("th,td")).toHaveText(["Participants", "4", "1", "1", "2", "0", "2"]);
    await expect(summary.last().locator("th,td")).toHaveText(["Visits", "2", "2", "0", "0", "0", "1"]);
    await expect(page.locator("#preview-warnings")).toContainText("Duplicate key");
    await page.setViewportSize({width:390, height:844});
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await page.setViewportSize({width:1280, height:900});
    await field("Save YAML to").fill(join(root, "workspace.yaml"));
    await button("Save and open workspace").click();
    await expect(page.locator("#task")).toHaveValue("Anatomy");
    await expect(page.getByRole("link", {name:"Group QC", exact:true})).toBeVisible();
    await page.locator("#rating-settings summary").click();
    const saved = page.waitForResponse(response => response.request().method() === "PUT" && response.url().includes("/api/review/"));
    await field("Head motion").selectOption({label:"0 — None"});
    expect((await saved).ok()).toBe(true);
    await page.locator("#workspace-source summary").click();
    await button("Edit workspace").click();
    await expect(field("Task name")).toHaveValue("Anatomy");
    await page.locator("#workspace-metadata summary").click();
    await expect(field("Metric label")).toHaveValue("Visit score");
    await expect(field("Description")).toHaveValue("Rating for this visit");
    await expect(tables.last().getByLabel("Anatomy")).toBeChecked();
    await expect(tables.last().getByLabel("Figures")).not.toBeChecked();
    await page.locator("#task-metrics summary").click();
    await expect(field("Mask").locator("option:checked")).toHaveText("2 · Brain mask");
    await page.locator("#task-ratings summary").click();
    await expect(page.locator("#rating-criteria")).toContainText("Criterion ID · head_motion");
    await field("Criterion name").fill("Motion severity");
    await field("Label 1").fill("Absent");
    await button("Preview matches").click();
    await button("Save changes").click();
    await page.locator("#rating-settings summary").click();
    await expect(field("Motion severity").locator("option:checked")).toHaveText("0 — None (saved)");
    expect(errors).toEqual([]);
  } finally {
    await stop();
    rmSync(root, {recursive:true, force:true});
  }
});

async function roleWorkspace(page, mode, run) {
  const root = mkdtempSync(join(tmpdir(), "voxelqc-roles-"));
  const {start, stop} = builderServer();
  try {
    const url = await start(["tests/serve_roles.py", root, mode]);
    await page.goto(url);
    await run(url, root);
  } finally {
    await stop();
    rmSync(root, {recursive:true, force:true});
  }
}

test("a late discovery poll cannot switch the dataset to another setup tab's folder", async ({page}) => {
  await roleWorkspace(page, "new", async (url, root) => {
    const other = await page.context().newPage();
    const waiting = Promise.withResolvers(), release = Promise.withResolvers();
    const pattern = "**/api/builder/discovery";
    const find = page.locator("#find-files");
    const first = realpathSync(join(root, "raw")), second = realpathSync(join(root, "processed"));
    await other.goto(url);
    // Let the first scan finish on the server, but send the tab's actual
    // status request only after the second tab has started its own scan.
    const delay = async route => {
      if (route.request().method() === "GET") {
        const response = await route.fetch();
        if ((await response.json()).state !== "done") return route.fulfill({response});
        waiting.resolve();
        await release.promise;
      }
      await route.continue();
    };
    await page.route(pattern, delay);
    try {
      await page.locator("#folder-path").fill(first);
      await find.click();
      await waiting.promise;
      await expect(page.locator("#selected-root")).toHaveText(first);
      await other.locator("#folder-path").fill(second);
      await other.locator("#find-files").click();
      await expect(other.locator("#scan-status")).toContainText("2 supported files");
      release.resolve();
      await expect(find).toBeEnabled();
      await expect(page.locator("#selected-root")).toHaveText(first, {timeout:1000});
      await expect(page.locator("#scan-status")).toContainText("another tab");
      await expect(page.locator("#add-suggestion")).toBeDisabled();
      await other.reload();
      await expect(other.locator("#selected-root")).toHaveText(second);
      await expect(other.locator("#folder-path")).toHaveValue(second);
      await expect(other.locator("#scan-status")).toContainText("2 supported files");
    } finally {
      release.resolve();
      await page.unroute(pattern, delay);
      await other.close();
    }
    await find.click();
    await expect(page.locator("#scan-status")).toContainText("2 supported files");
    await page.locator("#add-suggestion").click();
    await page.locator("#preview-workspace").click();
    await expect(page.locator("#preview-table")).toContainText("sub-002/T1.nii");
    await page.locator("#save-workspace").click();
    await expect(page.locator("#pass-review")).toBeEnabled();
    expect((await (await page.request.get(url + "/api/workspace")).json()).dataset_root).toBe(first);
  });
});

test("manual MRI paths keep distinct names in preview, panels and missing-image notices", async ({page}) => {
  await roleWorkspace(page, "new", async () => {
    await page.locator("#find-files").click();
    for (const [index, source] of ["raw", "processed"].entries()) {
      await page.getByRole("button", {name:"Add MRI path"}).click();
      await page.getByLabel(`MRI ${index + 1} path`).fill(source + "/sub-{subject}/T1.nii");
    }
    const names = await Promise.all([1, 2].map(i => page.getByLabel(`MRI ${i} name`).inputValue()));
    expect(names[0]).not.toEqual(names[1]);
    await page.locator("#preview-workspace").click();
    const preview = page.locator("#preview-counts");
    await expect(preview).toContainText("Required for Pass: " + names[0] + " ·");
    for (const name of names) await expect(preview).toContainText(name + " 2/3 found");
    await page.locator("#save-workspace").click();
    // Saving navigates to the viewer. Wait for that document before
    // evaluating the caption list in a browser execution context.
    await expect(page.locator("#pass-review")).toBeEnabled();
    const captions = page.locator("#scan-panes .image-frame > figcaption:first-child");
    await expect.poll(() => captions.allInnerTexts()).toEqual(names);
    const next = page.getByRole("button", {name:"Next case", exact:true});
    await next.click();
    await expect(page.locator("#view-notice")).toContainText(names[1] + " (Image missing)");
    await expect.poll(() => captions.allInnerTexts()).toEqual([names[0]]);
    await expect(page.locator("#pass-review")).toBeEnabled();
    await next.click();
    await expect(page.locator("#view-notice")).toContainText(
      `${names[0]} is unavailable. Showing ${names[1]} as underlay.`);
    await expect.poll(() => captions.allInnerTexts()).toEqual([names[1]]);
    await expect(page.getByRole("button", {name:"Export image"})).toBeVisible();
    await expect(page.locator("#pass-review")).toBeDisabled();
  });
});

test("manual figure paths skip an explicitly named figure when assigning defaults", async ({page}) => {
  await roleWorkspace(page, "new", async (_, root) => {
    const sources = ["before", "after", "difference"];
    for (const [index, name] of sources.entries())
      writeFileSync(join(root, `001-${name}.svg`),
        `<svg xmlns="http://www.w3.org/2000/svg" width="${10 + index}" height="10"><rect width="10" height="10"/></svg>`);
    await page.locator("#find-files").click();
    for (const [index, name] of sources.entries()) {
      await page.getByRole("button", {name:"Add figure path"}).click();
      await page.getByLabel(`Figure ${index + 1} path`).fill(`{subject}-${name}.svg`);
      if (index === 0) await page.getByLabel("Figure 1 name").fill("Figure 2");
    }
    const names = await Promise.all([1, 2, 3].map(i => page.getByLabel(`Figure ${i} name`).inputValue()));
    expect(names[0]).toBe("Figure 2");
    expect(new Set(names).size).toBe(3);
    await page.locator("#preview-workspace").click();
    await page.locator("#save-workspace").click();
    await page.getByRole("button", {name:"Side by side", exact:true}).click();
    const first = page.getByLabel("First figure");
    const second = page.getByLabel("Second figure");
    await expect(first.locator("option")).toHaveText([names[0], names[2]]);
    await expect(second.locator("option")).toHaveText([names[1], names[2]]);
    const figures = () => page.locator("#scan-panes img").evaluateAll(images =>
      images.map(image => [image.alt, image.naturalWidth]));
    await expect.poll(figures).toEqual([[names[0], 10], [names[1], 11]]);
    await expect(page.locator("#pass-review")).toBeEnabled();
    await first.selectOption({label:names[2]});
    await expect.poll(figures).toEqual([[names[2], 12], [names[1], 11]]);
    await expect(page.locator("#pass-review")).toBeDisabled();
  });
});

for (const layer of ["raw", "processed"]) {
  test("rechecking keeps required layer " + layer, async ({page}) => {
    await roleWorkspace(page, layer, async url => {
      await page.goto(url + "/workspace/edit");
      const box = page.locator("#starting-overlays").getByRole("checkbox", {name:layer});
      await box.uncheck();
      await box.check();
      await page.locator("#preview-workspace").click();
      await page.locator("#save-workspace").click();
      await expect(page.locator("#task")).toHaveValue("QC");
      const manifest = await (await page.request.get(url + "/api/workspace")).json();
      expect(manifest.tasks[0].options.default_overlays[0]).toBe(layer);
      expect(manifest.review_coverage.QC.required_roles).toEqual([layer]);
    });
  });

  test("distinguishes suggested image names starting with " + layer, async ({page}) => {
    await roleWorkspace(page, "new", async () => {
      await page.locator("#find-files").click();
      for (const source of [layer, layer === "raw" ? "processed" : "raw"]) {
        await page.locator("#path-suggestions").selectOption(source + "/sub-{subject}/T1.nii");
        await page.locator("#add-suggestion").click();
      }
      const names = await Promise.all([1,2].map(i => page.getByLabel("MRI " + i + " name").inputValue()));
      expect(names[0]).not.toEqual(names[1]);
      await page.locator("#preview-workspace").click();
      for (const name of names) await expect(page.locator("#preview-counts")).toContainText(name + " 2/3 found");
    });
  });
}

test("pipeline flags show distinct session and run scopes", async ({page}) => {
  await roleWorkspace(page, "flags", async () => {
    const panel = page.locator("#pipeline-alerts");
    await panel.locator("summary").click();
    await expect(panel.locator("p")).toHaveText([
      "Subject 001 · Session 01 · Run (any) · Motion",
      "Subject 001 · Session (any) · Run 01 · Marker",
    ]);
    await page.getByRole("button", {name:"Next case", exact:true}).click();
    await expect(panel.locator("p")).toHaveText(["Subject 001 · Session 01 · Run (any) · Motion"]);
    await page.getByRole("button", {name:"Next case", exact:true}).click();
    await expect(panel.locator("p")).toHaveText(["Subject 001 · Session (any) · Run 01 · Marker"]);
  });
});

test("finishing the folder listing does not move starting overlays during a click", async ({page}) => {
  await page.setViewportSize({width:1280, height:1350});
  await roleWorkspace(page, "processed", async url => {
    const release = Promise.withResolvers();
    const pattern = "**/api/builder/folders?*";
    await page.route(pattern, async route => {
      await release.promise;
      await route.continue();
    });
    try {
      await page.goto(url + "/workspace/edit", {waitUntil:"domcontentloaded"});
      await expect(page.locator("#folder-status")).toContainText("Opening folder");
      const overlay = name => page.locator("#starting-overlays").getByRole("checkbox", {name});
      const box = overlay("processed");
      await expect(box).toBeChecked();
      await box.hover();
      await page.mouse.down();
      release.resolve();
      await expect(page.locator("#folder-list option")).toHaveText(["cache", "processed", "raw", "state"]);
      await expect(page.locator("#folder-status")).toBeEmpty();
      await page.mouse.up();
      await expect(box).not.toBeChecked();
      await expect(overlay("raw")).toBeChecked();
    } finally {
      release.resolve();
      await page.unroute(pattern);
    }
  });
});

test("discovery uses the requested child or parent even before its listing returns", async ({page}) => {
  await roleWorkspace(page, "new", async () => {
    const path = page.locator("#folder-path");
    const folders = page.locator("#folder-list");
    await expect(folders.locator("option", {hasText:"processed"})).toHaveCount(1);
    const parent = await path.inputValue();
    const child = join(parent, "processed");
    const find = page.locator("#find-files");
    async function navigateAndFind(button, expected) {
      const listing = Promise.withResolvers(), release = Promise.withResolvers();
      const pattern = "**/api/builder/folders?*";
      await page.route(pattern, async route => {
        listing.resolve();
        await release.promise;
        await route.continue();
      });
      try {
        await button.click();
        await listing.promise;
        const start = page.waitForRequest(r => r.url().endsWith("/api/builder/discovery") && r.method() === "POST");
        await find.click();
        const request = await start;
        release.resolve();
        await expect(path).toHaveValue(expected);
        expect(request.postDataJSON().root).toBe(expected);
        await expect(page.locator("#selected-root")).toHaveText(expected);
        await expect(find).toBeEnabled();
      } finally {
        release.resolve();
        await page.unroute(pattern);
      }
    }
    await folders.selectOption("processed");
    await navigateAndFind(page.locator("#open-folder"), child);
    await expect(folders.locator("option", {hasText:"sub-001"})).toHaveCount(1);
    await navigateAndFind(page.locator("#parent-folder"), parent);
  });
});

test("a pending folder change retires the old preview before discovery responds", async ({page}) => {
  await roleWorkspace(page, "new", async (_, root) => {
    const find = page.locator("#find-files"), preview = page.locator("#preview-workspace");
    const folder = page.locator("#folder-path"), save = page.locator("#save-workspace");
    const rawRoot = realpathSync(join(root, "raw")), newRoot = realpathSync(join(root, "processed"));
    await folder.fill(rawRoot);
    await find.click();
    await page.getByRole("button", {name:"Add MRI path"}).click();
    await page.getByLabel("MRI 1 path").fill("sub-{subject}/T1.nii");
    await preview.click();
    await expect(save).toBeVisible();
    await expect(save).toBeEnabled();

    const started = Promise.withResolvers(), release = Promise.withResolvers();
    await page.route("**/api/builder/discovery", async route => {
      if (route.request().method() !== "POST") return route.continue();
      const response = await route.fetch();
      started.resolve();
      await release.promise;
      await route.fulfill({response});
    });
    try {
      await folder.fill(newRoot);
      await find.click();
      await started.promise;
      expect(await save.isVisible()).toBe(false);
      expect(await preview.isDisabled()).toBe(true);
    } finally {
      release.resolve();
    }
    await expect(page.locator("#selected-root")).toHaveText(newRoot);
    await preview.click();
    await expect(save).toBeEnabled();
    await expect(page.locator("#workspace-yaml")).toHaveValue(new RegExp("processed"));
    await save.click();
    await expect(page.locator("#identity")).toHaveText("001");
    await page.getByRole("button", {name:"Next case", exact:true}).click();
    await expect(page.locator("#identity")).toHaveText("003");
  });
});
