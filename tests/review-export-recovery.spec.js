const {test, expect} = require("@playwright/test");
const {readFile} = require("node:fs/promises");

const button = (page, name) => page.getByRole("button", {name, exact:true});

test("the renamed workspace carries forward a draft and reads the existing inspector preference", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const id = workspace.tasks.find(task => task.name === "Anatomy").cases[0].id;
  const draftKey = "flagDraft:" + JSON.stringify([workspace.config_file, workspace.dataset_root, id]);
  await page.setViewportSize({width:1280, height:900});
  await page.addInitScript(key => {
    sessionStorage.setItem("neuroqc." + key, JSON.stringify({reason:"Other", notes:"Unsaved review"}));
    localStorage.setItem("neuroqc.group.rowDetails.wide", "closed");
  }, draftKey);
  await page.goto("/");
  await expect(page).toHaveTitle("VoxelQC");
  await expect.poll(() => page.evaluate(key => JSON.parse(sessionStorage.getItem("voxelqc." + key)), draftKey))
    .toEqual({reason:"Other", notes:"Unsaved review"});
  await page.evaluate(key => sessionStorage.removeItem("voxelqc." + key), draftKey);
  await page.goto("/group?task=Group+QC");
  await expect(page.getByRole("button", {name:"Row details", exact:true})).toHaveAttribute("aria-expanded", "false");
  await expect(page).toHaveTitle(/VoxelQC$/);
  expect(await page.evaluate(key => sessionStorage.getItem("voxelqc." + key), draftKey)).toBeNull();
});

test("a saved reason removed from the configuration survives note edits and conflict recovery", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const id = workspace.tasks.find(task => task.name === "Anatomy").cases[0].id;
  const url = "/api/review/" + id;
  const original = {status:"Unreviewed", reason:"", notes:"", evidence:null, ...workspace.reviews[id]};
  const flagged = {status:"Flagged", reason:"Retired category", notes:"Initial"};
  const reason = page.getByRole("combobox", {name:"Flag reason"});
  const notes = page.getByRole("textbox", {name:"Optional notes"});
  try {
    await request.put(url, {data:{...flagged, evidence:null}});
    await page.goto("/");
    await page.getByText("Flag details (optional)", {exact:true}).click();
    await expect(reason).toHaveValue(flagged.reason);
    await notes.fill("Notes-only correction");
    const saved = page.waitForResponse(r => r.url().endsWith(url) && r.status() === 200);
    await button(page, "Save details").click();
    expect(await (await saved).json()).toEqual({...flagged, notes:"Notes-only correction"});

    await request.put(url, {data:{...flagged, reason:"Second retired category"}});
    await notes.fill("Local draft");
    await button(page, "Save details").click();
    await button(page, "Use saved review").click();
    await expect(reason).toHaveValue("Second retired category");
    await expect(notes).toHaveValue("Initial");
    await expect(reason.locator('option[value="Retired category"]')).toHaveCount(0);
  } finally {
    await request.put(url, {data:original});
  }
});

test("returning to a failed flag edit restores the attempted details and retry saves them", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const id = workspace.tasks.find(task => task.name === "Anatomy").cases[0].id;
  const url = "/api/review/" + id;
  const original = {status:"Unreviewed", reason:"", notes:"", evidence:null, ...workspace.reviews[id]};
  const flagged = {status:"Flagged", reason:"Other", notes:"Initial note"};
  const corrected = {...flagged, notes:"Corrected note"};
  const notes = page.getByRole("textbox", {name:"Optional notes"});
  try {
    await request.put(url, {data:{...flagged, evidence:null}});
    await page.goto("/");
    await page.getByText("Flag details (optional)", {exact:true}).click();
    await notes.fill(corrected.notes);
    await page.route("**" + url, route => route.fulfill({status:500, json:{error:"Save failed"}}), {times:1});
    await button(page, "Save details").click();
    await expect(button(page, "Retry save")).toBeVisible();
    await button(page, "Next case").click();
    await button(page, "Previous case").click();
    await page.getByText("Flag details (optional)", {exact:true}).click();
    await expect(notes).toHaveValue(corrected.notes);
    const saved = page.waitForResponse(r => r.url().endsWith(url) && r.status() === 200);
    await button(page, "Retry save").click();
    expect(await (await saved).json()).toEqual(corrected);
    await expect(notes).toHaveValue(corrected.notes);
    expect((await (await request.get("/api/workspace")).json()).reviews[id]).toEqual(corrected);
  } finally {
    await request.put(url, {data:original});
  }
});

