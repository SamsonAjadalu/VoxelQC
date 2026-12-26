const {test, expect} = require("@playwright/test");

const histogramLabels = page => page.locator(".histogram-bar")
  .evaluateAll(bars=>bars.map(bar=>bar.getAttribute("aria-label")));

test("a mixed measurement is the starting chart when the other fields are IDs or labels", async ({page}) => {
  await page.route("**/api/group/table?*", route=>route.fulfill({json:{
    name:"Motion QC", fields:[{name:"subject",kind:"identifier"},{name:"site",kind:"category"},{name:"motion",kind:"category"}],
    numeric_fields:["subject","motion"], rows:[
      {values:{subject:"001",site:"East",motion:"0.30"}},
      {values:{subject:"002",site:"West",motion:"failed"}},
      {values:{subject:"003",site:"East",motion:"0.80"}},
    ],
  }}));
  await page.goto("/group?task=Group+QC");
  await expect(page.locator("#x-field")).toHaveValue("motion");
  await expect(page.locator("#plot circle[data-row]")).toHaveCount(2);
  await page.goto("/group?task=Group+QC&x=");
  await expect(page.locator("#x-field")).toHaveValue("");
  await expect(page.locator("#plot")).toBeHidden();
});

// Supply extreme values through the real explorer UI without relying on any dataset.
async function chart(page, rows, params) {
  const fields = Object.keys(rows[0]).map(name=>({name, kind:name==="batch" ? "category" : "metric"}));
  const numeric = fields.filter(f=>f.kind==="metric").map(f=>f.name);
  await page.route("**/api/group/table?*", route=>route.fulfill({json:{
    name:"Instrument measurements", fields, numeric_fields:numeric, defaults:{metrics:numeric},
    rows:rows.map(values=>({values, case_id:null, preview:null})),
  }}));
  await page.goto("/group?"+new URLSearchParams(params));
  await expect(page.locator("#explorer")).toBeVisible();
}

test("distribution renders finite extremes and leaves hexadecimal text out", async ({page}) => {
  await chart(page, [
    {signal:"-1e308", displacement:"0x10"},
    {signal:"0", displacement:"2"},
    {signal:"1e308", displacement:"4"},
  ], {x:"signal"});
  const points = page.locator("#plot circle[data-row]");
  await expect(points).toHaveCount(3);
  await expect(page.locator('#plot > text[text-anchor="middle"]').first()).toHaveText("-1.00e+308");
  await expect(page.locator('#plot > text[text-anchor="middle"]').last()).toHaveText("1.00e+308");
  await page.locator("#x-field").selectOption("displacement");
  await expect(points).toHaveCount(2);
});

test("tight measurement ranges retain distinct bins, quartiles and sample z-scores", async ({page}) => {
  const baseline = 10000000000000000;
  const rows = [0,2,4,6,null].map((delta,i)=>({
    batch:i<2?"A":"B", measurement:delta===null?"failure":String(baseline+delta), other:String(i),
  }));
  await chart(page,rows,{group:"batch",x:"measurement",y:"other"});
  await expect(page.locator("#legend .legend-key")).toHaveText(["A (2)","B (2 of 3 plotted)"]);
  await expect(page.locator("#chart-status")).toContainText(`offsets from ${baseline}`);
  expect(await histogramLabels(page)).toEqual(
    ["[0, 3)","[3, 6]"]
      .map((bin,i)=>`2 rows (100%) · ${bin} relative to ${baseline} · ${i===0 ? "A" : "B"}`));
  const quartiles = await page.locator("#statistics-body tbody tr").evaluateAll(
    rows=>rows.map(row=>[...row.cells].map(cell=>cell.textContent)));
  expect(quartiles).toEqual([["A","2","0","0.5","1","1.5","2"],["B","2","4","4.5","5","5.5","6"]]);

  await page.getByRole("button",{name:"Scatter",exact:true}).click();
  await expect(page.locator("#legend .legend-key")).toHaveText(["A (2)","B (2 of 3 plotted)"]);
  const xTicks = await page.locator('#plot text[text-anchor="middle"]').allTextContents();
  expect(xTicks[0]).toBe("+0");
  expect(xTicks.at(-1)).toBe("+6");
  expect(new Set(xTicks).size).toBe(xTicks.length);
  await page.getByRole("button",{name:"Heatmap",exact:true}).click();
  for(const [row,delta] of [-3,-1,1,3].entries()){
    const cell=page.locator(`#heat-table tr[data-row="${row}"] td`).nth(1);
    const label=await cell.getAttribute("title");
    expect(Number(label.split("z = ")[1])).toBeCloseTo(delta/Math.sqrt(20/3),3);
  }
  await expect(page.locator('#heat-table tr[data-row="4"] td').nth(1)).toHaveText("—");
  await expect(page.locator("#chart-status")).toContainText("1 missing");
});

