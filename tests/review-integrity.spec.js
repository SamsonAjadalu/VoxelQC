const {test, expect} = require("@playwright/test");
const {readFileSync, writeFileSync} = require("node:fs");
const {join} = require("node:path");

const button = (page, name) => page.getByRole("button", {name, exact:true});
const status = page => page.locator("#reviewbar strong");
const blank = {status:"Unreviewed", reason:"", notes:"", evidence:null};

const reviewTest = test.extend({
  scan:async ({page, request}, use) => {
    const model = await (await request.get("/api/workspace")).json();
    const first = model.tasks.find(task => task.name === "Manual ratings").cases.find(c => c.key[1] === "visit-B");
    const url = "/api/review/" + first.id;
    const context = async () => (await request.get(url + "/context")).json();
    const update = async fields => {
      const {revision} = await context();
      const result = await request.put(url, {data:{...fields, review_revision:revision}});
      expect(result.ok(), await result.text()).toBeTruthy();
    };
    const ratings = {coverage:null, motion:null, confidence:null};
    await update({...blank, ratings});
    const image = join(model.dataset_root, ...first.key.filter(Boolean), "anat.nii.gz");
    let previous;
    const replace = () => {
      previous = readFileSync(image);
      writeFileSync(image, readFileSync(join(model.dataset_root, "001/visit-A/shifted.nii.gz")));
    };
    const open = async () => {
      await page.goto("/?case=" + first.id);
      await expect(button(page, "Pass")).toBeEnabled();
    };
    const write = () => page.waitForResponse(r => r.url().endsWith(url) && r.request().method() === "PUT");
    const rate = async label => {
      const field = page.getByLabel("Coverage", {exact:true});
      if (!await field.isVisible()) await page.locator("#rating-settings summary").click();
      const saved = write();
      await field.selectOption({label});
      const response = await saved;
      expect(response.status()).toBe(200);
      await page.locator("#rating-settings summary").click();
      return response.request().postDataJSON();
    };
    try {
      await use({url, open, update, context, replace, write, rate});
    } finally {
      if (previous) writeFileSync(image, previous);
      const original = model.reviews[first.id];
      await update({...blank, ...original, ratings:{...ratings, ...original?.ratings}});
    }
  },
});

reviewTest("review requests remember the latest confirmed generation across decisions", async ({page, scan}) => {
  await scan.update({status:"Flagged", notes:"Saved"});
  await scan.open();
  for (const decision of ["Pass", "Flag"]) {
    const {generation} = await scan.context();
    const pending = scan.write();
    await button(page, decision).click();
    const response = await pending;
    expect(response.status()).toBe(200);
    expect(await response.request().headerValue("X-VoxelQC-Review-Generation")).toBe(String(generation));
    await expect(status(page)).toHaveText(decision === "Pass" ? "Passed" : "Flagged");
  }
});

reviewTest("reloading a replaced scan retires the rejected Pass and keeps the old draft readable", async ({page, scan}) => {
  await scan.update({status:"Flagged", notes:"Saved"});
  await scan.open();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await page.getByLabel("Optional notes").fill("Check prior scan");
  const old = await scan.context();
  scan.replace();
  const rejected = scan.write();
  await button(page, "Pass").click();
  expect((await rejected).status()).toBe(409);
  await button(page, "Reload case").click();
  await expect(button(page, "Pass")).toBeEnabled();
  await expect(status(page)).toHaveText("Unreviewed");
  const payload = await scan.rate("Partial");
  expect(payload.review_revision).not.toBe(old.revision);
  expect(payload).not.toHaveProperty("status");
  expect((await scan.context()).record).toMatchObject({status:"Unreviewed", ratings:{coverage:{label:"Partial"}}});
  await expect(page.locator("#review-errors")).toBeEmpty();
  await page.reload();
  await page.getByText("Unsaved draft from a previous scan").click();
  await expect(page.getByText("Check prior scan")).toBeVisible();
  await button(page, "Flag").click();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  await expect(page.getByLabel("Optional notes")).toHaveValue("");
});

reviewTest("a delayed success applies only to the original input revision", async ({page, scan}) => {
  await scan.open();
  const committed = Promise.withResolvers(), release = Promise.withResolvers();
  await page.route("**" + scan.url, async route => {
    const response = await route.fetch();
    committed.resolve(response.status());
    await release.promise;
    await route.fulfill({response});
  }, {times:1});
  try {
    const reply = scan.write();
    await button(page, "Pass").click();
    expect(await committed.promise).toBe(200);
    await button(page, "Next case").click();
    await expect(button(page, "Pass")).toBeEnabled();
    scan.replace();
    await button(page, "Previous case").click();
    await expect(button(page, "Pass")).toBeEnabled();
    expect((await scan.context()).record).toBeNull();
    release.resolve();
    await reply;
    // A subsequent save waits for the delayed callback to finish.
    const payload = await scan.rate("Partial");
    expect(payload.expected.status).toBe("Unreviewed");
    await expect(status(page)).toHaveText("Unreviewed");
    expect((await scan.context()).record.status).toBe("Unreviewed");
  } finally {
    release.resolve();
  }
});

reviewTest("a lost Pass reply cannot restore a decision another session has cleared", async ({page, scan}) => {
  await scan.open();
  await page.route("**" + scan.url, async route => {
    expect((await route.fetch()).status()).toBe(200);
    await route.abort("connectionreset");
  }, {times:1});
  await button(page, "Pass").click();
  await expect(button(page, "Retry save")).toBeVisible();
  expect((await scan.context()).record.status).toBe("Passed");
  await scan.update(blank);
  const retried = scan.write();
  await button(page, "Retry save").click();
  expect((await (await retried).json()).status).toBe("Unreviewed");
  await expect(page.locator("#review-pending")).toBeEmpty();
  await expect(status(page)).toHaveText("Unreviewed");
  expect((await scan.context()).record).toBeNull();
});

reviewTest("a score cannot resubmit a failed decision and replacement does not retain a pending retry", async ({page, scan}) => {
  await scan.open();
  await page.route("**" + scan.url, route => route.fulfill({status:503, json:{error:"Interrupted"}}), {times:1});
  await button(page, "Pass").click();
  await expect(button(page, "Retry save")).toBeVisible();
  expect(await scan.rate("Complete")).not.toHaveProperty("status");
  await expect(button(page, "Retry save")).toBeVisible();
  await button(page, "Next case").click();
  scan.replace();
  await button(page, "Previous case").click();
  await expect(button(page, "Pass")).toBeEnabled();
  await expect(button(page, "Retry save")).toHaveCount(0);
  expect(await scan.rate("Partial")).not.toHaveProperty("status");
  expect((await scan.context()).record.status).toBe("Unreviewed");
});

