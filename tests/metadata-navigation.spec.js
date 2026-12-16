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
