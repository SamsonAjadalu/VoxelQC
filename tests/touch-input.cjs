const { test } = require("@playwright/test");

// Playwright only exposes CDP in Chromium. For WebKit, send synthetic
// TouchEvents to the real canvas after checking where each finger landed.
module.exports = test.extend({
  touchOn: async ({page, browserName}, use) => {
    if (browserName === "webkit") return use(webKitTouches);
    const session = await page.context().newCDPSession(page);
    await session.send("Emulation.setTouchEmulationEnabled", {enabled:true});
    await use(() => (type, touchPoints) => session.send("Input.dispatchTouchEvent", {type, touchPoints}));
    await session.detach();
  },
});

function webKitTouches(canvas) {
  let active = [];
  return async (type, points) => {
    const changed = type === "touchStart" ? points.slice(active.length) : type === "touchEnd" ? active : points;
    await canvas.evaluate((element, {type, points, changed}) => {
      // WebKit requires TouchList objects and page coordinates for createTouch.
      const list = items => document.createTouchList(...items.map(({x, y, id = 1}) =>
        document.createTouch(window, element, id, x + scrollX, y + scrollY, x + screenX, y + screenY)));
      if (type === "touchStart" && changed.some(({x, y}) => document.elementFromPoint(x, y) !== element))
        throw new Error("Touch did not land on the canvas");
      const touches = list(points);
      element.dispatchEvent(new TouchEvent(type.toLowerCase(), {
        bubbles:true, cancelable:true, touches, targetTouches:touches, changedTouches:list(changed)
      }));
    }, {type, points, changed});
    active = points;
  };
}
