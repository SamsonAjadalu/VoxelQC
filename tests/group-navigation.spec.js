const { test, expect } = require("@playwright/test");

const table = "/group?task=Group%20QC&mode=scatter&x=mean_signal&y=displacement";

test("ordinary case navigation survives reload and a visit to Group QC", async ({page}) => {
  await page.goto("/");
  await page.getByLabel("QC task").selectOption("Motion QC");
  await page.getByRole("button", {name:"Next case"}).click();
  const caseId = new URL(page.url()).searchParams.get("case");
  expect(caseId).toBeTruthy();
  const selected = await page.locator("#identity").textContent();
  await page.reload();
  await expect(page.getByLabel("QC task")).toHaveValue("Motion QC");
  await expect(page.locator("#identity")).toHaveText(selected);
  await page.getByRole("link", {name:"Group QC", exact:true}).click();
  await page.getByRole("button", {name:"Heatmap", exact:true}).click();
  await page.getByLabel("QC table").selectOption("Anatomy measurements");
  await expect(page.getByRole("button", {name:"Heatmap", exact:true})).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("link", {name:"Case workspace"}).click();
  await expect(page.getByLabel("QC task")).toHaveValue("Motion QC");
  await expect(page.locator("#identity")).toHaveText(selected);
  expect(new URL(page.url()).searchParams.get("case")).toBe(caseId);
});

test("keyboard selection survives reload and case return restores chart focus", async ({page}) => {
  await page.setViewportSize({width:360,height:640});
  await page.goto(table);
  const plot = page.locator("#plot");
  await expect(page.locator("circle[data-row]").first()).toBeVisible();
  await plot.focus();
  await page.keyboard.press("Home");
  const first = await page.locator("#row-select").inputValue();
  const untouched = await plot.evaluate(node => node.dispatchEvent(new KeyboardEvent("keydown", {
    key:"ArrowRight", altKey:true, bubbles:true, cancelable:true,
  })));
  expect(untouched).toBe(true);
  await expect(page.locator("#row-select")).toHaveValue(first);
  await page.keyboard.press("ArrowRight");
  const selected = await page.locator("#row-select").inputValue();
  await page.reload();
  await expect(page.locator("#row-select")).toHaveValue(selected);
  await plot.scrollIntoViewIfNeeded();
  await plot.focus();
  const scroll = await page.evaluate(()=>window.scrollY);
  await page.keyboard.press("Enter");
  await page.getByRole("link",{name:"Back to Group QC"}).click();
  await expect(plot).toBeFocused();
  await expect(page.locator("#row-select")).toHaveValue(selected);
  await expect.poll(async()=>Math.abs(await page.evaluate(()=>window.scrollY)-scroll)).toBeLessThanOrEqual(2);
  await page.keyboard.press("Enter");
  await expect(page.locator("#identity")).toContainText("001 / visit-A / 02");
  await page.goBack();
  await expect(plot).toBeFocused();
  await expect(page.locator("#row-select")).toHaveValue(selected);
});

test("heatmap pagination, keyboard and inspector agree on the selected row", async ({page}) => {
  await page.setViewportSize({width:375,height:680});
  // Supply three full pages to the real explorer without growing the demo image fixture.
  await page.route("**/api/group/table?*",async route=>{
    const response = await route.fetch();
    const payload = await response.json();
    const template = payload.rows[0];
    payload.rows = Array.from({length:72},(_,i)=>({
      values:{...template.values,subject:String(i+1),mean_signal:String(i)},case_id:null,preview:null
    }));
    await route.fulfill({response,json:payload});
  });
  await page.goto(table+"&row=38");
  await page.getByRole("button",{name:"Heatmap",exact:true}).click();
  const current = page.locator("#heat-table tr[aria-current=true]");
  await expect(current).toHaveAttribute("data-row","38");
  await expect(page.locator("#page-label")).toContainText("25–48");
  await page.getByRole("button",{name:"Next",exact:true}).click();
  await expect(current).toHaveAttribute("data-row","48");
  await expect(page.locator("#row-select")).toHaveValue("48");
  await current.focus();
  await page.keyboard.press("ArrowUp");
  await expect(current).toHaveAttribute("data-row","47");
  await expect(current).toBeFocused();
  await expect(page.locator("#page-label")).toContainText("25–48");
  await page.keyboard.press("ArrowDown");
  await expect(current).toHaveAttribute("data-row","48");
  await expect(current).toBeFocused();
  await page.reload();
  await expect(current).toHaveAttribute("data-row","48");
  await expect(page.locator("#page-label")).toContainText("49–72");
  await expect(page.locator("#row-select")).toHaveValue("48");
});

