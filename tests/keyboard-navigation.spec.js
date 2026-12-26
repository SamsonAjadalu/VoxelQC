const {test, expect} = require("@playwright/test");

const button = (page, name) => page.getByRole("button", {name, exact:true});
const identity = page => page.locator("#identity");
const activeRow = page => page.locator("#cases .case.active");
const motionCases = ["001 / visit-A / 01", "001 / visit-A / 02", "001 / visit-B / 01",
  "010 / visit-A / 01", "020 / 01"];

test("case row focus follows runs, sessions, collapsed subjects and filtered case boundaries", async ({page}) => {
  await page.goto("/");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Motion QC");
  const group = page.locator('#cases details[data-subject="010"]');
  await group.locator("summary").click();
  await expect(group).not.toHaveAttribute("open", "");
  await button(page, motionCases[0]).click();
  await expect(activeRow(page)).toBeFocused();
  for (const name of motionCases.slice(1)) {
    await page.keyboard.press("ArrowRight");
    await expect(identity(page)).toHaveText(name);
    await expect(activeRow(page)).toBeFocused();
  }
  await expect(group).toHaveAttribute("open", "");
  await page.keyboard.press("ArrowRight");
  await expect(identity(page)).toHaveText(motionCases.at(-1));
  for (const name of motionCases.slice(0, -1).reverse()) {
    await page.keyboard.press("ArrowLeft");
    await expect(identity(page)).toHaveText(name);
    await expect(activeRow(page)).toBeFocused();
  }
  await page.keyboard.press("ArrowLeft");
  await expect(identity(page)).toHaveText(motionCases[0]);

  const query = page.getByRole("searchbox", {name:"Find case"});
  await query.fill("001");
  await page.keyboard.press("ArrowRight");
  await expect(query).toBeFocused();
  await expect(identity(page)).toHaveText(motionCases[0]);
  await button(page, motionCases[0]).click();
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await expect(identity(page)).toHaveText(motionCases[2]);
  await expect(activeRow(page)).toBeFocused();
  await page.keyboard.press("ArrowLeft");
  await expect(identity(page)).toHaveText(motionCases[1]);
});

test("neutral workspace clicks switch arrows from scan controls back to cases", async ({page}) => {
  await page.goto("/");
  await button(page, "Interactive").click();
  await expect(button(page, "Export image")).toBeVisible();
  const original = await identity(page).textContent();
  const canvas = page.locator("#scan-panes canvas");
  await canvas.click({position:{x:90,y:65}});
  await expect(canvas).toBeFocused();
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("ArrowRight");
  await expect(identity(page)).toHaveText(original);

  await page.locator("body").click({position:{x:2,y:2}});
  const toolbar = page.locator("#case-toolbar");
  await expect(toolbar).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#position")).toHaveText(/^2 of /);
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#position")).toHaveText(/^3 of /);
  await expect(toolbar).toBeFocused();
  await page.keyboard.press("Shift+ArrowLeft");
  await expect(page.locator("#position")).toHaveText(/^3 of /);
  await page.keyboard.press("ArrowLeft");
  await page.keyboard.press("ArrowLeft");
  await expect(identity(page)).toHaveText(original);
  await expect(toolbar).toBeFocused();

  // Focus lost during an unrelated render cannot become a case-navigation shortcut.
  await toolbar.evaluate(element => element.blur());
  await page.keyboard.press("ArrowRight");
  await expect(identity(page)).toHaveText(original);
  await identity(page).click();
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#position")).toHaveText(/^2 of /);
});

test("a case selected in the narrow drawer remains keyboard navigable after the drawer closes", async ({page}) => {
  await page.setViewportSize({width:430,height:820});
  await page.goto("/");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Motion QC");
  await button(page, "Cases").click();
  await button(page, motionCases[0]).click();
  await expect(page.locator("#case-sidebar")).toBeHidden();
  await expect(page.locator("#case-toolbar")).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(identity(page)).toHaveText(motionCases[1]);
  await page.keyboard.press("ArrowRight");
  await expect(identity(page)).toHaveText(motionCases[2]);
});

test("Escape cancels a frame edit before closing the narrow drawer", async ({page}) => {
  await page.setViewportSize({width:400,height:700});
  await page.goto("/");
  await page.locator("#task").selectOption("Time series with missing voxels");
  const frame = page.getByRole("spinbutton", {name:"Underlay frame", exact:true});
  await expect(frame).toHaveValue("1");
  await button(page, "Viewer").click();
  await frame.fill("33");
  await frame.press("Enter");
  await expect(frame).toHaveAttribute("aria-invalid", "true");
  await page.keyboard.press("Escape");
  await expect(frame).toHaveValue("1");
  await expect(frame).toBeFocused();
  await expect(page.locator("#case-sidebar")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator("#case-sidebar")).toBeHidden();
});

test("Escape closes the image header before the drawer that opened it", async ({page}) => {
  await page.setViewportSize({width:390,height:844});
  await page.goto("/");
  await expect(page.locator("#viewer img")).toBeVisible();
  await button(page, "Cases").click();
  await page.getByText("Source images", {exact:true}).click();
  const trigger = button(page, "Show header for T1 anatomy");
  await trigger.click();
  const header = page.getByRole("dialog", {name:"Image header"});
  await expect(header).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(header).toBeHidden();
  await expect(trigger).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(page.locator("#case-sidebar")).toBeHidden();
});

test("frame transport and idle frame input own arrows at both boundaries without stealing edits", async ({page}) => {
  await page.goto("/");
  await page.getByRole("combobox", {name:"QC task"}).selectOption("Time series");
  await button(page, "Interactive").click();
  const original = await identity(page).textContent();
  const raw = page.getByRole("group", {name:"Raw frames"});
  const frame = raw.getByRole("spinbutton");
  const graph = page.getByRole("slider", {name:"Raw voxel signal frame", exact:true});
  await raw.getByRole("button", {name:"Next frame"}).focus();
  for (const value of ["2", "3", "4"]) {
    await page.keyboard.press("ArrowRight");
    await expect(frame).toHaveValue(value);
  }
  await expect(frame).toBeFocused();
  await page.keyboard.press("ArrowRight");
  await expect(frame).toHaveValue("4");
  await page.keyboard.press("ArrowLeft");
  await expect(frame).toHaveValue("3");
  await expect(graph).toHaveAttribute("aria-valuenow", "3");

  await frame.fill("2");
  await page.keyboard.press("ArrowLeft");
  await expect(frame).toHaveValue("2");
  await expect(graph).toHaveAttribute("aria-valuenow", "3");
  await frame.press("Enter");
  await expect(graph).toHaveAttribute("aria-valuenow", "2");
  await raw.getByRole("button", {name:"Previous frame"}).press("ArrowLeft");
  await expect(frame).toHaveValue("1");
  await expect(frame).toBeFocused();
  await frame.press("ArrowLeft");
  await expect(frame).toHaveValue("1");
  await graph.press("ArrowRight");
  await expect(graph).toHaveAttribute("aria-valuenow", "2");
  await expect(identity(page)).toHaveText(original);
});
