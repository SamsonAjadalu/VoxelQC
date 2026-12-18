const { test, expect } = require("@playwright/test");
const { coordinate, openViewer, setCoordinates } = require("./viewer-controls.cjs");
const task = (p, name) => p.locator("#task").selectOption(name);
const b = (p, name) => p.getByRole("button", { name, exact: true });
const view = (p) => p.locator("#viewer");
async function visit(p) {
  await p.goto("/");
  await expect(view(p).locator("img")).toHaveCount(1);
}
async function go(p, position) {
  await setCoordinates(p, position.split(" "));
}
async function isolateOverlay(p) {
  await p.getByLabel("Choose comparison image", {exact:true}).click();
  await b(p, "Overlay only").click();
}
test("MRI landmarks, live settings, signed layers, zoom, safe comparison and exports", async ({
  page: p,
}) => {
  await visit(p);
  await task(p, "Statistical map");
  await expect(view(p).locator("img")).toHaveCount(1);
  await b(p, "Viewer").click();
  await expect(p.getByLabel("Slice selection", {exact:true})).toHaveValue("manual");
  await p.getByLabel("axial positions (mm)").fill("6");
  await Promise.all([
    p.waitForResponse(
      (r) =>
        r.url().includes("/api/mosaic/") &&
        r.url().includes("settings=") &&
        r.status() === 200,
    ),
    b(p, "Apply settings").click(),
  ]);
  await expect(view(p).locator("img")).toHaveCount(1);
  const original = await view(p).locator("img").getAttribute("src");
  await openViewer(p);
  await p.getByRole("slider", {name:"View zoom"}).fill("1.25");
  expect(await view(p).locator("img").getAttribute("src")).toBe(original);
  await b(p, "Fit").click();
  const dl = p.waitForEvent("download");
  await b(p, "Export image").click();
  expect((await dl).suggestedFilename()).toBe("voxelqc-view.png");
  await b(p, "Interactive").click();
  await expect(view(p)).toContainText("RAS");
  await go(p, "-10 -4 6");
  await expect(view(p)).toContainText(
    "X -10.0 Y -4.0 Z 6.0 mm · Value 255 / 4",
  );
  await go(p, "10 4 -6");
  await expect(view(p)).toContainText("/ -3");
  await b(p, "Side by side").click();
  await expect(p.locator("#feedback")).toContainText("Linked");
  await expect(p.getByLabel("Overlay opacity")).toHaveCount(0);
  await expect(p.getByLabel("Signed overlay")).toBeChecked();
  await go(p, "-10 -4 6");
  await expect(view(p).locator("figure").nth(1)).toContainText(
    "X -10.0 Y -4.0 Z 6.0 mm · Value 4",
  );
  await task(p, "Different grids");
  await expect(b(p, "Interactive")).toHaveAttribute("aria-pressed", "true");
  await b(p, "Mosaic").click();
  await expect(view(p).locator("img")).toHaveCount(2);
  await expect(b(p, "Combined")).toBeDisabled();
  await b(p, "Interactive").click();
  await expect(view(p).locator("figure").nth(1)).toContainText("RAS");
  const independent = await view(p).locator("figure").nth(1).innerText();
  await go(p, "-10 -4 6");
  expect(await view(p).locator("figure").nth(1).innerText()).toBe(independent);
  const canvas = view(p).locator("canvas").first();
  await openViewer(p);
  await p.getByRole("slider", {name:"View zoom"}).fill("1.25");
  await canvas.scrollIntoViewIfNeeded();
  const box = await canvas.boundingBox();
  await p.mouse.move(box.x + box.width * 0.26, box.y + box.height * 0.25);
  const first = view(p).locator("figure").first().locator("figcaption").last();
  const before = await first.textContent();
  const initialPixels = await canvas.screenshot();
  await p.keyboard.down("Shift");
  await p.mouse.down();
  await p.mouse.move(box.x + box.width * 0.34, box.y + box.height * 0.30, {steps:6});
  await p.mouse.up();
  await p.keyboard.up("Shift");
  expect(await canvas.screenshot()).not.toEqual(initialPixels);
  await expect(first).toHaveText(before);
  await p.mouse.wheel(0, 100);
  await expect(first).not.toHaveText(before);
  await b(p, "Fit").click();
  await expect(p.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "100%");
});
test("a FreeSurfer scalar volume opens at its source scanner coordinates", async ({page: p}) => {
  await visit(p);
  await task(p, "FreeSurfer volume");
  await expect(view(p).locator("img")).toHaveCount(1);
  await b(p, "Interactive").click();
  await expect(view(p)).toContainText("RAS");
  await go(p, "-10 -4 6");
  await expect(view(p)).toContainText("X -10.0 Y -4.0 Z 6.0 mm · Value 4");
});
test("exact run survives task fallback, unavailable images and filtered navigation", async ({
  page: p,
}) => {
  await visit(p);
  await task(p, "Motion QC");
  const run = p.getByLabel("Run", { exact: true });
  await run.focus();
  await run.selectOption("02");
  await expect(run).toBeFocused();
  await task(p, "Anatomy");
  await expect(p.locator("#identity")).toHaveText("001 / visit-A");
  await task(p, "Motion QC");
  await expect(p.locator("#identity")).toHaveText("001 / visit-A / 02");
  const session = p.getByLabel("Session", { exact: true });
  await session.focus();
  await session.selectOption("visit-B");
  await expect(session).toBeFocused();
  await task(p, "Saved mosaics");
  await expect(view(p)).toContainText("No image available");
  await b(p, "Previous case").click();
  await expect(view(p).locator("img")).toHaveCount(1);
  await task(p, "Unavailable task");
  await expect(view(p)).toContainText("No assets available");
  await task(p, "Motion QC");
  await p.getByLabel("Find case").fill("020");
  await expect(p.locator("#identity")).toHaveText("020 / 01");
  await expect(b(p, "Next case")).toBeDisabled();
  await p.getByLabel("Find case").fill("missing");
  await expect(view(p)).toContainText("No matching cases");
  await p.getByLabel("Find case").fill("");
  await p.locator("#sort").selectOption("displacement");
  await expect(p.locator(".case").last()).toContainText("020");
  await p.locator("#direction").click();
  await expect(p.locator(".case").last()).toContainText("020");
  await p.locator(".case").first().click();
  const second = await p.locator(".case").nth(1).innerText();
  await b(p, "Next case").press("ArrowRight");
  expect(second).toContain(await p.locator("#identity").textContent());
});
test("Group QC opens the exact run for review, notes, reload and CSV", async ({
  page: p,
}) => {
  await visit(p);
  await task(p, "Motion QC");
  await p.getByRole("link", {name:"Group QC", exact:true}).click();
  await p.locator("#row-select").selectOption("1");
  await p.getByRole("link", {name:"Open case", exact:true}).click();
  await expect(p.locator("#identity")).toHaveText("001 / visit-A / 02");
  await expect(p.getByLabel("Review status")).toHaveValue("");
  await expect(view(p).locator("img")).toHaveCount(1);
  await expect(b(p, "Mosaic")).toHaveCount(0);
  await b(p, "Side by side").click();
  await expect(view(p).locator("img")).toHaveCount(2);
  await b(p, "Flag").click();
  const details = p.locator("#flag-settings details");
  await expect(details).toBeVisible();
  expect(await details.getAttribute("open")).toBeNull();
  await details.locator("summary").click();
  await p.getByLabel("Optional notes").fill("inspect run 02");
  await b(p, "Sort direction").click();
  await expect(p.getByLabel("Optional notes")).toHaveValue("inspect run 02");
  await Promise.all([
    p.waitForResponse(
      (r) => r.url().includes("/api/review") && r.status() === 200,
    ),
    b(p, "Save details").click(),
  ]);
  await p.reload();
  await expect(p.locator("#reviewbar strong")).toHaveText("Flagged");
  await p.getByText("Flag details (optional)", {exact:true}).click();
  await expect(p.getByLabel("Optional notes")).toHaveValue("inspect run 02");
  const csv = await (await p.request.get("/api/export.csv")).text();
  expect(csv).toContain("Motion QC,001,visit-A,02,Flagged,,inspect run 02");
  await expect(b(p, "Clear review")).toHaveCount(0);
  await b(p, "Flag").click();
  await expect(p.locator("#reviewbar strong")).toHaveText("Unreviewed");
  await b(p, "Pass").click();
  await expect(p.locator("#reviewbar strong")).toHaveText("Passed");
  await p.getByText("Previous flag details", {exact:true}).click();
  await expect(p.locator("#flag-settings")).toContainText("inspect run 02");
  await b(p, "Pass").click();
  await expect(p.locator("#reviewbar strong")).toHaveText("Unreviewed");
  await b(p, "Flag").click();
  await expect(p.locator("#reviewbar strong")).toHaveText("Flagged");
  await p.getByText("Flag details (optional)", {exact:true}).click();
  await expect(p.getByLabel("Optional notes")).toHaveValue("inspect run 02");
  await b(p, "Flag").click();
  await expect(p.locator("#reviewbar strong")).toHaveText("Unreviewed");
  await p.getByRole("link", {name:"Back to Group QC", exact:true}).click();
  await expect(p.locator("#row-select")).toHaveValue("1");
  await p.getByRole("link", {name:"Case workspace", exact:true}).click();
  await task(p, "Group figure");
  await expect(view(p).locator("img")).toHaveCount(1);
  await expect(b(p, "Flag")).toHaveCount(0);
});
test("participant and visit tasks match across missing identifiers only when unambiguous", async ({page: p}) => {
  await p.route("**/api/workspace", async route => {
    const model = await (await route.fetch()).json();
    const scans = model.tasks.find(t => t.name === "Motion QC");
    const cases = ["001", "010"].map(subject => {
      const c = scans.cases.find(c => c.key[0] === subject);
      return {...c, key: [subject, "", ""]};
    });
    model.tasks.push({...scans, name: "Participants", cases});
    await route.fulfill({json: model});
  });
  await visit(p);
  await task(p, "Participants");
  await p.locator('#cases button[aria-label="010"]').click();
  await task(p, "Motion QC");
  await expect(p.locator("#identity")).toHaveText("010 / visit-A / 01");
  await task(p, "Participants");
  await p.locator('#cases button[aria-label="001"]').click();
  await task(p, "Motion QC");
  await expect(view(p)).toContainText("No image available for 001");
});
test("out-of-order render cannot replace current case and warm navigation reuses PNG", async ({
  page: p,
}) => {
  await visit(p);
  let release, start;
  const waiting = new Promise((r) => {
      start = r;
    }),
    gate = new Promise((r) => {
      release = r;
    });
  await p.route("**/api/mosaic/**", async (route) => {
    start();
    await gate;
    try {
      await route.continue();
    } catch {}
  });
  await b(p, "Next case").click();
  await waiting;
  await task(p, "Motion QC");
  await expect(view(p).locator("img")).toHaveAttribute("alt", "Carpet plot");
  release();
  await p.unrouteAll({ behavior: "wait" });
  await expect(view(p).locator("img")).toHaveAttribute("alt", "Carpet plot");
  await task(p, "Anatomy");
  const reopen = p.waitForResponse(
    (r) => r.url().includes("/api/mosaic/") && r.status() === 200,
  );
  await p.reload();
  expect((await reopen).headers()["x-voxelqc-cache"]).toBe("hit");
});

