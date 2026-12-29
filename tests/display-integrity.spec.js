const {test, expect} = require("@playwright/test");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {mkdtemp, readFile, rm} = require("node:fs/promises");
const {tmpdir} = require("node:os");
const {join} = require("node:path");
const {openViewer, setCoordinates} = require("./viewer-controls.cjs");

let directory, server, tasks;
const origins = {};

test.beforeAll(async ({request}) => {
  directory = await mkdtemp(join(tmpdir(), "voxelqc-display-"));
  server = spawn(".venv/bin/python", ["tests/serve_display.py", directory], {stdio:["ignore", "pipe", "pipe"]});
  await new Promise((resolve, reject) => {
    let errors = "", output = "";
    server.on("error", reject);
    server.on("exit", () => reject(new Error(errors)));
    server.stderr.on("data", chunk => { errors = (errors + chunk).slice(-4096); });
    server.stdout.on("data", chunk => {
      output += chunk;
      for (const [, variant, origin] of output.matchAll(/(implicit|explicit) (http:\/\/127\.0\.0\.1:\d+)\n/g))
        origins[variant] = origin;
      if (origins.explicit && origins.implicit) resolve();
    });
  });
  tasks = (await (await request.get(origins.implicit + "/api/workspace")).json()).tasks;
});

test.afterAll(async () => {
  if (server?.pid && server.exitCode === null && server.signalCode === null) {
    const closed = once(server, "exit");
    server.kill();
    await closed;
  }
  if (directory) await rm(directory, {recursive:true, force:true});
});

const button = (page, name) => page.getByRole("button", {name, exact:true});
const reading = page => page.locator("#viewer .location");
const canvas = page => page.locator("#viewer canvas");

async function show(page, name, index = 0, variant = "implicit") {
  const {id} = tasks.find(task => task.name === name).cases[index];
  await page.goto(origins[variant] + "/?case=" + id);
  await expect(button(page, "Export image")).toBeVisible();
  return id;
}

async function exported(page) {
  const pending = page.waitForEvent("download");
  await button(page, "Export image").click();
  return readFile(await (await pending).path());
}

async function flag(page) {
  const pending = page.waitForResponse(r => r.request().method() === "PUT" && r.url().includes("/api/review/"));
  await button(page, "Flag").click();
  const response = await pending;
  expect(response.ok()).toBe(true);
  const review = await response.json();
  expect(review.status).toBe("Flagged");
  return review.evidence;
}

async function reopen(page) {
  const open = button(page, "Open saved view");
  // Reload can finish before the case, review and exported canvas are ready.
  // Wait for the evidence before deciding whether the disclosure needs a click.
  await expect(button(page, "Export image")).toBeVisible();
  await expect(page.locator('#flag-settings [data-view-action="open"]')).toBeAttached();
  const details = page.locator("#flag-settings details");
  if (!await details.evaluate(node => node.open)) await details.locator("summary").click();
  await expect(open).toBeVisible();
  await open.click();
  await expect(page.getByText("Saved view opened.", {exact:true})).toBeVisible();
}

// Decode screenshots and actual downloaded PNGs independently of the viewer.
// Count solid regions away from anti-aliased edges, captions and annotations.
async function pixels(page, png, cropTop = 0) {
  return page.evaluate(async ({uri, cropTop}) => {
    const image = new Image();
    image.src = uri;
    await image.decode();
    const raster = document.createElement("canvas");
    const width = raster.width = image.width, height = raster.height = image.height - cropTop;
    const context = raster.getContext("2d");
    context.drawImage(image, 0, -cropTop);
    const {data} = context.getImageData(0, 0, width, height);
    const gray = Array(256).fill(0), trace = [];
    let red = 0, green = 0, blue = 0, cyan = 0, light = 0, outside = 0;
    for (let i = 0; i < data.length; i += 4) {
      const r = data[i], g = data[i+1], b = data[i+2], x = (i / 4) % width;
      if (r === g && g === b) gray[r]++;
      if (r > 220 && g < 20 && b < 20) red++;
      if (r < 20 && g > 220 && b < 20) green++;
      if (r < 20 && g < 20 && b > 110) {
        blue++;
        if (x > width * .73) outside++;
      }
      if (g > 180 && b > 180 && r + 70 < g) cyan++;
      if (r > 25 && g > 25 && b > 25) light++;
      if (height < 150 && g > 90 && b > 100 && r + 20 < g) trace.push(x / width);
    }
    return {width, height, gray, red, green, blue, cyan, light, outside, trace};
  }, {uri:"data:image/png;base64," + png.toString("base64"), cropTop});
}

