const { test: base, expect } = require("@playwright/test");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { mkdtemp, writeFile, readFile, rm } = require("node:fs/promises");
const { tmpdir } = require("node:os");
const path = require("node:path");

const png = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAQAAAAECAAAAACMmsGiAAAAEElEQVR4nGMsZWBgYGJAIQAJEwB9CmTLIgAAAABJRU5ErkJggg==", "base64");

// Launch the public CLI, reusing the same state when a table is reopened.
async function serve(config, use, {port = "0", state = "state"} = {}) {
  const directory = path.dirname(config);
  const server = spawn(".venv/bin/python", ["-m", "voxelqc", config, "--port", port,
    "--state", path.join(directory, state), "--cache", path.join(directory, "cache")],
    { cwd: path.resolve(__dirname, ".."), stdio: ["ignore", "ignore", "pipe"] });
  try {
    const url = await new Promise((resolve, reject) => {
      let log = "";
      server.once("error", reject);
      server.once("exit", code => reject(new Error("Server exited (" + code + "): " + log)));
      server.stderr.on("data", chunk => {
        log = (log + chunk.toString()).slice(-4096);
        const match = log.match(/Running on (http:\/\/127\.0\.0\.1:\d+)/);
        if (match) resolve(match[1]);
      });
    });
    await use(url);
  } finally {
    if (server.pid && server.exitCode == null && server.signalCode == null) {
      const closed = once(server, "exit");
      server.kill();
      await closed;
    }
  }
}

base("an unsaved flag draft stays with its reviewer when a port is reused", async ({page}, testInfo) => {
  const yaml = testInfo.outputPath("workspace.yaml");
  const image = testInfo.outputPath("001.png");
  await writeFile(yaml, 'tasks:\n  Scan:\n    figures: [{path: "{subject}.png"}]\n');
  await writeFile(image, png);
  const notes = page.getByLabel("Optional notes");
  let port;
  async function open(state, expected) {
    await serve(yaml, async origin => {
      port = new URL(origin).port;
      await page.goto(origin);
      await expect(page.locator("#pass-review")).toBeEnabled();
      if (await page.locator("#reviewbar strong").innerText() === "Unreviewed") {
        await page.getByRole("button", {name:"Flag", exact:true}).click();
        await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
      }
      if (!await notes.isVisible()) await page.locator("#flag-settings summary").click();
      await expect(notes).toHaveValue(expected);
      await expect(page.getByText("Unsaved draft from a previous scan")).toHaveCount(0);
      if (!expected) await notes.fill(state + " draft");
    }, {port, state});
  }
  await open("alice", "");
  await open("bob", "");
  await open("alice", "alice draft");
  // A replacement scan must not reveal the other reviewer's earlier drafts either.
  await writeFile(image, png);
  await open("charlie", "");
});

const test = base.extend({
  csvURL: [async ({}, use) => {
    const directory = await mkdtemp(path.join(tmpdir(), "voxelqc-table-"));
    try {
      const csv = path.join(directory, "measurements.csv");
      await writeFile(csv, [
        "participant_id,pipeline,batch,quality,motion,constant,preview",
        "001,alpha,10,4.2,1.4,7,alpha.png",
        "001,beta,20,4.2,1.4,7,beta.png",
        "002,alpha,10,,2.1,7,",
        "003,beta,20,6.8,9.2,7,",
        "004,alpha,10,7.3,2.3,7,",
        "005,beta,20,8.1,4.5,7,",
      ].join("\n") + "\n");
      for (const name of ["alpha.png", "beta.png"]) await writeFile(path.join(directory, name), png);
      await serve(csv, use);
    } finally {
      await rm(directory, {recursive:true, force:true});
    }
  }, {scope:"worker"}],
});

test("a replacement MRN cannot inherit an old review or bookmark and history stays downloadable", async ({page}, testInfo) => {
  const csv = testInfo.outputPath("table.csv");
  await writeFile(testInfo.outputPath("shared.png"), png);
  await writeFile(csv, "MRN,image,score\n001,shared.png,3.2\n");
  let bookmark;
  await serve(csv, async url => {
    await page.goto(url);
    await expect(page.locator("#review-history")).toBeHidden();
    await page.locator("#open-case").click();
    await expect(page.locator("#identity")).toHaveText("001");
    bookmark = new URL(page.url()).search;
    await page.getByRole("button", {name:"Pass", exact:true}).click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
  });
  await writeFile(csv, "MRN,image,score\n002,shared.png,3.2\n");
  await serve(csv, async url => {
    expect((await page.request.get(url + "/" + bookmark)).status()).toBe(404);
    await page.goto(url);
    const download = page.waitForEvent("download");
    await page.getByRole("link", {name:"Review history"}).click();
    const history = await readFile(await (await download).path(), "utf8");
    expect(history).toContain(",Review images,001,,,");
    expect(history).toContain(",Passed,");
    await page.locator("#open-case").click();
    await expect(page.locator("#identity")).toHaveText("002");
    await expect(page.locator("#reviewbar strong")).toHaveText("Unreviewed");
  });
});

