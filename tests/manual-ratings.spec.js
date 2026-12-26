const {test, expect} = require("@playwright/test");

test("manual ratings stay with each case and review decisions remain independent", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const [first, second] = workspace.tasks.find(task => task.name === "Manual ratings").cases;
  const summary = page.locator("#rating-settings summary");
  const button = name => page.getByRole("button", {name, exact:true});
  const motion = page.getByLabel("Head motion", {exact:true});
  const coverage = page.getByLabel("Coverage", {exact:true});
  const confidence = page.getByLabel("Confidence", {exact:true});
  const caseUrl = id => `/api/review/${id}`;
  async function putReview(id, data) {
    const response = await request.get(caseUrl(id) + "/context");
    expect(response.ok()).toBe(true);
    const {revision} = await response.json();
    const saved = await request.put(caseUrl(id), {data:{...data, review_revision:revision}});
    expect(saved.ok()).toBe(true);
  }
  for (const item of [first, second]) {
    await putReview(item.id, {
      status:"Unreviewed", reason:"", notes:"", evidence:null,
      ratings:{motion:null, confidence:null, coverage:null},
    });
  }
  async function save(action, id = first.id) {
    const response = page.waitForResponse(r => r.url().endsWith(caseUrl(id)) && r.ok());
    await action();
    return (await response).json();
  }
  await page.goto(`/?case=${first.id}`);
  await expect(summary).toBeVisible();
  await expect(motion).toBeHidden();
  await summary.click();
  await expect(motion.locator("option")).toHaveText(["Unscored", "0 — None", "10 — Severe"]);
  const firstRating = await save(() => motion.selectOption({label:"0 — None"}));
  expect(firstRating).toMatchObject({status:"Unreviewed", ratings:{motion:{score:0, label:"None"}}});
  expect(await save(() => coverage.selectOption({label:"Partial"}))).toMatchObject({ratings:{coverage:{label:"Partial"}}});
  await expect(button("Export image")).toBeVisible();
  const flag = await save(() => button("Flag").click());
  expect(flag).toMatchObject({status:"Flagged", evidence:{mode:"mosaic"}, ratings:firstRating.ratings});
  await button("Next case").click();
  await summary.click();
  await expect(motion).toHaveValue("");
  expect(await save(() => confidence.selectOption({label:"5"}), second.id)).toMatchObject({ratings:{confidence:{score:5}}});
  await button("Previous case").click();
  await summary.click();
  await expect(motion.locator("option:checked")).toHaveText("0 — None");
  await expect(coverage.locator("option:checked")).toHaveText("Partial");
  const passed = await save(() => button("Pass").click());
  expect(passed).toMatchObject({status:"Passed", ratings:firstRating.ratings});
  await page.setViewportSize({width:390, height:844});
  await page.reload();
  await summary.click();
  await expect(motion.locator("option:checked")).toHaveText("0 — None");
  await expect.poll(async () => {
    const {x, width} = await motion.boundingBox();
    return x + width;
  }).toBeLessThanOrEqual(390);
  await putReview(first.id, {ratings:{motion:{score:10, label:"Severe"}}});
  await motion.selectOption("");
  await expect(page.getByRole("alert")).toContainText("Head motion · 10 — Severe");
  await button("Use saved review").click();
  await summary.click();
  await expect(motion.locator("option:checked")).toHaveText("10 — Severe");
  expect(await save(() => motion.selectOption(""))).toMatchObject({status:"Passed", ratings:{coverage:{label:"Partial"}}});
  const exported = await (await request.get("/api/export.csv")).text();
  expect(exported).toContain("rating.motion.score,rating.motion.label,rating.confidence.score,rating.coverage.label");
});

test("open ratings stay in reach when a pending scan finishes loading", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const [first] = workspace.tasks.find(task => task.name === "Manual ratings").cases;
  await page.setViewportSize({width:390, height:844});
  let resume;
  const pending = new Promise(resolve => { resume = resolve; });
  await page.route("**/api/mosaic/**", async route => {
    await pending;
    await route.continue();
  });
  const fields = page.locator("#rating-settings .rating-fields");
  async function fits() {
    const bounds = await fields.boundingBox();
    return Boolean(bounds && bounds.x >= 0 && bounds.x + bounds.width <= 390);
  }
  try {
    await page.goto(`/?case=${first.id}`);
    await page.locator("#rating-settings summary").click();
    await expect(page.locator("#pass-review")).toBeDisabled();
    await expect.poll(fits).toBe(true);
  } finally {
    resume();
  }
  await expect(page.locator("#pass-review")).toBeEnabled();
  await expect.poll(fits).toBe(true);
});

test("optional ratings open over the scan and fit a narrow viewport", async ({page}) => {
  const toolbar = page.locator("#case-toolbar");
  const summary = toolbar.locator("#rating-settings summary");
  const fields = toolbar.locator(".rating-fields");
  const viewer = page.locator("#viewer");
  const task = page.getByLabel("QC task");
  await page.goto("/");
  await expect(task).toHaveValue("Anatomy");
  await expect(summary).toHaveCount(0);
  await task.selectOption("Manual ratings");
  await expect(page.getByRole("button", {name:"Export image", exact:true})).toBeVisible();
  await expect(summary).toBeVisible();
  const scanTop = (await viewer.boundingBox()).y;
  await summary.click();
  await expect(fields.getByLabel("Head motion")).toBeVisible();
  expect((await viewer.boundingBox()).y).toBe(scanTop);
  await fields.getByLabel("Head motion").press("Escape");
  await expect(fields).toBeHidden();
  await expect(summary).toBeFocused();

  await summary.click();
  await page.setViewportSize({width:320, height:720});
  await expect.poll(async () => {
    const {x, width} = await fields.boundingBox();
    return x >= 0 && x + width <= 320;
  }).toBe(true);
  await toolbar.locator("#identity").click();
  await expect(fields).toBeHidden();
});