reviewTest("accepting a saved note preserves a rating confirmed after the conflict", async ({page, scan}) => {
  await scan.update({status:"Flagged", notes:"Original"});
  await scan.open();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  const notes = page.getByLabel("Optional notes");
  await notes.fill("Proposed");
  await scan.update({status:"Flagged", notes:"Correction"});
  await button(page, "Save details").click();
  await expect(button(page, "Use saved review")).toBeVisible();
  await scan.rate("Complete");
  await expect(page.locator("#review-pending")).toBeEmpty();
  await button(page, "Use saved review").click();
  await expect(notes).toHaveValue("Correction");
  expect((await scan.context()).record.ratings.coverage.label).toBe("Complete");
  await page.locator("#rating-settings summary").click();
  await expect(page.getByLabel("Coverage", {exact:true}).locator("option:checked")).toHaveText("Complete");
});

reviewTest("accepting a saved rating preserves a Pass confirmed after the conflict", async ({page, scan}) => {
  await scan.open();
  await scan.update({ratings:{coverage:{label:"Partial"}}});
  await page.locator("#rating-settings summary").click();
  const coverage = page.getByLabel("Coverage", {exact:true});
  await coverage.selectOption({label:"Complete"});
  await expect(button(page, "Use saved review")).toBeVisible();
  await button(page, "Pass").click();
  await expect(status(page)).toHaveText("Passed");
  await button(page, "Use saved review").click();
  expect((await scan.context()).record.status).toBe("Passed");
  await expect(coverage.locator("option:checked")).toHaveText("Partial");
  await expect(status(page)).toHaveText("Passed");
});

for (const first of ["note", "rating"]) {
  reviewTest(`two conflicts keep the latest review when accepting the saved ${first} first`, async ({page, scan}) => {
    await scan.update({status:"Flagged", notes:"Original"});
    await scan.open();
    await page.getByText("Flag details (optional)", {exact:true}).click();
    const notes = page.getByLabel("Optional notes");
    await notes.fill("Proposed");
    await scan.update({status:"Flagged", notes:"Correction"});
    await button(page, "Save details").click();
    const accept = button(page, "Use saved review");
    await expect(accept).toHaveCount(1);
    await scan.update({ratings:{coverage:{label:"Partial"}}});
    await page.locator("#rating-settings summary").click();
    const coverage = page.getByLabel("Coverage", {exact:true});
    await coverage.selectOption({label:"Complete"});
    await expect(accept).toHaveCount(2);
    await accept.nth(first === "note" ? 0 : 1).click();
    await accept.click();
    await expect(notes).toHaveValue("Correction");
    await expect(coverage.locator("option:checked")).toHaveText("Partial");
  });
}

reviewTest("rating refreshes untouched notes and a simultaneous edit to the same note conflicts", async ({page, scan}) => {
  await scan.update({status:"Flagged", reason:"Other", notes:"Initial"});
  await scan.open();
  await page.getByText("Flag details (optional)", {exact:true}).click();
  const notes = page.getByLabel("Optional notes");
  await expect(notes).toHaveValue("Initial");
  await scan.update({status:"Flagged", notes:"Dropout"});
  await scan.rate("Partial");
  await expect(notes).toHaveValue("Dropout");
  await page.getByLabel("Flag reason").selectOption("");
  const changed = scan.write();
  await button(page, "Save details").click();
  const saved = await changed;
  expect(saved.request().postDataJSON()).not.toHaveProperty("notes");
  expect(await saved.json()).toMatchObject({reason:"", notes:"Dropout"});
  await notes.fill("Local draft");
  await scan.update({status:"Flagged", notes:"Another correction"});
  await scan.rate("Complete");
  await expect(notes).toHaveValue("Local draft");
  const conflict = scan.write();
  await button(page, "Save details").click();
  expect((await conflict).status()).toBe(409);
  await expect(page.locator("#review-errors")).toContainText("Another correction");
  expect((await scan.context()).record.notes).toBe("Another correction");
});

for (const nextAction of ["save", "rate", "reload"]) {
  reviewTest(`an acknowledged draft corrected by another reviewer survives retry and ${nextAction}`, async ({page, scan}) => {
    await scan.update({status:"Flagged", notes:"Original"});
    await scan.open();
    await page.getByText("Flag details (optional)", {exact:true}).click();
    const notes = page.getByLabel("Optional notes");
    const reason = page.getByLabel("Flag reason");
    await notes.fill("Local");
    await reason.selectOption("Other");
    await page.route("**" + scan.url, async route => {
      expect((await route.fetch()).status()).toBe(200);
      await route.abort();
    }, {times:1});
    await button(page, "Save details").click();
    await expect(button(page, "Retry save")).toBeVisible();
    expect((await scan.context()).record).toMatchObject({notes:"Local", reason:"Other"});
    await scan.update({status:"Flagged", notes:"Remote", reason:""});
    const retry = scan.write();
    await button(page, "Retry save").click();
    expect((await retry).status()).toBe(200);
    await expect(page.locator("#review-pending")).toBeEmpty();
    if (nextAction === "rate") await scan.rate("Complete");
    if (nextAction === "reload") {
      await page.reload();
      await page.getByText("Flag details (optional)", {exact:true}).click();
    }
    await expect(page.locator("[data-flag-draft]")).toBeVisible();
    await expect(notes).toHaveValue("Local");
    await expect(reason).toHaveValue("Other");
    const saving = scan.write();
    await button(page, "Save details").click();
    expect((await saving).status()).toBe(409);
    await expect(page.locator("#review-errors")).toContainText("Remote");
    await expect(page.locator("#review-errors")).toContainText("Local");
    await button(page, "Use saved review").click();
    await expect(notes).toHaveValue("Remote");
    await expect(reason).toHaveValue("");
    await expect(page.locator("[data-flag-draft]")).toBeHidden();
  });
}