test("isolated finite samples are visible across gaps in TSV and voxel timelines", async ({page}) => {
  await show(page, "Sparse");
  await page.getByText("T1 timeline", {exact:true}).click();
  for (const name of ["signal frame", "T1 voxel signal frame"]) {
    const plot = page.getByRole("slider", {name, exact:true});
    await plot.scrollIntoViewIfNeeded();
    await expect(plot).toHaveAttribute("aria-valuetext", "Frame 1 · 0 s · No value");
    for (const width of [1450, 850]) {
      await page.setViewportSize({width, height:1120});
      const {trace} = await pixels(page, await plot.screenshot());
      for (const fraction of [.25, .5, .75])
        expect(trace.some(x => Math.abs(x - fraction) < .01), name + " point " + fraction).toBe(true);
      expect(trace.some(x => x > .27 && x < .48)).toBe(false);
    }
  }
  const control = page.getByRole("spinbutton", {name:"T1 frame", exact:true});
  await control.fill("9");
  await control.press("Enter");
  await expect(reading(page)).toContainText("Value 15");
  await expect(page.getByRole("slider", {name:"signal frame", exact:true}))
    .toHaveAttribute("aria-valuetext", "Frame 9 · 6.4 s · 15");
  await expect(page.locator(".timeline-markers")).toHaveAttribute("d", /^M300,5V39$/);
});

function sliceReferences(page) {
  const refs = [];
  page.on("request", request => {
    const url = new URL(request.url());
    if (url.pathname.startsWith("/api/mosaic/")) refs.push(url.searchParams.get("reference"));
  });
  return refs;
}

test("named side-by-side panes share slices, evidence and Interactive locations", async ({page}) => {
  const refs = sliceReferences(page);
  await show(page, "Named pair");
  const panes = page.locator("#viewer .image-scroll");
  expect(refs.slice(-2)).toEqual(["t1", "t1"]);
  await openViewer(page);
  await page.getByLabel("View zoom").press("End");
  await panes.first().evaluate(pane => { pane.scrollTop = 512; });
  await expect.poll(() => panes.last().evaluate(pane => pane.scrollTop)).toBeGreaterThan(400);
  expect(await flag(page)).toMatchObject({display:"side_by_side", layers:{underlay:"t1", comparison:"map"}});
  await page.reload();
  refs.length = 0;
  await reopen(page);
  await expect(page.locator("#feedback")).toContainText("linked scrolling");
  expect(refs.slice(-2)).toEqual(["t1", "t1"]);
  await button(page, "Interactive").click();
  await expect(canvas(page)).toHaveCount(2);
  await expect(page.locator("#feedback")).toContainText("Linked positions");
  await setCoordinates(page, [32, 24, 24]);
  await expect(reading(page).first()).toContainText(/Z 24\.0 mm · Value 80\b/);
  await expect(reading(page).last()).toContainText(/Z 24\.0 mm · Value 1\b/);
  // A restored pair must not select another readable, unchecked image on 02.
  await button(page, "Next case").click();
  await expect(canvas(page)).toHaveCount(1);
  await expect(canvas(page)).toHaveAttribute("aria-label", /T1 orthogonal/);
});

test("named side-by-side never substitutes an unchecked peer or hides a third image", async ({page}) => {
  await show(page, "Named pair", 1);
  const images = page.locator("#viewer .image-scroll img");
  await expect(images).toHaveCount(1);
  await expect(images).toHaveAttribute("alt", "T1");
  const refs = sliceReferences(page);
  await show(page, "Independent grid");
  await expect(images).toHaveCount(2);
  expect(refs.slice(-2)).toEqual([null, null]);
  await show(page, "Named pair");
  await page.getByLabel("Choose overlays", {exact:true}).click();
  await page.getByLabel("Show Extra", {exact:true}).check();
  await expect(images).toHaveCount(3);
  await expect(button(page, "Back to stack")).toBeVisible();
  await page.getByLabel("Show Extra", {exact:true}).uncheck();
  await expect(page.locator("#feedback")).toContainText("linked scrolling");
});