test("the heatmap uses the Berlin scale and readable text at both ends", async ({page}) => {
  await chart(page, [-100, ...Array(20).fill(0), 100].map(value => ({signal:String(value)})), {mode:"heatmap"});
  const response = await page.request.get("/api/palette/berlin");
  const palette = await response.json();
  const color = i => `rgb(${palette.R[i]}, ${palette.G[i]}, ${palette.B[i]})`;
  const cells = page.locator("#heat-table tbody td");
  await expect(cells.first()).toHaveCSS("background-color", color(0));
  await expect(cells.first()).toHaveCSS("color", "rgb(0, 0, 0)");
  await expect(cells.nth(1)).toHaveCSS("background-color", color(128));
  await expect(cells.nth(1)).toHaveCSS("color", "rgb(255, 255, 255)");
  await expect(cells.last()).toHaveCSS("background-color", color(255));
  await expect(cells.last()).toHaveCSS("color", "rgb(0, 0, 0)");
  const gradient = await page.locator("#heat-color-band").evaluate(band => getComputedStyle(band).backgroundImage);
  expect(gradient).toContain(color(0));
  expect(gradient).toContain(color(255));
});

test("unequal groups share histogram bin edges and count scale, including a constant column",async ({page})=>{
  const rows = [...Array(33).fill(0),9,9,9,0,9,9].map((v,i)=>({
    batch:i<36?"large":"small", signal:String(v), constant:"7",
  }));
  await chart(page,rows,{group:"batch",x:"signal"});
  const bars=page.locator(".histogram-bar");
  const binData = await bars.evaluateAll(nodes=>nodes.map(node=>({
    label:node.getAttribute("aria-label"), x:Number(node.getAttribute("x")), h:Number(node.getAttribute("height")),
  })));
  expect(binData.map(bin=>bin.label)).toEqual(["33 rows (91.7%) · [0, 1.5) · large","3 rows (8.3%) · [7.5, 9] · large",
                                               "1 row (33.3%) · [0, 1.5) · small","2 rows (66.7%) · [7.5, 9] · small"]);
  expect(binData[0].x).toBe(binData[2].x);
  expect(binData[1].x).toBe(binData[3].x);
  expect(binData[0].h/binData[2].h).toBeCloseTo(33,8);
  await page.locator("#x-field").selectOption("constant");
  const center=await bars.first().evaluate(node=>node.x.baseVal.value+node.width.baseVal.value/2);
  const dot=await page.locator("circle[data-row]").first().getAttribute("cx");
  expect(Math.abs(center-Number(dot))).toBeLessThanOrEqual(1);
  await page.getByRole("button",{name:"Heatmap",exact:true}).click();
  await expect(page.locator("#heat-table tbody tr").first().locator("td").last())
    .toHaveAttribute("title",/No variation/);
});