test("a row bookmark follows identity on reorder and never falls back to the new occupant", async ({page}) => {
  let revision = "original";
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const payload = await response.json();
    const [first, second, ...rest] = payload.rows;
    payload.rows = revision === "original" ? [first, second, ...rest] :
      revision === "reordered" ? [second, first, ...rest] : [first, ...rest];
    await route.fulfill({response, json:payload});
  });
  await page.goto(table + "&row=1");
  await expect(page.locator("#row-select")).toHaveValue("1");
  const key = new URL(page.url()).searchParams.get("row_key");
  expect(key).toMatch(/^[0-9a-f]{24}$/);
  const bookmark = page.url();
  revision = "reordered";
  await page.goto(bookmark);
  await expect(page.locator("#row-select")).toHaveValue("0");
  await expect(page.locator("#open-case")).toBeVisible();
  revision = "removed";
  await page.goto(bookmark);
  await expect(page.locator("#bookmark-status")).toContainText("saved row is unavailable");
  await expect(page.locator("#row-select")).toHaveValue("");
  await expect(page.locator("#open-case")).toBeHidden();
  await page.locator("#plot").focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("#bookmark-status")).toBeVisible();
  await expect(page.locator("#open-case")).toBeHidden();
  await page.getByRole("button", {name:"Heatmap", exact:true}).click();
  await expect(page.locator("#bookmark-status")).toBeVisible();
  await page.locator("#row-select").selectOption("0");
  await expect(page.locator("#bookmark-status")).toBeHidden();
  await expect(page.locator("#open-case")).toBeVisible();
});

test("row and case bookmarks decline a different workspace on the same local address", async ({page,request}) => {
  let changedSource = false;
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const payload = await response.json();
    if (changedSource) payload.table_key = "different-table";
    await route.fulfill({response,json:payload});
  });
  await page.goto(table + "&row=1");
  const openCase = page.locator("#open-case");
  await expect(openCase).toBeVisible();
  const bookmark = page.url();
  expect(new URL(bookmark).searchParams.get("table_key")).toMatch(/^[0-9a-f]{24}$/);
  const caseURL = new URL(await openCase.getAttribute("href"), bookmark);
  expect(caseURL.searchParams.get("workspace_key")).toMatch(/^[0-9a-f]{24}$/);
  expect((await request.get(caseURL.href)).ok()).toBeTruthy();
  caseURL.searchParams.set("workspace_key","other-workspace");
  const wrongCase = await request.get(caseURL.href);
  expect(wrongCase.status()).toBe(404);
  expect((await wrongCase.json()).error).toContain("different workspace");
  const wrongTab = await page.goto(caseURL.href);
  expect(wrongTab.status()).toBe(404);
  await expect(page.getByRole("heading", {name:"Case unavailable"})).toBeVisible();
  await expect(page.getByText(/belongs to a different workspace/)).toBeVisible();
  await page.getByRole("link", {name:"Open current workspace"}).click();
  await expect(page.getByLabel("QC task", {exact:true})).toBeVisible();

  changedSource = true;
  await page.goto(bookmark);
  await expect(page.locator("#bookmark-status")).toContainText("different table");
  await expect(openCase).toBeHidden();
  await page.locator("#row-select").selectOption("1");
  await expect(openCase).toBeVisible();
  expect(new URL(page.url()).searchParams.get("table_key")).toBe("different-table");
});