test("a restored partial grid returns to the configured pair when both scans are present", async ({page}) => {
  await show(page, "Named pair", 1, "explicit");
  expect(await flag(page)).toMatchObject({display:"grid", layers:{checked:["map"]}});
  await page.reload();
  await reopen(page);
  await expect(page.locator("#viewer .image-scroll img")).toHaveCount(1);
  await button(page, "Previous case").click();
  await expect(page.locator("#feedback")).toContainText("linked scrolling");
});

test("making the checked overlay the base links the visible pair to the new base", async ({page}) => {
  const refs = sliceReferences(page);
  await show(page, "Named pair");
  await page.getByLabel("Choose underlay", {exact:true}).click();
  await page.getByRole("radio", {name:"Map", exact:true}).click();
  await expect(page.locator("#viewer .image-scroll img")).toHaveCount(1);
  await page.getByLabel("Choose overlays", {exact:true}).click();
  await page.getByLabel("Show T1", {exact:true}).check();
  await expect(page.locator("#viewer .image-scroll img")).toHaveCount(2);
  expect(refs.slice(-2)).toEqual(["map", "map"]);
});

test("opening a flag on a fallback image keeps the requested base for the next complete pair", async ({page}) => {
  await show(page, "Missing base", 1);
  await expect(button(page, "Pass")).toBeDisabled();
  expect(await flag(page)).toMatchObject({display:"grid", layers:{underlay:"t1", checked:["map"]}});
  await page.reload();
  await reopen(page);
  const images = page.locator("#viewer .image-scroll img");
  await expect(images.first()).toHaveAttribute("alt", "T1");
  await expect(button(page, "Pass")).toBeDisabled();
  await button(page, "Previous case").click();
  await expect(images.first()).toHaveAttribute("alt", "Required");
  await expect(button(page, "Pass")).toBeEnabled();
});

test("clicking a plotted 1201-frame peak selects and saves the visible sample", async ({page}) => {
  await page.setViewportSize({width:2400, height:1100});
  await show(page, "Peaks");
  await page.getByText("T1 timeline", {exact:true}).click();
  const voxel = page.getByRole("slider", {name:"T1 voxel signal frame"});
  const tsv = page.getByRole("slider", {name:"signal frame", exact:true});
  await voxel.scrollIntoViewIfNeeded();
  await expect(voxel).toHaveAttribute("aria-valuetext", "Frame 1 · 0 s · 10");
  for (const [width, index] of [[2400, 100], [1860, 600], [2100, 1100]]) {
    await page.setViewportSize({width, height:1100});
    await voxel.scrollIntoViewIfNeeded();
    const peak = await voxel.evaluate((svg, index) => {
      const pair = svg.querySelector("path").getAttribute("d").match(/[ML][\d.]+,[\d.]+/g)[index];
      const [x, y] = pair.slice(1).split(",").map(Number);
      const point = new DOMPoint(x, y).matrixTransform(svg.getScreenCTM());
      return {x:Math.round(point.x), y:Math.round(point.y), valueY:y, width:svg.getBoundingClientRect().width};
    }, index);
    expect(peak.valueY).toBe(5);
    expect(peak.width).toBeGreaterThan(1201);
    const frame = page.waitForResponse(response => /\/frame\/\d+.nii$/.test(response.url()));
    await page.mouse.click(peak.x, peak.y);
    expect((await frame).url()).toContain("/frame/" + index + ".nii");
    for (const plot of [voxel, tsv])
      await expect(plot).toHaveAttribute("aria-valuetext", "Frame " + (index + 1) + " · " + index * .8 + " s · 95");
    await expect(reading(page)).toContainText("Value 95");
  }
  expect((await flag(page)).frames.t1).toBe(1101);
  await page.reload();
  await reopen(page);
  await voxel.scrollIntoViewIfNeeded();
  await expect(voxel).toHaveAttribute("aria-valuetext", "Frame 1101 · 880 s · 95");
});