test("standalone tables expose each volume and figure task for review and export", async ({page, request}, testInfo) => {
  const {dataset_root} = await (await request.get("/api/workspace")).json();
  const scan = await readFile(path.join(dataset_root, "001/visit-A/anat.nii.gz"));
  await writeFile(testInfo.outputPath("t1.nii.gz"), scan);
  await writeFile(testInfo.outputPath("bold.nii.gz"), scan);
  await writeFile(testInfo.outputPath("qc.png"), png);
  const csv = testInfo.outputPath("mixed.csv");
  await writeFile(csv, "participant_id,anat,func,plot,score\n001,t1.nii.gz,bold.nii.gz,qc.png,4\n002,,,qc.png,5\n");
  await serve(csv, async origin => {
    const {tasks} = await (await page.request.get(origin + "/api/workspace")).json();
    const figures = tasks.find(t => t.name === "Review images").cases;
    await page.goto(origin);
    await page.locator("#row-select").selectOption("0");
    await expect(page.locator("#open-case")).toBeHidden();
    await expect(page.locator("#case-links h3")).toHaveText(["Volume · anat", "Volume · func", "Review images"]);
    await page.locator("#plot").press("Enter");
    await expect(page.locator("#case-links a")).toHaveCount(3);
    await page.getByRole("link", {name:"Review images · 001"}).click();
    await expect(page.locator("#task")).toHaveValue("Review images");
    await page.getByRole("button", {name:"Pass", exact:true}).click();
    await page.getByRole("link", {name:"Back to Group QC"}).click();
    await page.locator("#review-queue > summary").click();
    await page.locator("#queue-column").selectOption("score");
    await page.locator("#queue-min").fill("3");
    await page.getByRole("button", {name:"Apply filter"}).click();
    await expect(page.locator("#queue-open")).toBeDisabled();
    // An older bookmark specified only the primary case, without task choices.
    const bookmark = new URL(page.url());
    bookmark.searchParams.delete("queue_choose");
    bookmark.searchParams.set("queue_resume", "a".repeat(36));
    bookmark.searchParams.set("queue_case", tasks[0].cases[0].id);
    await page.goto(bookmark.href);
    await expect(page.locator("#queue-choices input")).toHaveCount(3);
    await expect(page.locator("#queue-choices input:checked")).toHaveCount(0);
    await expect(page.locator("#queue-open")).toBeDisabled();
    await expect(page.locator("#queue-resume")).toBeHidden();
    await page.locator("#queue-all").click();
    await expect(page.locator("#queue-preview")).toContainText("4 unique scans");
    await expect(page.locator("#queue-preview")).toContainText("1 passed");
    const download = page.waitForEvent("download");
    await page.locator("#queue-export").click();
    const exported = await readFile(await (await download).path(), "utf8");
    expect(exported.trimEnd().split("\r\n")).toHaveLength(5);
    for (const task of tasks) {
      expect(exported).toContain(`"${task.name}"`);
      for (const item of task.cases) expect(exported).toContain(item.id);
    }
    expect(exported).toContain(`"${figures[0].id}","Passed"`);
    await page.locator("#queue-choices input[value='Volume · anat']").uncheck();
    await page.locator("#queue-choices input[value='Volume · func']").uncheck();
    await page.locator("#queue-open").click();
    await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
    await expect(page.locator("#task")).toHaveValue("Review images");
    await page.getByRole("button", {name:"Next case"}).click();
    await expect(page.locator("#identity")).toHaveText("002");
    await page.getByRole("link", {name:"Back to Group QC"}).click();
    await expect(page.locator("#open-case")).toBeVisible();
    await page.locator("#queue-resume").click();
    await expect(page.locator("#position")).toHaveText("2 of 2 in review queue");
    expect(new URL(page.url()).searchParams.get("case")).toBe(figures[1].id);
  });
});

test("legacy metadata shared by two tasks offers matching scans and never substitutes the other task", async ({page}, testInfo) => {
  for (const image of ["001-raw.png", "002-raw.png", "001-mask.png"]) await writeFile(testInfo.outputPath(image), png);
  await writeFile(testInfo.outputPath("scores.csv"), "sid,quality\n001,1.3\n002,2.2\n");
  const yaml = testInfo.outputPath("workspace.yaml");
  await writeFile(yaml, `tasks:
  Raw MRI:
    figures: [{path: "{subject}-raw.png"}]
    metadata: {file: scores.csv, subject_column: sid}
  Brain Mask:
    figures: [{path: "{subject}-mask.png"}]
    metadata: {file: scores.csv, subject_column: sid}
`);
  await serve(yaml, async url => {
    await page.goto(url);
    await page.locator("#task").selectOption("Brain Mask");
    await page.locator("#group-link").click();
    await expect(page.locator("#table-select")).toHaveValue("Brain Mask");
    await expect(page.locator("#case-links h3")).toHaveText(["Raw MRI", "Brain Mask"]);
    await page.getByRole("link", {name:"Brain Mask · 001"}).click();
    await expect(page.locator("#task")).toHaveValue("Brain Mask");
    await page.locator("#group-link").click();
    await page.locator("#row-select").selectOption("1");
    await expect(page.locator("#open-case")).toBeHidden();
    await expect(page.locator("#case-links h3")).toHaveText(["Raw MRI"]);
    await page.locator("#review-queue > summary").click();
    await page.locator("#queue-column").selectOption("sid");
    await page.locator("#queue-value").fill("002");
    await page.getByRole("button", {name:"Apply filter"}).click();
    await expect(page.locator("#queue-open")).toBeDisabled();
    await expect(page.locator("#queue-choices input")).not.toBeChecked();
    await page.locator("#queue-value").fill("001");
    await page.getByRole("button", {name:"Apply filter"}).click();
    await page.locator("#queue-choices input[value='Brain Mask']").check();
    const download = page.waitForEvent("download");
    await page.locator("#queue-export").click();
    const exported = await readFile(await (await download).path(), "utf8");
    expect(exported).toContain('"review_task"');
    expect(exported).toContain('"Brain Mask"');
    expect(exported).not.toContain('"Raw MRI"');
    await page.locator("#queue-open").click();
    await expect(page.locator("#task")).toHaveValue("Brain Mask");
    await expect(page.locator("#position")).toHaveText("1 of 1 in review queue");
  });
});

async function fitsViewport(page) {
  const dimensions = await page.evaluate(() => ({
    viewport: document.documentElement.clientWidth,
    document: document.documentElement.scrollWidth,
  }));
  expect(dimensions.document).toBeLessThanOrEqual(dimensions.viewport + 1);
}

test("grouping and exact filters preserve distinct literal image paths", async ({page}, testInfo) => {
  const csv = testInfo.outputPath("paths.csv");
  await writeFile(csv, "id,plot,score\n001,qc.png,2\n002, qc.png,3\n");
  for (const name of ["qc.png", " qc.png"]) await writeFile(testInfo.outputPath(name), png);
  await serve(csv, async origin => {
    await page.goto(origin);
    await page.locator("#group-field").selectOption("plot");
    await expect(page.locator("#legend")).toContainText('" qc.png" (1)');
    await expect(page.locator("#legend")).toContainText("qc.png (1)");
    await page.locator("#review-queue > summary").click();
    await page.locator("#queue-column").selectOption("plot");
    await expect(page.locator("#queue-values option")).toHaveCount(2);
    await page.locator("#queue-value").fill(" qc.png");
    await page.getByRole("button", {name:"Apply filter"}).click();
    await expect(page.locator("#plot [data-queue-match]")).toHaveAttribute("data-row", "1");
    await page.reload();
    await expect(page.locator("#queue-value")).toHaveValue(" qc.png");
    await page.emulateMedia({media:"print"});
    await page.evaluate(() => window.dispatchEvent(new Event("beforeprint")));
    expect(await page.locator("#group-report dl").innerText()).toContain('plot = " qc.png"');
    await page.evaluate(() => window.dispatchEvent(new Event("afterprint")));
    await page.emulateMedia({media:"screen"});
    await page.locator("#queue-open").click();
    await expect(page.locator("#position")).toHaveText("1 of 1 in review queue");
    await expect(page.locator("#identity")).toHaveText("002");
  });
});

