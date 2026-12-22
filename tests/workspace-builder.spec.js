const {test, expect} = require("@playwright/test");
const {spawn} = require("node:child_process");
const {mkdtempSync, rmSync, readFileSync} = require("node:fs");
const {tmpdir} = require("node:os");
const {join} = require("node:path");
const {once} = require("node:events");

const raw = "sub-{subject}/ses-{session}/anat/sub-{subject}_ses-{session}_T1w.nii.gz";
const mask = "sub-{subject}/ses-{session}/anat/sub-{subject}_ses-{session}_mask.nii.gz";
const figure = "sub-{subject}/ses-{session}/qc.png";

test("the no-config CLI discovers files, previews missing layers, and opens the saved workspace", async ({page}) => {
  const root = mkdtempSync(join(tmpdir(), "voxelqc-builder-test-"));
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
  try {
    const url = await start(["tests/serve_builder.py", root]);
    await page.goto(url);
    await expect(page.getByRole("heading", {name:"New workspace"})).toBeVisible();
    await page.getByRole("button", {name:"Use this folder and find files"}).click();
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