test("Mosaic restores a required layer at implicit opacity even after a default is added", async ({page}) => {
  const required = button(page, "Pass"), rating = page.locator("#rating-settings select").first();
  const selectT1 = async () => {
    await page.getByLabel("Choose underlay", {exact:true}).click();
    await page.getByRole("radio", {name:"T1", exact:true}).click();
    await expect(page.locator("#scan-panes img")).toHaveAttribute("alt", "Combined");
    await expect(button(page, "Export image")).toBeVisible();
  };
  await show(page, "Required zero");
  await selectT1();
  await expect(required).toBeDisabled();
  await expect(rating).toBeDisabled();
  await show(page, "Required implicit");
  await selectT1();
  await expect(required).toBeEnabled();
  await expect(rating).toBeEnabled();
  const original = await exported(page);
  expect((await flag(page)).layers.overlays).toEqual(["seg"]);
  for (const variant of ["implicit", "explicit"]) {
    await show(page, "Required implicit", 0, variant);
    await reopen(page);
    expect((await exported(page)).equals(original)).toBe(true);
    expect(await required.isEnabled(), "Pass with " + variant + " default").toBe(true);
    expect(await rating.isEnabled(), "rating with " + variant + " default").toBe(true);
  }
  await button(page, "View separately").click();
  await expect(required).toBeEnabled();
  await button(page, "Back to stack").click();
  await expect(required).toBeEnabled();
});

for (const mode of ["mosaic", "interactive"]) {
  test(mode + " honors explicit underlay startup and reset over configured overlays", async ({page}) => {
    await show(page, mode + " base");
    const reference = await exported(page);
    await show(page, mode + " combined");
    const combined = await exported(page);
    expect(combined.equals(reference)).toBe(false);
    await show(page, mode + " explicit");
    expect((await exported(page)).equals(reference)).toBe(true);
    const choice = page.getByRole("checkbox", {name:"Show Map", exact:true});
    await page.getByLabel("Choose overlays", {exact:true}).click();
    await expect(choice).not.toBeChecked();
    await choice.check();
    await expect(button(page, "Export image")).toBeVisible();
    expect((await exported(page)).equals(combined)).toBe(true);
    await button(page, "Reset view").click();
    await expect(button(page, "Export image")).toBeVisible();
    expect((await exported(page)).equals(reference)).toBe(true);
  });
}

for (const version of [1, 2]) {
  test("NIfTI-" + version + " crosshairs use the valid sform with missing pixdim", async ({page}) => {
    const capture = async name => {
      await show(page, name + version);
      const center = await pixels(page, await canvas(page).screenshot());
      await setCoordinates(page, [0, 21, 0]);
      await expect(reading(page)).toContainText("X 0.0 Y 21.0 Z 0.0 mm · Value 1");
      const moved = await exported(page);
      return {center:center.red, moved:(await pixels(page, moved, 36)).red, png:moved};
    };
    const good = await capture("Good");
    expect(good.center).toBeGreaterThan(1000);
    expect(good.moved).toBeGreaterThan(1000);
    const invalid = await capture("Invalid");
    expect(invalid.center).toEqual(good.center);
    expect(invalid.moved).toEqual(good.moved);
    expect(invalid.png.equals(good.png)).toBe(true);
  });
}

test("high label IDs follow the numeric palette when parcels swap", async ({page}) => {
  const pair = async name => {
    const renders = [];
    for (const index of [0, 1]) {
      await show(page, name, index);
      await expect(reading(page)).toContainText(index ? " / 1001" : " / 2001");
      renders.push(await exported(page));
    }
    return renders;
  };
  const reference = await pair("Scalar");
  expect(reference[0].equals(reference[1])).toBe(false);
  const labels = await pair("Label");
  expect(labels[0].equals(labels[1])).toBe(false);
  for (const index of [0, 1]) expect(labels[index].equals(reference[index])).toBe(true);
  await flag(page);
  await page.reload();
  await reopen(page);
  expect((await exported(page)).equals(labels[1])).toBe(true);
});