async function expectControlsToFit(p) {
  const problems = await p.evaluate(() => {
    const errors = [];
    const width = document.documentElement.clientWidth;
    const nav = document.getElementById("case-toolbar");
    const dock = document.getElementById("case-sidebar");
    const dockBox = dock.getBoundingClientRect();
    function visibleRect(node) {
      const rect = node.getBoundingClientRect();
      return {left:rect.left, right:rect.right, top:Math.max(rect.top, dock.contains(node) ? dockBox.top : 0, 0),
        bottom:Math.min(rect.bottom, dock.contains(node) ? dockBox.bottom : innerHeight, innerHeight)};
    }
    if (document.documentElement.scrollWidth > width) errors.push("Page overflows");
    const controls = Array.from(document.querySelectorAll(
      "button, input, select, textarea, summary, .nav h2, .metadata dt, .metadata dd",
    )).filter((node) => node.checkVisibility() && node.getBoundingClientRect().width);
    for (const [index, node] of controls.entries()) {
      const rect = visibleRect(node);
      const name = node.getAttribute("aria-label") || node.name || node.id || node.textContent;
      if (rect.left < -1 || rect.right > width + 1) errors.push(name + " outside viewport");
      for (const other of controls.slice(index + 1)) {
        const box = visibleRect(other);
        if (Math.min(rect.right, box.right) - Math.max(rect.left, box.left) > 1 &&
            Math.min(rect.bottom, box.bottom) - Math.max(rect.top, box.top) > 1) {
          // Content scrolls beneath the opaque pinned case bar. Its buttons must
          // own hit testing there; overlaps inside a toolbar still fail.
          if (nav.contains(node) !== nav.contains(other) && nav.getBoundingClientRect().top === 0) {
            const x = (Math.max(rect.left, box.left) + Math.min(rect.right, box.right)) / 2;
            const y = (Math.max(rect.top, box.top) + Math.min(rect.bottom, box.bottom)) / 2;
            if (nav.contains(document.elementFromPoint(x, y))) continue;
          }
          if (getComputedStyle(dock).position === "fixed" && dock.contains(node) !== dock.contains(other)) {
            const x = (Math.max(rect.left, box.left) + Math.min(rect.right, box.right)) / 2;
            const y = (Math.max(rect.top, box.top) + Math.min(rect.bottom, box.bottom)) / 2;
            if (dock.contains(document.elementFromPoint(x, y))) continue;
          }
          errors.push(name + " overlaps " + (other.name || other.id || other.textContent));
        }
      }
    }
    return errors;
  });
  expect(problems).toEqual([]);
}

