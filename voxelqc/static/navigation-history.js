export function currentPath() {
  return location.pathname + location.search + location.hash;
}

export function createNavigationHistory(key, prefix) {
  try {
    const navigation = performance.getEntriesByType("navigation")[0]?.type;
    const saved = JSON.parse(sessionStorage.getItem(key));
    if (saved) {
      sessionStorage.removeItem(key);
      if ((navigation === "reload" || navigation === "back_forward") &&
          saved.from === currentPath() && saved.to?.startsWith(prefix)) {
        history.replaceState(null, "", saved.to);
      }
    }
  } catch { /* Navigation still works with session storage disabled. */ }

  const interval = 150, burst = 8;
  let budget = burst, updatedAt = performance.now(), timer, pending;
  window.addEventListener("pagehide", () => {
    if (!pending) return;
    try {
      sessionStorage.setItem(key, JSON.stringify({from:currentPath(), to:pending}));
    } catch { /* Navigation still works with session storage disabled. */ }
  });

  function replace(url, leaving = false) {
    clearTimeout(timer);
    pending = undefined;
    if (url === currentPath()) return;

    // WebKit limits history writes. Coalesce rapid navigation to the last selection.
    const now = performance.now();
    budget = Math.min(burst, budget + (now - updatedAt) / interval);
    updatedAt = now;
    if (budget < (leaving ? -1 : 1)) {
      pending = url;
      timer = setTimeout(() => replace(url), Math.ceil((1 - budget) * interval));
      return;
    }
    budget--;
    history.replaceState(null, "", url);
  }

  return {replace, get pending() { return pending; }};
}
