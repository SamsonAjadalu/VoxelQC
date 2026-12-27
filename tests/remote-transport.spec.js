const {test, expect} = require("@playwright/test");
const {spawn} = require("node:child_process");
const {copyFileSync, mkdtempSync, rmSync, writeFileSync} = require("node:fs");
const {tmpdir} = require("node:os");
const {join} = require("node:path");
const {once} = require("node:events");

const transport = test.extend({
  viewer: async ({}, use) => {
    const root = mkdtempSync(join(tmpdir(), "voxelqc-transport-test-"));
    let worker;
    async function stop() {
      if (worker && worker.exitCode === null && worker.signalCode === null) {
        const exited = once(worker, "exit");
        worker.kill("SIGTERM");
        await exited;
      }
    }
    async function launch(port = "0") {
      await stop();
      worker = spawn(".venv/bin/python", ["tests/serve_remote_transport.py", root, port], {stdio:["ignore","ignore","pipe"]});
      return new Promise((resolve, reject) => {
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
    }
    try {
      await use({launch, stop, root});
    } finally {
      await stop();
      rmSync(root, {recursive:true, force:true});
    }
  },
});

transport("an offline Pass stays with the original scan when a replacement gets a rating", async ({page, context, viewer}) => {
  const url = await viewer.launch();
  const model = await (await page.request.get(url + "/api/workspace")).json();
  const [first] = model.tasks[0].cases;
  const review = url + "/api/review/" + first.id;
  const read = async () => (await page.request.get(review + "/context")).json();
  const original = await read();
  const button = name => page.getByRole("button", {name, exact:true});
  await page.goto(url + "/?case=" + first.id);
  await expect(button("Pass")).toBeEnabled();
  await context.setOffline(true);
  await button("Pass").click();
  await expect(button("Retry save")).toBeVisible();
  await context.setOffline(false);
  const visit = join(viewer.root, "data", "001", "visit-A");
  copyFileSync(join(visit, "mask.nii.gz"), join(visit, "anat.nii.gz"));
  await button("Next case").click();
  await expect(page.locator("#identity")).toContainText("visit-B");
  await button("Previous case").click();
  await expect(page.locator("#identity")).toContainText("visit-A");
  await expect(button("Pass")).toBeEnabled();
  expect((await read()).revision).not.toBe(original.revision);
  await page.locator("#rating-settings summary").click();
  const saved = page.waitForResponse(r => r.url() === review && r.request().method() === "PUT");
  await page.getByLabel("Coverage", {exact:true}).selectOption({label:"Partial"});
  expect((await saved).status()).toBe(200);
  expect((await read()).record).toMatchObject({status:"Unreviewed", ratings:{coverage:{label:"Partial"}}});
  const fresh = await context.newPage();
  await fresh.goto(await viewer.launch());
  await expect(fresh.locator("#reviewbar strong")).toHaveText("Unreviewed");
  await fresh.locator("#rating-settings summary").click();
  await expect(fresh.getByLabel("Coverage", {exact:true}).locator("option:checked")).toHaveText("Partial");
});

transport("the remote transport carries viewer assets, navigation and persistent reviews", async ({page, viewer}) => {
  const button = name => page.getByRole("button", {name, exact:true});
  const url = await viewer.launch();
  const image = page.waitForResponse(r => r.url().includes("/api/assets/") && r.ok());
  await page.goto(url);
  expect((await image).headers()["cache-control"]).toBe("private, no-store");
  expect((await page.request.get(url + "/api/workspace")).headers()["cache-control"]).toBe("private, no-store");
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
});

transport("offline and lost-response saves retain their decision and notes until confirmed", async ({page, context, viewer}) => {
  const url = await viewer.launch();
  await page.goto(url);
  const button = name => page.getByRole("button", {name, exact:true});
  const pending = page.locator("#review-pending"), error = page.locator("#review-errors");
  const notes = page.getByLabel("Optional notes");
  const workspace = async () => (await page.request.get(url + "/api/workspace")).json();
  const id = (await workspace()).tasks[0].cases[0].id;
  const review = url + "/api/review/" + id;
  await expect(button("Pass")).toBeEnabled();

  await context.setOffline(true);
  await button("Flag").click();
  await expect(button("Retry save")).toBeVisible();
  await expect(pending).toContainText("Pending · Flagged");
  await expect(error).toContainText("lost contact");
  await expect(error).toContainText("copy pending notes before closing this tab");
  await expect(page.locator("#reviewbar strong")).toHaveText("Unreviewed");
  await context.setOffline(false);
  expect((await workspace()).reviews[id]).toBeUndefined();
  await button("Retry save").click();
  await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
  await expect(pending).toBeEmpty();

  await page.getByText("Flag details (optional)", {exact:true}).click();
  await page.getByLabel("Flag reason").selectOption("Other");
  const text = "Left margin cropped.\nInspect the inferior slices.";
  await notes.fill(text);
  await context.setOffline(true);
  await button("Save details").click();
  await expect(button("Retry save")).toBeVisible();
  await expect(pending).toContainText("Other");
  await expect(pending.locator("p")).toHaveText(text);
  await expect(notes).toHaveValue(text);
  await context.setOffline(false);
  expect((await workspace()).reviews[id].notes).toBe("");

  const sent = Promise.withResolvers();
  await page.route(review, async route => {
    const response = await route.fetch();
    sent.resolve(await response.json());
    await route.abort("connectionreset");
  }, {times:1});
  await button("Retry save").click();
  expect(await sent.promise).toMatchObject({status:"Flagged", reason:"Other", notes:text});
  await expect(button("Retry save")).toBeVisible();
  await expect(pending.locator("p")).toHaveText(text);
  await expect(error).toContainText("Only reviews that reached the server");
  expect((await workspace()).reviews[id].notes).toBe(text);
  await button("Next case").click();
  await expect(pending.locator("p")).toHaveText(text);
  const blocked = Promise.withResolvers();
  await page.route(review, route => blocked.resolve(route), {times:1});
  await button("Retry save").click();
  const retry = await blocked.promise;
  await expect(pending.locator("p")).toHaveText(text);
  await retry.continue();
  await expect(pending).toBeEmpty();
  await expect(error).toBeEmpty();

  // A new job and new browser tab can recover only the data stored on the server.
  await button("Previous case").click();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await expect(notes).toHaveValue(text);
  await viewer.stop();
  await notes.fill("Unsaved note after shutdown");
  await button("Save details").click();
  await expect(pending).toContainText("Unsaved note after shutdown");
  await expect(button("Retry save")).toBeVisible();
  const fresh = await context.newPage();
  await fresh.goto(await viewer.launch());
  await expect(fresh.locator("#reviewbar strong")).toHaveText("Flagged");
  await fresh.getByText("Flag details (optional)", {exact:true}).click();
  await expect(fresh.getByLabel("Optional notes")).toHaveValue(text);
  await expect(fresh.getByLabel("Flag reason")).toHaveValue("Other");
  await expect(notes).toHaveValue("Unsaved note after shutdown");
});

transport("a fresh TLS relay resumes the last started subset after a worker restart", async ({page, viewer}) => {
  const first = await viewer.launch();
  await page.goto(first + "/group?task=Participants");
  await page.getByRole("checkbox", {name:"Select row 1 for review"}).check();
  await page.locator("#queue-selection").click();
  await expect(page.locator("#queue-unreviewed")).toHaveText("Start unreviewed (2)");
  await page.locator("#queue-unreviewed").click();
  await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
  await expect(page.locator("#identity")).toHaveText("001 / visit-A");
  await page.getByRole("button", {name:"Pass", exact:true}).click();
  await page.locator("#group-link").click();
  await expect(page.locator("#queue-preview")).toContainText("1 passed");
  await page.evaluate(() => sessionStorage.clear());

  const second = await viewer.launch();
  await page.goto(second + "/group?task=Participants");
  await expect(page.locator("#saved-progress")).toContainText("2 scans · 1 reviewed · 1 remaining");
  await page.locator("#saved-continue").click();
  await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
  await expect(page.locator("#identity")).toHaveText("001 / visit-B");
  await page.getByRole("button", {name:"Flag", exact:true}).click();
  await page.locator("#group-link").click();
  // The expanded queue offers this tab's resume action. Collapse it to
  // reach the saved workspace queue without two competing resume buttons.
  await expect(page.locator("#queue-resume")).toBeVisible();
  await expect(page.locator("#saved-queue")).toBeHidden();
  await page.locator("#review-queue > summary").click();
  await expect(page.locator("#saved-queue")).toBeVisible();
  await expect(page.locator("#saved-progress")).toContainText("2 reviewed · 0 remaining");
  await expect(page.locator("#saved-continue")).toHaveText("Review again");
  await page.locator("#saved-dismiss").click();
  await expect(page.locator("#saved-queue")).toBeHidden();
  const {reviews} = await (await page.request.get(second + "/api/workspace")).json();
  expect(Object.values(reviews).map(r => r.status).sort()).toEqual(["Flagged", "Passed"]);
});

transport("same-port TLS worker restart accepts unchanged inputs and rejects stale metadata",
  async ({page, viewer}) => {
    const origin = await viewer.launch();
    const port = new URL(origin).port;
    await page.goto(origin);
    await expect(page.locator("#pass-review")).toBeEnabled();
    await expect(page.locator("#metadata")).toContainText("East");
    const id = (await (await page.request.get(origin + "/api/workspace")).json()).tasks[0].cases[0].id;
    const review = origin + "/api/review/" + id;
    const submit = async selector => {
      const submitted = page.waitForResponse(r => r.url() === review && r.request().method() === "PUT");
      await page.locator(selector).click();
      return (await submitted).status();
    };
    expect(await viewer.launch(port)).toBe(origin);
    expect(await submit("#flag-review")).toBe(200);
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    writeFileSync(join(viewer.root, "data/qc/participants.csv"), "id,site,expert_rating\n001,West,Severe\n");
    expect(await viewer.launch(port)).toBe(origin);
    expect(await submit("#pass-review")).toBe(409);
    expect((await (await page.request.get(review + "/context")).json()).record.status).toBe("Flagged");
    await page.reload();
    await expect(page.locator("#metadata")).toContainText("West");
    expect(await submit("#pass-review")).toBe(200);
    expect(await (await page.request.get(origin + "/api/export.csv")).text()).toContain(",001,visit-A,,Passed,");
  });