test("grouped histogram bars preserve their count scale on the last page", async ({page}) => {
  const rows = "ABCDEF".split("").map(batch=>({batch, signal:"3"}));
  rows.push({batch:"A", signal:"3"}, {batch:"A", signal:"9"});
  await chart(page,rows,{group:"batch",x:"signal"});
  const bars = page.getByRole("img",{name:/1 row \(100%\) · \[3, 6\)/});
  await expect(bars).toHaveCount(4);
  const firstHeight = await bars.first().getAttribute("height");

  await page.getByRole("button",{name:"Next",exact:true}).click();
  await expect(page.locator("#page-label")).toContainText("6–6");
  await expect(bars).toHaveCount(1);
  await expect(bars.first()).toHaveAttribute("height",firstHeight);

  const handle = page.getByRole("separator", {name:"Resize chart", exact:true});
  await handle.press("ArrowDown");
  await expect(bars.first()).not.toHaveAttribute("height",firstHeight);
  const resized = await bars.first().getAttribute("height");
  await page.locator("#prev-page").click();
  await expect(bars.first()).toHaveAttribute("height",resized);
  await handle.press("End");
  await expect(bars.first()).not.toHaveAttribute("height",resized);
  const maximum = await bars.first().getAttribute("height");
  await page.locator("#next-page").click();
  await expect(bars.first()).toHaveAttribute("height",maximum);
});

test("a rare outlier keeps the dominant histogram bin below 100%", async ({page}) => {
  const rows = Array.from({length:2501}, (_,i) => ({signal:i ? "0.5" : "1.5"}));
  await chart(page, rows, {x:"signal"});
  expect(await histogramLabels(page)).toEqual([
    "2,500 rows (>99.9%) · [0.5, 0.52)", "1 row (<0.1%) · [1.48, 1.5]",
  ]);
});

test("the square-root rule rounds 42 plotted rows up to seven bins", async ({page}) => {
  const rows = Array.from({length:42}, (_,i) => ({signal:String(i)}));
  await chart(page, rows, {x:"signal"});
  const bars = page.getByRole("img", {name:/^6 rows \(14\.3%\)/});
  await expect(bars).toHaveCount(7);
  await expect(page.locator(".histogram-bar")).toHaveCount(7);
});

for (const [rowCount, binCount] of [[4,2],[2501,50]]) {
  test(`the square-root rule uses ${binCount} bins for ${rowCount} rows`, async ({page}) => {
    const rows = Array.from({length:rowCount}, (_,i) => ({signal:String(i)}));
    await chart(page, rows, {x:"signal"});
    await expect(page.locator(".histogram-bar")).toHaveCount(binCount);
  });
}

test("a decimal exactly on a histogram edge belongs to the labeled interval", async ({page})=>{
  await chart(page,["0.1","0.2","0.3","0.5"].map(signal=>({signal})),{x:"signal"});
  expect(await histogramLabels(page)).toEqual([
    "2 rows (50%) · [0.1, 0.3)", "2 rows (50%) · [0.3, 0.5]",
  ]);
});

test("the Rows axis and inspected bars report counts and percentages of plotted rows", async ({page}) => {
  await chart(page, ["90","90","90","120","150","180",""].map(signal=>({signal})), {x:"signal"});
  const axis = page.locator(".histogram-axis");
  const bars = page.locator(".histogram-bar");
  const readout = page.locator("#histogram-readout");
  const tooltip = page.locator("#histogram-tooltip");
  await expect(axis.getByText("Rows",{exact:true})).toBeVisible();
  await expect(axis.locator('text[text-anchor="end"]')).toHaveText(["0","1","3"]);
  await expect(page.locator("#chart-status")).toContainText("6 of 7 rows plotted");
  await expect(tooltip).toBeHidden();
  await expect(bars.locator("title")).toHaveCount(0);
  await bars.first().hover();
  await expect(tooltip).toHaveText("3 rows (50%) · [90, 120)", {timeout:300});
  await expect(tooltip).toBeVisible({timeout:300});
  await expect(readout).toHaveText("3 rows (50%) · [90, 120)");
  await bars.last().hover();
  await expect(tooltip).toHaveText("2 rows (33.3%) · [150, 180]", {timeout:300});
  await page.getByRole("button",{name:"Distribution"}).hover();
  await expect(tooltip).toBeHidden();
  await bars.first().press("ArrowRight");
  await expect(bars.nth(1)).toBeFocused();
  await expect(readout).toHaveText("1 row (16.7%) · [120, 150)");
  await page.setViewportSize({width:390,height:844});
  await expect(bars.nth(1)).toBeFocused();
  await expect(readout).toHaveText("1 row (16.7%) · [120, 150)");
  await bars.last().click();
  await expect(readout).toHaveText("2 rows (33.3%) · [150, 180]");
});

