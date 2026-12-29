const {test:base, expect} = require("@playwright/test");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {mkdtemp, readFile, rename, rm, writeFile} = require("node:fs/promises");
const {tmpdir} = require("node:os");
const {join} = require("node:path");

const test = base.extend({
  cohort:async ({}, use) => {
    const directory = await mkdtemp(join(tmpdir(), "voxelqc-group-"));
    let server;
    async function stop() {
      if (server?.pid && server.exitCode === null && server.signalCode === null) {
        const closed = once(server, "exit");
        server.kill();
        await closed;
      }
    }
    async function start(filename, contents, images = "figures") {
      await stop();
      const path = join(directory, filename);
      if (contents !== undefined) await writeFile(path, contents);
      server = spawn(".venv/bin/python", ["tests/serve_group_regressions.py", path, images],
        {stdio:["ignore", "ignore", "pipe"]});
      return new Promise((resolve, reject) => {
        let log = "";
        server.once("error", reject);
        server.once("exit", () => reject(new Error(log)));
        server.stderr.on("data", chunk => {
          log += chunk;
          const match = log.match(/Running on (http:\/\/127\.0\.0\.1:\d+)/);
          if (match) resolve(match[1]);
        });
      });
    }
    try {
      await use({directory, start});
    } finally {
      await stop();
      await rm(directory, {recursive:true, force:true});
    }
  }
});

const subjects = ["A1","A2","A3","B1","B2","B3","C1","C2","C3"];
async function openMasks(cohort) {
  const scores = subjects.map((id, i) => `${id},${9-i},${i%3}`);
  await writeFile(join(cohort.directory, "sites.csv"), ["id,pipeline_mean,snr", ...scores].join("\n"));
  return cohort.start("workspace.yaml", `metadata:
  Sites:
    file: sites.csv
    subject_column: id
    metric_details:
      pipeline_mean: {name: Signal / mean}
tasks:
  Scans:
    images:
      raw: {name: Raw, path: "{subject}-raw.nii"}
      mask: {name: Mask, path: "{subject}-mask.nii"}
    metrics:
      Brain: {type: mask, image: mask}
      Signal: {type: image, image: raw}
`, "masks");
}
async function compute(page) {
  const reload = page.waitForEvent("load");
  await page.locator("#generate-metrics").click();
  await reload;
  await expect(page.locator("#generated-status")).toContainText("Metrics available");
}
async function apply(page, column, match, values = {}) {
  if (!await page.locator("#queue-column").isVisible()) await page.locator("#review-queue summary").first().click();
  await page.locator("#queue-column").selectOption(column);
  await page.locator("#queue-match").selectOption(match);
  for (const [field, value] of Object.entries(values)) await page.locator("#queue-" + field).fill(value);
  await page.getByRole("button", {name:"Apply filter", exact:true}).click();
}
async function download(page, selector) {
  const pending = page.waitForEvent("download");
  await page.locator(selector).click();
  return readFile(await (await pending).path(), "utf8");
}

// These fixtures contain only single-line, comma-free fields.
function csvRows(csv) {
  const [header, ...rows] = csv.trimEnd().split("\r\n").map(line => line.split(",").map(cell => JSON.parse(cell)));
  return rows.map(row => Object.fromEntries(header.map((key, i) => [key, row[i]])));
}

test("equal physical volumes stay constant in the heatmap and all pass an exact cutoff", async ({page, cohort}) => {
  const origin = await openMasks(cohort);
  await page.goto(origin + "/group?task=Sites");
  await compute(page);
  await apply(page, "Brain / volume", "range", {min:"8", max:"8"});
  const csv = await download(page, "#queue-export");
  expect(csvRows(csv).map(row => row.review_subject)).toEqual(subjects);
  await page.locator('[data-mode="heatmap"]').click();
  await expect(page.locator("#heat-table thead th")).toContainText(["Brain / volume"]);
  const column = await page.locator("#heat-table thead th").allTextContents();
  const index = column.findIndex(label => label.includes("Brain / volume"));
  expect(index).toBeGreaterThan(0);
  const cells = page.locator(`#heat-table tbody td:nth-child(${index + 1})`);
  await expect(cells).toHaveCount(9);
  await expect(cells.first()).toHaveAttribute("title", /No variation among finite values/);
  const colors = await cells.evaluateAll(nodes => nodes.map(node => getComputedStyle(node).backgroundColor));
  expect(new Set(colors).size).toBe(1);
  await page.locator("#queue-open").click();
  await expect(page.locator("#position")).toHaveText("1 of 9 in review queue");
});

