async function openViewer(page) {
  const button = page.getByRole("button", { name:"Viewer", exact:true });
  if (await button.getAttribute("aria-expanded") !== "true") await button.click();
}

function coordinate(page, axis) {
  return page.getByRole("textbox", { name:axis + " (mm)", exact:true });
}

async function setCoordinates(page, position) {
  await openViewer(page);
  for (const [axis, value] of position.entries()) await coordinate(page, "XYZ"[axis]).fill(String(value));
  await coordinate(page, "Z").press("Enter");
}

// macOS WebKit leaves native buttons and checkboxes unfocused on click.
// Use keyboard activation there when testing focus retention across redraws.
async function activateFocused(control) {
  const browser = control.page().context().browser();
  if (process.platform === "darwin" && browser.browserType().name() === "webkit")
    await control.press("Space");
  else await control.click();
}

async function enableClipboard(context) {
  if (context.browser().browserType().name() !== "webkit")
    return context.grantPermissions(["clipboard-read", "clipboard-write"]);
  // WebKit cannot grant clipboard-write. Capture exactly what Copy writes.
  await context.addInitScript(() => {
    let value;
    Object.defineProperty(navigator, "clipboard", {
      value:{writeText:async text => { value = text; }, readText:async () => value},
    });
  });
}

module.exports = { openViewer, coordinate, setCoordinates, activateFocused, enableClipboard };