test("workspace reflows while resizing with settings, source details and paired images open", async ({page: p}) => {
  await p.setViewportSize({width: 304, height: 740});
  await visit(p);
  await expect(b(p, "Cases")).toBeVisible();
  const image = await view(p).locator("img").boundingBox();
  expect(image.y + Math.min(image.height, 100)).toBeLessThan(740);
  await b(p, "Cases").click();
  await expectControlsToFit(p);
  await p.locator("#cases .case").first().click();
  await expect(p.locator("#case-sidebar")).toBeHidden();
  await task(p, "Motion QC");
  await b(p, "Side by side").click();
  await expect(view(p).locator("img")).toHaveCount(2);
  await p.locator("#workspace-source summary").click();
  await expect(p.locator("#config-file")).toHaveText(/workspace\.yaml$/);
  await b(p, "Cases").click();
  await p.locator("#asset-info summary").click();
  await expect(p.locator("#asset-info")).toContainText("carpet.png");
  await b(p, "Cases").click();
  await p.getByText(/Choose columns/).click();
  const column = p.locator(".column-choices input").first();
  await column.uncheck();
  await expect(column).toBeFocused();
  await column.check();
  await b(p, "Viewer").click();
  await expect(p.getByRole("heading", {name: "Figure settings"})).toBeInViewport();
  for (const width of [304, 375, 600, 760, 768, 820, 1024, 1440, 375]) {
    await p.setViewportSize({width, height: 800});
    await expect(p.locator("#settings")).toHaveAttribute("aria-expanded", "true");
    await expectControlsToFit(p);
    const [left, right] = await view(p).locator("figure").evaluateAll(
      (frames) => frames.map((frame) => frame.getBoundingClientRect().toJSON()),
    );
    const space = (await view(p).boundingBox()).width;
    if (space < 650) expect(right.top).toBeGreaterThan(left.bottom);
    if (space > 800) expect(right.left).toBeGreaterThan(left.right);
  }
  await p.setViewportSize({width: 844, height: 390});
  await expectControlsToFit(p);
  await p.getByLabel("View zoom").fill("2");
  await expect(p.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "200%");
  await expectControlsToFit(p);
  await b(p, "Reset view").click();
  await expect(view(p).locator("img")).toHaveCount(1);
  await expect(p.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "100%");
  await p.keyboard.press("Escape");
  await expect(b(p, "Viewer")).toBeFocused();
});