test("failed recalculation refreshes another tab and invalidates earlier exports in both directions", async ({page, cohort}) => {
  const origin = await openMasks(cohort);
  const url = origin + "/group?task=Sites";
  await page.goto(url);
  await compute(page);
  await page.locator("#x-field").selectOption("Signal / mean");
  await expect(page.locator("#plot .point")).toHaveCount(9);
  const other = await page.context().newPage();
  await other.goto(url);
  const cache = join(cohort.directory, "cache", "metrics", "values");
  const downloadURL = () => page.locator("#download-metrics").getAttribute("href");
  const initial = await downloadURL();
  await rename(cache, cache + ".backup");
  await writeFile(cache, "temporarily inaccessible");
  await compute(other);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.locator("#generated-status")).toContainText("18 unavailable");
  expect(await page.locator("#plot .point").count()).toBe(0);
  expect((await page.request.get(origin + initial)).status()).toBe(409);
  const failed = await downloadURL();
  expect(await (await page.request.get(origin + failed)).text()).toContain("Unavailable");
  await rm(cache);
  await rename(cache + ".backup", cache);
  await compute(other);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.locator("#plot .point")).toHaveCount(9);
  expect((await page.request.get(origin + failed)).status()).toBe(409);
  expect(await downloadURL()).toBe(initial);
});

test("generating metrics in another tab keeps imported and measured sort labels distinct", async ({page, cohort}) => {
  const origin = await openMasks(cohort);
  await page.goto(origin + "/");
  await expect(page.locator('#sort option[value="pipeline_mean"]')).toHaveCount(1);
  const other = await page.context().newPage();
  await other.goto(origin + "/group?task=Sites");
  await compute(other);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect(page.locator('#sort option[value="Signal / mean"]')).toHaveCount(1);
  const labels = await page.locator("#sort option").allTextContents();
  expect(new Set(labels).size).toBe(labels.length);
  await page.locator("#sort").selectOption("pipeline_mean");
  await expect(page.locator("#cases .case").first()).toContainText("C3");
  await page.locator("#sort").selectOption("Signal / mean");
  await expect(page.locator("#cases .case").first()).toContainText("A1");
});

const runTask = `tasks:
  MRI:
    images:
      raw: {name: Raw, path: "{subject}-{run}.nii"}
    metrics:
      Signal: {type: image, image: raw}
metadata:
`;

test("reordering YAML does not silently redirect a bookmarked score filter", async ({page, cohort}) => {
  const runs = "  Runs: {file: runs.csv, subject_column: id, run_column: run}\n";
  const baseline = "  Baseline: {file: baseline.csv, subject_column: id}\n";
  const follow = "  Follow: {file: follow.csv, subject_column: id}\n";
  await writeFile(join(cohort.directory, "baseline.csv"), "id,score\nB,9\nC,1\n");
  await writeFile(join(cohort.directory, "follow.csv"), "id,score\nB,1\nC,9\n");
  await writeFile(join(cohort.directory, "runs.csv"), "id,run\nB,1\nC,1\n");
  const start = order => cohort.start("workspace.yaml", runTask + runs + order, "runs");
  await page.goto(await start(baseline + follow) + "/group?task=Runs");
  await page.locator("#x-field").selectOption("score");
  await apply(page, "score", "range", {min:"5"});
  const bookmark = new URL(page.url());
  expect(csvRows(await download(page, "#queue-export"))).toMatchObject([
    {review_subject:"B", id:"B", run:"1", score:"9", "Follow / score":"1"}
  ]);
  await page.goto(await start(follow + baseline) + bookmark.pathname + bookmark.search);
  await expect(page.locator("#queue-summary")).toContainText("1 matching row");
  expect(csvRows(await download(page, "#queue-export"))).toMatchObject([
    {review_subject:"B", id:"B", run:"1", score:"9", "Follow / score":"1"}
  ]);
  await page.locator("#queue-open").click();
  await expect(page.locator("#identity")).toHaveText("B / 1");
});