test("a large table keeps the picker usable and can select a row beyond its initial choices", async ({page}) => {
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const payload = await response.json();
    const [template] = payload.rows;
    payload.rows = Array.from({length:1200}, (_,i) => ({
      values:{...template.values,subject:`person-${i+1}`,mean_signal:String(i)},
      case_id:null, preview:null, row_key:`person-${i+1}`,
    }));
    await route.fulfill({response, json:payload});
  });
  await page.goto(table);
  const picker = page.getByLabel("Table row", {exact:true});
  await expect(picker.locator("option")).toHaveCount(1000);
  await expect(page.locator("#row-picker-range")).toContainText("Use Find a row");
  await page.locator("#row-search-tools summary").click();
  const search = page.getByRole("searchbox", {name:"Search rows"});
  await search.fill("#1200");
  await search.press("Enter");
  await expect(picker).toHaveValue("1199");
  await expect(page.locator("#row-title")).toContainText("person-1200");
  await page.locator("#table-panel > summary").click();
  const current = page.locator("#data-table tr[aria-current=true]");
  await expect(current).toHaveAttribute("data-index", "1199");
  await expect.poll(() => current.evaluate(row => {
    const bounds = row.closest("#data-scroll").getBoundingClientRect();
    const target = row.getBoundingClientRect();
    return target.top >= bounds.top && target.bottom <= bounds.bottom + 1;
  })).toBe(true);
  await page.locator("#table-panel > summary").click();
  await search.fill("");
  await expect(picker).toHaveValue("1199");
  await expect(picker.locator("option")).toHaveCount(1001);
  await page.locator("#plot").focus();
  await page.keyboard.press("ArrowLeft");
  await expect(picker).toHaveValue("1198");
  await expect(picker.locator("option")).toHaveCount(1001);
});

test("a restored exact row search follows the bookmarked observation after its table moves it", async ({page}) => {
  let moved = false;
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const payload = await response.json();
    if (moved) payload.rows.unshift(payload.rows.pop());
    await route.fulfill({response, json:payload});
  });
  await page.goto(table);
  await page.locator("#row-search-tools summary").click();
  const search = page.getByRole("searchbox", {name:"Search rows"});
  await search.fill("#4");
  await search.press("Enter");
  const picker = page.getByLabel("Table row", {exact:true});
  await expect(picker).toHaveValue("3");
  const bookmark = new URL(page.url()).searchParams.get("row_key");
  expect(bookmark).toBeTruthy();
  moved = true;
  await page.reload();
  await expect(search).toHaveValue("#1");
  await expect(picker).toHaveValue("0");
  expect(new URL(page.url()).searchParams.get("row_key")).toBe(bookmark);
});

test("a burst of row selections preserves the latest bookmark within browser history limits", async ({page}) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const payload = await response.json();
    const [template] = payload.rows;
    payload.rows = Array.from({length:160}, (_,i) => ({
      values:{...template.values,subject:`person-${i+1}`},
      case_id:null, preview:null, row_key:`identity-${i+1}`,
    }));
    await route.fulfill({response, json:payload});
  });
  await page.goto(table);
  await page.locator("#row-select").evaluate(select => {
    for (let i = 1; i <= 132; i++) {
      select.value = String(i);
      select.dispatchEvent(new Event("change"));
    }
  });
  await expect(page.locator("#row-title")).toContainText("person-133");
  await expect(page).toHaveURL(url => url.searchParams.get("row_key") === "identity-133");
  expect(errors).toEqual([]);
  await page.reload();
  const picker = page.locator("#row-select");
  await expect(picker).toHaveValue("132");

  // Reload inside the same browser event task, before the trailing write can run.
  const reloading = page.waitForEvent("load");
  await picker.evaluate(select => {
    for (let i = 1; i <= 145; i++) {
      select.value = String(i);
      select.dispatchEvent(new Event("change"));
    }
    location.reload();
  });
  await reloading;
  await expect(picker).toHaveValue("145");
  await expect(page).toHaveURL(url => url.searchParams.get("row_key") === "identity-146");
  expect(errors).toEqual([]);
});