for (const editReason of [true, false]) {
  const local = editReason ? "reason" : "notes";
  const external = editReason ? "notes" : "reason";
  reviewTest(`a rating keeps the draft ${local} and refreshes another tab's ${external}`, async ({page, scan}) => {
    await scan.update({status:"Flagged", reason:"Other", notes:"Initial"});
    await scan.open();
    await page.getByText("Flag details (optional)", {exact:true}).click();
    const notes = page.getByLabel("Optional notes");
    const reason = page.getByLabel("Flag reason");
    const latest = {notes:"Corrected note", reason:""};
    if (editReason) await reason.selectOption(latest.reason);
    else await notes.fill(latest.notes);
    await scan.update({status:"Flagged", [external]:latest[external]});
    await scan.rate("Partial");
    await expect(notes).toHaveValue(latest.notes);
    await expect(reason).toHaveValue(latest.reason);
    await expect(page.getByText("Unsaved draft", {exact:true})).toBeVisible();
    const changed = scan.write();
    await button(page, "Save details").click();
    const response = await changed;
    expect(response.status()).toBe(200);
    expect(response.request().postDataJSON()).not.toHaveProperty(external);
    expect((await scan.context()).record).toMatchObject(latest);
    await expect(page.getByText("Unsaved draft", {exact:true})).toBeHidden();
  });
}

reviewTest("a decision queued behind a rating compares against the review visible at click time", async ({page, scan}) => {
  await scan.open();
  await scan.update({status:"Flagged", notes:"New flag in another tab"});
  const held = Promise.withResolvers();
  await page.route("**" + scan.url, route => held.resolve(route), {times:1});
  await page.locator("#rating-settings summary").click();
  await page.getByLabel("Coverage", {exact:true}).selectOption({label:"Complete"});
  const rating = await held.promise;
  await expect(status(page)).toHaveText("Unreviewed");
  await button(page, "Pass").click();
  await rating.continue();
  await expect(page.locator("#review-errors")).toContainText("New flag in another tab");
  expect((await scan.context()).record).toMatchObject({status:"Flagged", ratings:{coverage:{label:"Complete"}}});
});

for (const change of ["decision", "score"]) {
  reviewTest(`two rapid changes to a ${change} behind a pending rating cannot clear an unseen edit`, async ({page, scan}) => {
    await scan.open();
    const decision = change === "decision";
    const external = decision ? {status:"Flagged"} : {ratings:{confidence:{score:10}}};
    await scan.update(external);

    // Delay another control's response, which will include the unseen edit.
    const held = Promise.withResolvers();
    await page.route("**" + scan.url, route => held.resolve(route), {times:1});
    await page.locator("#rating-settings summary").click();
    await page.getByLabel("Coverage", {exact:true}).selectOption({label:"Partial"});
    const rating = await held.promise;
    if (decision) {
      await button(page, "Pass").click();
      await button(page, "Pass").click();
    } else {
      const confidence = page.getByLabel("Confidence", {exact:true});
      await confidence.selectOption({label:"5"});
      await confidence.selectOption("");
    }
    const queued = page.waitForResponse(response => {
      if (!response.url().endsWith(scan.url) || response.request().method() !== "PUT") return false;
      return !response.request().postDataJSON().ratings?.coverage;
    });
    await rating.continue();
    expect((await queued).status()).toBe(409);
    await button(page, "Use saved review").click();
    expect((await scan.context()).record).toMatchObject({
      ...external, ratings:{...external.ratings, coverage:{label:"Partial"}},
    });
  });
}

reviewTest("a pending score change cannot silently accept another tab's correction returned by a retry", async ({page, scan}) => {
  await scan.open();
  await page.route("**" + scan.url, async route => {
    expect((await route.fetch()).status()).toBe(200);
    await route.abort("connectionreset");
  }, {times:1});
  const coverage = page.getByLabel("Coverage", {exact:true});
  await page.locator("#rating-settings summary").click();
  await coverage.selectOption({label:"Partial"});
  await expect(button(page, "Retry save")).toBeVisible();
  await scan.update({ratings:{coverage:{label:"Complete"}}});

  const held = Promise.withResolvers();
  await page.route("**" + scan.url, route => held.resolve(route), {times:1});
  await button(page, "Retry save").click();
  const retry = await held.promise;
  if (!await coverage.isVisible()) await page.locator("#rating-settings summary").click();
  await coverage.selectOption("");
  await retry.continue();
  await expect(page.locator("#review-errors")).toContainText("Coverage · Complete");
  await button(page, "Use saved review").click();
  expect((await scan.context()).record.ratings.coverage).toEqual({label:"Complete"});
});

reviewTest("a stalled review context leaves a bounded, recoverable flag", async ({page, scan}) => {
  await page.addInitScript(() => {
    const timeout = AbortSignal.timeout.bind(AbortSignal);
    AbortSignal.timeout = ms => timeout(ms === 20_000 ? 1200 : ms);
  });
  const waiting = Promise.withResolvers();
  await page.route("**" + scan.url + "/context", route => waiting.resolve(route), {times:1});
  await page.goto("/?case=" + scan.url.split("/").at(-1));
  const request = await waiting.promise;
  await button(page, "Flag").click();
  await expect(button(page, "Retry save")).toBeVisible({timeout:5000});
  await expect(button(page, "Reload case")).toBeVisible();
  await request.abort();
  await button(page, "Reload case").click();
  await expect(button(page, "Pass")).toBeEnabled();
  await button(page, "Retry save").click();
  await expect(status(page)).toHaveText("Flagged");
});

test("reload restores a cohort figure or a task without the selected visit", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const source = workspace.tasks.find(task => task.name === "Motion QC").cases.find(c => c.key[1] === "visit-B");
  const task = page.locator("#task");
  await page.goto("/?case=" + source.id);
  for (const name of ["Group figure", "Saved mosaics"]) {
    await task.selectOption(name);
    await expect(page).toHaveURL(url => !url.searchParams.has("case") && url.searchParams.get("review_task") === name);
    await page.reload();
    await expect(task).toHaveValue(name);
    await expect(button(page, "Pass")).toHaveCount(0);
    if (name === "Group figure") await expect(page.locator("#viewer img")).toHaveCount(1);
    else await expect(page.locator("#viewer")).toContainText("No image available");
    await task.selectOption("Motion QC");
    await expect(page).toHaveURL(url => url.searchParams.get("case") === source.id);
  }
});

async function revisit(page) {
  await button(page, "Next case").click();
  await expect(button(page, "Pass")).toBeEnabled();
  await button(page, "Previous case").click();
  await expect(button(page, "Pass")).toBeEnabled();
}

async function exportedScoreRow(request) {
  const lines = (await (await request.get("/api/export.csv")).text()).split("\r\n");
  return lines.find(line => line.includes(",Manual ratings,001,visit-B,"));
}

