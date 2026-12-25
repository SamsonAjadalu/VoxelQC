const { test, expect } = require("@playwright/test");

test("keyboard search exposes visits in a collapsed group and reports the active sort", async ({page}) => {
  await page.goto("/");
  const group = page.locator("#cases details").filter({has: page.locator("summary", {hasText:"001"})});
  await group.locator("summary").press("Enter");
  await expect(group).not.toHaveAttribute("open", "");
  const query = page.getByRole("searchbox", {name:"Find case"});
  await query.fill("001");
  const visits = page.locator("#cases button.case");
  await expect(visits).toHaveCount(2);
  await expect(visits.first()).toBeVisible();
  await expect(visits.last()).toBeVisible();
  await query.press("Escape");
  await expect(group).not.toHaveAttribute("open", "");
  const statusFilter = page.getByRole("combobox", {name:"Review status"});
  await statusFilter.selectOption("Unreviewed");
  await expect(page.getByRole("button", {name:"001 / visit-A", exact:true})).toBeVisible();
  await statusFilter.selectOption("");
  await expect(group).not.toHaveAttribute("open", "");

  const sort = page.getByRole("combobox", {name:"Sort by"});
  await sort.selectOption("expert_rating");
  await sort.press("Tab");
  const direction = page.getByRole("button", {name:"Sort direction"});
  await expect(direction).toBeFocused();
  await expect(direction).toHaveAccessibleDescription("Ascending");
  await direction.press("Enter");
  await expect(direction).toHaveAccessibleDescription("Descending");
  await direction.press("Tab");
  await expect(visits.first()).toBeFocused();
  const metric = await visits.first().locator(".metric").innerText();
  await expect(visits.first()).toHaveAccessibleDescription("Unreviewed, expert_rating " + metric);
});

test("review summary counts the search cohort and updates when a review is saved", async ({page, request}) => {
  const {tasks} = await (await request.get("/api/workspace")).json();
  const cases = tasks.find(task => task.name === "Motion QC").cases;
  const matching = cases.filter(item => item.key[0] === "001");
  expect(matching).toHaveLength(3);
  const saved = new Map();
  const empty = {status:"Unreviewed", reason:"", notes:"", evidence:null};
  async function setReview(item, record) {
    const url = "/api/review/" + item.id;
    const context = await (await request.get(url + "/context")).json();
    if (!saved.has(item.id)) saved.set(item.id, context.record || empty);
    const response = await request.put(url, {data:{...record, review_revision:context.revision}});
    expect(response.ok(), await response.text()).toBeTruthy();
  }
  const count = status => page.locator("#counts .count").filter({hasText:status}).locator("strong");
  async function expectCounts(unreviewed, passed, flagged) {
    await expect(count("Unreviewed")).toHaveText(String(unreviewed));
    await expect(count("Passed")).toHaveText(String(passed));
    await expect(count("Flagged")).toHaveText(String(flagged));
  }
  try {
    for (const item of cases) await setReview(item, empty);
    await setReview(matching[0], {...empty, status:"Passed"});
    await setReview(matching[1], {...empty, status:"Flagged"});
    await setReview(cases.find(item => item.key[0] === "010"), {...empty, status:"Passed"});
    await setReview(cases.find(item => item.key[0] === "020"), {...empty, status:"Flagged"});
    await page.goto("/");
    await page.locator("#task").selectOption("Motion QC");
    await expectCounts(1, 2, 2);
    const search = page.getByRole("searchbox", {name:"Find case"});
    await search.fill("001");
    await expectCounts(1, 1, 1);
    await expect(page.locator("#review-summary-scope")).toHaveText("Matching search");
    const filter = page.getByRole("combobox", {name:"Review status"});
    await filter.selectOption("Unreviewed");
    await expectCounts(1, 1, 1);
    await expect(page.locator("#cases button.case")).toHaveCount(1);
    await expect(page.locator("#identity")).toHaveText(matching[2].key.filter(Boolean).join(" / "));
    await filter.selectOption("");
    await page.getByRole("button", {name:"Pass", exact:true}).click();
    await expectCounts(0, 2, 1);
    await search.fill("unknown case");
    await expectCounts(0, 0, 0);
    await search.clear();
    await expectCounts(0, 3, 2);
    await expect(page.locator("#review-summary-scope")).toHaveText("Current QC task");
  } finally {
    for (const item of cases) if (saved.has(item.id)) await setReview(item, saved.get(item.id));
  }
});

test("the column chooser and selections belong to each task across case changes", async ({page}) => {
  await page.goto("/");
  const chooser = page.locator("#metadata details details");
  await chooser.locator("summary").press("Enter");
  await page.getByRole("checkbox", {name:"expert_rating"}).uncheck();
  await expect(page.locator("#metadata dt", {hasText:"expert_rating"})).toHaveCount(0);

  const task = page.locator("#task");
  await task.selectOption("Motion QC");
  await expect(chooser).not.toHaveAttribute("open", "");
  await page.getByRole("button", {name:"Next case"}).press("Enter");
  await expect(chooser).not.toHaveAttribute("open", "");
  await chooser.locator("summary").press("Enter");
  await expect(page.getByRole("checkbox", {name:"mean_signal"})).toBeChecked();
  await task.selectOption("Anatomy");
  await expect(chooser).toHaveAttribute("open", "");
  await expect(page.getByRole("checkbox", {name:"expert_rating"})).not.toBeChecked();
  await expect(page.getByRole("checkbox", {name:"mean_signal"})).toHaveCount(0);
});

test("resizing the Cases dock keeps keyboard focus in the search field", async ({page}) => {
  await page.setViewportSize({width:1280, height:720});
  await page.goto("/");
  const query = page.getByRole("searchbox", {name:"Find case"});
  await query.focus();
  const identity = await page.locator("#identity").innerText();
  await page.setViewportSize({width:360, height:640});
  await expect(query).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#identity")).toHaveText(identity);
});

test("an absent subject cannot carry a review across tasks and Next opens the first case", async ({page}) => {
  await page.goto("/");
  const task = page.locator("#task");
  await task.selectOption("Motion QC");
  await page.locator("#cases .case").last().click();
  await expect(page.locator("#identity")).toHaveText("020 / 01");
  await task.selectOption("Participants");
  await expect(page.locator("#viewer")).toContainText("use Next to open the first available case");
  await expect(page.locator("#cases .active")).toHaveCount(0);
  await expect(page.locator("#pass-review")).toHaveCount(0);
  await expect(page.locator("#next")).toBeEnabled();
  await page.locator("#next").click();
  await expect(page.locator("#identity")).toHaveText("001");
  await expect(page.locator("#cases .active")).toHaveCount(1);
  await expect(page.locator("#viewer img")).toBeVisible();
  await expect(page.locator("#pass-review")).toBeEnabled();
  await expect(page.locator("#previous")).toBeDisabled();
});

test("viewer column choices survive a tab restart and stay scoped to the task", async ({page, context}) => {
  await page.goto("/");
  await page.locator("#metadata details details summary").click();
  await page.getByRole("checkbox", {name:"expert_rating"}).uncheck();
  const url = page.url();
  await page.close();
  const restored = await context.newPage();
  await restored.goto(url);
  await expect(restored.locator("#metadata dt", {hasText:"site"})).toHaveCount(1);
  await expect(restored.locator("#metadata dt", {hasText:"expert_rating"})).toHaveCount(0);
  await restored.locator("#task").selectOption("Motion QC");
  await expect(restored.locator("#metadata dt", {hasText:"expert_rating"})).toHaveCount(1);
});
