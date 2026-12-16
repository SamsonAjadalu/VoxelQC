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

module.exports = { openViewer, coordinate, setCoordinates };