test("a new CSV column cannot take over a bookmarked generated measurement", async ({page, cohort}) => {
  const first = await openMasks(cohort);
  await page.goto(first + "/group?task=Sites");
  await compute(page);
  await page.locator("#x-field").selectOption("Signal / mean");
  await apply(page, "Signal / mean", "range", {max:"3"});
  const bookmark = new URL(page.url());
  const selected = async () => csvRows(await download(page, "#queue-export")).map(row => row.review_subject);
  expect(await selected()).toEqual(["A1", "A2", "A3"]);

  // The refreshed pipeline scores select C instead. The scans and YAML did not change.
  const scores = subjects.map((id, i) => `${id},${9-i},${i%3},${9-i}`);
  await writeFile(join(cohort.directory, "sites.csv"), ["id,pipeline_mean,snr,Signal / mean", ...scores].join("\n"));
  const next = await cohort.start("workspace.yaml");
  await page.goto(next + bookmark.pathname + bookmark.search);
  for (const ready of [false, true]) {
    if (ready) await compute(page);
    await expect(page.locator("#queue-message")).toContainText("another table");
    await expect(page.locator("#queue-open")).toBeDisabled();
    await expect(page.locator("#queue-export")).toBeDisabled();
    await expect(page.locator("#x-field")).toHaveValue("");
  }
  await apply(page, "Signal / mean", "range", {max:"3"});
  expect(await selected()).toEqual(["C1", "C2", "C3"]);
  await page.locator("#x-field").selectOption("Generated / Signal / mean");
  await apply(page, "Generated / Signal / mean", "range", {max:"3"});
  await page.reload();
  await expect(page.locator("#x-field")).toHaveValue("Generated / Signal / mean");
  await expect(page.locator("#open-case")).toBeHidden();
  expect(await selected()).toEqual(["A1", "A2", "A3"]);
  await page.locator("#queue-open").click();
  await expect(page.locator("#identity")).toHaveText("A1");
});

test("participant and scan queues agree on missing markers and literal sites after expansion", async ({page, cohort}) => {
  await writeFile(join(cohort.directory, "participants.csv"),
    "id,age,site\nA,failed,1\nB,102,East\nC,88,West\nD,NaN,NA\nE,N/A,NA\nF,,North\nG,145,South\n");
  const origin = await cohort.start("workspace.yaml",
    runTask + "  People: {file: participants.csv, subject_column: id}\n", "runs");
  for (const name of ["People", "MRI"]) {
    await page.goto(origin + "/group?task=" + name);
    if (name === "MRI") await compute(page);
    await apply(page, "site", "missing");
    await expect(page.locator("#queue-summary")).toContainText("0 matching rows");
    await apply(page, "site", "exact", {value:"NA"});
    await expect(page.locator("#queue-summary")).toContainText("2 matching rows");
    await apply(page, "age", "missing");
    const csv = await download(page, "#queue-export");
    expect(csvRows(csv).map(row => row.review_subject)).toEqual(["D","E","F"]);
  }
  await page.locator("#queue-open").click();
  await expect(page.locator("#identity")).toHaveText("D / 1");
  await expect(page.locator("#position")).toHaveText("1 of 3 in review queue");
});

test("one legacy task offers both linked runs in row details and queue preview", async ({page, cohort}) => {
  await writeFile(join(cohort.directory, "scores.csv"), "id,score\nA,9\nB,1\n");
  const origin = await cohort.start("workspace.yaml", `metadata: {file: scores.csv, subject_column: id}
tasks:
  Images:
    figures: [{path: "{subject}-{run}.png"}]
`, "legacy");
  await page.goto(origin + "/group?task=Images");
  await page.locator("#row-select").selectOption("0");
  await expect(page.locator("#case-links a")).toHaveText(["A · Run 1", "A · Run 2"]);
  await apply(page, "id", "exact", {value:"A"});
  await page.locator("#queue-scans summary").click();
  await expect(page.locator("#queue-list li")).toHaveText([/Images · A · Run 1/, /Images · A · Run 2/]);
  await page.locator("#case-links a").last().click();
  await expect(page.locator("#identity")).toHaveText("A / 2");
});