test("MRI settings select automatic or manual slices and reset to the configured view", async ({page: p}) => {
  await p.setViewportSize({width: 375, height: 750});
  await visit(p);
  await task(p, "Statistical map");
  await b(p, "Viewer").click();
  const selection = p.getByLabel("Slice selection", {exact: true});
  await expect(selection).toHaveValue("manual");
  await selection.selectOption("auto");
  await p.getByLabel("Axial slice count").fill("3");
  const source = await p.locator("#identity").textContent();
  const response = p.waitForResponse(r => {
    const url = new URL(r.url());
    return url.pathname.includes("/api/mosaic/") && r.ok() &&
      JSON.parse(url.searchParams.get("settings") || "{}").n_slices === "3";
  });
  await b(p, "Apply settings").click();
  const settings = JSON.parse(new URL((await response).url()).searchParams.get("settings"));
  expect(settings).toMatchObject({n_slices: "3", axial_mm: "", coronal_mm: "", sagittal_mm: ""});
  await expect(selection).toHaveValue("auto");
  await selection.selectOption("manual");
  await b(p, "Apply settings").click();
  await expect(p.getByLabel("sagittal positions (mm)")).toBeFocused();
  await b(p, "Interactive").click();
  const axial = b(p, "Move superior");
  await expect(axial).toBeVisible();
  const before = await view(p).locator(".location").textContent();
  await axial.click();
  await expect(view(p).locator(".location")).not.toHaveText(before);
  await expectControlsToFit(p);
  await b(p, "Reset view").click();
  await expect(selection).toHaveValue("manual");
  await expect(p.getByLabel("axial positions (mm)")).toHaveValue("-4 6");
  await expect(b(p, "Mosaic")).toHaveAttribute("aria-pressed", "true");
  await expect(p.locator("#identity")).toHaveText(source);
  await expectControlsToFit(p);
});

test("case navigation keeps the selected MRI mode and available layers", async ({page: p}) => {
  await visit(p);
  await task(p, "Statistical map");
  await b(p, "Interactive").click();
  await b(p, "Side by side").click();
  await expect(p.locator("#feedback")).toContainText("Linked");
  const first = await p.locator("#identity").textContent();
  await b(p, "Next case").click();
  await expect(p.locator("#identity")).not.toHaveText(first);
  await expect(b(p, "Interactive")).toHaveAttribute("aria-pressed", "true");
  await expect(view(p).locator(".location")).toContainText("RAS");
  await expect(view(p).locator("canvas")).toHaveCount(1);
  await expect(b(p, "Side by side")).toHaveCount(0);
  await expect(p.locator("#view-notice")).toHaveText("Signed response is missing for this case. Showing T1 anatomy.");
  await b(p, "Previous case").click();
  await expect(p.locator("#view-notice")).toBeEmpty();
  await expect(b(p, "Side by side")).toHaveAttribute("aria-pressed", "true");
  await expect(view(p).locator(".location").last()).toContainText("RAS");
  await p.getByLabel("Find case").fill("no matches");
  await expect(view(p)).toContainText("No matching cases");
  await p.getByLabel("Find case").fill("");
  await expect(p.locator("#feedback")).toContainText("Linked");
  await b(p, "Reset view").click();
  await expect(b(p, "Mosaic")).toHaveAttribute("aria-pressed", "true");
  await expect(b(p, "Combined")).toHaveAttribute("aria-pressed", "true");
  await expect(view(p).locator("img")).toHaveCount(1);
});

test("case focus, collapsed groups and selection survive navigation and an empty filter", async ({page: p}) => {
  await visit(p);
  const groups = p.locator("#cases details");
  const firstGroup = groups.first();
  await firstGroup.locator("summary").click();
  const lastCase = p.locator("#cases .case").last();
  const identity = await lastCase.getAttribute("aria-label");
  await lastCase.focus();
  await p.keyboard.press("Enter");
  await expect(lastCase).toBeFocused();
  await expect(p.locator("#identity")).toHaveText(identity);
  await expect(firstGroup).not.toHaveAttribute("open", "");
  const search = p.getByLabel("Find case");
  await search.fill("no-such-case");
  await expect(view(p)).toContainText("No matching cases");
  await search.press("Escape");
  await expect(p.locator("#identity")).toHaveText(identity);
  await expect(firstGroup).not.toHaveAttribute("open", "");
});

test("sparse task navigation uses shared metadata and restores each task's sort direction", async ({page: p}) => {
  await visit(p);
  await p.getByRole("button", {name:"002", exact:true}).click();
  await p.getByLabel("Sort by").selectOption("expert_rating");
  await task(p, "Statistical map");
  await p.getByLabel("Sort by").selectOption("site");
  await b(p, "Sort direction").click();
  await expect(view(p)).toContainText("No image available");
  await expect(b(p, "Previous case")).toBeDisabled();
  await expect(b(p, "Next case")).toBeEnabled();
  await task(p, "Anatomy");
  await expect(p.getByLabel("Sort by")).toHaveValue("expert_rating");
  await expect(b(p, "Sort direction")).toHaveText("↑ Asc");
  await task(p, "Statistical map");
  await expect(p.getByLabel("Sort by")).toHaveValue("site");
  await expect(b(p, "Sort direction")).toHaveText("↓ Desc");
});

test("linked slice controls, coordinates and display changes preserve the inspected point", async ({page: p}) => {
  await visit(p);
  await task(p, "Statistical map");
  await b(p, "Interactive").click();
  await b(p, "Side by side").click();
  await expect(p.locator("#feedback")).toContainText("Linked");
  await go(p, "0 2.4 4.3");
  const frames = view(p).locator("figure");
  for (const coords of ["0 2 ", " 2 3", "1  3", "outside 4 3", "1000 0 0"]) {
    await go(p, coords);
    await expect(coordinate(p, "X")).toHaveAttribute("aria-invalid", "true");
    await expect(p.locator("#slice-positions").getByRole("alert")).toBeVisible();
    await expect(frames.last().locator(".location")).toContainText("X 0.0 Y 2.4 Z 4.3");
  }
  const right = b(p, "Move right");
  await right.click();
  await expect(right).toBeFocused();
  for (const frame of await frames.all())
    await expect(frame.locator(".location")).toContainText("X 2.0 Y 2.4 Z 4.3");
  await b(p, "Combined").click();
  await expect(view(p).locator(".location")).toContainText("X 2.0 Y 2.4 Z 4.3");
  await b(p, "Apply settings").click();
  await expect(view(p).locator(".location")).toContainText("X 2.0 Y 2.4 Z 4.3");
  await b(p, "Reset view").click();
  await b(p, "Interactive").click();
  await expect(view(p).locator(".location")).toContainText("X 0.0 Y 0.0 Z 0.0");
});