test("table and queue exports keep distinct headers when escaping formula-like text", async ({page}, testInfo) => {
  const csv = testInfo.outputPath("headers.csv");
  await writeFile(csv, "id,=Site,'=Site,''=Site,review_status,score,plot\n001,=North,South,West,local,-2.5,qc.png\n");
  await writeFile(testInfo.outputPath("qc.png"), png);
  await serve(csv, async origin => {
    await page.goto(origin);
    await page.locator("#table-panel > summary").click();
    await page.getByRole("checkbox", {name:"Select row 1 for review"}).check();
    await page.locator("#queue-selection").click();
    for (const id of ["table", "queue"]) {
      const pending = page.waitForEvent("download");
      await page.locator(`#${id}-export`).click();
      const [headers, values] = (await readFile(await (await pending).path(), "utf8")).split("\r\n");
      expect(headers).toContain(`"id","'''=Site","'=Site","''=Site","review_status","score","plot"`);
      expect(values).toContain(`"001","'=North","South","West","local","-2.5","qc.png"`);
      if (id === "queue") expect(headers).toContain('"_review_status"');
    }
  });
});

test("a CSV scatterplot can open the exact overlapping pipeline row and retain its state on return", async ({page, csvURL}) => {
  await page.setViewportSize({width:390, height:844});
  await page.goto(csvURL);
  await expect(page.getByLabel("QC table")).toBeHidden();
  await page.getByRole("button", {name:"Scatter", exact:true}).click();
  await page.locator("#x-field").selectOption("quality");
  await page.locator("#y-field").selectOption("motion");
  await page.getByLabel("Group by").selectOption("batch");
  const marks = page.locator("circle[data-row]");
  await expect(marks).toHaveCount(5);
  await fitsViewport(page);

  // Click the shared coordinate itself so the browser resolves the overlap.
  const shared = page.locator('circle[data-row="1"]');
  const point = await shared.boundingBox();
  await page.mouse.click(point.x + point.width / 2, point.y + point.height / 2);
  const candidates = page.locator("#overlap-select");
  await expect(candidates).toBeVisible();
  await expect(candidates.locator('option[value="1"]')).toContainText("beta");
  await candidates.selectOption("1");
  await page.getByRole("button", {name:"Row details", exact:true}).click();
  const open = page.locator("#open-case");
  await expect(open).toBeVisible();
  const selected = await open.getAttribute("href");
  await open.click();
  await expect(page.locator("#source-kind")).toHaveText("Table");
  await expect(page).toHaveURL(url => url.searchParams.get("case") === new URL(selected, csvURL).searchParams.get("case"));
  await expect(page.locator("#viewer img").first()).toBeVisible();
  await expect(page.locator("#metadata dd", {hasText:/^beta$/})).toHaveCount(1);
  await expect(page.locator("#asset-info")).toContainText("beta.png");
  await page.getByRole("link", {name:/Back to Group QC/i}).click();
  await expect(page.locator("#x-field")).toHaveValue("quality");
  await expect(page.locator("#y-field")).toHaveValue("motion");
  await expect(page.getByLabel("Group by")).toHaveValue("batch");
  await expect(page.locator("#row-select")).toHaveValue("1");
});

test("distribution, heatmap and PCA use the chosen metrics and handle missing rows", async ({page, csvURL}) => {
  await page.setViewportSize({width:1366, height:768});
  await page.goto(csvURL);
  await page.getByRole("button", {name:"Distribution", exact:true}).click();
  await page.locator("#x-field").selectOption("motion");
  await expect(page.locator("circle[data-row]")).toHaveCount(6);
  await page.locator("#x-field").selectOption("quality");
  await expect(page.locator("circle[data-row]")).toHaveCount(5);
  await page.getByRole("button", {name:"Heatmap", exact:true}).click();
  await expect(page.locator("tr[data-row]")).toHaveCount(6);
  await expect(page.locator("#plot")).toBeHidden();
  await expect(page.getByRole("img", {name:/relative to the column average/i})).toBeVisible();
  await expect(page.locator("#heat-legend span").filter({hasText:/\S/})).toHaveText(["Below average", "Average", "Above average"]);
  await expect(page.locator("#legend")).toBeEmpty();
  await fitsViewport(page);
  await page.getByRole("button", {name:"PCA", exact:true}).click();
  await expect(page.locator("#heat-legend")).toBeHidden();
  await page.getByText("Metrics", {exact:true}).click();
  for (const input of await page.locator('input[type="checkbox"]').all()) {
    const value = await input.inputValue();
    await input.setChecked(["quality", "motion"].includes(value));
  }
  await expect(page.locator("circle[data-row]")).toHaveCount(5);
  await expect(page.locator("#chart-status")).toContainText(/1/);
  await page.getByRole("checkbox", {name:"constant", exact:true}).check();
  await page.getByRole("checkbox", {name:"motion", exact:true}).uncheck();
  await expect(page.locator("#chart-status")).toContainText(/varying|variance|constant/i);
  await expect(page.locator("circle[data-row]")).toHaveCount(0);
  await expect(page.locator("#plot")).toBeHidden();
  await page.locator("#row-select").selectOption("2");
  await expect(page.locator("#open-case")).toBeHidden();
  await page.getByText("Row metadata", {exact:true}).click();
  await expect(page.locator("#metadata-values")).toContainText("002");
  await fitsViewport(page);
});

test("a YAML group can open an exact run with the keyboard and return to that table", async ({page}) => {
  await page.setViewportSize({width:768, height:600});
  await page.goto("/");
  await page.locator("#task").selectOption("Motion QC");
  const groupLink = page.locator("header").getByRole("link", {name:"Group QC", exact:true});
  await expect(page.locator('#task option[value="Group QC"]')).toHaveCount(0);
  await groupLink.click();
  await expect(page.locator("#table-name")).toHaveText("Group QC");
  await page.locator("#table-source summary").click();
  await expect(page.locator("#table-path")).toContainText("qc/run_metrics.tsv");
  await expect(page.locator("#workspace-path")).toContainText("workspace.yaml");
  await page.getByRole("button", {name:"Scatter", exact:true}).click();
  await page.locator("#x-field").selectOption("mean_signal");
  await page.locator("#y-field").selectOption("displacement");
  await page.locator("#plot").focus();
  await page.keyboard.press("Home");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Enter");
  await expect(page.locator("#identity")).toContainText("001 / visit-A / 02");
  const originalCase = new URL(page.url()).searchParams.get("case");
  await page.locator("#task").selectOption("Anatomy");
  await expect(page.locator("#viewer").getByRole("img", {name:"T1 anatomy"})).toBeVisible();
  await expect(page).toHaveURL(url => Boolean(url.searchParams.get("case")) && url.searchParams.get("case") !== originalCase);
  await page.reload();
  await expect(page.locator("#task")).toHaveValue("Anatomy");
  await expect(page.locator("#identity")).toContainText("001 / visit-A");
  await page.getByRole("link", {name:/Back to Group QC/i}).click();
  await expect(page.locator("#row-select")).toHaveValue("1");
  await fitsViewport(page);
});

