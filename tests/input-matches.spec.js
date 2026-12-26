const {test, expect} = require("@playwright/test");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {readFile, writeFile} = require("node:fs/promises");

test("Config follows the selected MRI task and shows where a figure or timeline is missing", async ({page}) => {
  await page.goto("/");
  await page.locator("#workspace-source > summary").click();
  const summary = page.locator("#input-matches");
  await expect(summary).toBeHidden();
  await page.locator("#task").selectOption("MRI with supporting figures");
  await expect(summary).toContainText("Carpet plot · 2 of 2 cases linked");
  await expect(summary).toContainText("Motion plot · 1 of 2 cases linked · 1 missing");
  await summary.getByRole("button", {name:"Show examples"}).click();
  await expect(summary.getByRole("listitem")).toContainText("Motion plot · Missing link · Subject 002");
  await page.locator("#task").selectOption("Time series");
  await expect(summary).toContainText("Timeline · Processed · 1 of 2 cases linked · 1 missing");
  await expect(summary).not.toContainText("Motion plot");
  await summary.getByRole("button", {name:"Show examples"}).click();
  await expect(summary.getByRole("listitem")).toContainText("Processed · Missing link · Subject 002");
  await page.locator("#task").selectOption("Anatomy");
  await expect(summary).toBeHidden();
});

test("flag examples and shared report counts agree in Config and preview without affecting reviews", async ({page}, testInfo) => {
  const file = name => testInfo.outputPath(name);
  const config = `tasks:
  Reports:
    figures:
      - {name: Main, path: "{subject}-{run}.png"}
      - {name: Summary, path: "{subject}.jpg"}
    flag_list: alerts.csv
  Separate:
    figures:
      - {name: Other, path: "{subject}.jpg"}
`;
  const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAAAAACMmsGiAAAAEElEQVR4nGMsZWBgYGJAIQAJEwB9CmTLIgAAAABJRU5ErkJggg==", "base64");
  await writeFile(file("workspace.yaml"), config);
  await writeFile(file("alerts.csv"), "subject,run,reason\n001,,Check\n001,01,Details\n001,1,Wrong run\n<img>,,Other\n");
  for (const name of ["001-01.png", "001-02.png", "002-01.png", "001.jpg"]) await writeFile(file(name), png);
  const server = spawn(".venv/bin/python", ["-m", "voxelqc", file("workspace.yaml"), "--port", "0",
    "--state", file("state"), "--cache", file("cache")], {stdio:["ignore", "ignore", "pipe"]});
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
    await page.goto(origin);
    await page.getByRole("button", {name:"Pass", exact:true}).click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
    await page.locator("#workspace-source > summary").click();
    async function checkMatches() {
      const summary = page.locator("#input-matches");
      await expect(summary).toContainText("2 of 4 rows matched · 2 unmatched · 1 covering multiple cases · 2 distinct cases");
      await expect(summary).toContainText("Summary · 2 of 3 cases linked · 1 missing · 1 linked file · 1 shared");
      await expect(summary.locator("ul")).toBeHidden();
      await summary.getByRole("button", {name:"Show examples"}).click();
      await expect(summary.locator("ul")).toContainText("Subject 001 · Session (any) · Run 1");
      await expect(summary.locator("ul")).toContainText("Subject 001 · Session (any) · Run (any) · 2 cases");
      await expect(summary.locator("ul")).toContainText("Subject <img>");
      await expect(summary.locator("img")).toHaveCount(0);
      await summary.getByRole("button", {name:"Hide examples"}).click();
      await expect(summary.locator("ul")).toBeHidden();
    }
    await checkMatches();
    await page.locator("#edit-workspace").click();
    await page.locator("#preview-workspace").click();
    await checkMatches();
    await page.locator("#preview-task").selectOption("Separate");
    await expect(page.locator("#input-matches")).not.toContainText("alerts.csv");
    await page.locator("#save-workspace").click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
    expect(await readFile(file("workspace.yaml"), "utf8")).toEqual(config);
  } finally {
    if (server.pid && server.exitCode === null && server.signalCode === null) {
      const closed = once(server, "exit");
      server.kill();
      await closed;
    }
  }
});