test("reopening a table export retains signed missing measurements and protects text", async ({page, cohort}) => {
  const values = ["-inf","+Infinity","-NaN","+nan","inf","none","NaN","NA","","-1.2","+2.5",
    ...Array.from({length:11}, (_, i) => String((i + 1) * 0.14))];
  const rows = values.map((value, index) => `P${index}\t${value}\t${index ? "normal" : "-inf"}\tP${index}.png`);
  const source = ["subject\tSNR\tsite\timage", ...rows].join("\n");
  const origin = await cohort.start("input.tsv", source, "signed");
  await page.goto(origin + "/group");
  await apply(page, "SNR", "missing");
  const selected = csvRows(await download(page, "#queue-export"));
  const ids = Array.from({length:9}, (_, i) => "P" + i);
  expect(selected.map(row => row.subject)).toEqual(ids);
  await page.locator("#table-panel > summary").click();
  const exported = await download(page, "#table-export");
  const reopened = await cohort.start("export.csv", exported);
  await page.goto(reopened + "/group");
  await apply(page, "SNR", "missing");
  const again = csvRows(await download(page, "#queue-export"));
  expect(again.map(row => row.subject)).toEqual(ids);
  expect(again.map(row => row.image)).toEqual(selected.map(row => row.image));
  const table = csvRows(exported);
  expect(table[0].site).toBe("'-inf");
  expect(table.slice(0,4).map(row => row.SNR)).toEqual(["NA","NA","NA","NA"]);
  expect(table.slice(9,11).map(row => row.SNR)).toEqual(["-1.2","+2.5"]);
  expect(selected.slice(0,4).map(row => row.SNR)).toEqual(["NA","NA","NA","NA"]);
  await page.locator("#queue-open").click();
  await expect(page.locator("#identity")).toContainText("P0");
  await expect(page.locator("#position")).toHaveText("1 of 9 in review queue");
});

for (const [name, prefix] of [["BOM","\ufeff"], ["NEL","\u0085"]]) {
  test(`numeric cell padding ${name} keeps PCA, scatter and queue membership consistent`, async ({page, cohort}) => {
    const rows = ["P01,0.12,43","P02,0.14,42","P03,0.19,44","P04,0.11,46",
      "P05,0.13,43","P06,0.32,45",`P07,${prefix}1.7,8`];
    const origin = await cohort.start("scores.csv", "subject,FD,SNR,image\n" + rows.map(r => r + ",a.png").join("\n"));
    await page.goto(origin + "/group?mode=scatter&x=FD&y=SNR&metric=FD&metric=SNR");
    await expect(page.locator("#chart-status")).toContainText("rows plotted");
    expect(await page.locator("#plot .point").count()).toBe(7);
    await apply(page, "FD", "range", {min:"1"});
    await expect(page.locator("#plot .point[data-queue-match]")).toHaveAttribute("data-row", "6");
    await page.locator('[data-mode="pca"]').click();
    await expect(page.locator("#chart-status")).toContainText("rows plotted");
    expect(await page.locator("#plot .point").count()).toBe(7);
    await expect(page.locator("#chart-status")).toContainText("99.18%");
    await expect(page.locator("#plot .point[data-queue-match]")).toHaveAttribute("data-row", "6");
    await page.locator('[data-mode="heatmap"]').click();
    await expect(page.locator('#heat-table tr[data-row="6"] td').first()).toHaveAttribute("title", /z = /);
    expect(csvRows(await download(page, "#queue-export"))).toMatchObject([{subject:"P07", FD:prefix + "1.7"}]);
  });
}

test("numeric identifier filters preserve integers either side of the safe-number boundary", async ({page, cohort}) => {
  const ids = ["9007199254740991", "9007199254740992", "9007199254740993", "001", "1",
    "-9007199254740992", "-9007199254740993"];
  const origin = await cohort.start("ids.csv", "subject,image\n" + ids.map(id => id + ",a.png").join("\n"));
  await page.goto(origin + "/group");
  await apply(page, "subject", "exact", {value:"001"});
  expect(csvRows(await download(page, "#queue-export"))).toMatchObject([{subject:"001"}]);
  for (const id of [ids[0], ids[1], ids[6], ids[2]]) {
    await apply(page, "subject", "range", {min:id, max:id});
    expect(csvRows(await download(page, "#queue-export"))).toMatchObject([{subject:id}]);
  }
  await page.locator("#queue-unreviewed").click();
  await expect(page.locator("#identity")).toHaveText(ids[2]);
  await expect(page.locator("#position")).toHaveText("1 of 1 in review queue");
});