test("Darkest compares scaled physical voxels before texture rounding across frames and contrast changes", async ({page}) => {
  const shell = async (name, value) => {
    await show(page, "Cutoff " + name);
    await setCoordinates(page, [16, 24, 20]);
    await expect(reading(page)).toContainText(" / " + value);
  };
  const blue = async () => (await pixels(page, await exported(page), 36)).blue;
  await shell("exact", "1");
  expect(await blue()).toBeGreaterThan(1000);

  await shell("series", "0.999999977648");
  expect(await blue()).toBe(0);
  await page.getByRole("spinbutton", {name:"Map frame", exact:true}).press("ArrowUp");
  await expect(reading(page)).toContainText(" / 1.009999");
  expect(await blue()).toBeGreaterThan(1000);

  await shell("scaled", "0.999999977648");
  expect.soft((await pixels(page, await canvas(page).screenshot())).blue).toBe(0);
  expect.soft(await blue()).toBe(0);
  const darkest = page.getByRole("spinbutton", {name:"Darkest", exact:true});
  await expect(darkest).toHaveValue("1");
  for (const value of ["0.99", "1"]) {
    await darkest.fill(value);
    await button(page, "Apply settings").click();
    await expect(darkest).toHaveAttribute("data-initial", value);
    if (value === "1") expect(await blue()).toBe(0);
    else expect(await blue()).toBeGreaterThan(1000);
  }
});

test("a cropped label ends at its physical boundary even when the edge is active", async ({page}) => {
  await show(page, "Padded");
  const reference = await pixels(page, await exported(page), 36);
  expect(reference.blue).toBeGreaterThan(100);
  expect(reference.outside).toBe(0);
  for (const version of [1, 2]) {
    await show(page, "Crop " + version);
    await expect(reading(page)).toContainText("Outside image");
    for (const view of [await pixels(page, await canvas(page).screenshot()), await pixels(page, await exported(page), 36)]) {
      expect(view.blue).toBeGreaterThan(100);
      expect(view.outside).toBe(0);
    }
    await flag(page);
    await page.reload();
    await reopen(page);
    expect((await pixels(page, await exported(page), 36)).outside).toBe(0);
  }
});

test("binary overlay outline adds cyan edges without dimming interior tissue", async ({page}) => {
  await show(page, "Tissue");
  const control = await pixels(page, await exported(page), 36);
  await show(page, "Outline");
  const filled = await exported(page);
  const toggle = button(page, "Mask outline");
  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-pressed", "true");
  const outline = await exported(page);
  for (const result of [await pixels(page, outline, 36), await pixels(page, await canvas(page).screenshot())]) {
    expect(result.cyan).toBeGreaterThan(1000);
    for (const level of [140, 220]) {
      expect(control.gray[level]).toBeGreaterThan(1000);
      expect(result.gray[level]).toBeGreaterThan(control.gray[level] * .9);
    }
    expect(result.gray[70]).toBeGreaterThan(control.gray[70] * .7);
  }
  await flag(page);
  await toggle.click();
  expect((await exported(page)).equals(filled)).toBe(true);
  await page.reload();
  await reopen(page);
  expect((await exported(page)).equals(outline)).toBe(true);
});

test("nonfinite exterior shells leave 3D anatomy visible after rotation and replay", async ({page}) => {
  const capture = async name => {
    await show(page, name + " shell");
    await canvas(page).press("v");
    await expect(canvas(page)).toHaveAttribute("aria-label", /3D volume/);
    const front = await pixels(page, await canvas(page).screenshot());
    await canvas(page).press("ArrowRight");
    const png = await exported(page);
    return {front:front.light, rotated:(await pixels(page, png, 36)).light, png};
  };
  const control = await capture("Zero");
  for (const name of ["Missing", "Positive", "Negative"]) {
    const result = await capture(name);
    for (const angle of ["front", "rotated"]) {
      expect(control[angle]).toBeGreaterThan(5000);
      expect(result[angle], name + " " + angle).toBeGreaterThan(control[angle] * .98);
      expect(result[angle]).toBeLessThan(control[angle] * 1.02);
    }
  }
  const before = await exported(page);
  await flag(page);
  await page.reload();
  await reopen(page);
  expect((await exported(page)).equals(before)).toBe(true);
});

test("an enclosed nonfinite base voxel is black, never maximum signal", async ({page}) => {
  await show(page, "Zero");
  await expect(reading(page)).toContainText("Value 0");
  const reference = await exported(page);
  const control = await pixels(page, await canvas(page).screenshot());
  expect(control.gray[255]).toBeGreaterThan(100);
  for (const [name, value] of [["Missing", "Missing (NaN)"], ["Positive", "Invalid (+Infinity)"],
    ["Negative", "Invalid (-Infinity)"]]) {
    await show(page, name);
    await expect(reading(page)).toContainText("Value " + value);
    const actual = await pixels(page, await canvas(page).screenshot());
    expect(actual.gray[255]).toEqual(control.gray[255]);
    expect((await exported(page)).equals(reference)).toBe(true);
  }
});

