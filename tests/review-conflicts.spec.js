const {test, expect} = require("@playwright/test");
const {readFileSync, writeFileSync} = require("node:fs");
const {join} = require("node:path");

test("revisiting a case adopts another session's review while preserving its local draft", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const [first] = workspace.tasks.find(task => task.name === "Manual ratings").cases;
  const url = "/api/review/" + first.id;
  const original = workspace.reviews[first.id] ?? {status:"Unreviewed", reason:"", notes:""};
  const button = name => page.getByRole("button", {name, exact:true});
  const notes = page.getByLabel("Optional notes");
  const coverage = page.getByLabel("Coverage", {exact:true});
  async function externalReview(record) {
    const {revision} = await (await request.get(url + "/context")).json();
    const response = await request.put(url, {data:{...record, review_revision:revision}});
    expect(response.ok(), await response.text()).toBe(true);
  }
  async function showDetails() {
    if (!await notes.isVisible()) await page.getByText("Flag details (optional)", {exact:true}).click();
    if (!await coverage.isVisible()) await page.locator("#rating-settings summary").click();
  }
  try {
    await externalReview({status:"Unreviewed", reason:"", notes:"", ratings:{coverage:null}});
    await page.goto("/?case=" + first.id);
    await expect(page.locator("#reviewbar strong")).toHaveText("Unreviewed");
    await expect(button("Pass")).toBeEnabled();
    await button("Next case").click();
    await externalReview({status:"Flagged", reason:"Other", notes:"Saved in another session", ratings:{coverage:{label:"Partial"}}});
    await button("Previous case").click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    await showDetails();
    await expect(notes).toHaveValue("Saved in another session");
    await expect(coverage.locator("option:checked")).toHaveText("Partial");

    await notes.fill("Local draft");
    await button("Next case").click();
    await externalReview({status:"Flagged", notes:"New saved note", ratings:{coverage:{label:"Complete"}}});
    await button("Previous case").click();
    await showDetails();
    await expect(notes).toHaveValue("Local draft");
    await expect(coverage.locator("option:checked")).toHaveText("Complete");
    const conflict = page.waitForResponse(response => response.url().endsWith(url) && response.request().method() === "PUT");
    await button("Save details").click();
    expect((await conflict).status()).toBe(409);
    await expect(page.locator("#review-errors")).toContainText("New saved note");
    await button("Use saved review").click();
    await expect(notes).toHaveValue("New saved note");
  } finally {
    await externalReview({...original, evidence:original.evidence ?? null, ratings:{coverage:original.ratings?.coverage ?? null}});
  }
});

test("an interrupted review-context request can be reopened and the queued flag retried", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const id = workspace.tasks.find(task => task.name === "Anatomy").cases[0].id;
  const url = "/api/review/" + id;
  const original = {status:"Unreviewed", reason:"", notes:"", evidence:null, ...workspace.reviews[id]};
  const arrived = Promise.withResolvers();
  const button = name => page.getByRole("button", {name, exact:true});
  try {
    await request.put(url, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
    await page.route("**" + url + "/context", route => arrived.resolve(route), {times:1});
    await page.goto("/?case=" + id);
    const pending = await arrived.promise;
    await button("Flag").click();
    await pending.fulfill({status:503, json:{error:"Temporary context failure"}});
    await expect(page.locator("#review-errors")).toContainText("Reopen the case to check the current review inputs");
    await expect(button("Flag")).toBeDisabled();
    await expect(button("Reload case")).toBeVisible();
    await button("Retry save").click();
    await expect(button("Pass")).toBeEnabled();
    await button("Retry save").click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    await expect(page.locator("#review-errors")).toBeEmpty();
  } finally {
    await request.put(url, {data:original});
  }
});