test("the header opens a simplified YAML table using the scan task's metadata", async ({page}) => {
  await page.setViewportSize({width:320, height:720});
  await page.goto("/");
  await page.getByLabel("QC task").selectOption("Motion QC");
  const actions = page.locator(".header-actions");
  await expect(actions.getByRole("button", {name:"Cases", exact:true})).toBeVisible();
  await expect(actions.getByRole("button", {name:"Viewer", exact:true})).toBeVisible();
  const group = actions.getByRole("link", {name:"Group QC", exact:true});
  await expect(page.getByRole("link", {name:/Group QC/})).toHaveCount(1);
  await expect(page.locator('#task option[value="Anatomy measurements"]')).toHaveCount(0);
  await fitsViewport(page);
  await group.click();
  const tables = page.getByLabel("QC table");
  await expect(tables.locator("option")).toHaveText(["Group QC", "Anatomy measurements", "Measure series · Generated QC metrics"]);
  await expect(tables).toHaveValue("Group QC");
  await tables.selectOption("Anatomy measurements");
  await expect(page.locator("#table-name")).toHaveText("Anatomy measurements");
  await expect(page.locator("#x-field")).toHaveValue("mask_score");
  await fitsViewport(page);
  const plot = page.locator("#plot");
  await plot.press("Home");
  await plot.press("ArrowRight");
  await expect(page.locator("#row-title")).toContainText("002");
  await plot.press("Enter");
  await expect(page.getByLabel("QC task")).toHaveValue("Anatomy");
  await expect(page.locator("#identity")).toHaveText("002");
  await page.locator(".header-actions").getByRole("link", {name:"Back to Group QC"}).click();
  await expect(tables).toHaveValue("Anatomy measurements");
  await expect(page.locator("#row-title")).toContainText("002");
});

test("closing row details widens the chart and survives scan and table navigation", async ({page}) => {
  await page.goto("/group?task=Group+QC");
  const header = page.locator("header");
  const toggle = header.getByRole("button", {name:"Row details", exact:true});
  const inspector = page.locator("#row-inspector");
  const chart = page.locator("#plot");
  const chartWidth = () => chart.evaluate(node => node.viewBox.baseVal.width);
  await expect(header.getByRole("link", {name:"Case workspace"})).toBeVisible();
  await expect(toggle).toHaveAttribute("aria-expanded","true");
  await expect(inspector).toBeVisible();
  const openWidth = await chartWidth();
  await chart.press("Home");
  await chart.press("ArrowRight");
  const selected = await page.locator("#row-select").inputValue();

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded","false");
  await expect(inspector).toBeHidden();
  await expect.poll(chartWidth).toBeGreaterThan(openWidth);
  await chart.press("Enter");
  await expect(page.locator("#identity")).toHaveText("001 / visit-A / 02");
  await page.getByRole("link", {name:"Back to Group QC"}).click();
  await expect(toggle).toHaveAttribute("aria-expanded","false");
  await expect(chart).toBeFocused();
  await expect(page.locator("#row-select")).toHaveValue(selected);

  await page.getByLabel("QC table").selectOption("Anatomy measurements");
  await expect(page.locator("#table-name")).toHaveText("Anatomy measurements");
  await expect(inspector).toBeHidden();
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded","true");
  await expect.poll(chartWidth).toBe(openWidth);
  await page.reload();
  await expect(inspector).toBeVisible();
});

test("narrow screens start with row details collapsed and remember their own choice", async ({page}) => {
  await page.setViewportSize({width:390,height:844});
  await page.goto("/group?task=Group+QC");
  const toggle = page.getByRole("button", {name:"Row details", exact:true});
  const inspector = page.locator("#row-inspector");
  await expect(toggle).toHaveAttribute("aria-expanded","false");
  await expect(inspector).toBeHidden();
  await page.getByRole("button", {name:"Inspect row", exact:true}).click();
  await expect(toggle).toHaveAttribute("aria-expanded","true");
  await expect(page.locator("#row-title")).toBeFocused();
  await expect(page.getByText("Row metadata", {exact:true})).toBeVisible();
  expect((await inspector.boundingBox()).y).toBeGreaterThan(
    (await page.locator("#chart-area").boundingBox()).y,
  );
  await fitsViewport(page);
  await page.reload();
  await expect(inspector).toBeVisible();

  await page.setViewportSize({width:1280,height:900});
  await expect(inspector).toBeVisible();
  await toggle.click();
  await expect(inspector).toBeHidden();
  await page.setViewportSize({width:390,height:844});
  await expect(inspector).toBeVisible();
  await toggle.click();
  await expect(inspector).toBeHidden();
  await toggle.press("Enter");
  await expect(page.locator("#row-inspector-heading")).toBeFocused();
});

test("configured metric names explain each chart while links use source columns", async ({page}) => {
  await page.goto("/group?task=Group+QC");
  await expect(page.locator("#chart-title")).toHaveText("Distribution of Mean signal");
  await expect(page.locator('#x-field option[value="mean_signal"]')).toHaveText("Mean signal");
  await page.getByRole("button", {name:"Scatter", exact:true}).click();
  await expect(page.locator("#chart-title")).toHaveText("Mean displacement vs. Mean signal");
  await expect(page.locator("#row-values")).toContainText("Mean signal");
  await expect(page).toHaveURL(url => url.searchParams.get("x") === "mean_signal" &&
    url.searchParams.get("y") === "displacement");

  await page.getByRole("button", {name:"Heatmap", exact:true}).click();
  await expect(page.getByRole("columnheader", {name:"Mean signal"})).toHaveAttribute("title", "Mean signal (mean_signal)");
  await page.getByRole("button", {name:"PCA", exact:true}).click();
  await page.locator("#metric-control summary").click();
  await expect(page.getByRole("checkbox", {name:"Mean displacement"})).toBeChecked();
  await expect(page).toHaveURL(url => url.searchParams.getAll("metric").includes("displacement"));
  await expect(page.locator("#chart-status")).toContainText("only one independent component");
});

