const { test, expect } = require("@playwright/test");
const { openViewer, setCoordinates } = require("./viewer-controls.cjs");

const button = (page, name) => page.getByRole("button", { name, exact: true });
const panes = page => page.locator("#scan-panes > .image-frame");
const gridTask = "Large interactive grid";

async function expectLivePage(page, range) {
  await expect(page.getByText(`Images ${range} of 18`, { exact: true })).toBeVisible();
  await expect(panes(page)).toHaveCount(6);
  await expect.poll(() => panes(page).locator(".location").evaluateAll(locations =>
    locations.filter(location => /^RAS ·/.test(location.textContent)).length,
  )).toBe(6);
  const canvases = panes(page).locator("canvas");
  await expect(canvases).toHaveCount(6);
  expect(await canvases.evaluateAll(nodes => nodes.map(canvas =>
    canvas.getContext("webgl2")?.isContextLost(),
  ))).toEqual(Array(6).fill(false));
}

function contextWarnings(page) {
  const warnings = [];
  page.on("console", message => {
    if (/too many active webgl contexts|oldest context will be lost/i.test(message.text()))
      warnings.push(message.text());
  });
  return warnings;
}

// WebKit can count explicitly lost contexts until garbage collection. Measure
// the same five pages of six in a blank tab, with no application code.
async function disposalBaseline(page) {
  const blank = await page.context().newPage();
  const warnings = contextWarnings(blank);
  try {
    await blank.evaluate(() => {
      for (let i = 0; i < 5; i++) {
        const batch = Array.from({length: 6}, () => document.createElement("canvas").getContext("webgl2"));
        for (const gl of batch) {
          gl.getExtension("WEBGL_lose_context").loseContext();
          if (!gl.isContextLost()) throw new Error("Control context did not retire");
        }
      }
    });
    return warnings;
  } finally {
    await blank.close();
  }
}

test("18 checked images page through healthy Interactive canvases and all remain in Mosaic", async ({ page, browserName }) => {
  test.setTimeout(75_000);
  const warnings = contextWarnings(page);
  async function leavePage(control) {
    const outgoing = await panes(page).locator("canvas").elementHandles();
    expect(outgoing).toHaveLength(6);
    await control.click();
    for (const canvas of outgoing) {
      expect(await canvas.evaluate(node => !node.isConnected && node.getContext("webgl2")?.isContextLost())).toBe(true);
      await canvas.dispose();
    }
  }

  await page.goto("/");
  await page.evaluate(() => {
    window.liveLosses = [];
    document.addEventListener("webglcontextlost", event => {
      if (event.target.isConnected) window.liveLosses.push(event.target.getAttribute("aria-label"));
    }, true);
  });
  await page.locator("#task").selectOption(gridTask);
  const previous = button(page, "Previous images"), next = button(page, "Next images");
  await expectLivePage(page, "1–6");
  await expect(previous).toBeDisabled();
  await expect(button(page, "Inspect Map 01")).toBeVisible();
  await expect(button(page, "Inspect Map 06")).toBeVisible();
  await leavePage(next);
  await expectLivePage(page, "7–12");
  await expect(button(page, "Inspect Map 07")).toBeVisible();
  await expect(button(page, "Inspect Map 12")).toBeVisible();
  await leavePage(next);
  await expectLivePage(page, "13–18");
  await expect(button(page, "Inspect Map 13")).toBeVisible();
  await expect(button(page, "Inspect Map 18")).toBeVisible();
  await expect(next).toBeDisabled();

  await page.setViewportSize({ width: 390, height: 844 });
  await expectLivePage(page, "13–18");
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await leavePage(previous);
  await expectLivePage(page, "7–12");
  await leavePage(previous);
  await expectLivePage(page, "1–6");
  await expect(previous).toBeDisabled();

  await leavePage(button(page, "Mosaic"));
  await expect(next).toBeHidden();
  const mosaics = panes(page).locator("img");
  await expect(mosaics).toHaveCount(18);
  await expect.poll(() => mosaics.evaluateAll(images =>
    images.filter(image => image.complete && image.naturalWidth > 0).length,
  )).toBe(18);
  expect(await page.evaluate(() => window.liveLosses)).toEqual([]);
  if (browserName === "webkit" && warnings.length) {
    const baseline = await disposalBaseline(page);
    console.info("WebGL warnings", {viewer: warnings.length, blank: baseline.length, message: warnings[0]});
    // Collection can reduce the count. Any extra or different warning fails.
    expect(warnings).toEqual(baseline.slice(0, warnings.length));
  } else {
    expect(warnings).toEqual([]);
  }
});