test("PCA explains omissions before and after complete-row screening", async ({page}) => {
  await page.route("**/api/group/pca?*", route=>route.fulfill({json:{
    points:[{row:0,x:1,y:0.5},{row:1,x:-1,y:0.5},{row:2,x:0,y:-1}],
    variance:[75,25],
    loadings:[{column:"a",x:0.7,y:0.7},{column:"b",x:0.7,y:-0.7}],
    excluded:2,
    dropped:["globally_constant","constant_among_complete_rows"],
    dropped_after_screening:["constant_among_complete_rows"],
  }}));
  await chart(page,[
    {a:"1",b:"2",globally_constant:"7",constant_among_complete_rows:"1"},
    {a:"2",b:"1",globally_constant:"7",constant_among_complete_rows:"1"},
    {a:"3",b:"5",globally_constant:"7",constant_among_complete_rows:"1"},
    {a:"4",b:"3",globally_constant:"",constant_among_complete_rows:""},
    {a:"",b:"1",globally_constant:"7",constant_among_complete_rows:"2"},
  ], {mode:"pca"});
  const status=page.locator("#chart-status");
  await expect(status).toContainText("2 incomplete rows excluded");
  await expect(status).toContainText("Dropped before checking for missing values (constant or no finite values): globally_constant.");
  await expect(status).toContainText("Constant in the complete rows and omitted from PCA: constant_among_complete_rows.");
  await expect(status).toContainText("These columns still counted when checking for missing values.");
});

test("subnormal histogram edges and labels agree with the plotted intervals", async ({page}) => {
  await chart(page,[{signal:"5e-324"},{signal:"1e-323"},{signal:"1.5e-323"},{signal:"2e-323"}],{x:"signal"});
  const ticks = await page.locator('#plot > text[text-anchor="middle"]').allTextContents();
  expect(ticks).toEqual(["4.94e-324","9.88e-324","1.48e-323","1.98e-323"]);
  expect(await histogramLabels(page)).toEqual([
    "1 row (25%) · [5e-324, 1e-323)","3 rows (75%) · [1e-323, 2e-323]",
  ]);
  const coordinates = await page.evaluate(()=>{
    const plot = document.querySelector("#plot");
    return [Array.from(plot.querySelectorAll(".histogram-bar"),bar=>Number(bar.getAttribute("x"))),
      Array.from(plot.querySelectorAll("circle[data-row]"),dot=>Number(dot.getAttribute("cx")))];
  });
  expect(coordinates[0]).toEqual(coordinates[1].slice(0,2));
});