test("case metric sorting keeps finite values first and literal sites intact", async ({page, cohort}) => {
  const values = ["0.2","0.12","0.15","NaN","Infinity","None","-Infinity",""];
  const sites = ["NA","West","North","East","East","East","East","East"];
  const rows = values.map((v,i) => `P${i},${v},${sites[i]},a.png`);
  const origin = await cohort.start("sort.csv", "subject,FD,site,image\n" + rows.join("\n"));
  await page.goto(origin + "/group?x=FD");
  await expect(page.locator("#plot .point")).toHaveCount(3);
  await page.locator("#row-select").selectOption("0");
  await page.locator("#open-case").click();
  await page.locator("#sort").selectOption("FD");
  const valuesShown = () => page.locator("#cases .case .metric").allTextContents();
  expect((await valuesShown()).slice(0,3)).toEqual(["0.12","0.15","0.2"]);
  await page.locator("#direction").click();
  expect((await valuesShown()).slice(0,3)).toEqual(["0.2","0.15","0.12"]);
  await page.locator("#sort").selectOption("site");
  expect((await valuesShown()).slice(0,3)).toEqual(["West","North","NA"]);
});

test("mixed metric sorting remains transitive for all six input orders", async ({page, cohort}) => {
  const permutations = [[0,1,2],[0,2,1],[1,0,2],[1,2,0],[2,0,1],[2,1,0]];
  const values = ["0.5","0.7mm","0.12"];
  const fields = permutations.map((_,i) => "FD" + i);
  const rows = values.map((_,i) => [`P${i}`, ...permutations.map(order => values[order[i]]), "a.png"].join(","));
  const origin = await cohort.start("mixed.csv", "subject," + fields.join(",") + ",image\n" + rows.join("\n"));
  await page.goto(origin + "/group");
  await page.locator("#row-select").selectOption("0");
  await page.locator("#open-case").click();
  for (const column of fields) {
    await page.locator("#sort").selectOption(column);
    const shown = () => page.locator("#cases .case .metric").allTextContents();
    expect(await shown()).toEqual(["0.12","0.5","0.7mm"]);
    await page.locator("#direction").click();
    expect(await shown()).toEqual(["0.5","0.12","0.7mm"]);
    await page.locator("#direction").click();
  }
});

test("a copied two-space site selects the same participants after saving and resuming", async ({page, browser, cohort}) => {
  const sites = ["North West","East","North  West"];
  const rows = Array.from({length:6}, (_,i) => `P0${i},${sites[i%3]},${i},a.png`);
  const origin = await cohort.start("sites.csv", "subject,site,FD,image\n" + rows.join("\n"));
  await page.goto(origin + "/group?group=site&x=FD");
  await page.locator("#table-panel > summary").click();
  const site = page.locator("#data-table").getByRole("columnheader", {name:"site", exact:true});
  const index = await site.evaluate(header => header.cellIndex);
  const cell = page.locator('#data-table tr[data-index="2"] td').nth(index);
  const selected = await cell.evaluate(node => {
    const selection = window.getSelection();
    selection.selectAllChildren(node);
    return selection.toString();
  });
  await apply(page, "site", "exact", {value:selected});
  const csv = csvRows(await download(page, "#queue-export"));
  expect(csv.map(row => row.subject)).toEqual(["P02","P05"]);
  expect(selected).toEqual(sites[2]);
  const labels = await page.locator("#legend .legend-key").allInnerTexts();
  expect(new Set(labels).size).toBe(3);
  await page.locator("#queue-open").click();
  await expect(page.locator("#identity")).toHaveText("P02");
  const fresh = await browser.newPage();
  try {
    await fresh.goto(origin + "/group");
    await fresh.locator("#saved-continue").click();
    await expect(fresh.locator("#identity")).toHaveText("P02");
    await fresh.locator("#next").click();
    await expect(fresh.locator("#identity")).toHaveText("P05");
  } finally {
    await fresh.close();
  }
});