test("the grid pager stays under the pointer when the required image finishes loading", async ({ page, request }) => {
  const { tasks } = await (await request.get("/api/workspace")).json();
  const { id } = tasks.find(task => task.name === gridTask).cases[0];
  const started = Promise.withResolvers(), release = Promise.withResolvers();
  await page.route("**/api/assets/*/layer01.nii.gz", async route => {
    started.resolve();
    await release.promise;
    await route.continue();
  });
  await page.goto(`/?case=${id}`);
  await started.promise;
  const next = button(page, "Next images");
  const notice = page.locator("#review-readiness");
  await expect(notice).toBeVisible();
  await next.hover();
  const top = (await next.boundingBox()).y;
  await page.mouse.down();
  release.resolve();
  await expect(button(page, "Pass")).toBeEnabled();
  await expect(notice).toBeHidden();
  expect.soft((await next.boundingBox()).y).toBe(top);
  await page.mouse.up();
  await expectLivePage(page, "7–12");
});

test("a lost WebGL context can be retried without replacing the other grid panes", async ({ page }) => {
  await page.goto("/");
  await page.locator("#task").selectOption(gridTask);
  await expectLivePage(page, "1–6");
  const lostPane = panes(page).first();
  const lostCanvas = lostPane.locator("canvas");
  const location = lostPane.locator(".location");
  const otherCanvas = await panes(page).nth(1).locator("canvas").elementHandle();
  await button(page, "Inspect Map 01").click();
  await setCoordinates(page, [5, 6, 7]);
  await expect(location).toContainText(/X 5\.0\s+Y 6\.0\s+Z 7\.0/);
  const positioned = await location.textContent();
  const releasedCanvas = await lostCanvas.elementHandle();
  await lostCanvas.focus();
  await releasedCanvas.evaluate(canvas => {
    canvas.getContext("webgl2").getExtension("WEBGL_lose_context").loseContext();
  });

  const retry = button(page, "Retry Map 01");
  await expect(retry).toBeFocused();
  await expect(lostPane).toContainText("The browser released this interactive image.");
  await expect(panes(page).locator("canvas")).toHaveCount(5);
  await retry.click();
  await expectLivePage(page, "1–6");
  await expect(lostCanvas).toBeFocused();
  await expect(location).toHaveText(positioned);
  expect(await releasedCanvas.evaluate(canvas => canvas.isConnected)).toBe(false);
  expect(await otherCanvas.evaluate(canvas => canvas.isConnected)).toBe(true);
  await expect(button(page, "Export image")).toHaveCount(1);
});

test("a flagged Interactive grid reopens its later page, active series, frame, and landmark", async ({ page, request }) => {
  test.setTimeout(75_000);
  const { tasks, reviews } = await (await request.get("/api/workspace")).json();
  const { id } = tasks.find(task => task.name === gridTask).cases[0];
  const review = `/api/review/${id}`;
  const emptyReview = { status: "Unreviewed", reason: "", notes: "", evidence: null };
  const motion = button(page, "Inspect Motion series");
  const motionPane = panes(page).filter({ has: motion });
  const location = motionPane.locator(".location");
  const controls = page.getByRole("group", { name: "Motion series frames", exact: true });
  const frame = controls.getByRole("spinbutton");
  const zoom = page.getByRole("slider", { name: "View zoom" });
  const next = button(page, "Next images"), previous = button(page, "Previous images");

  try {
    expect((await request.put(review, { data: emptyReview })).ok()).toBe(true);
    await page.goto(`/?case=${id}`);
    await next.click();
    await next.click();
    await expectLivePage(page, "13–18");
    await motion.click();
    await openViewer(page);
    await zoom.fill("1.5");
    await setCoordinates(page, [5, 6, 7]);
    await controls.getByRole("button", { name: "Next frame", exact: true }).click();
    await expect(frame).toHaveValue("2");
    await expect(location).toContainText(/X 5\.0\s+Y 6\.0\s+Z 7\.0/);
    const positioned = await location.textContent();

    await previous.click();
    await expectLivePage(page, "7–12");
    await next.click();
    await expectLivePage(page, "13–18");
    await motion.click();
    await expect(frame).toHaveValue("2");
    await expect(location).toHaveText(positioned);

    const saved = page.waitForResponse(response =>
      response.url().endsWith(review) && response.request().method() === "PUT",
    );
    await button(page, "Flag").click();
    const saveResponse = await saved;
    expect(saveResponse.ok()).toBe(true);
    const { evidence } = await saveResponse.json();
    expect(evidence).toMatchObject({
      grid_page: 2, display: "grid", zoom: 1.5,
      frames: { layer15: 2 }, layers: { selected: "layer15" },
    });

    await page.reload();
    const open = button(page, "Open saved view");
    if (!await open.isVisible()) await page.getByText("Flag details (optional)", { exact: true }).click();
    await open.click();
    await expect(page.getByText("Saved view opened.", { exact: true })).toBeVisible();
    await expectLivePage(page, "13–18");
    await expect(motion).toHaveAttribute("aria-pressed", "true");
    await expect(frame).toHaveValue("2");
    await expect(location).toHaveText(positioned);
    await openViewer(page);
    await expect(zoom).toHaveValue("1.5");
  } finally {
    await request.put(review, { data: { ...emptyReview, ...reviews[id] } });
  }
});