test("large legends expand in pages and blank groups have their own label", async ({page}) => {
  const rows = Array.from({length:128},(_,i)=>({batch:"group-"+(i+1), a:String(i), b:String(i+5)}));
  rows.push({batch:"", a:"41", b:"42"}, {batch:"(Missing)", a:"55", b:"37"});
  await chart(page,rows,{mode:"scatter",group:"batch",x:"a",y:"b"});
  const entries = page.locator("#legend .legend-key");
  await expect(entries).toHaveCount(8);
  await page.getByText("122 more groups",{exact:true}).click();
  await expect(entries).toHaveCount(58);
  await page.getByRole("button",{name:"Next legend page"}).click();
  await page.getByRole("button",{name:"Next legend page"}).click();
  await expect(entries.last()).toHaveText("(Missing) (blank) (1)");
  await expect(entries.filter({hasText:"(Missing) (1)"})).toHaveCount(1);
  await page.getByRole("button",{name:"Previous legend page"}).click();
  await expect(entries.last()).toHaveText("group-107 (1)");
  const previous = page.getByRole("button",{name:"Previous legend page"});
  await previous.focus();
  const width = await page.locator("#plot").getAttribute("viewBox");
  await page.setViewportSize({width:320, height:740});
  await expect(page.locator("#plot")).not.toHaveAttribute("viewBox", width);
  await expect(entries.last()).toHaveText("group-107 (1)");
  await expect(previous).toBeFocused();

  await page.getByRole("button",{name:"Heatmap",exact:true}).click();
  await page.getByRole("button",{name:"Row details",exact:true}).click();
  await page.locator("#row-select").selectOption("128");
  await expect(page.locator('#heat-table tr[data-row="128"] td').first()).toHaveText("(Missing) (blank)");
  await page.locator("#row-select").selectOption("129");
  await expect(page.locator('#heat-table tr[data-row="129"] td').first()).toHaveText("(Missing)");
});

test("rapid metric changes run only the final PCA selection", async ({page}) => {
  await page.route("**/api/group/pca?*", route=>route.fulfill({json:{
    points:[{row:0,x:1,y:0.5},{row:1,x:-1,y:0.5},{row:2,x:0,y:-1}],
    variance:[75,25], loadings:[], excluded:0, dropped:[],
  }}));
  await chart(page,[
    {a:"1",b:"2",c:"6",d:"0.1"},
    {a:"2",b:"1",c:"7",d:"0.4"},
    {a:"3",b:"5",c:"8",d:"0.9"},
  ], {mode:"pca",metric:"a"});
  await expect(page.locator("#chart-status")).toContainText("Choose at least two numeric metrics");
  const immediate = await page.evaluate(()=>{
    window.requestedPcaMetrics = [];
    const fetch = window.fetch;
    window.fetch = (url,options) => {
      if (String(url).startsWith("/api/group/pca?"))
        window.requestedPcaMetrics.push(new URL(url,location.href).searchParams.getAll("column"));
      return fetch(url,options);
    };
    for (const value of ["b","c","d"]) {
      const checkbox = document.querySelector(`#metric-list input[value="${value}"]`);
      checkbox.checked = true;
      checkbox.dispatchEvent(new Event("change",{bubbles:true}));
    }
    return window.requestedPcaMetrics;
  });
  expect(immediate).toEqual([]);
  await expect(page.locator("#plot circle.point")).toHaveCount(3);
  expect(await page.evaluate(()=>window.requestedPcaMetrics)).toEqual([["a","b","c","d"]]);
});


test("scatter and distribution ticks distinguish measurements on a large baseline", async ({page}) => {
  const rows = [0,1000,2000,3000,4000].map(delta => ({
    signal: String(1000000 + delta), other: String(2000000 + delta)
  }));
  await chart(page, rows, {mode:"scatter", x:"signal", y:"other"});
  const x = page.locator('#plot > text[text-anchor="middle"]');
  const y = page.locator('#plot text[text-anchor="end"]');
  await expect(x).toHaveText(["+0", "+1000", "+2000", "+3000", "+4000"]);
  await expect(y).toHaveText(["+0", "+1000", "+2000", "+3000", "+4000"]);
  await page.setViewportSize({width:390, height:844});
  await expect(x).toHaveText(["+0", "+2000", "+4000"]);
  await page.getByRole("button", {name:"Distribution", exact:true}).click();
  await expect(x).toHaveText(["+0", "+2000", "+4000"]);
  await expect(page.locator("#statistics-label")).toContainText("offsets from 1000000");
});