async function pairedRows(page, cohort) {
  const origin = await cohort.start("paired.csv", "subject,session,run,pipeline,image,volume,score\n" +
    "P001,01,01,denoised,a.png,a.nii,2\nP001,01,01,anatomical,b.png,b.nii,3\n", "paired");
  const workspace = await (await page.request.get(origin + "/api/workspace")).json();
  return {origin, cases:workspace.tasks.find(task => task.name === "Review images").cases};
}

async function review(page, action) {
  const put = page.waitForResponse(response => response.request().method() === "PUT" &&
    response.url().includes("/api/review/"));
  await page.getByRole("button", {name:action, exact:true}).click();
  expect((await put).ok()).toBe(true);
}

for (const [field, empty] of [["query","nothing matches"], ["filter","Flagged"]]) {
  test(`clearing empty ${field} preserves the active acquisition and review target`, async ({page, cohort}) => {
    const {origin, cases} = await pairedRows(page, cohort);
    const second = cases[1].id;
    await page.goto(origin + "/?case=" + second);
    const pixel = () => page.locator("#viewer img").first().evaluate(async image => {
      await image.decode();
      const context = document.createElement("canvas").getContext("2d");
      context.drawImage(image, 0, 0);
      return [...context.getImageData(0, 0, 1, 1).data];
    });
    expect(await pixel()).toEqual([0,0,255,255]);
    const change = value => field === "query" ? page.locator("#query").fill(value) :
      page.locator("#filter").selectOption(value);
    await change(empty);
    await expect(page.locator("#cases")).toContainText("No matching cases");
    await change("");
    expect(await pixel()).toEqual([0,0,255,255]);
    expect(new URL(page.url()).searchParams.get("case")).toBe(second);
    await review(page, "Pass");
    await page.reload();
    await expect(page.locator("#identity")).toContainText("Row 2");
    const csv = await (await page.request.get(origin + "/api/export.csv")).text();
    const passed = csv.split("\r\n").filter(line => line.includes(",Passed,"));
    expect(passed).toHaveLength(1);
    expect(passed[0]).toContain(",paired.csv,2," + second + ",");
  });
}

test("reverse-order queue preview identifies the source row beside each saved decision", async ({page, cohort}) => {
  const {origin, cases} = await pairedRows(page, cohort);
  await page.goto(origin + "/?case=" + cases[0].id);
  await review(page, "Pass");
  await page.goto(origin + "/?case=" + cases[1].id);
  await review(page, "Flag");
  await page.goto(origin + "/group");
  await page.locator("#table-panel > summary").click();
  for (const row of [2, 1]) await page.getByLabel("Select row " + row + " for review", {exact:true}).check();
  await page.locator("#queue-selection").click();
  await page.locator('#queue-choices input[value="Review images"]').check();
  await page.locator("#queue-scans summary").click();
  await expect(page.locator("#queue-list")).toContainText("Flagged");
  const preview = await page.locator("#queue-list li").allTextContents();
  expect(preview).toEqual([expect.stringMatching(/P001.*Row 2.*Flagged/), expect.stringMatching(/P001.*Row 1.*Passed/)]);
  expect(csvRows(await download(page, "#queue-export"))).toMatchObject([
    {review_row:"2", review_case_id:cases[1].id, review_status:"Flagged"},
    {review_row:"1", review_case_id:cases[0].id, review_status:"Passed"}
  ]);
  await page.locator("#queue-open").click();
  await expect(page.locator("#identity")).toContainText("Row 2");
});

for (const pick of [false, true]) {
  test(`heatmap Enter follows the visible row after scroll and hover when selecting=${pick}`, async ({page, cohort}) => {
    const rows = Array.from({length:24}, (_, i) => `P${String(i+1).padStart(3, "0")},${i},a.png`);
    const origin = await cohort.start("heat.csv", "subject,FD,image\n" + rows.join("\n"));
    await page.goto(origin + "/group?mode=heatmap&metric=FD");
    if (pick) await page.locator("#queue-pick").click();
    await page.locator('#heat-table tr[data-row="0"]').focus();
    await page.keyboard.press("ArrowDown");
    await expect(page.locator('#heat-table tr[data-row="1"]')).toBeFocused();
    await page.locator("#heat-scroll").evaluate(node => node.scrollTop = node.scrollHeight);
    const target = page.locator('#heat-table tr[data-row="20"]');
    await page.mouse.move(2, 2);
    await target.hover();
    await expect(target).toHaveAttribute("aria-current", "true");
    await expect(page.locator("#row-title")).toContainText("P021");
    await page.keyboard.press("Enter");
    if (pick) {
      await page.locator("#queue-selection").click();
      expect(csvRows(await download(page, "#queue-export"))).toMatchObject([{subject:"P021"}]);
    } else {
      await expect(page.locator("#identity")).toBeVisible();
      expect(await page.locator("#identity").innerText()).toBe("P021");
    }
  });
}