test("columns with the same chart name remain distinguishable and cleared axes stay cleared", async ({page}) => {
  await page.setViewportSize({width:320, height:740});
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const table = await response.json();
    table.defaults.metric_labels = {mean_signal:"Score", displacement:"Score", run:"Score (mean_signal)"};
    await route.fulfill({response, json:table});
  });
  await page.goto("/group?task=Group+QC&mode=scatter");
  const x = page.locator("#x-field"), y = page.locator("#y-field");
  await expect(x.locator('option[value="mean_signal"]')).toHaveText("mean_signal");
  await expect(y.locator('option[value="displacement"]')).toHaveText("Score (displacement)");
  await expect(page.locator("#chart-title")).toHaveText("Score (displacement) vs. mean_signal");
  await x.selectOption("");
  await y.selectOption("");
  await expect(page).toHaveURL(url => url.searchParams.get("x") === "" && url.searchParams.get("y") === "");
  await page.reload();
  await expect(x).toHaveValue("");
  await expect(y).toHaveValue("");
  await expect(page.locator("#chart-title")).toHaveText("Scatter");
  await fitsViewport(page);
});

test("metric help and the print report follow the chart and applied review filter", async ({page}) => {
  await page.addInitScript(() => {
    window.print = () => window.dispatchEvent(new Event("beforeprint"));
  });
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const table = await response.json();
    table.defaults.metric_help = {
      displacement: {unit:"mm",description:"Distance moved between frames."},
    };
    await route.fulfill({response,json:table});
  });
  await page.setViewportSize({width:320,height:740});
  await page.goto("/group?task=Group+QC&mode=scatter&group=run");
  await expect(page.locator("#chart-title")).toHaveText("Mean displacement (mm) vs. Mean signal");
  await page.getByText("Metric help", {exact:true}).click();
  await expect(page.locator("#metric-definitions")).toContainText("Distance moved between frames.");
  await fitsViewport(page);
  await page.getByText("Build a review queue", {exact:true}).click();
  await page.getByRole("combobox", {name:"Column",exact:true}).selectOption("displacement");
  await page.getByLabel("Minimum", {exact:true}).fill("0.55");
  await page.getByLabel("Maximum", {exact:true}).fill("0.95");
  await page.getByRole("button", {name:"Apply filter"}).click();
  const print = page.getByRole("button", {name:"Print report"});
  await print.click();
  await page.emulateMedia({media:"print"});
  const report = page.locator("#group-report");
  await expect(page.locator(".group-app")).toBeHidden();
  await expect(report.getByRole("heading", {name:"Group QC",exact:true})).toBeVisible();
  await expect(report).toContainText("Mean displacement (mm) ≥ 0.55 and ≤ 0.95 · 2 matching rows");
  await expect(report).toContainText("4 of 4 rows plotted");
  await expect(report.locator(".report-plot circle[data-queue-match]")).toHaveCount(2);
  await page.evaluate(() => window.dispatchEvent(new Event("afterprint")));
  await page.emulateMedia({media:"screen"});
  await expect(report).toBeHidden();
  await page.getByRole("button", {name:"Distribution", exact:true}).click();
  await expect(page.locator("#metric-help")).toBeHidden();
  await page.locator("#x-field").selectOption("");
  await expect(print).toBeDisabled();
});

test("printing a scatter plot includes the full legend when group choices are paged", async ({page}) => {
  await page.addInitScript(() => window.print = () => window.dispatchEvent(new Event("beforeprint")));
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const payload = await response.json();
    const first = payload.rows[0];
    payload.rows = Array.from({length:72}, (_, i) => ({
      ...first, values:{...first.values, run:"run-" + String(i + 1).padStart(2, "0"), mean_signal:String(i + 10)},
    }));
    await route.fulfill({response, json:payload});
  });
  await page.goto("/group?task=Group+QC&mode=scatter&group=run");
  await expect(page.locator("#legend .legend-key")).toHaveCount(8);
  await page.getByRole("button", {name:"Print report"}).click();
  const report = page.locator("#group-report .report-legend");
  await expect(report.locator(".legend-key")).toHaveCount(72);
  await expect(report).toContainText("run-72");
});