test("opening a saved view checks the complete review revision, including unchecked images", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const second = workspace.tasks.find(task => task.name === "Named layers").cases[1];
  const url = "/api/review/" + second.id;
  const shifted = join(workspace.dataset_root, "series/002-shifted.nii.gz");
  const original = readFileSync(shifted);
  const button = name => page.getByRole("button", {name, exact:true});
  try {
    await request.put(url, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
    await page.goto("/?case=" + second.id);
    await expect(button("Export image")).toBeVisible();
    const saved = page.waitForResponse(response => response.url().endsWith(url) && response.request().method() === "PUT");
    await button("Flag").click();
    const record = await (await saved).json();
    expect(record.evidence.sources).not.toHaveProperty("shifted");
    await page.getByText("Flag details (optional)", {exact:true}).click();
    writeFileSync(shifted, readFileSync(join(workspace.dataset_root, "series/001-mask.nii.gz")));
    await button("Open saved view").click();
    await expect(page.getByText("This saved view belongs to an earlier version of the review inputs.")).toBeVisible();
    await expect(button("Pass")).toBeDisabled();
    await expect(button("Flag")).toBeDisabled();
    await button("Reload case").click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Unreviewed");
    await expect(page.getByRole("link", {name:"Previous reviews"})).toBeVisible();
    await expect(button("Pass")).toBeEnabled();
  } finally {
    writeFileSync(shifted, original);
  }
});

test("a case can be flagged while the required review pane fails to load", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const id = workspace.tasks.find(task => task.name === "Anatomy").cases[0].id;
  const url = `/api/review/${id}`;
  const original = {status:"Unreviewed", reason:"", notes:"", evidence:null, ...workspace.reviews[id]};
  await request.put(url, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
  const pass = page.getByRole("button", {name:"Pass", exact:true});
  try {
    await page.route("**/api/mosaic/**", route => route.fulfill({status:503, body:"Test image failure"}));
    await page.goto(`/?case=${id}`);
    await expect(page.locator("#viewer")).toContainText("Cannot display");
    await expect(pass).toBeDisabled();
    await page.getByRole("button", {name:"Flag", exact:true}).click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    await expect(page.getByText("No saved view. Use Flag details to capture it.")).toBeVisible();
    await page.unroute("**/api/mosaic/**");
    await page.locator("#viewer").getByRole("button", {name:/^Retry /}).first().click();
    await expect(pass).toBeEnabled();
  } finally {
    await request.put(url, {data:original});
  }
});

test("unsaved flag details stay with each case through navigation and reload", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const cases = workspace.tasks.find(task => task.name === "Anatomy").cases.slice(0, 2);
  const button = name => page.getByRole("button", {name, exact:true});
  const summary = page.getByText("Flag details (optional)", {exact:true});
  const notes = page.getByLabel("Optional notes");
  try {
    for (const [index, item] of cases.entries()) {
      await request.put(`/api/review/${item.id}`, {data:{status:"Flagged", reason:"Other", notes:"Saved " + index}});
    }
    await page.goto(`/?case=${cases[0].id}`);
    await summary.click();
    await notes.fill("First draft");
    await page.getByLabel("Flag reason").selectOption("");
    await expect(page.getByText("Unsaved draft", {exact:true})).toBeVisible();
    await button("Next case").click();
    await summary.click();
    await expect(notes).toHaveValue("Saved 1");
    await notes.fill("Second draft");
    await page.reload();
    await expect(page.getByText("Unsaved draft", {exact:true})).toBeVisible();
    await summary.click();
    await expect(notes).toHaveValue("Second draft");
    await button("Previous case").click();
    await summary.click();
    await expect(notes).toHaveValue("First draft");
    await expect(page.getByLabel("Flag reason")).toHaveValue("");
    await expect(button("Export image")).toBeVisible();
    await request.put(`/api/review/${cases[0].id}`, {data:{status:"Flagged", notes:"Saved in another tab"}});
    await button("Save current view").click();
    await button("Use saved review").click();
    await expect(notes).toHaveValue("First draft");
    const savedView = page.waitForResponse(r => r.url().endsWith(`/api/review/${cases[0].id}`) && r.ok());
    await button("Save current view").press("Enter");
    expect(await (await savedView).json()).toMatchObject({reason:"Other", notes:"Saved in another tab", evidence:{mode:"mosaic"}});
    await expect(page.getByText("Unsaved draft", {exact:true})).toBeVisible();
    await expect(button("Open saved view")).toBeVisible();
    await expect(button("Replace saved view")).toBeFocused();
    await button("Save details").click();
    await expect(page.getByText("Unsaved draft", {exact:true})).toBeHidden();
    const saved = await (await request.get("/api/workspace")).json();
    expect(saved.reviews[cases[0].id].notes).toBe("First draft");
    expect(saved.reviews[cases[1].id].notes).toBe("Saved 1");
  } finally {
    for (const item of cases) await request.put(`/api/review/${item.id}`, {data:
      {status:"Unreviewed", reason:"", notes:"", evidence:null, ...workspace.reviews[item.id]}});
  }
});

