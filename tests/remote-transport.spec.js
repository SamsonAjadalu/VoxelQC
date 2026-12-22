const {test, expect} = require("@playwright/test");
const {spawn} = require("node:child_process");
const {mkdtempSync, rmSync} = require("node:fs");
const {tmpdir} = require("node:os");
const {join} = require("node:path");
const {once} = require("node:events");

test("the remote transport carries viewer assets, navigation and persistent reviews", async ({page}) => {
  const root = mkdtempSync(join(tmpdir(), "voxelqc-transport-test-"));
  const worker = spawn(".venv/bin/python", ["tests/serve_remote_transport.py", root], {stdio:["ignore","ignore","pipe"]});
  try {
    const url = await new Promise((resolve, reject) => {
      let log = "";
      const timeout = setTimeout(() => reject(new Error("Remote transport startup timed out: " + log)), 15000);
      worker.stderr.on("data", chunk => {
        log += chunk;
        const match = log.match(/Running on (http:\/\/127\.0\.0\.1:\d+)/);
        if (match) {clearTimeout(timeout); resolve(match[1]);}
      });
      worker.once("exit", () => {clearTimeout(timeout); reject(new Error(log));});
      worker.once("error", error => {clearTimeout(timeout); reject(error);});
    });
    const button = name => page.getByRole("button", {name, exact:true});
    await page.goto(url);
    await expect(page.locator("#identity")).toContainText("001");
    await expect(page.locator("#scan-panes canvas")).toHaveCount(1);
    await expect(button("Pass")).toBeEnabled();
    await button("Flag").click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    await button("Next case").click();
    await expect(page.locator("#identity")).toContainText("visit-B");
    await button("Mosaic").click();
    await expect(page.locator("#scan-panes img")).toHaveCount(1);
    await expect(button("Pass")).toBeEnabled();
    await button("Previous case").click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    await page.reload();
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
  } finally {
    if (worker.exitCode === null && worker.signalCode === null) {
      const exited = once(worker, "exit");
      worker.kill("SIGTERM");
      await exited;
    }
    rmSync(root, {recursive:true, force:true});
  }
});