for (const action of ["Pass", "Save current view"]) {
  reviewTest(`queuing ${action} behind a conflicting note cannot replace the correction`, async ({page, scan, request}) => {
    await scan.update({status:"Flagged", notes:"Original"});
    await scan.open();
    await page.locator("#flag-settings summary").click();
    await page.getByLabel("Optional notes").fill("Local draft");
    await scan.update({status:"Flagged", notes:"Remote correction"});
    await revisit(page);
    await page.locator("#flag-settings summary").click();
    await expect(page.getByLabel("Optional notes")).toHaveValue("Local draft");
    const held = Promise.withResolvers();
    await page.route("**" + scan.url, async route => held.resolve({route, response:await route.fetch()}), {times:1});
    await button(page, "Save details").click();
    const {route, response} = await held.promise;
    expect(response.status()).toBe(409);
    await button(page, action).click();
    const next = page.waitForResponse(r => r.url().endsWith(scan.url) && r.request().method() === "PUT" &&
      (action === "Pass" ? r.request().postDataJSON().status === "Passed" : !!r.request().postDataJSON().evidence));
    await route.fulfill({response});
    const result = await next;
    expect.soft(result.request().postDataJSON().expected.notes).toBe("Original");
    expect.soft(result.status()).toBe(409);
    expect((await scan.context()).record).toMatchObject({status:"Flagged", notes:"Remote correction"});
    expect(await exportedScoreRow(request)).toContain(",Flagged,,Remote correction,");
    await expect(page.locator("#review-errors")).toContainText("Remote correction");
  });
}

for (const lost of ["request", "reply"]) {
  reviewTest(`a revised pending rating keeps its expected choice after a lost ${lost} and revisit`,
    async ({page, scan, request}) => {
      await scan.open();
      await page.route("**" + scan.url, async route => {
        if (lost === "reply") expect((await route.fetch()).status()).toBe(200);
        await route.abort("connectionreset");
      }, {times:1});
      const coverage = page.getByLabel("Coverage", {exact:true});
      await page.locator("#rating-settings summary").click();
      await coverage.selectOption({label:"Complete"});
      await expect(button(page, "Retry save")).toBeVisible();
      await scan.update({ratings:{coverage:{label:"Partial"}}});
      await revisit(page);
      if (!await coverage.isVisible()) await page.locator("#rating-settings summary").click();
      await expect(coverage.locator("option:checked")).toHaveText("Complete");
      const next = scan.write();
      await coverage.selectOption("");
      const result = await next;
      expect.soft(result.request().postDataJSON().expected.ratings?.coverage).toBeUndefined();
      expect.soft(result.status()).toBe(409);
      expect((await scan.context()).record).toMatchObject({ratings:{coverage:{label:"Partial"}}});
      expect(await exportedScoreRow(request)).toContain("Partial");
      await button(page, "Use saved review").click();
      await expect(coverage.locator("option:checked")).toHaveText("Partial");
    });
}

for (const rejected of ["notes", "reason"]) {
  reviewTest(`accepting saved ${rejected} drops only the rejected field when the other field was edited`,
    async ({page, scan, request}) => {
      await scan.update({status:"Flagged", reason:"Other", notes:"Initial"});
      await scan.open();
      await page.locator("#flag-settings summary").click();
      const notes = page.getByLabel("Optional notes"), reason = page.getByLabel("Flag reason");
      const edit = key => key === "notes" ? notes.fill("Mild motion") : reason.selectOption("");
      await edit(rejected);
      const external = rejected === "notes" ? {notes:"Severe ghosting"} : {reason:"Retired reason"};
      await scan.update({status:"Flagged", ...external});
      await button(page, "Save details").click();
      await expect(button(page, "Use saved review")).toBeVisible();
      await edit(rejected === "notes" ? "reason" : "notes");
      await button(page, "Use saved review").click();
      const expected = {reason:"", notes:"Mild motion", ...external};
      expect.soft(await notes.inputValue()).toBe(expected.notes);
      expect.soft(await reason.inputValue()).toBe(expected.reason);
      await page.reload();
      await page.locator("#flag-settings summary").click();
      const saved = scan.write();
      await button(page, "Save details").click();
      const result = await saved;
      expect(result.status()).toBe(200);
      expect.soft(result.request().postDataJSON()).not.toHaveProperty(rejected);
      expect((await scan.context()).record).toMatchObject(expected);
      expect(await exportedScoreRow(request)).toContain(`,Flagged,${expected.reason},${expected.notes},`);
    });
}

for (const change of ["status", "notes", "rating"]) {
  reviewTest(`a delayed rating response cannot roll back a newer confirmed ${change}`, async ({page, scan, request}) => {
    await scan.update({status:"Flagged", notes:"Original"});
    await scan.open();
    const held = Promise.withResolvers();
    await page.route("**" + scan.url, async route => held.resolve({route, response:await route.fetch()}), {times:1});
    await page.locator("#rating-settings summary").click();
    await page.getByLabel("Coverage", {exact:true}).selectOption({label:"Complete"});
    const {route, response} = await held.promise;
    expect(response.status()).toBe(200);
    const correction = change === "status" ? {status:"Passed"} :
      change === "notes" ? {status:"Flagged", notes:"New note"} : {ratings:{confidence:{score:10}}};
    await scan.update(correction);
    await revisit(page);
    async function visible() {
      if (change === "status") return status(page).textContent();
      if (change === "notes") return page.getByLabel("Optional notes").inputValue();
      return page.getByLabel("Confidence", {exact:true}).locator("option:checked").textContent();
    }
    const expected = change === "status" ? "Passed" : change === "notes" ? "New note" : "10";
    expect(await visible()).toBe(expected);
    await route.fulfill({response});
    await expect(page.locator("#review-pending")).toBeEmpty();
    expect((await scan.context()).record).toMatchObject(correction);
    expect(await exportedScoreRow(request)).toContain(expected);
    expect(await visible()).toBe(expected);
  });
}

reviewTest("a context delayed until after a rating reply still delivers a newer remote correction",
  async ({page, scan, request}) => {
    await scan.update({status:"Flagged", notes:"Original"});
    await scan.open();
    const committed = Promise.withResolvers(), loaded = Promise.withResolvers();
    await page.route("**" + scan.url, async route => committed.resolve({route, response:await route.fetch()}), {times:1});
    await page.locator("#rating-settings summary").click();
    await page.getByLabel("Coverage", {exact:true}).selectOption({label:"Complete"});
    const write = await committed.promise;
    expect(write.response.status()).toBe(200);
    await scan.update({status:"Passed"});
    await button(page, "Next case").click();
    await expect(button(page, "Pass")).toBeEnabled();
    const release = Promise.withResolvers();
    await page.route("**" + scan.url + "/context", async route => {
      const response = await route.fetch();
      loaded.resolve(await response.json());
      await release.promise;
      await route.fulfill({response});
    });
    await button(page, "Previous case").click();
    expect((await loaded.promise).record.status).toBe("Passed");
    await write.route.fulfill({response:write.response});
    await expect(page.locator("#review-pending")).toBeEmpty();
    release.resolve();
    await expect(button(page, "Pass")).toBeEnabled();
    expect(await exportedScoreRow(request)).toContain("Passed");
    expect(await status(page).textContent()).toBe("Passed");
  });