test("two tabs can reconcile changed flag details without losing another reviewer's note", async ({page, context, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const anatomy = workspace.tasks.find(task => task.name === "Anatomy");
  const id = anatomy.cases[0].id;
  const url = "/api/review/" + id;
  const original = {status:"Unreviewed", reason:"", notes:"", evidence:null, ...workspace.reviews[id]};
  const flagged = {status:"Flagged", reason:"Other", notes:"Original note"};
  const second = await context.newPage();
  const button = (tab, name) => tab.getByRole("button", {name, exact:true});
  async function save(tab, name) {
    const [response] = await Promise.all([
      tab.waitForResponse(r => r.url().endsWith(url) && r.request().method() === "PUT"),
      button(tab, name).click(),
    ]);
    return response.status();
  }
  async function stored() {
    return (await (await request.get("/api/workspace")).json()).reviews[id];
  }
  try {
    await request.put(url, {data:flagged});
    for (const tab of [page, second]) {
      await tab.goto("/");
      await tab.getByText("Flag details (optional)", {exact:true}).click();
    }
    await second.getByLabel("Flag reason").selectOption("");
    await page.getByLabel("Optional notes").fill("Corrected by the first reviewer");
    expect(await save(page, "Save details")).toBe(200);
    await second.reload();
    await second.getByText("Flag details (optional)", {exact:true}).click();
    await expect(second.getByLabel("Flag reason")).toHaveValue("");
    expect(await save(second, "Save details")).toBe(409);
    await expect(second.locator("#review-errors")).toContainText("Corrected by the first reviewer");
    expect(await stored()).toEqual({...flagged, notes:"Corrected by the first reviewer"});
    // Another change during reconciliation must also be compared before writing.
    await page.getByLabel("Optional notes").fill("Latest correction");
    expect(await save(page, "Save details")).toBe(200);
    expect(await save(second, "Save proposed review")).toBe(409);
    expect(await save(second, "Save proposed review")).toBe(200);
    await expect(second.getByLabel("Optional notes")).toHaveValue("Latest correction");
    expect(await stored()).toEqual({status:"Flagged", reason:"", notes:"Latest correction"});

    // Explicitly accepting the saved version updates both the status model and the form.
    expect(await save(page, "Pass")).toBe(409);
    await button(page, "Use saved review").click();
    await expect(page.getByLabel("Flag reason")).toHaveValue("");
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    expect(await save(page, "Pass")).toBe(200);
  } finally {
    await second.close();
    await request.put(url, {data:original});
  }
});

test("a queued bookmark replacement survives saving the flag details immediately afterwards", async ({page, request}) => {
  const model = await (await request.get("/api/workspace")).json();
  const [first, second] = model.tasks.find(task => task.name === "Anatomy").cases;
  const pending = Promise.withResolvers(), release = Promise.withResolvers();
  const reviewURL = item => "/api/review/" + item.id;
  const empty = {status:"Unreviewed", reason:"", notes:"", evidence:null};
  const button = name => page.getByRole("button", {name, exact:true});
  try {
    for (const item of [first, second]) await request.put(reviewURL(item), {data:empty});
    await page.goto("/?case=" + second.id);
    await expect(button("Export image")).toBeVisible();
    await button("Flag").click();
    await page.getByText("Flag details (optional)", {exact:true}).click();
    await expect(button("Replace saved view")).toBeVisible();
    await page.route("**" + reviewURL(first), async route => {
      pending.resolve();
      await release.promise;
      await route.continue();
    }, {times:1});
    await button("Previous case").click();
    await button("Pass").click();
    await pending.promise;
    await button("Next case").click();
    await button("Interactive").click();
    await expect(button("Export image")).toBeVisible();
    await page.getByText("Flag details (optional)", {exact:true}).click();
    const notes = page.getByLabel("Optional notes");
    await notes.fill("Updated view and note");
    await button("Replace saved view").click();
    await button("Save details").click();
    release.resolve();
    await expect.poll(async () => {
      const {reviews} = await (await request.get("/api/workspace")).json();
      return {note:reviews[second.id].notes, position:reviews[second.id].evidence.positions?.underlay};
    }).toMatchObject({note:"Updated view and note", position:expect.any(Array)});
    await notes.fill("x".repeat(12_001));
    await button("Save details").click();
    await expect(page.locator("#flag-note-limit")).toContainText("12,000 characters or fewer");
    await expect(notes).toHaveValue("x".repeat(12_001));
    await expect(page.getByText("Unsaved draft", {exact:true})).toBeVisible();
  } finally {
    release.resolve();
    for (const item of [first, second])
      await request.put(reviewURL(item), {data:{...empty, ...model.reviews[item.id]}});
  }
});

for (const edit of ["revert", "save revert", "save different", "lost reply", "lost reply and concurrent update"]) {
  test(`a delayed flag reply respects a later edit: ${edit}`, async ({page, request}) => {
    const workspace = await (await request.get("/api/workspace")).json();
    const id = workspace.tasks.find(task => task.name === "Anatomy").cases[0].id;
    const url = "/api/review/" + id;
    const original = {status:"Unreviewed", reason:"", notes:"", evidence:null, ...workspace.reviews[id]};
    const pending = Promise.withResolvers(), release = Promise.withResolvers();
    const notes = page.getByLabel("Optional notes"), reason = page.getByLabel("Flag reason");
    const save = page.getByRole("button", {name:"Save details"});
    const reply = () => page.waitForResponse(r => r.url().endsWith(url) && r.request().method() === "PUT");
    const latest = edit === "save different" ? "C" : "A";
    const lost = edit.startsWith("lost reply");
    try {
      expect((await request.put(url, {data:{status:"Flagged", reason:"", notes:"A"}})).ok()).toBe(true);
      await page.goto("/?case=" + id);
      await page.getByText("Flag details (optional)", {exact:true}).click();
      await page.route("**" + url, async route => {
        const response = await route.fetch();
        pending.resolve();
        await release.promise;
        if (lost) return route.abort();
        await route.fulfill({response});
      }, {times:1});
      await notes.fill("B");
      await reason.selectOption("Other");
      const first = lost ? null : reply();
      await save.click();
      await pending.promise;
      await notes.fill(latest);
      await reason.selectOption("");
      if (edit.startsWith("save")) await save.click();
      release.resolve();
      if (first) expect((await first).status()).toBe(200);
      if (lost) {
        const retry = page.getByRole("button", {name:"Retry save"});
        await expect(retry).toBeVisible();
        if (edit.endsWith("concurrent update")) {
          expect((await request.put(url, {data:{status:"Flagged", notes:"Another reviewer"}})).ok()).toBe(true);
          const receipt = reply();
          await retry.click();
          expect((await receipt).status()).toBe(200);
          await expect(page.locator("#review-pending")).toBeEmpty();
          expect(await notes.inputValue()).toBe(latest);
          await expect(page.locator("[data-flag-draft]")).toBeVisible();
        }
        const second = reply();
        await save.click();
        expect((await second).status()).toBe(409);
        await expect(page.locator("#review-errors dd").filter({hasText:/^A$/})).toBeVisible();
        await page.getByRole("button", {name:"Save proposed review"}).click();
      }
      if (edit === "revert") {
        await expect(page.locator('[id^="pending-review-"]')).toHaveCount(0);
        await expect(page.locator("[data-flag-draft]")).toBeVisible();
        await expect(notes).toHaveValue(latest);
        await save.click();
      }
      await expect(page.locator('[id^="pending-review-"]')).toHaveCount(0);
      const saved = (await (await request.get("/api/workspace")).json()).reviews[id];
      expect(saved).toMatchObject({notes:latest, reason:""});
      await expect(notes).toHaveValue(latest);
      await expect(reason).toHaveValue("");
      await expect(page.locator("[data-flag-draft]")).toBeHidden();
    } finally {
      release.resolve();
      await request.put(url, {data:original});
    }
  });
}

test("toggling off a flag preserves corrected details queued before the toggle", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const id = workspace.tasks.find(task => task.name === "Anatomy").cases[0].id;
  const url = "/api/review/" + id;
  const original = {status:"Unreviewed", reason:"", notes:"", evidence:null, ...workspace.reviews[id]};
  const initial = {status:"Flagged", reason:"Other", notes:"Initial note"};
  const button = name => page.getByRole("button", {name, exact:true});
  let writes = 0, fail = true, received, release;
  const pending = new Promise(resolve => { received = resolve; });
  const gate = new Promise(resolve => { release = resolve; });
  try {
    await request.put(url, {data:initial});
    await page.route("**" + url, async route => {
      writes++;
      if (fail) {
        fail = false;
        await route.fulfill({status:500, json:{error:"Interrupted"}});
        return;
      }
      received();
      await gate;
      await route.continue();
    });
    await page.goto("/");
    await page.getByText("Flag details (optional)", {exact:true}).click();
    const notes = page.getByLabel("Optional notes");
    await notes.fill("First attempt");
    await button("Save details").click();
    await expect(button("Retry save")).toBeVisible();
    await notes.fill("Corrected note");
    await page.getByLabel("Flag reason").selectOption("");
    await button("Save details").click();
    await pending;
    await expect(button("Retry save")).toHaveCount(0);
    const saved = page.waitForResponse(r => r.url().endsWith(url) && r.status() === 200 &&
      r.request().postDataJSON().status === "Unreviewed");
    await button("Flag").click();
    release();
    await saved;
    await expect(page.locator("#reviewbar strong")).toHaveText("Unreviewed");
    expect(writes).toBe(3);
    const current = (await (await request.get("/api/workspace")).json()).reviews[id];
    expect(current).toEqual({status:"Unreviewed", reason:"", notes:"Corrected note"});
    await button("Flag").click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
    await page.getByText("Flag details (optional)", {exact:true}).click();
    await expect(notes).toHaveValue("Corrected note");
  } finally {
    release();
    await request.put(url, {data:original});
  }
});


