const {test, expect} = require("@playwright/test");
const {setCoordinates} = require("./viewer-controls.cjs");

const button = (page, name) => page.getByRole("button", {name, exact:true});

test("resampled MRI layers keep their native frame and voxel values in both modes and saved evidence", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const [{id}] = workspace.tasks.find(task => task.name === "Resampled layers").cases;
  const url = `/api/review/${id}`;
  await request.put(url, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
  await page.goto(`/?case=${id}`);
  await expect(page.locator("#view-notice")).toContainText("resampled using image headers");
  const image = page.locator("#scan-panes img");
  await expect(image).toHaveAttribute("alt", "Combined");
  await button(page, "Interactive").click();
  const location = page.locator("#viewer .location");
  await expect(location).toContainText("RAS");
  await setCoordinates(page, [12, 12, 12]);
  await expect(location).toContainText("Value 50 / 1 / 10");
  const frames = page.getByRole("group", {name:"Coarse run frames"});
  await frames.getByRole("button", {name:"Next frame"}).click();
  await expect(location).toContainText("Value 50 / 1 / 20");
  const trace = page.locator('.voxel-trace[data-layer="signal"]');
  await expect(trace).toContainText("20");
  await setCoordinates(page, [0, 0, 0]);
  await expect(location).toContainText("Value 50 / Outside image / Outside image");
  await expect(trace).toContainText("Outside image field of view");
  await setCoordinates(page, [12, 12, 12]);
  await expect(trace).toContainText("20");
  await button(page, "Mosaic").click();
  await expect(image).toHaveAttribute("alt", "Combined");
  await expect(page.locator("#scan-panes figcaption")).toContainText("Frame 2");
  const response = page.waitForResponse(response => response.request().method() === "PUT" && response.url().endsWith(url));
  await button(page, "Flag").click();
  const saved = await (await response).json();
  expect(saved.evidence.resampling).toEqual({method:"nearest", target:"anatomy", overlays:["coverage", "signal"]});
  expect(saved.evidence.frames).toEqual({signal:2});
  await page.reload();
  await expect(image).toBeVisible();
  const reopen = button(page, "Open saved view");
  if (!await reopen.isVisible()) await page.getByText("Flag details (optional)", {exact:true}).click();
  await reopen.click();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
  await expect(page.locator("#scan-panes figcaption")).toContainText("Frame 2");
  await button(page, "View separately").click();
  await expect(page.locator("#scan-panes img")).toHaveCount(3);
  await button(page, "Back to stack").click();
  await expect(image).toHaveAttribute("alt", "Combined");
  await request.put(url, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
});

test("reopening an earlier saved underlay preserves the layers actually displayed", async ({page, request}) => {
  const workspace = await (await request.get("/api/workspace")).json();
  const [{id}] = workspace.tasks.find(task => task.name === "Resampled layers").cases;
  const geometry = await (await request.get(`/api/geometry/${id}`)).json();
  const evidence = {mode:"mosaic", display:"underlay", columns:0, zoom:1, frames:{}, mask:false, settings:{},
    prepared:[], offsets:{underlay:{x:0,y:0}}, sources:{anatomy:geometry.headers.anatomy.source_revision},
    layers:{underlay:"anatomy", base:"anatomy", checked:["coverage", "signal"], overlays:[], comparison:null,
      selected:"anatomy", settings:{}}};
  const url = `/api/review/${id}`;
  expect((await request.put(url, {data:{status:"Flagged", reason:"", notes:"", evidence}})).ok()).toBe(true);
  await page.goto(`/?case=${id}`);
  const image = page.locator("#scan-panes img");
  await expect(image).toHaveAttribute("alt", "Combined");
  const reopen = button(page, "Open saved view");
  if (!await reopen.isVisible()) await page.getByText("Flag details (optional)", {exact:true}).click();
  await reopen.click();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
  await expect(image).toHaveAttribute("alt", "Base scan");
  await page.getByLabel("Choose overlays", {exact:true}).click();
  await expect(page.getByRole("checkbox", {name:"Show Coarse run", exact:true})).not.toBeChecked();
  await request.put(url, {data:{status:"Unreviewed", reason:"", notes:"", evidence:null}});
});