test("signed and unsigned overlay controls preserve their applied settings across views", async ({page: p}) => {
  await visit(p);
  await task(p, "Statistical map");
  await isolateOverlay(p);
  await b(p, "Viewer").click();
  const overlay = view(p).getByRole("img", {name:"Signed response"});
  await expect(overlay).toBeVisible();
  const original = await overlay.getAttribute("src");
  const signed = p.getByLabel("Signed overlay", {exact:true});
  await expect(signed).toBeChecked();
  await signed.uncheck();
  await p.locator('#controls [name="vmin"]').fill("-1");
  await p.locator('#controls [name="vmax"]').fill("1");
  await b(p, "Apply settings").click();
  await expect(overlay).not.toHaveAttribute("src", original);
  await expect(overlay).toBeVisible();
  await b(p, "Combined").click();
  await expect(signed).not.toBeChecked();
  await expect(view(p).getByRole("img", {name:"Combined"})).toBeVisible();
  await b(p, "Interactive").click();
  await expect(view(p).locator(".location")).toContainText("RAS");
  await isolateOverlay(p);
  await expect(view(p).locator(".location")).toContainText("RAS");
  await expect(p.locator('#controls [name="vmax"]')).toHaveValue("1");
});

test("rejected mosaic drafts keep the current image and never enter another view", async ({page: p}) => {
  await visit(p);
  await task(p, "Statistical map");
  const img = view(p).getByRole("img", {name:"Combined"});
  await expect(img).toBeVisible();
  const original = await img.getAttribute("src");
  await b(p, "Viewer").click();
  const axial = p.locator('[name="axial_mm"]');
  for (const value of ["oops", "99999"]) {
    await axial.fill(value);
    await b(p, "Apply settings").click();
    await expect(p.locator("#settings-error")).toBeVisible();
    await expect(axial).toHaveAttribute("aria-invalid", "true");
    await expect(axial).toBeFocused();
    await expect(img).toHaveAttribute("src", original);
  }
  await b(p, "Interactive").click();
  await expect(view(p).locator(".location")).toContainText("RAS");
  await b(p, "Mosaic").click();
  await expect(axial).toHaveValue("-4 6");
  await axial.fill("0 2");
  await b(p, "Apply settings").click();
  await expect(img).not.toHaveAttribute("src", original);
  await expect(img).toBeVisible();
  await expect(p.locator("#settings-error")).toBeEmpty();
});

test("copy reports the applied settings of the active display", async ({page: p}) => {
  await p.addInitScript(() => {
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText: async text => { window.copiedView = JSON.parse(text); } },
    });
  });
  async function copy() {
    await p.evaluate(() => { window.copiedView = null; });
    await b(p, "Copy view settings").click();
    await p.waitForFunction(() => Boolean(window.copiedView));
    return p.evaluate(() => window.copiedView);
  }
  await visit(p);
  await task(p, "Statistical map");
  await isolateOverlay(p);
  let settings = await copy();
  expect(settings).toMatchObject({display:"overlay", signed_overlay:true, signed_max:4, signed_threshold:0.2});
  expect(settings).not.toHaveProperty("overlay_alpha");
  await b(p, "Viewer").click();
  const img = view(p).getByRole("img", {name:"Signed response"});
  const original = await img.getAttribute("src");
  const signed = p.getByLabel("Signed overlay", {exact:true});
  await signed.uncheck();
  await p.locator('#controls [name="vmin"]').fill("2");
  await p.locator('#controls [name="vmax"]').fill("12");
  await b(p, "Apply settings").click();
  await expect(img).not.toHaveAttribute("src", original);
  settings = await copy();
  expect(settings).toMatchObject({display:"overlay", vmin:2, vmax:12});
  expect(settings).not.toHaveProperty("signed_max");
  await b(p, "Combined").click();
  await signed.check();
  await b(p, "Apply settings").click();
  settings = await copy();
  expect(settings).toMatchObject({display:"combined", signed_overlay:true, signed_threshold:0.2, signed_max:4,
    axial_mm:[-4, 6], mask:true});
  expect(settings).not.toHaveProperty("vmin");
  expect(settings).not.toHaveProperty("vmax");
  await b(p, "Interactive").click();
  await b(p, "Side by side").click();
  settings = await copy();
  expect(settings).toMatchObject({mode:"interactive", display:"side_by_side", mask:false,
    signed_overlay:true, signed_threshold:0.2, signed_max:4});
  for (const key of ["vmin", "vmax", "overlay_alpha", "axial_mm", "dpi"]) expect(settings).not.toHaveProperty(key);
  await expect(p.locator("#feedback")).toContainText("Linked");
  await task(p, "Different grids");
  await b(p, "Mosaic").click();
  await b(p, "Underlay").click();
  expect((await copy()).mask).toBe(true);
  await expect(p.getByLabel("Use mask")).toBeChecked();
  await isolateOverlay(p);
  expect((await copy()).mask).toBe(false);
  await expect(p.getByLabel("Use mask")).toHaveCount(0);
  await b(p, "Side by side").click();
  expect((await copy()).mask).toBe(true);
});