for (const failures of [0, 1, 2]) {
  reviewTest(`the first offline retry still controls the first rating after ${failures} failed retries`,
    async ({page, scan, request}) => {
      await scan.open();
      await page.route("**" + scan.url, route => route.abort("connectionreset"));
      const retry = button(page, "Retry save");
      await page.locator("#rating-settings summary").click();
      await page.getByLabel("Head motion", {exact:true}).selectOption({label:"10 — Severe"});
      await expect(retry).toHaveCount(1);
      await page.getByLabel("Confidence", {exact:true}).selectOption({label:"5"});
      await expect(retry).toHaveCount(2);
      for (let i = 0; i < failures; i++) {
        await retry.first().click();
        await expect(retry).toHaveCount(2);
      }
      const action = page.locator("#review-errors > div").first();
      expect.soft(await action.innerText()).toContain("Head motion · 10 — Severe");
      await expect(retry.first()).toHaveAccessibleDescription(/Head motion · 10 — Severe.*Manual ratings/);
      await page.unroute("**" + scan.url);
      const sent = scan.write();
      await retry.first().click();
      const response = await sent;
      expect(response.status()).toBe(200);
      expect.soft(response.request().postDataJSON().ratings).toEqual({motion:{score:10, label:"Severe"}});
      await button(page, "Dismiss").click();
      await page.reload();
      await expect(button(page, "Pass")).toBeEnabled();
      expect((await scan.context()).record.ratings).toEqual({motion:{score:10, label:"Severe"}});
      expect(await exportedScoreRow(request)).toContain(",10,Severe,");
    });
}

reviewTest("an offline retry keeps its case and task across two failed flags", async ({page, scan, request}) => {
  const model = await (await request.get("/api/workspace")).json();
  const other = model.tasks.find(t => t.name === "Anatomy").cases.find(c => c.key[1] === "visit-B");
  const url = "/api/review/" + other.id;
  const original = model.reviews[other.id];
  try {
    expect((await request.put(url, {data:blank})).status()).toBe(200);
    await scan.open();
    await page.route("**/api/review/*", route => route.abort("connectionreset"));
    const retry = button(page, "Retry save");
    await button(page, "Flag").click();
    await expect(retry).toHaveCount(1);
    await page.locator("#task").selectOption("Anatomy");
    await expect(button(page, "Pass")).toBeEnabled();
    await button(page, "Flag").click();
    await expect(retry).toHaveCount(2);
    await retry.first().click();
    await expect(retry).toHaveCount(2);
    const first = page.locator("#review-errors > div").first();
    expect.soft(await first.innerText()).toContain("001 / visit-B (Manual ratings)");
    await page.unroute("**/api/review/*");
    const submitted = page.waitForResponse(r => r.request().method() === "PUT");
    await retry.first().click();
    expect.soft((await submitted).url()).toContain(scan.url);
    await button(page, "Dismiss").click();
    const reviews = (await (await request.get("/api/workspace")).json()).reviews;
    expect(reviews[other.id]).toBeUndefined();
    expect((await scan.context()).record.status).toBe("Flagged");
    expect(await exportedScoreRow(request)).toContain(",Flagged,");
  } finally {
    await request.put(url, {data:{...blank, ...original}});
  }
});

for (const choice of ["Use saved review", "Save proposed review"]) {
  reviewTest(`a conflict shows both saved positions before choosing ${choice}`, async ({page, scan, context, request}) => {
    const other = await context.newPage();
    const open = async tab => {
      await tab.goto("/?case=" + scan.url.split("/").at(-1));
      await button(tab, "Interactive").click();
      await button(tab, "Viewer").click();
      await expect(button(tab, "Pass")).toBeEnabled();
    };
    const write = async (tab, action) => {
      const sent = tab.waitForResponse(r => r.url().endsWith(scan.url) && r.request().method() === "PUT");
      await button(tab, action).click();
      return sent;
    };
    await open(page);
    expect((await write(page, "Flag")).status()).toBe(200);
    await open(other);
    for (const [tab, direction] of [[other, "Move superior"], [page, "Move right"]]) {
      await button(tab, direction).click();
      await tab.locator("#flag-settings summary").click();
    }
    expect((await write(other, "Replace saved view")).status()).toBe(200);
    const conflict = await write(page, "Replace saved view");
    expect(conflict.status()).toBe(409);
    const actual = (await conflict.json()).current.evidence.positions;
    const proposed = conflict.request().postDataJSON().evidence.positions;
    expect(actual).not.toEqual(proposed);
    const comparisons = page.locator("#review-errors dl > div");
    await expect(comparisons).toHaveCount(2);
    for (const [index, positions] of [actual, proposed].entries()) {
      const coords = Object.values(positions)[0];
      expect.soft(await comparisons.nth(index).innerText()).toContain(coords.join(", "));
    }
    if (choice === "Save proposed review") expect((await write(page, choice)).status()).toBe(200);
    else await button(page, choice).click();
    await expect(page.locator("#review-errors")).toBeEmpty();
    const selected = choice === "Use saved review" ? actual : proposed;
    expect((await scan.context()).record.evidence.positions).toEqual(selected);
    expect(await exportedScoreRow(request)).toContain(Object.values(selected)[0].join(", "));
    await other.close();
  });
}

const leavingWarns = page => page.evaluate(() =>
  !window.dispatchEvent(new Event("beforeunload", {cancelable:true})));