test("printing a wide heatmap includes each metric on the current row page", async ({page}) => {
  await page.addInitScript(() => {
    window.print = () => window.dispatchEvent(new Event("beforeprint"));
  });
  const metrics = Array.from({length:9}, (_, i) => "Metric " + (i+1));
  await page.route("**/api/group/table?*", route => route.fulfill({json:{
    name:"Cohort",
    fields:metrics.map(name => ({name,kind:"metric"})),
    numeric_fields:metrics,
    defaults:{metrics},
    rows:Array.from({length:26}, (_, i) => ({
      values:Object.fromEntries(metrics.map((column,j) => [column,String(i+j)])),
    })),
  }}));
  const palette = Promise.withResolvers();
  await page.route("**/api/palette/berlin", async route => {
    await palette.promise;
    await route.continue();
  });
  await page.goto("/group?task=Group+QC&mode=heatmap");
  await page.getByRole("button", {name:"Next",exact:true}).click();
  const print = page.getByRole("button", {name:"Print report"});
  await expect(print).toBeDisabled();
  await expect(page.locator("#heat-legend")).toBeHidden();
  palette.resolve();
  await print.click();
  await page.emulateMedia({media:"print"});
  const report = page.locator("#group-report");
  await expect(report).toContainText("Rows 25–26 of 26");
  await expect(report.locator(".report-heat-legend")).toContainText("Below average");
  await expect(report.locator("[data-heat-fraction]").first()).toHaveCSS("background-color", /^rgb\(/);
  await expect(report.locator("table")).toHaveCount(2);
  for (const table of await report.locator("table").all()) {
    await expect(table.locator("tbody tr")).toHaveCount(2);
    await expect(table.locator("tbody tr:first-child th")).toHaveText("Row 25");
  }
  await expect(report.getByRole("columnheader", {name:"Metric 9"})).toBeVisible();
});

test("a heatmap can print its cell values when the color request fails", async ({page}) => {
  await page.addInitScript(() => {
    window.print = () => window.dispatchEvent(new Event("beforeprint"));
  });
  await page.route("**/api/palette/berlin", route => route.fulfill({status:503}));
  await page.goto("/group?task=Group+QC&mode=heatmap");
  await expect(page.locator("#chart-status")).toContainText("Heatmap colors unavailable");
  await expect(page.locator("#heat-legend")).toBeHidden();
  await page.getByRole("button", {name:"Print report"}).click();
  await page.emulateMedia({media:"print"});
  const report = page.locator("#group-report");
  await expect(report).toContainText("Heatmap colors unavailable");
  await expect(report.locator("td[data-heat-fraction]").first()).toBeVisible();
  await expect(report.locator(".report-heat-legend")).toHaveCount(0);
});

test("find a row by ID, pipeline or row number without filtering cohort charts", async ({page, csvURL}) => {
  await page.setViewportSize({width:360, height:740});
  await page.goto(csvURL);
  await page.getByRole("button", {name:"Row details", exact:true}).click();
  await page.locator("#row-search-tools summary").click();
  const search = page.getByRole("searchbox", {name:"Search rows"});
  const picker = page.getByLabel("Table row", {exact:true});
  await search.fill("001 beta");
  await expect(page.locator("#row-matches")).toHaveText("1 of 6 rows");
  await search.press("Enter");
  await expect(picker).toHaveValue("1");
  await expect(page.locator("#row-title")).toContainText("beta");
  const points = await page.locator("circle[data-row]").count();
  await search.fill("#6");
  await search.press("Enter");
  await expect(picker).toHaveValue("5");
  await expect(page.locator("#open-case")).toBeHidden();
  await search.fill("");
  await page.getByLabel("Only rows with a linked case").check();
  await expect(page.locator("#row-matches")).toHaveText("2 of 6 rows");
  await expect(page.locator("circle[data-row]")).toHaveCount(points);
  await picker.selectOption("0");
  await page.locator("#open-case").click();
  await page.getByRole("link",{name:"Back to Group QC"}).click();
  await expect(page.getByLabel("Only rows with a linked case")).toBeChecked();
  await expect(search).toBeVisible();
  await expect(picker).toHaveValue("0");
  await search.fill("not in this table");
  await expect(picker).toBeDisabled();
  await expect(page.locator("#row-matches")).toHaveText("0 of 6 rows");
  await fitsViewport(page);
});

test("a stale table bookmark provides a route back to the workspace", async ({page}) => {
  await page.goto("/group?task=retired");
  await expect(page.locator("#load-status")).toContainText("Could not load");
  await page.getByRole("link", {name:"Return to workspace"}).click();
  await expect(page.getByLabel("QC task", {exact:true})).toBeVisible();
});

test("an unlinked YAML table explains the identifier mismatch before row details are opened", async ({page}) => {
  await page.setViewportSize({width:320,height:680});
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const table = await response.json();
    for (const row of table.rows) row.case_id = null;
    await route.fulfill({response,json:table});
  });
  await page.goto("/group?task=Group+QC");
  await expect(page.locator("#table-size")).toContainText("0 linked cases");
  await expect(page.locator("#table-messages")).toContainText("identifiers in the CSV");
  await expect(page.locator("#row-inspector")).toBeHidden();
  await expect(page.locator("#plot circle[data-row]").first()).toBeVisible();
});

test("removed axes and ambiguous rows never open a replacement selection on reload", async ({page}) => {
  await page.route("**/api/group/table?*", async route => {
    const response = await route.fetch();
    const table = await response.json();
    table.rows[1] = {...table.rows[1], row_key:null, case_id:null};
    await route.fulfill({response, json:table});
  });
  await page.goto("/group?task=Group+QC&mode=scatter&x=renamed&y=displacement");
  await expect(page.locator("#x-field")).toHaveValue("");
  await expect(page.locator("#plot")).toBeHidden();
  await page.locator("#row-select").selectOption("1");
  await expect(page).toHaveURL(url => url.searchParams.get("row_unavailable") === "1");
  await page.reload();
  await expect(page.locator("#bookmark-status")).toContainText("could not be restored uniquely");
  await expect(page.locator("#open-case")).toBeHidden();
  await page.locator("#row-select").selectOption("0");
  await expect(page.locator("#open-case")).toBeVisible();
  await expect(page.locator("#bookmark-status")).toBeHidden();
});


test("the review queue recognizes the table's missing-value markers", async ({page, csvURL}) => {
  await page.route("**/api/group/table*", async route => {
    const response = await route.fetch();
    const data = await response.json();
    data.rows[0].values.quality = "None";
    data.rows[1].values.quality = " -Infinity ";
    data.rows[3].values.quality = "n/a";
    await route.fulfill({response, json:data});
  });
  await page.goto(csvURL + "/group?mode=heatmap");
  await page.getByText("Build a review queue", {exact:true}).click();
  await page.getByRole("combobox", {name:"Column", exact:true}).selectOption("quality");
  const match = page.getByRole("combobox", {name:"Match", exact:true});
  await match.selectOption("missing");
  const apply = page.getByRole("button", {name:"Apply filter", exact:true});
  await apply.click();
  await expect(page.locator("#queue-summary")).toContainText("4 matching rows");
  await expect(page.locator('#heat-table tr[data-queue-match]')).toHaveCount(4);

  await match.selectOption("exact");
  await page.getByLabel("Value", {exact:true}).fill("None");
  await apply.click();
  await expect(page.locator("#queue-summary")).toContainText("1 matching rows");
  await expect(page.locator('#heat-table tr[data-queue-match]')).toHaveAttribute("data-row", "0");
});