test("case arrow shortcuts stay out of settings controls and search fields", async ({page: p}) => {
  await visit(p);
  const original = await p.locator("#identity").textContent();
  for (const width of [560, 1024]) {
    await p.setViewportSize({width, height:650});
    await b(p, "Viewer").focus();
    await p.keyboard.press("Enter");
    await expect(b(p, "Viewer")).toBeFocused();
    await p.keyboard.press("ArrowRight");
    await expect(p.locator("#identity")).toHaveText(original);
    await expect(b(p, "Viewer")).toBeFocused();
    await p.keyboard.press("Escape");
    await expect(b(p, "Viewer")).toBeFocused();
  }
  await b(p, "Cases").click();
  const query = p.getByLabel("Find case");
  await query.fill("00");
  await query.press("Escape");
  await expect(query).toHaveValue("");
  await expect(query).toBeFocused();
  await expect(p.locator("#case-tools")).toBeVisible();
  await b(p, "Viewer").click();
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await p.route("**/api/geometry/*", async route => { await gate; await route.continue(); });
  const resetStarted = p.waitForRequest(req => req.url().includes("/api/geometry/"));
  await b(p, "Reset view").click();
  await resetStarted;
  await p.keyboard.press("Escape");
  await expect(b(p, "Viewer")).toBeFocused();
  release();
  await p.unrouteAll({behavior:"wait"});
  await expect(view(p).locator("img")).toBeVisible();
  await expect(p.locator("#controls")).toBeHidden();
  for (const mode of ["Interactive", "Mosaic"]) {
    await b(p, mode).focus();
    await p.keyboard.press("Enter");
    await expect(b(p, mode)).toBeFocused();
    await p.keyboard.press("ArrowRight");
    await expect(p.locator("#identity")).toHaveText(original);
  }
  await p.locator("body").click({position:{x:2,y:2}});
  await expect(p.locator("#case-toolbar")).toBeFocused();
  await p.keyboard.press("ArrowRight");
  await expect(p.locator("#identity")).not.toHaveText(original);
  await b(p, "Previous case").press("ArrowLeft");
  await expect(p.locator("#identity")).toHaveText(original);
});

test("a review completed after navigation updates the original row and task counts", async ({page: p}) => {
  await visit(p);
  const original = await p.locator(".case.active").getAttribute("aria-label");
  const passed = p.locator(".count").filter({hasText:"Passed"}).locator("strong");
  const before = Number(await passed.textContent());
  let release;
  const gate = new Promise(resolve => { release = resolve; });
  await p.route("**/api/review/*", async route => {
    await gate;
    await route.fulfill({json:{status:"Passed", reason:"", notes:""}});
  });
  const started = p.waitForRequest(req => req.url().includes("/api/review/"));
  await b(p, "Pass").click();
  await started;
  await b(p, "Next case").click();
  const destination = await p.locator("#identity").textContent();
  await b(p, "Viewer").click();
  release();
  await expect(b(p, "Viewer")).toBeFocused();
  await b(p, "Cases").click();
  await expect(b(p, original)).toHaveAttribute("aria-description", "Passed");
  await expect(b(p, original).locator(".dot")).toHaveText("✓");
  await expect(passed).toHaveText(String(before + 1));
  await expect(p.locator("#identity")).toHaveText(destination);
  await expect(b(p, "Cases")).toBeFocused();
});

test("metadata and source disclosures survive a temporarily empty case list", async ({page: p}) => {
  await visit(p);
  const metadata = p.locator("#metadata > details");
  const sources = p.locator("#asset-info > details");
  await metadata.locator(":scope > summary").click();
  await sources.locator("summary").click();
  const query = p.getByLabel("Find case");
  await query.fill("no match");
  await expect(metadata).toHaveCount(0);
  await query.press("Escape");
  await expect(metadata).toBeVisible();
  await expect(metadata).not.toHaveAttribute("open", "");
  await expect(sources).toHaveAttribute("open", "");
});

test("a failed review identifies its original case and retries that case after navigation", async ({page: p}) => {
  await visit(p);
  const original = await p.locator(".case.active").getAttribute("aria-label");
  const writes = [];
  await p.route("**/api/review/*", async route => {
    writes.push([route.request().url(), route.request().postDataJSON()]);
    await route.fulfill(writes.length === 1 ? {status:500, json:{error:"Save failed"}} :
      {json:{status:"Passed", reason:"", notes:""}});
  });
  await b(p, "Pass").click();
  const failure = p.locator("#review-errors");
  await expect(failure).toContainText("Could not save Passed for " + original + " (Anatomy)");
  await b(p, "Next case").click();
  await task(p, "Motion QC");
  await expect(failure).toBeInViewport();
  await b(p, "Retry save").click();
  await expect(failure).toBeEmpty();
  expect(writes).toHaveLength(2);
  expect(writes[1]).toEqual(writes[0]);
});

test("wheel and canvas keys move one slice without rounding the other axes", async ({page: p}) => {
  await visit(p);
  await task(p, "Statistical map");
  await b(p, "Interactive").click();
  await b(p, "Side by side").click();
  await expect(p.locator("#feedback")).toContainText("Linked");
  const start = [0.3, 2.4, 4.3];
  await go(p, start.join(" "));
  const canvas = view(p).locator("canvas").first();
  const location = view(p).locator(".location");
  await canvas.scrollIntoViewIfNeeded();
  const box = await canvas.boundingBox();
  await p.mouse.move(box.x + box.width * 0.26, box.y + box.height * 0.25);
  await p.mouse.wheel(0, 90);
  const coords = async () => (await location.first().textContent()).match(/[XYZ] (-?[\d.]+)/g).map(s => Number(s.slice(2)));
  await expect.poll(coords).not.toEqual(start);
  const moved = await coords();
  expect(moved.filter((value, axis) => value !== start[axis])).toHaveLength(1);
  const axes = ["X", "Y", "Z"];
  for (const [axis, value] of moved.entries())
    await expect(location.last()).toContainText(axes[axis] + " " + value.toFixed(1));
  await canvas.press("l");
  await expect.poll(coords).not.toEqual(moved);
  expect((await coords()).slice(1)).toEqual(moved.slice(1));
});