reviewTest("export warns about another case's unsaved draft after reload and returns to the exact scan",
  async ({page, scan, request, context}) => {
    await scan.update({status:"Flagged", reason:"Other", notes:"Saved text"});
    await scan.open();
    await page.locator("#flag-settings summary").click();
    await page.getByLabel("Optional notes").fill("Unsaved artifact");
    await button(page, "Next case").click();
    await expect(button(page, "Pass")).toBeEnabled();
    expect.soft(await leavingWarns(page)).toBe(true);
    await page.reload();
    await expect(button(page, "Pass")).toBeEnabled();
    const download = page.waitForEvent("download");
    await page.locator("#csv").click();
    const text = readFileSync(await (await download).path(), "utf8");
    expect(text).toContain(",Manual ratings,001,visit-B,,Flagged,Other,Saved text,");
    expect(text).not.toContain("Unsaved artifact");
    expect(await page.locator("#csv-status").innerText()).toContain("1 unsaved draft");
    expect(await leavingWarns(page)).toBe(true);
    const fresh = await context.newPage();
    await fresh.goto(page.url());
    await expect(button(fresh, "Pass")).toBeEnabled();
    expect(await leavingWarns(fresh)).toBe(false);
    await expect(fresh.locator("#csv-status")).not.toContainText("unsaved draft");
    await fresh.close();
    await page.locator("#query").fill("002");
    await button(page, "Open draft · 001 / visit-B (Manual ratings)").click();
    await expect(page.locator("#identity")).toHaveText("001 / visit-B");
    await expect(page.getByLabel("Optional notes")).toBeVisible();
    await expect(page.getByLabel("Optional notes")).toHaveValue("Unsaved artifact");
    await button(page, "Save details").click();
    await expect(page.locator("#csv-status")).not.toContainText("unsaved draft");
    expect(await leavingWarns(page)).toBe(false);
    expect(await exportedScoreRow(request)).toContain(",Flagged,Other,Unsaved artifact,");
  });

reviewTest("draft recovery after scan replacement keeps previous text read-only", async ({page, scan}) => {
  await scan.update({status:"Flagged"});
  await scan.open();
  await page.locator("#flag-settings summary").click();
  await page.getByLabel("Optional notes").fill("Previous acquisition");
  await button(page, "Next case").click();
  await expect(button(page, "Pass")).toBeEnabled();
  scan.replace();
  expect(await page.locator("#csv-status").innerText()).toContain("1 unsaved draft");
  await button(page, "Open draft · 001 / visit-B (Manual ratings)").click();
  await expect(page.getByText("Previous acquisition", {exact:true})).toBeVisible();
  await expect(status(page)).toHaveText("Unreviewed");
  await expect(button(page, "Pass")).toBeEnabled();
  await button(page, "Flag").click();
  await page.locator("#flag-settings summary").click();
  await expect(page.getByLabel("Optional notes")).toHaveValue("");
  expect((await scan.context()).record.notes).toBe("");
});

for (const resolve of ["Dismiss", "Use saved review"]) {
  reviewTest(`a context refreshed during a pending decision survives ${resolve}`, async ({page, scan, request}) => {
    await scan.update({status:"Flagged", notes:"Original"});
    await scan.open();
    await page.locator("#flag-settings summary").click();
    await page.getByLabel("Optional notes").fill("Local note");
    if (resolve === "Dismiss") {
      await page.route("**" + scan.url, route => route.abort(), {times:1});
    } else {
      await scan.update({status:"Flagged", notes:"Conflict"});
    }
    await button(page, "Save details").click();
    await expect(button(page, resolve)).toBeVisible();
    await scan.update({status:"Passed"});
    await revisit(page);
    await button(page, resolve).click();
    await expect(page.locator("#review-errors")).toBeEmpty();
    expect((await scan.context()).record.status).toBe("Passed");
    expect(await exportedScoreRow(request)).toContain(",Passed,");
    expect(await status(page).textContent()).toBe("Passed");
  });
}

for (const rejected of ["notes", "reason"]) {
  reviewTest(`a reason or note edit after a refreshed conflict never resends accepted ${rejected}`,
    async ({page, scan, request}) => {
      await scan.update({status:"Flagged", reason:"Other", notes:"Initial"});
      await scan.open();
      await page.locator("#flag-settings summary").click();
      const fields = {notes:page.getByLabel("Optional notes"), reason:page.getByLabel("Flag reason")};
      const edit = key => key === "notes" ? fields.notes.fill("Local") : fields.reason.selectOption("");
      const edited = rejected === "notes" ? "reason" : "notes";
      await edit(rejected);
      const first = {status:"Flagged", [rejected]:"Peripheral"};
      await scan.update(first);
      await button(page, "Save details").click();
      await expect(button(page, "Use saved review")).toBeVisible();
      await edit(edited);
      await scan.update({...first, [rejected]:"Critical"});
      await scan.rate("Complete");
      await expect(page.locator("#review-pending")).toBeEmpty();
      await button(page, "Use saved review").click();
      await expect(fields[rejected]).toHaveValue("Critical");
      // The other reviewer restores the earlier wording before we save
      // the unrelated field. An old precondition could silently match it.
      await scan.update(first);
      const saved = scan.write();
      await button(page, "Save details").click();
      const response = await saved;
      expect.soft(response.request().postDataJSON()).not.toHaveProperty(rejected);
      expect(response.request().postDataJSON().expected[rejected]).toBe("Critical");
      // The decision and its details are one conflict unit. Both changed
      // since confirmation, so require an explicit resolution before writing.
      expect(response.status()).toBe(409);
      expect((await scan.context()).record).toMatchObject(first);
      const confirm = scan.write();
      await button(page, "Save proposed review").click();
      expect((await confirm).status()).toBe(200);
      const expected = {...first, [edited]:edited === "notes" ? "Local" : ""};
      expect.soft((await scan.context()).record).toMatchObject(expected);
      expect(await exportedScoreRow(request)).toContain(`,Flagged,${expected.reason},${expected.notes},`);
    });
}

for (const action of ["Pass", "Flag"]) {
  reviewTest(`a queued detail save followed by ${action} retires only the committed draft`,
    async ({page, scan, request}) => {
      await scan.update({status:"Flagged", notes:"First"});
      await scan.open();
      await page.locator("#flag-settings summary").click();
      const notes = page.getByLabel("Optional notes");
      await notes.fill("Corrected");
      const pending = Promise.withResolvers();
      await page.route("**" + scan.url, route => pending.resolve(route), {times:1});
      await page.locator("#rating-settings summary").click();
      await page.getByLabel("Coverage", {exact:true}).selectOption({label:"Partial"});
      const held = await pending.promise;
      await page.locator("#rating-settings summary").click();
      await button(page, "Save details").click();
      await button(page, action).click();
      await held.continue();
      await expect(page.locator("#review-pending")).toBeEmpty();
      expect((await scan.context()).record).toMatchObject({
        status:action === "Pass" ? "Passed" : "Unreviewed", notes:"Corrected",
      });
      expect.soft(await page.locator("#csv-status").innerText()).not.toContain("unsaved draft");
      await scan.update({status:"Flagged", notes:"First"});
      await page.reload();
      await page.locator("#flag-settings summary").click();
      expect.soft(await notes.inputValue()).toBe("First");
      await page.getByLabel("Flag reason").selectOption("Other");
      const saved = scan.write();
      await button(page, "Save details").click();
      const result = await saved;
      expect(result.status()).toBe(200);
      expect.soft(result.request().postDataJSON()).not.toHaveProperty("notes");
      expect(await exportedScoreRow(request)).toContain(",Flagged,Other,First,");
    });
}