test("numeric missing markers survive mixed and binary imports without erasing text or IDs", async ({page}, testInfo) => {
  const csv = testInfo.outputPath("quality.csv");
  await writeFile(testInfo.outputPath("qc.png"), png);
  await writeFile(csv, [
    "participant_id,region,fd,excluded,snr,image",
    "NA,NA,N/A,1,31,qc.png",
    "1,EU,failed,0,32,qc.png",
    "2,APAC,NaN,N/A,33,qc.png",
    "3,7, +inf ,0,34,qc.png",
    "4,NA,0.1,1,35,qc.png",
    "5,EU,0.2,NA,36,qc.png",
    "6,,0.3,0,37,qc.png",
    "7,EU,,,38,qc.png",
  ].join("\n"));
  await serve(csv, async url => {
    await page.goto(url + "/group?mode=scatter&x=snr&y=snr&group=fd&metric=fd");
    await page.getByText("Build a review queue", {exact:true}).click();
    for (const [field, indices] of [
      ["fd", [0, 2, 3, 7]], ["excluded", [2, 5, 7]], ["region", [6]], ["participant_id", []],
    ]) {
      await page.locator("#group-field").selectOption(field);
      await page.locator("#queue-column").selectOption(field);
      await page.locator("#queue-match").selectOption("missing");
      await page.getByRole("button", {name:"Apply filter", exact:true}).click();
      const matches = page.locator("#plot .point[data-queue-match]");
      expect(await matches.evaluateAll(nodes => nodes.map(n => Number(n.dataset.row)))).toEqual(indices);
      if (indices.length) await expect(page.locator("#legend")).toContainText(`(Missing) (${indices.length})`);
      if (field === "fd") await expect(page.locator("#legend")).toContainText("failed (1)");
      if (field === "region" || field === "participant_id") await expect(page.locator("#legend")).toContainText("NA (");
    }
    await page.locator("#queue-column").selectOption("fd");
    await page.locator("#queue-match").selectOption("exact");
    await page.locator("#queue-value").fill("failed");
    await page.getByRole("button", {name:"Apply filter", exact:true}).click();
    await page.getByRole("button", {name:"Heatmap", exact:true}).click();
    await expect(page.locator("#heat-table tr[data-queue-match] td").last()).toHaveAttribute("title", "Nonnumeric: failed");
    await expect(page.locator('#heat-table tr[data-row="0"] td').last()).toHaveAttribute("title", "Missing: N/A");
  });
});

test("a review queue keeps the original whitespace in a table column name", async ({page, csvURL}) => {
  const name = "  signal with spaces  ";
  await page.route("**/api/group/table*", async route => {
    const response = await route.fetch();
    const data = await response.json();
    data.fields.push({name, kind:"metric"});
    data.numeric_fields.push(name);
    for (const [index, row] of data.rows.entries()) row.values[name] = String(index + 1);
    await route.fulfill({response, json:data});
  });
  await page.goto(csvURL);
  await page.getByText("Build a review queue", {exact:true}).click();
  const column = page.getByRole("combobox", {name:"Column", exact:true});
  await column.selectOption(name);
  await page.getByLabel("Minimum", {exact:true}).fill("2");
  await page.getByLabel("Maximum", {exact:true}).fill("3");
  await page.getByRole("button", {name:"Apply filter", exact:true}).click();
  await expect(page.locator("#queue-summary")).toContainText("2 matching rows");
  await expect(page).toHaveURL(url => url.searchParams.get("queue_column") === name);
  await page.reload();
  await expect(column).toHaveValue(name);
  await expect(page.locator("#queue-summary")).toContainText("2 matching rows");
});

test("a saved manual queue survives a new CLI process, port and browser context", async ({page, browser}, testInfo) => {
  const csv = testInfo.outputPath("scans.csv");
  const rows = "participant_id,score,plot\n001,2,a.png\n002,3,b.png\n003,4,c.png\n";
  await writeFile(csv, rows);
  for (const file of ["a.png", "b.png", "c.png"]) await writeFile(testInfo.outputPath(file), png);
  await serve(csv, async origin => {
    await page.goto(origin);
    await page.locator("#table-panel > summary").click();
    for (const i of [3, 1]) await page.getByRole("checkbox", {name:"Select row " + i + " for review"}).check();
    await page.locator("#queue-selection").click();
    await page.locator("#queue-open").click();
    await expect(page.locator("#position")).toHaveText("1 of 2 in review queue");
    await expect(page.locator("#identity")).toHaveText("003");
    await page.getByRole("button", {name:"Pass", exact:true}).click();
    await page.locator("#group-link").click();
    await expect(page.locator("#queue-preview")).toContainText("1 passed");
  });
  const fresh = await browser.newPage({viewport:{width:375,height:740}});
  try {
    await serve(csv, async origin => {
      await fresh.goto(origin);
      const saved = fresh.locator("#saved-queue");
      await expect(saved).toContainText("2 scans · 1 reviewed · 1 remaining");
      await fitsViewport(fresh);
      await fresh.getByRole("button", {name:"Continue review", exact:true}).click();
      await expect(fresh.locator("#position")).toHaveText("2 of 2 in review queue");
      await expect(fresh.locator("#identity")).toHaveText("001");
      await fresh.getByRole("button", {name:"Previous case"}).click();
      await expect(fresh.locator("#identity")).toHaveText("003");
      await fresh.locator("#group-link").click();
      await expect(fresh.locator("#row-select")).toHaveValue("2");
    });
    await writeFile(csv, rows.replace("002,3", "002,9"));
    await serve(csv, async origin => {
      await fresh.goto(origin);
      await expect(fresh.locator("#saved-queue")).toContainText("changed");
      await expect(fresh.locator("#saved-continue")).toBeHidden();
      await fresh.locator("#saved-dismiss").click();
      await expect(fresh.locator("#saved-queue")).toBeHidden();
      const {reviews} = await (await fresh.request.get(origin + "/api/workspace")).json();
      expect(Object.values(reviews).map(r => r.status)).toEqual(["Passed"]);
      await fresh.reload();
      await expect(fresh.locator("#table-name")).not.toHaveText("Group QC");
      await expect(fresh.locator("#saved-queue")).toBeHidden();
    });
  } finally {
    await fresh.close();
  }
});

base("reusing the local port with changed standalone scores rejects the old tab's decision", async ({page}, testInfo) => {
  const csv = testInfo.outputPath("results.csv");
  await writeFile(testInfo.outputPath("scan.png"), png);
  const scores = score => writeFile(csv, 'observation_id,subject,score,image\na,001,' + score + ',scan.png\n');
  await scores(85);
  let port, id;
  await serve(csv, async origin => {
    port = new URL(origin).port;
    await page.goto(origin);
    await page.locator("#open-case").click();
    await expect(page.locator("#pass-review")).toBeEnabled();
    await expect(page.locator("#metadata")).toContainText("85");
    id = new URL(page.url()).searchParams.get("case");
  });
  await scores(2);
  await serve(csv, async origin => {
    const review = origin + "/api/review/" + id;
    const submitted = page.waitForResponse(r => r.url() === review && r.request().method() === "PUT");
    await page.locator("#pass-review").click();
    expect((await submitted).status()).toBe(409);
    expect((await (await page.request.get(review + "/context")).json()).record).toBeNull();
    await page.reload();
    await expect(page.locator("#metadata dd", {hasText:/^2$/})).toHaveCount(1);
    await page.locator("#pass-review").click();
    await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
    expect(await (await page.request.get(origin + "/api/export.csv")).text()).toContain(",001,,,Passed,");
  }, {port});
});