test("interactive views keep wheel, crosshair, and pan gestures separate after zoom", async ({page: p}) => {
  await visit(p);
  await task(p, "Statistical map");
  await b(p, "Interactive").click();
  await b(p, "Side by side").click();
  await expect(p.locator("#feedback")).toContainText("Linked");
  await go(p, "0.3 2.4 4.3");
  const zoom = p.getByRole("slider", {name:"View zoom"});
  await zoom.fill("1.5");
  const canvas = view(p).locator("canvas").first();
  const locations = view(p).locator(".location");
  const coords = async () => (await locations.first().textContent()).match(/RAS · (.*?) mm/)[1];
  await canvas.scrollIntoViewIfNeeded();
  const box = await canvas.boundingBox();
  const x = box.x + box.width * 0.26, y = box.y + box.height * 0.25;
  const start = await coords();
  await p.mouse.move(x, y);
  await p.mouse.wheel(0, 90);
  await expect.poll(coords).not.toBe(start);
  await expect(zoom).toHaveValue("1.5");

  const afterWheel = await coords();
  await p.mouse.down();
  await expect.poll(coords).not.toBe(afterWheel);
  const afterClick = await coords();
  await p.mouse.move(x + 24, y + 12, {steps:4});
  await p.mouse.up();
  await expect.poll(coords).not.toBe(afterClick);
  const landmark = await coords();
  await expect(locations.last()).toContainText(landmark);

  const beforePan = await canvas.screenshot();
  await p.keyboard.down("Shift");
  await p.mouse.down();
  await p.mouse.move(x + 37, y + 26, {steps:4});
  await p.mouse.up();
  await p.keyboard.up("Shift");
  expect(await coords()).toBe(landmark);
  expect(await canvas.screenshot()).not.toEqual(beforePan);
  await expect(zoom).toHaveValue("1.5");
});

test("double-clicking cannot reset an explicitly applied intensity window", async ({page: p}) => {
  await visit(p);
  await b(p, "Interactive").click();
  await expect(view(p).locator(".location")).toContainText("RAS");
  await b(p, "Viewer").click();
  await p.locator('#controls [name="underlay_vmin"]').fill("0");
  await p.locator('#controls [name="underlay_vmax"]').fill("1");
  await b(p, "Apply settings").click();
  await expect(b(p, "Copy view settings")).toBeVisible();
  const canvas = view(p).locator("canvas");
  async function landmark() {
    await go(p, "0 2 4");
    await expect(view(p).locator(".location")).toContainText("Y 2.0 Z 4.0");
  }
  await landmark();
  const before = await canvas.screenshot();
  await canvas.dblclick({position:{x:85,y:65}});
  await landmark();
  await expect(p.locator('#controls [name="underlay_vmax"]')).toHaveValue("1");
  expect(await canvas.screenshot()).toEqual(before);
});

test("drag pans a magnified mosaic and Fit restores its origin", async ({page: p}) => {
  await visit(p);
  await openViewer(p);
  const slider = p.getByRole("slider", {name:"View zoom"});
  await slider.press("End");
  const scroll = view(p).locator(".image-scroll");
  await scroll.scrollIntoViewIfNeeded();
  const box = await scroll.boundingBox();
  const x = box.x + box.width / 2, y = box.y + box.height / 2;
  await p.mouse.move(x, y);
  await p.mouse.down();
  await p.mouse.move(x - 90, y - 40, {steps:5});
  await p.mouse.up();
  const offsets = () => scroll.evaluate(n => [n.scrollLeft, n.scrollTop]);
  await expect.poll(offsets).toEqual([90, 40]);
  await b(p, "Fit").click();
  await expect.poll(offsets).toEqual([0, 0]);
});

test("a magnified touch drag pans the volume without moving its linked landmark", async ({page: p}) => {
  await p.setViewportSize({width:430, height:932});
  const session = await p.context().newCDPSession(p);
  await session.send("Emulation.setTouchEmulationEnabled", {enabled:true});
  await visit(p);
  await task(p, "Statistical map");
  await b(p, "Interactive").click();
  await b(p, "Side by side").click();
  await expect(p.locator("#feedback")).toContainText("Linked");
  await go(p, "0.3 2.4 4.3");
  await openViewer(p);
  await p.getByRole("slider", {name:"View zoom"}).fill("1.5");
  const canvases = view(p).locator("canvas");
  const first = canvases.first();
  await first.scrollIntoViewIfNeeded();
  const before = await first.screenshot();
  const box = await first.boundingBox();
  const x = box.x + box.width * 0.24, y = box.y + box.height * 0.25;
  const touch = (type, points) => session.send("Input.dispatchTouchEvent", {type, touchPoints:points});
  await touch("touchStart", [{x,y}]);
  await touch("touchMove", [{x:x+30,y:y+12}]);
  await touch("touchEnd", []);
  const locations = view(p).locator(".location");
  for (const location of await locations.all()) await expect(location).toContainText("X 0.3 Y 2.4 Z 4.3");
  expect(await first.screenshot()).not.toEqual(before);
  await touch("touchStart", [{x,y}]);
  await touch("touchEnd", []);
  await expect(locations.first()).not.toContainText("X 0.3 Y 2.4 Z 4.3");
  await session.detach();
});