test("CSV failure keeps the workspace open and retry downloads the saved records", async ({page, request}) => {
  await page.goto("/");
  await button(page, "Next case").click();
  const identity = await page.locator("#identity").innerText();
  await page.route("**/api/export.csv", route => route.fulfill({status:503, json:{error:"Try again"}}));
  await page.locator("#csv").press("Enter");
  await expect(page.locator("#csv-status")).toContainText("Could not export reviews. Try again");
  await expect(page.locator("#identity")).toHaveText(identity);
  await expect(page.locator("#csv")).toBeFocused();
  await page.unroute("**/api/export.csv");

  await page.route("**/api/review/*", route => route.fulfill({
    status:503, contentType:"text/html", body:"<html><title>Unavailable</title></html>",
  }));
  await button(page, "Flag").click();
  await expect(page.locator("#review-errors")).toContainText("HTTP 503");
  await expect(button(page, "Dismiss")).toBeVisible();
  await button(page, "Next case").click();
  const nextIdentity = await page.locator("#identity").innerText();
  await button(page, "Flag").click();
  await expect(page.getByRole("button", {name:"Dismiss"})).toHaveCount(2);
  const download = page.waitForEvent("download");
  await page.locator("#csv").press("Enter");
  const file = await download;
  expect(file.suggestedFilename()).toBe("voxelqc_reviews.csv");
  expect(await readFile(await file.path())).toEqual(await (await request.get("/api/export.csv")).body());
  await expect(page.locator("#csv-status")).toContainText("2 review changes remain unsaved");
  await button(page, "Dismiss").first().press("Enter");
  await expect(page.locator("#csv-status")).toContainText("1 review change remains unsaved");
  let captureRetry;
  const retried = new Promise(resolve => { captureRetry = resolve; });
  await page.route("**/api/review/*", route => captureRetry(route), {times:1});
  await expect(button(page, "Pass")).toBeEnabled();
  await button(page, "Retry save").press("Enter");
  const retry = await retried;
  await expect(button(page, "Pass")).toBeFocused();
  await expect(page.locator("#csv-status")).toContainText("1 review change remains unsaved");
  await retry.fulfill({json:{status:"Flagged", reason:"", notes:""}});
  await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
  await expect(page.locator("#csv-status")).toHaveText("CSV downloaded.");
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#identity")).toHaveText(nextIdentity);
});

test("CSV export includes reviews queued while the first save is still pending", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const anatomy = workspace.tasks.find(task => task.name === "Anatomy");
  const target = anatomy.cases[0];
  const url = "/api/review/" + target.id;
  const empty = {status:"Unreviewed", reason:"", notes:"", evidence:null};
  const original = {...empty, ...workspace.reviews[target.id]};
  const started = Promise.withResolvers(), gate = Promise.withResolvers();
  try {
    await request.put(url, {data:empty});
    await page.goto("/");
    await page.route("**" + url, async route => {
      if (route.request().postDataJSON().status === "Passed") {
        started.resolve();
        await gate.promise;
      } else {
        // Keep the second write behind the first long enough to observe a premature export.
        await new Promise(resolve => setTimeout(resolve, 250));
      }
      await route.continue();
    });
    await expect(button(page, "Export image")).toBeVisible();
    await button(page, "Pass").click();
    await started.promise;
    const download = page.waitForEvent("download");
    await page.locator("#csv").click();
    await button(page, "Flag").click();
    gate.resolve();
    const csv = await readFile(await (await download).path(), "utf-8");
    const prefix = [workspace.dataset, anatomy.name, ...target.key].join(",") + ",";
    const row = csv.split("\r\n").find(line => line.startsWith(prefix));
    expect(row).toContain(prefix + "Flagged,,,");
    expect(row).toContain('""mode"": ""mosaic""');
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
  } finally {
    gate.resolve();
    await request.put(url, {data:original});
  }
});

test("a keyboard retry while the image is loading retains safe focus on the case toolbar", async ({page, request}) => {
  const data = await (await request.get("/api/workspace")).json();
  const id = data.tasks.find(t => t.name === "Anatomy").cases[0].id;
  const started = Promise.withResolvers(), paint = Promise.withResolvers();
  const retried = Promise.withResolvers();
  await page.route("**/api/mosaic/**", async route => {
    started.resolve();
    await paint.promise;
    await route.continue();
  });
  await page.route("**/api/review/" + id, route =>
    route.fulfill({status:503, json:{error:"Offline"}}), {times:1});
  try {
    await page.goto("/?case=" + id);
    await started.promise;
    await button(page, "Flag").click();
    await expect(button(page, "Retry save")).toBeVisible();
    await page.route("**/api/review/" + id, route => retried.resolve(route), {times:1});
    await button(page, "Retry save").press("Enter");
    const retry = await retried.promise;
    await expect(button(page, "Pass")).toBeDisabled();
    await expect(page.locator("#case-toolbar")).toBeFocused();
    paint.resolve();
    await expect(button(page, "Pass")).toBeEnabled();
    await expect(page.locator("#case-toolbar")).toBeFocused();
    await retry.fulfill({json:{status:"Flagged", reason:"", notes:""}});
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    await page.keyboard.press("ArrowRight");
    await expect(page.locator("#identity")).toHaveText("001 / visit-B");
  } finally {
    paint.resolve();
  }
});