base("a delayed Group QC preview cannot show another participant's pixels", async ({page}, testInfo) => {
  const csv = testInfo.outputPath("previews.csv");
  await writeFile(csv, "subject,quality,image\n01,80,red.png\n02,16,blue.png\n03,50,green.png\n");
  for (const color of ["red", "blue", "green"]) {
    const data = await page.evaluate(color => {
      const image = document.createElement("canvas");
      const context = image.getContext("2d");
      context.fillStyle = color;
      context.fillRect(0, 0, image.width, image.height);
      return image.toDataURL().split(",")[1];
    }, color);
    await writeFile(testInfo.outputPath(color + ".png"), Buffer.from(data, "base64"));
  }
  await serve(csv, async origin => {
    const choose = index => page.locator("#row-select").selectOption(String(index));
    const preview = page.locator("#preview-image");
    await page.goto(origin);
    await choose(0);
    await expect(preview).toBeVisible();
    await preview.scrollIntoViewIfNeeded();
    // Read the composited screen. Inspecting .src or drawing the image to a
    // canvas can miss stale pixels while the next request is still pending.
    async function pixels(color) {
      const screen = await page.screenshot();
      return page.evaluate(async ({color, uri}) => {
        const bitmap = await createImageBitmap(await (await fetch(uri)).blob());
        const ctx = new OffscreenCanvas(bitmap.width, bitmap.height).getContext("2d");
        ctx.drawImage(bitmap, 0, 0);
        const {data} = ctx.getImageData(0, 0, bitmap.width, bitmap.height);
        const channel = color === "red" ? 0 : 2;
        let count = 0;
        for (let i = 0; i < data.length; i += 4)
          if (data[i + channel] > 250 && data[i + 2 - channel] < 5 && data[i + 1] < 5) count++;
        return count;
      }, {color, uri:"data:image/png;base64," + screen.toString("base64")});
    }
    await expect.poll(() => pixels("red")).toBeGreaterThan(5000);
    const held = Promise.withResolvers();
    await page.route("**/blue.png*", route => held.resolve(route), {times:1});
    await choose(1);
    const request = await held.promise;
    await expect(page.locator("#row-title")).toContainText("02");
    expect.soft(await pixels("red")).toBeLessThan(50);
    await request.continue();
    await expect.poll(() => pixels("blue")).toBeGreaterThan(5000);
    await choose(0);
    await expect.poll(() => pixels("red")).toBeGreaterThan(5000);
    // WebKit can reuse an already-decoded blue image without another request.
    // Use a third case to guarantee a real failing load.
    await page.route("**/green.png*", route => route.abort(), {times:1});
    await choose(2);
    await expect(page.locator("#row-title")).toContainText("03");
    await expect(page.locator("#preview-error")).toBeVisible();
    expect(await pixels("red")).toBeLessThan(50);
    await choose(0);
    await expect.poll(() => pixels("red")).toBeGreaterThan(5000);
    await expect(page.locator("#preview-error")).toBeHidden();
  });
});

base("the active case stays on its page after sorting or clearing search", async ({page}, testInfo) => {
  const csv = testInfo.outputPath("cases.csv");
  const rows = Array.from({length:121}, (_, i) => [String(i + 1).padStart(3, "0"), 121 - i, "scan.png"].join(","));
  await writeFile(csv, ["subject,score,image", ...rows].join("\n"));
  await writeFile(testInfo.outputPath("scan.png"), png);
  await serve(csv, async origin => {
    await page.goto(origin);
    await page.locator("#open-case").click();
    await expect(page.locator("#identity")).toHaveText("001");
    const active = page.locator("#cases .case.active");
    const query = page.locator("#query");
    await page.locator("#sort").selectOption("score");
    await expect(page.locator("#position")).toHaveText("121 of 121");
    expect(await active.count()).toBe(1);
    await expect(active).toBeInViewport();
    await page.getByRole("button", {name:"Earlier cases"}).click();
    await expect(active).toHaveCount(0);
    await page.getByRole("button", {name:"More cases"}).click();
    await expect(active).toHaveAccessibleName("001");
    for (const [asc, subjects] of [[true, ["022", "021"]], [false, ["101", "100"]]]) {
      if (!asc) await page.locator("#direction").click();
      await expect(active).toBeInViewport();
      for (const subject of subjects) {
        await query.fill(subject);
        await expect(page.locator("#identity")).toHaveText(subject);
        await query.fill("");
        await expect(active).toHaveAccessibleName(subject);
        await expect(active).toBeInViewport();
      }
    }
  });
});

for (const filter of ["Unreviewed", "Flagged"]) {
  base(`holding Enter cannot decide subsequent scans under the ${filter} filter`, async ({page}, testInfo) => {
    const csv = testInfo.outputPath("reviews.csv");
    await writeFile(csv, "subject,image\n001,one.png\n002,two.png\n003,three.png\n");
    for (const name of ["one", "two", "three"]) await writeFile(testInfo.outputPath(name + ".png"), png);
    const expected = ["Passed", filter, filter];
    async function exported(origin) {
      const response = await page.request.get(origin + "/api/export.csv");
      return (await response.text()).trim().split("\n").slice(1).map(line => line.split(",")[5]);
    }
    await serve(csv, async origin => {
      const {tasks} = await (await page.request.get(origin + "/api/workspace")).json();
      if (filter === "Flagged") {
        for (const {id} of tasks[0].cases)
          expect((await page.request.put(origin + "/api/review/" + id, {data:{status:"Flagged"}})).status()).toBe(200);
      }
      await page.goto(origin + "/?case=" + tasks[0].cases[0].id);
      await page.locator("#filter").selectOption(filter);
      const pass = page.locator("#pass-review");
      await expect(pass).toBeEnabled();
      const gate = Promise.withResolvers();
      await page.route("**/api/assets/**", async route => { await gate.promise; await route.continue(); });
      await pass.focus();
      try {
        await page.keyboard.down("Enter");
        await expect(page.locator("#identity")).toHaveText("002");
        await expect(pass).toBeDisabled();
        await page.keyboard.down("Enter");
        await page.keyboard.up("Enter");
        // Export waits for all submitted edits, including any accidental repeats.
        const download = page.waitForEvent("download");
        await page.locator("#csv").click();
        await download;
        expect(await exported(origin)).toEqual(expected);
        await expect(page.locator("#flag-review")).toBeEnabled();
      } finally {
        gate.resolve();
      }
    });
    await serve(csv, async origin => expect(await exported(origin)).toEqual(expected));
  });
}
