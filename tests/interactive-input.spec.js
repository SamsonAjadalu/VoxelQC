const { test, expect } = require("@playwright/test");
const { coordinate, setCoordinates } = require("./viewer-controls.cjs");

test("modified arrows on a loading canvas do not access a missing volume", async ({page}) => {
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.goto("/");
  await expect(page.locator("#viewer img")).toBeVisible();
  let hold;
  const pending = new Promise(resolve => { hold = resolve; });
  await page.route("**/api/assets/*/anat.nii.gz", route => hold(route), {times:1});
  await page.getByRole("button", {name:"Interactive", exact:true}).click();
  const request = await pending;
  const canvas = page.locator("#viewer canvas");
  await canvas.press("Shift+ArrowRight");
  await canvas.press("Shift+ArrowLeft");
  await request.continue();
  await expect(page.getByRole("button", {name:"Export image", exact:true})).toBeVisible();
  await expect(canvas).toBeFocused();
  expect(errors).toEqual([]);
});

async function openLinkedVolumes(page) {
  const button = name => page.getByRole("button", { name, exact: true });
  await page.goto("/");
  await page.getByRole("combobox", { name: "QC task" }).selectOption("Statistical map");
  await button("Interactive").click();
  await button("Side by side").click();
  await expect(page.locator("#feedback")).toContainText("Linked");
  const pane = page.locator("#viewer figure").first();
  const go = positions => setCoordinates(page, positions);
  return { pane, go, locations:page.locator("#viewer .location") };
}

test("unrepresentable RAS coordinates leave both landmarks and all slice controls intact", async ({ page }) => {
  const { go, locations } = await openLinkedVolumes(page);
  const input = coordinate(page, "Z");
  const alert = page.locator("#position-error");
  await go([-10, 2.4, -4]);
  await expect(locations.last()).toContainText("Y 2.4");
  const readings = await locations.allTextContents();
  await expect(page.locator(".slice-directions button")).toHaveCount(6);
  await expect(page.locator(".coordinate-fields input")).toHaveCount(3);

  for (const bad of ["1e300 1e300 1e300", "-1e300 -1e300 -1e300", "1000 0 0"]) {
    await go(bad.split(" "));
    await expect(input).toBeFocused();
    await expect(input).toHaveAttribute("aria-invalid", "true");
    await expect(alert).toHaveText("Position is outside the image");
    expect(await locations.allTextContents()).toEqual(readings);
  }

  await go([0, "-2e0", "+4"]);
  await expect(alert).toBeEmpty();
  await expect(input).toBeFocused();
  for (const location of await locations.all()) {
    await expect(location).toContainText("Y -2.0");
    await expect(location).toContainText("Z 4.0");
  }
});

for (const platform of ["MacIntel", "Win32"]) {
  test(`focused canvas handles slice keys and preserves browser shortcuts on ${platform}`, async ({ page }) => {
    await page.addInitScript(platform => Object.defineProperty(navigator, "platform", { value: platform }), platform);
    const { pane, go, locations } = await openLinkedVolumes(page);
    await go([0.3, 2.4, 4.3]);
    await pane.locator("canvas").focus();
    await page.keyboard.press("l");
    for (const location of await locations.all()) {
      await expect(location).toContainText("X 2.0");
      await expect(location).toContainText("Y 2.4");
      await expect(location).toContainText("Z 4.3");
    }

    const readings = await locations.allTextContents();
    for (const key of ["Meta+l", "Alt+j", "Control+h", "Meta+v"]) {
      await page.keyboard.press(key);
      expect(await locations.allTextContents()).toEqual(readings);
    }
    await page.keyboard.down("Alt");
    await page.keyboard.down("v");
    await page.keyboard.up("Alt");
    await page.keyboard.up("v");
    // V changes view on keyup. A swallowed modifier there would move the
    // canvas into 3-D, where H rotates the camera instead of stepping left.
    await page.keyboard.press("h");
    await expect(locations.last()).toContainText(/X -?0\.0/);
    await page.keyboard.press("Control+u");
    await expect(locations.last()).toContainText(platform === "MacIntel" ? "Z 6.0" : "Z 4.3");
  });
}