test("pending review conflicts use the saved view's task labels after switching tasks", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const {id} = workspace.tasks.find(task => task.name === "Time series").cases[0];
  const target = "/api/review/" + id;
  const empty = {status:"Unreviewed", reason:"", notes:"", evidence:null};
  const button = name => page.getByRole("button", {name, exact:true});
  try {
    await request.put(target, {data:empty});
    await page.goto("/?case=" + id);
    await button("Interactive").click();
    await expect(button("Export image")).toBeVisible();
    const saved = page.waitForResponse(response => response.url().endsWith(target) && response.ok());
    await button("Flag").click();
    await saved;
    await page.getByText("Flag details (optional)", {exact:true}).click();
    await page.getByLabel("Optional notes").fill("Tab A draft");
    await request.put(target, {data:{status:"Flagged", notes:"Tab B saved"}});
    const pending = Promise.withResolvers();
    await page.route("**" + target, route => pending.resolve(route), {times:1});
    await button("Save details").click();
    const route = await pending.promise;
    await page.getByRole("combobox", {name:"QC task"}).selectOption("Anatomy");
    await route.continue();
    const conflict = page.locator("#review-errors");
    await expect(conflict).toContainText("Time series");
    await expect(conflict.getByText("Saved view · Raw frame 1 · Processed frame 1", {exact:true})).toHaveCount(2);
    await expect(conflict).toContainText("Tab B saved");
  } finally {
    await request.put(target, {data:{...empty, ...workspace.reviews[id]}});
  }
});
