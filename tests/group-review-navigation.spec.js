const {test, expect} = require("@playwright/test");

const groupURL = "/group?task=Group+QC";
const button = (page, name) => page.getByRole("button", {name, exact:true});

const reviewCase = test.extend({
  reviewURL: async ({page, request}, use) => {
    const workspace = await (await request.get("/api/workspace")).json();
    const id = workspace.tasks.find(task => task.name === "Motion QC").cases[0].id;
    const reviewURL = "/api/review/" + id;
    const empty = {status:"Unreviewed", reason:"", notes:""};
    await request.put(reviewURL, {data:empty});
    try {
      await page.goto("/?" + new URLSearchParams({case:id, from_group:groupURL}));
      await expect(page.locator("#reviewbar strong")).toHaveText("Unreviewed");
      await use(reviewURL);
    } finally {
      await request.put(reviewURL, {data:workspace.reviews[id] || empty});
    }
  },
});

reviewCase("return to Group QC waits for both the active save and the change queued while waiting", async ({page, request, reviewURL}) => {
  const pass = Promise.withResolvers(), flag = Promise.withResolvers();
  await page.route("**" + reviewURL, route => {
    const next = route.request().postDataJSON().status;
    (next === "Passed" ? pass : flag).resolve(route);
  });
  const back = page.getByRole("link", {name:"Back to Group QC"});
  const status = page.locator("#group-navigation-status");

  await button(page, "Pass").click();
  const active = await pass.promise;
  await back.click();
  await expect(status).toHaveText("Saving reviews before opening Group QC…");
  await button(page, "Flag").click();
  await back.click();
  await expect(page.locator("#reviewbar strong")).toHaveText("Unreviewed");

  await active.continue();
  const latest = await flag.promise;
  await expect(back).toHaveAttribute("aria-busy", "true");
  await expect(page.locator("#reviewbar strong")).toHaveText("Passed");
  expect(latest.request().postDataJSON().expected.status).toBe("Passed");
  await latest.continue();

  await expect(page).toHaveURL(/\/group\?/);
  await expect(page.locator("#chart-title")).toBeVisible();
  const id = reviewURL.split("/").at(-1);
  expect((await (await request.get("/api/workspace")).json()).reviews[id].status).toBe("Flagged");
});

reviewCase("a failed pending review keeps the case open and offers a retry before returning", async ({page, request, reviewURL}) => {
  const failed = Promise.withResolvers();
  await page.route("**" + reviewURL, route => failed.resolve(route), {times:1});
  const back = page.getByRole("link", {name:"Back to Group QC"});
  await button(page, "Flag").click();
  const active = await failed.promise;
  await back.click();
  await active.fulfill({status:503, json:{error:"Database unavailable"}});

  const retry = button(page, "Retry save");
  await expect(page.locator("#group-navigation-status")).toHaveText("Resolve unsaved reviews before opening Group QC.");
  await expect(page.locator("#review-errors")).toContainText("Database unavailable");
  await expect(retry).toBeFocused();
  await back.click();
  await expect(retry).toBeFocused();
  await retry.press("Enter");
  await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
  await expect(page.locator("#group-navigation-status")).toBeEmpty();

  await back.click();
  await expect(page).toHaveURL(/\/group\?/);
  const id = reviewURL.split("/").at(-1);
  expect((await (await request.get("/api/workspace")).json()).reviews[id].status).toBe("Flagged");
});

reviewCase("closing the tab warns about an unsaved review and allows the reviewer to stay", async ({page, reviewURL}) => {
  const failed = Promise.withResolvers();
  await page.route("**" + reviewURL, route => failed.resolve(route), {times:1});
  await button(page, "Flag").click();
  const active = await failed.promise;
  await active.fulfill({status:503, json:{error:"Database unavailable"}});
  await expect(button(page, "Retry save")).toBeVisible();

  const dialogPromise = page.waitForEvent("dialog");
  await page.close({runBeforeUnload:true});
  const dialog = await dialogPromise;
  expect(dialog.type()).toBe("beforeunload");
  await dialog.dismiss();
  await expect(button(page, "Retry save")).toBeVisible();
  await button(page, "Dismiss").click();
  await page.reload();
  await expect(page.locator("#reviewbar strong")).toHaveText("Unreviewed");
});

reviewCase("a stalled save leaves the case open and retries a review that already reached SQLite", async ({page, request, reviewURL}) => {
  await page.addInitScript(() => {
    const timeout = AbortSignal.timeout.bind(AbortSignal);
    // Use the native deadline with a smaller delay in this test.
    AbortSignal.timeout = milliseconds => timeout(Math.min(milliseconds, 1200));
  });
  await page.reload();
  const delivered = Promise.withResolvers();
  await page.route("**" + reviewURL, async route => {
    // The server commits the review, but its response never reaches this page.
    delivered.resolve((await route.fetch()).status());
  }, {times:1});
  await button(page, "Flag").click();
  expect(await delivered.promise).toBe(200);
  await page.getByRole("link", {name:"Back to Group QC"}).click();
  await expect(page.locator("#review-errors")).toContainText("The server did not confirm the review in time.");
  await expect(button(page, "Retry save")).toBeFocused();
  await expect(page.locator("#reviewbar strong")).toHaveText("Unreviewed");
  await button(page, "Retry save").press("Enter");
  await expect(page.locator("#reviewbar strong")).toHaveText("Flagged");
  await expect(page.locator("#review-errors")).toBeEmpty();
  await page.getByRole("link", {name:"Back to Group QC"}).click();
  await expect(page).toHaveURL(/\/group\?/);
  const id = reviewURL.split("/").at(-1);
  expect((await (await request.get("/api/workspace")).json()).reviews[id].status).toBe("Flagged");
});