async function renderedPointRGB(page, target) {
  const png = await target.screenshot({scale:"css"});
  return page.evaluate(async bytes => {
    const image = new Image();
    image.src = "data:image/png;base64," + bytes;
    await image.decode();
    const context = document.createElement("canvas").getContext("2d");
    context.drawImage(image, 0, 0);
    return [...context.getImageData(Math.floor(image.width/2), Math.floor(image.height/2), 1, 1).data].slice(0,3);
  }, png.toString("base64"));
}

test("overlapping scatter references never obscure the matching site on screen or in print", async ({page, cohort}) => {
  const rows = Array.from({length:24}, (_, i) => `P${i},0,0,${i === 0 ? "A" : "B"},a.png`);
  rows.push("P24,1,1,B,a.png");
  for (const order of [rows, [...rows].reverse()]) {
    const origin = await cohort.start("binary.csv", "subject,motion,failed,site,image\n" + order.join("\n"));
    await page.goto(origin + "/group?mode=scatter&x=motion&y=failed&group=site");
    await apply(page, "subject", "exact", {value:"P0"});
    const match = ".point[data-queue-match]";
    const point = page.locator("#plot " + match);
    const screen = await renderedPointRGB(page, point);
    await page.evaluate(() => window.dispatchEvent(new Event("beforeprint")));
    await page.emulateMedia({media:"print"});
    const print = await renderedPointRGB(page, page.locator(".report-plot " + match));
    await page.emulateMedia({media:"screen"});
    await page.evaluate(() => window.dispatchEvent(new Event("afterprint")));
    for (const [r,g,b] of [screen, print]) {
      // Site A is cyan. Orange site B has red greater than blue.
      expect(g-r > 25 && b-r > 25, JSON.stringify({screen, print})).toBe(true);
    }
    await point.click();
    await expect(page.locator("#overlap-select option")).toHaveCount(24);
  }
});

test("a bookmarked filter cannot follow a measurement to another image or a replacement CSV", async ({page, cohort}) => {
  const first = await openMasks(cohort);
  await page.goto(first + "/group?task=Sites");
  await compute(page);
  await page.locator("#x-field").selectOption("Signal / mean");
  await apply(page, "Signal / mean", "range", {max:"3"});
  const bookmark = new URL(page.url());
  const selected = async () => csvRows(await download(page, "#queue-export")).map(row => row.review_subject);
  expect(await selected()).toEqual(["A1", "A2", "A3"]);
  const blocked = async () => {
    await expect(page.locator("#queue-message")).toContainText("another table");
    await expect(page.locator("#queue-open")).toBeDisabled();
    await expect(page.locator("#queue-export")).toBeDisabled();
    await expect(page.locator("#x-field")).toHaveValue("");
  };
  const config = await readFile(join(cohort.directory, "workspace.yaml"), "utf8");
  const switched = await cohort.start("workspace.yaml", config.replace("image: raw", "image: mask"));
  await page.goto(switched + bookmark.pathname + bookmark.search);
  await blocked();
  await compute(page);
  await blocked();

  const rows = subjects.map((id, i) => `${id},${9-i},${i%3},${9-i}`);
  await writeFile(join(cohort.directory, "sites.csv"), ["id,pipeline_mean,snr,Signal / mean", ...rows].join("\n"));
  const imported = await cohort.start("workspace.yaml", config.split("    metrics:")[0]);
  await page.goto(imported + bookmark.pathname + bookmark.search);
  await blocked();
  await apply(page, "Signal / mean", "range", {max:"3"});
  expect(await selected()).toEqual(["C1", "C2", "C3"]);
});