for (const field of ["notes", "reason"]) {
  reviewTest(`dismissing a failed Pass preserves a peer's corrected flag ${field} on the next edit`,
    async ({page, scan, request}) => {
      await scan.update({status:"Flagged", reason:"Other", notes:"Mild"});
      await scan.open();
      await page.route("**" + scan.url, route => route.abort(), {times:1});
      await button(page, "Pass").click();
      await expect(button(page, "Dismiss")).toBeVisible();
      const updated = field === "notes" ? {notes:"Severe"} : {reason:"Artifact"};
      await scan.update({status:"Flagged", ...updated});
      await revisit(page);
      await button(page, "Dismiss").click();
      if (!await page.getByLabel("Optional notes").isVisible())
        await page.locator("#flag-settings summary").click();
      const notes = page.getByLabel("Optional notes"), reason = page.getByLabel("Flag reason");
      expect.soft(await (field === "notes" ? notes : reason).inputValue()).toBe(updated[field]);
      if (field === "notes") await reason.selectOption("");
      else await notes.fill("Local");
      const save = scan.write();
      await button(page, "Save details").click();
      const response = await save;
      expect(response.status()).toBe(200);
      expect.soft(response.request().postDataJSON()).not.toHaveProperty(field);
      expect.soft((await scan.context()).record).toMatchObject(updated);
      expect(await exportedScoreRow(request)).toContain(field === "notes" ? ",Flagged,,Severe," : ",Flagged,Artifact,Local,");
    });
}

for (const edit of ["Pass", "rating", "note"]) {
  reviewTest(`Dismiss reconciles a committed ${edit} after a lost reply without resubmitting`,
    async ({page, scan, request}) => {
      await scan.update({status:"Flagged", notes:"Before"});
      await scan.open();
      let writes = 0;
      await page.route("**" + scan.url, async route => {
        writes++;
        expect((await route.fetch()).status()).toBe(200);
        await route.abort("connectionreset");
      });
      if (edit === "Pass") await button(page, "Pass").click();
      if (edit === "rating") {
        await page.locator("#rating-settings summary").click();
        await page.getByLabel("Confidence", {exact:true}).selectOption({label:"5"});
      }
      if (edit === "note") {
        await page.locator("#flag-settings summary").click();
        await page.getByLabel("Optional notes").fill("After");
        await button(page, "Save details").click();
      }
      await button(page, "Dismiss").click();
      await expect(page.locator("#review-errors")).toBeEmpty();
      const saved = (await scan.context()).record;
      if (edit === "Pass") {
        expect(saved.status).toBe("Passed");
        expect(await exportedScoreRow(request)).toContain(",Passed,");
        await expect(status(page)).toHaveText("Passed");
      } else if (edit === "rating") {
        expect(saved.ratings.confidence.score).toBe(5);
        await expect(page.getByLabel("Confidence", {exact:true}).locator("option:checked")).toHaveText("5");
      } else {
        expect(saved.notes).toBe("After");
        await expect(page.locator("#csv-status")).not.toContainText("unsaved draft");
      }
      expect(writes).toBe(1);
    });
}

reviewTest("an offline Dismiss keeps the unconfirmed review actionable until a read succeeds", async ({page, scan}) => {
  await scan.open();
  await page.route("**" + scan.url, route => route.abort(), {times:1});
  await button(page, "Pass").click();
  await page.route("**" + scan.url + "/dismiss", route => route.abort(), {times:1});
  await button(page, "Dismiss").click();
  await expect(page.locator("#review-errors")).toContainText("Could not verify the saved review");
  await expect(button(page, "Retry save")).toBeEnabled();
  await button(page, "Dismiss").click();
  await expect(page.locator("#review-errors")).toBeEmpty();
  await expect(status(page)).toHaveText("Unreviewed");
});

reviewTest("a delayed Pass cannot commit after Dismiss finishes", async ({page, scan, request}) => {
  await scan.update({status:"Flagged", notes:"Keep this"});
  await scan.open();
  let body;
  await page.route("**" + scan.url, route => {
    body = route.request().postDataJSON();
    return route.abort("connectionreset");
  }, {times:1});
  await button(page, "Pass").click();
  await button(page, "Dismiss").click();
  await expect(page.locator("#review-errors")).toBeEmpty();
  expect((await request.put(scan.url, {data:body})).status()).toBe(409);
  expect((await scan.context()).record.status).toBe("Flagged");
  expect(await exportedScoreRow(request)).toContain(",Flagged,,Keep this,");
  await expect(status(page)).toHaveText("Flagged");
});

for (const field of ["notes", "reason"]) {
  reviewTest(`restoring the old ${field} while Dismiss checks a lost save keeps the new draft`,
    async ({page, scan}) => {
      await scan.update({status:"Flagged", reason:"Other", notes:"Initial"});
      await scan.open();
      await page.locator("#flag-settings summary").click();
      const notes = page.getByLabel("Optional notes"), reason = page.getByLabel("Flag reason");
      const edit = original => field === "notes" ? notes.fill(original ? "Initial" : "Severe") :
        reason.selectOption(original ? "Other" : "");
      await edit(false);
      await page.route("**" + scan.url, async route => {
        expect((await route.fetch()).status()).toBe(200);
        await route.abort("connectionreset");
      }, {times:1});
      await button(page, "Save details").click();
      await expect(button(page, "Dismiss")).toBeVisible();
      const pending = Promise.withResolvers();
      await page.route("**" + scan.url + "/dismiss", async route => {
        const response = await route.fetch();
        pending.resolve(() => route.fulfill({response}));
      }, {times:1});
      await button(page, "Dismiss").click();
      const release = await pending.promise;
      await edit(true);
      await release();
      await expect(page.locator("#review-errors")).toBeEmpty();
      await page.reload();
      await expect(button(page, "Pass")).toBeEnabled();
      if (!await notes.isVisible()) await page.locator("#flag-settings summary").click();
      expect(await (field === "notes" ? notes : reason).inputValue()).toBe(field === "notes" ? "Initial" : "Other");
      await expect(page.locator("#csv-status")).toContainText("unsaved draft");
      const write = scan.write();
      await button(page, "Save details").click();
      expect((await write).status()).toBe(200);
      expect((await scan.context()).record[field]).toBe(field === "notes" ? "Initial" : "Other");
    });
}