test("a zoomed scan keeps focus, scroll and framing until its replacement finishes loading", async ({page: p}) => {
  await p.setViewportSize({width:390, height:680});
  await visit(p);
  await b(p, "Viewer").click();
  await p.getByLabel("View zoom").press("End");
  const surface = view(p).getByRole("region");
  await surface.evaluate(s => {
    scrollBy(0, s.getBoundingClientRect().top - 80);
    s.scrollTo(90, 45);
  });
  const box = await surface.boundingBox();
  await p.mouse.click(box.x + 60, box.y + 80);
  await expect(surface).toBeFocused();
  const pageY = () => p.evaluate(() => scrollY);
  const initialY = await pageY();
  const top = async () => (await surface.boundingBox()).y;
  const initialTop = await top();
  expect(initialY).toBeGreaterThan(100);
  const offsets = () => surface.evaluate(s => [s.scrollLeft / (s.scrollWidth - s.clientWidth),
    s.scrollTop / (s.scrollHeight - s.clientHeight)]);
  const initialOffsets = await offsets();
  let releaseGeometry, releaseImage;
  const geometryGate = new Promise(resolve => { releaseGeometry = resolve; });
  const imageGate = new Promise(resolve => { releaseImage = resolve; });
  await p.route("**/api/geometry/*", async route => { await geometryGate; await route.continue(); });
  await p.route("**/api/mosaic/**", async route => { await imageGate; await route.continue(); });
  const readGeometry = p.waitForRequest(req => req.url().includes("/api/geometry/"));
  const readImage = p.waitForRequest(req => req.url().includes("/api/mosaic/"));
  const next = b(p, "Next case");
  await next.evaluate(button => button.focus({preventScroll:true}));
  await p.keyboard.press("ArrowRight");
  await readGeometry;
  await expect(p.locator("#position")).toHaveText(/^2 of /);
  expect(await pageY()).toBe(initialY);
  await expect(view(p).locator("img")).toHaveCount(0);
  releaseGeometry();
  await readImage;
  expect(await pageY()).toBe(initialY);
  releaseImage();
  await expect(surface.locator("img")).toBeVisible();
  expect(Math.abs(await top() - initialTop)).toBeLessThan(2);
  expect(Math.abs(await pageY() - initialY)).toBeLessThan(2);
  await expect(surface.locator("img")).toHaveAttribute("style", /width: (?:min\()?400%/);
  await expect.poll(async () => Math.max(...(await offsets()).map(
    (offset, axis) => Math.abs(offset - initialOffsets[axis])))).toBeLessThan(0.005);
  await expect(next).toBeInViewport();
  // A locator click first scrolls the document. Click where the pinned control
  // already appears, just as a reader inspecting the image would.
  const nextBox = await next.boundingBox();
  await p.mouse.click(nextBox.x + nextBox.width / 2, nextBox.y + nextBox.height / 2);
  await expect(p.locator("#position")).toHaveText(/^3 of /);
  await expect(view(p).locator("img")).toBeVisible();
  expect(Math.abs(await top() - initialTop)).toBeLessThan(2);
});

test("reselecting an active case or MRI mode keeps the current scan and landmark", async ({page: p}) => {
  await visit(p);
  await b(p, "Interactive").click();
  await go(p, "0.3 2.4 4.3");
  await openViewer(p);
  await p.getByRole("slider", {name:"View zoom"}).fill("1.25");
  const canvas = view(p).locator("canvas");
  const original = await canvas.elementHandle();
  await b(p, "Cases").click();
  for (const control of [b(p, "Interactive"), p.locator(".case.active")]) {
    await control.click();
    expect(await canvas.evaluate((n, previous) => n === previous, original)).toBe(true);
    await expect(view(p).locator(".location")).toContainText("X 0.3 Y 2.4 Z 4.3");
  }
  const box = await canvas.boundingBox();
  for (const [x, y] of [[0.25, 0.25], [0.72, 0.67], [0.98, 0.98]]) {
    await b(p, "Interactive").focus();
    await canvas.click({position:{x:box.width*x, y:box.height*y}});
    await expect(canvas).toBeFocused();
  }
  await b(p, "Next case").press("ArrowRight");
  await expect(p.locator("#position")).toHaveText(/^2 of /);
  await expect(canvas).toBeVisible();
  await openViewer(p);
  await expect(p.getByRole("slider", {name:"View zoom"})).toHaveAttribute("aria-valuetext", "125%");
  await expect(view(p).locator(".location")).toContainText("Value");
  await expect(view(p).locator(".location")).not.toContainText("X 0.3 Y 2.4 Z 4.3");
});

test("native interactive camera layout survives a round trip through another subject", async ({page: p}) => {
  await visit(p);
  await b(p, "Interactive").click();
  await expect(b(p, "Export image")).toBeVisible();
  const canvas = view(p).locator("canvas");
  await canvas.click({position:{x:90,y:65}});
  const orthogonal = await canvas.screenshot();
  await canvas.press("v");
  const changed = await canvas.screenshot();
  expect(changed).not.toEqual(orthogonal);
  await b(p, "Next case").press("ArrowRight");
  await expect(p.locator("#position")).toHaveText(/^2 of /);
  await expect(canvas).toBeVisible();
  await b(p, "Previous case").press("ArrowLeft");
  await expect(p.locator("#position")).toHaveText(/^1 of /);
  await expect(canvas).toBeVisible();
  expect(await canvas.screenshot()).toEqual(changed);
});