test("quantitative bands keep their fractional grayscale levels below a 1e-5 window width", async ({page}) => {
  for (const name of ["Converted", "Limit", "Small", "SI"]) {
    await show(page, name);
    for (const image of [await pixels(page, await canvas(page).screenshot()), await pixels(page, await exported(page), 36)]) {
      for (const level of [64, 128, 192, 255]) {
        const count = image.gray.slice(level - 1, level + 2).reduce((a, b) => a + b);
        expect(count, name + " gray level " + level).toBeGreaterThan(1000);
      }
    }
  }
});

for (const suffix of ["", " auto", " overlay"]) {
  test("a 257-voxel SI change remains visible in Interactive" + suffix + " and on reopen", async ({page}) => {
    const pair = [];
    for (const index of [0, 1]) {
      await show(page, "SI" + suffix, index);
      await setCoordinates(page, [26, 24, 20]);
      await expect(reading(page)).toContainText(index ? /1\.999\d+e-9/ : /9\.999\d+e-10/);
      pair.push(await exported(page));
    }
    expect(pair[0].equals(pair[1])).toBe(false);
    await flag(page);
    await page.reload();
    await reopen(page);
    expect((await exported(page)).equals(pair[1])).toBe(true);
  });
}

test("Interactive oblique ties match native-order nearest samples and image support", async ({page}) => {
  for (const degrees of [5, 32]) {
    await show(page, "Reference" + degrees);
    const expected = await exported(page);
    await show(page, "Native" + degrees);
    expect.soft((await exported(page)).equals(expected), degrees + " degree image").toBe(true);
    const angle = degrees * Math.PI / 180;
    for (const [x, y, z, value] of [[3, 0, 0, 101], [49, 49, 3, 1250], [12, 12, 2, 314]]) {
      await setCoordinates(page, [x * Math.cos(angle) - y * Math.sin(angle), y * Math.cos(angle) + x * Math.sin(angle), z]);
      expect.soft((await reading(page).textContent()).split(" / ").at(-1), [degrees, x, y, z].join()).toBe(String(value));
    }
  }
});

for (const format of ["1LE", "1BE", "2LE", "2BE"]) {
  test("NIfTI " + format + " disabled scaling ignores its intercept and preserves an empty overlay", async ({page}) => {
    await show(page, "Active" + format);
    await expect(reading(page)).toContainText(" / 90");
    const active = await pixels(page, await exported(page), 36);
    await show(page, "Disabled" + format);
    expect(await reading(page).textContent()).toContain(" / 0");
    await expect(reading(page)).toContainText("contains no nonzero finite voxels");
    const empty = await pixels(page, await exported(page), 36);
    expect(empty.gray.slice(70, 140).reduce((a,b) => a + b)).toBeGreaterThan(10000);
    expect(active.red).toBeGreaterThan(empty.red + 1000);
  });
}

test("a standalone signed map hides zero and subthreshold values on either side of zero", async ({page}) => {
  await page.setViewportSize({width:1360, height:920});
  await show(page, "Signed");
  await button(page, "View separately").click();
  const map = canvas(page).last();
  await expect(map).toHaveAttribute("aria-label", /Map orthogonal/);
  await map.focus();
  await setCoordinates(page, [26, 12, 10]);
  await expect(reading(page).last()).toContainText("Value 0");
  for (const frame of [1, 2]) {
    if (frame === 2) {
      const field = page.getByRole("spinbutton", {name:"Map frame", exact:true});
      await field.press("ArrowUp");
      await expect(field).toHaveValue("2");
    }
    // Equal-width slabs at the positive (red) and negative (green) thresholds.
    // Red also includes the crosshair. If the other three slabs are red the
    // ratio rises above four, even before counting the sagittal pane.
    for (const result of [await pixels(page, await map.screenshot()), await pixels(page, await exported(page), 79)]) {
      expect(result.green).toBeGreaterThan(1000);
      expect(result.red).toBeGreaterThan(result.green * .9);
      expect(result.red).toBeLessThan(result.green * 3);
    }
  }
  const before = await exported(page);
  expect((await flag(page)).frames.map).toBe(2);
  await page.reload();
  await reopen(page);
  expect((await exported(page)).equals(before)).toBe(true);
});