for (const [field, recovery] of [["notes", "Dismiss"], ["reason", "Retry save"], ["notes", "reload"]]) {
  reviewTest(`a rating preserves reverted ${field} across an interrupted detail save and ${recovery}`,
    async ({page, scan, request}) => {
      await scan.update({status:"Flagged", reason:"Other", notes:"Initial"});
      await scan.open();
      const notes = page.getByLabel("Optional notes"), reason = page.getByLabel("Flag reason");
      const edit = restore => field === "notes" ? notes.fill(restore ? "Initial" : "Severe") :
        reason.selectOption(restore ? "Other" : "");
      await page.locator("#flag-settings summary").click();
      await edit(false);
      let delayed;
      await page.route("**" + scan.url, async route => {
        if (recovery === "Retry save") delayed = route.request().postDataJSON();
        else expect((await route.fetch()).status()).toBe(200);
        await route.abort("connectionreset");
      }, {times:1});
      await button(page, "Save details").click();
      await expect(button(page, "Dismiss")).toBeVisible();
      await edit(true);
      await expect(page.locator("#csv-drafts")).toContainText("unsaved draft");
      if (recovery === "reload") {
        await page.reload();
        await expect(button(page, "Pass")).toBeEnabled();
      } else await revisit(page);
      await scan.rate("Partial");
      // A rating response can contain either the outgoing value or the old
      // value while the original request is still on its way to the server.
      expect.soft(await notes.inputValue()).toBe("Initial");
      expect.soft(await reason.inputValue()).toBe("Other");
      expect.soft(await page.locator("#csv-drafts").textContent()).toContain("unsaved draft");
      if (delayed) expect((await request.put(scan.url, {data:delayed})).status()).toBe(200);
      if (recovery !== "reload") await button(page, recovery).click();
      await expect(page.locator("#review-errors")).toBeEmpty();
      await expect(page.locator("#review-pending")).toBeEmpty();
      await page.reload();
      await expect(button(page, "Pass")).toBeEnabled();
      if (!await notes.isVisible()) await page.locator("#flag-settings summary").click();
      expect(await notes.inputValue()).toBe("Initial");
      expect(await reason.inputValue()).toBe("Other");
      const write = scan.write();
      await button(page, "Save details").click();
      const reply = await write;
      expect(reply.request().postDataJSON()[field]).toBe(field === "notes" ? "Initial" : "Other");
      if (recovery === "reload") {
        // The lost receipt cannot establish a new baseline across a reload.
        expect(reply.status()).toBe(409);
        const confirm = scan.write();
        await button(page, "Save proposed review").click();
        expect((await confirm).status()).toBe(200);
      } else expect(reply.status()).toBe(200);
      await expect(page.locator("#csv-drafts")).toBeEmpty();
      expect((await scan.context()).record).toMatchObject({
        notes:"Initial", reason:"Other", ratings:{coverage:{label:"Partial"}},
      });
      expect(await exportedScoreRow(request)).toContain(",Flagged,Other,Initial,");
    });
}

for (const edit of ["decision", "rating", "note"]) {
  for (const timing of edit === "decision" ? ["in flight"] : ["in flight", "after a disconnect"]) {
    reviewTest(`a superseded ${edit} ${timing} cannot undo a correction after reaching the server late`,
      async ({page, scan, request}) => {
        await scan.update({status:edit === "decision" ? "Passed" : "Flagged", notes:"Initial"});
        await scan.open();
        const change = async restore => {
          if (edit === "decision") return button(page, restore ? "Pass" : "Flag").click();
          if (edit === "note") {
            const notes = page.getByLabel("Optional notes");
            if (!await notes.isVisible()) await page.locator("#flag-settings summary").click();
            await notes.fill(restore ? "Initial" : "Correction");
            return button(page, "Save details").click();
          }
          const coverage = page.getByLabel("Coverage", {exact:true});
          if (!await coverage.isVisible()) await page.locator("#rating-settings summary").click();
          await coverage.selectOption(restore ? "" : {label:"Complete"});
        };
        const held = Promise.withResolvers();
        await page.route("**" + scan.url, route => held.resolve(route), {times:1});
        await change(false);
        const first = await held.promise;
        if (timing === "after a disconnect") {
          await first.abort("connectionreset");
          await expect(button(page, "Dismiss")).toBeVisible();
        }
        const corrected = scan.write();
        await change(true);
        if (timing === "in flight") await first.abort("connectionreset");
        expect((await corrected).status()).toBe(200);
        await expect(page.locator("#review-pending")).toBeEmpty();
        const before = (await scan.context()).record;
        const exported = await exportedScoreRow(request);
        const late = await request.put(scan.url, {data:first.request().postDataJSON()});
        expect.soft(late.status()).toBe(409);
        expect.soft((await scan.context()).record).toEqual(before);
        expect(await exportedScoreRow(request)).toBe(exported);
      });
  }
}

reviewTest("a lost settlement reply cannot skip the check or send the correction twice", async ({page, scan, request}) => {
  await scan.open();
  let lost;
  await page.route("**" + scan.url, route => {
    lost = route.request().postDataJSON();
    return route.abort("connectionreset");
  }, {times:1});
  await page.locator("#rating-settings summary").click();
  const coverage = page.getByLabel("Coverage", {exact:true});
  await coverage.selectOption({label:"Partial"});
  await expect(button(page, "Dismiss")).toBeVisible();
  const writes = [];
  page.on("request", r => {
    if (r.url().endsWith(scan.url) && r.method() === "PUT") writes.push(r.postDataJSON().ratings);
  });
  await page.route("**" + scan.url + "/dismiss", async route => {
    const response = await route.fetch();
    expect(response.status()).toBe(200);
    expect((await response.json()).committed).toBe(false);
    await route.abort("connectionreset");
  }, {times:1});
  await coverage.selectOption({label:"Complete"});
  await expect(page.locator("#review-errors")).toContainText("Coverage · Complete");
  expect(writes).toHaveLength(0);
  await button(page, "Retry save").click();
  await expect(page.locator("#review-pending")).toBeEmpty();
  expect(writes).toEqual([{coverage:{label:"Complete"}}]);
  expect((await request.put(scan.url, {data:lost})).status()).toBe(409);
  expect((await scan.context()).record.ratings.coverage).toEqual({label:"Complete"});
});
