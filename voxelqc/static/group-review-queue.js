const storageKey = "voxelqc.reviewQueue";
const casePattern = /^[a-f0-9]{24}$/;

export function saveReviewQueue(workspaceKey, entries) {
  const token = crypto.randomUUID();
  sessionStorage.setItem(storageKey, JSON.stringify({token, workspaceKey, entries}));
  return token;
}

export function loadReviewQueue(params) {
  const token = params.get("review_queue");
  const workspaceKey = params.get("workspace_key");
  if (!/^[a-f0-9-]{36}$/.test(token ?? "") || !casePattern.test(workspaceKey ?? "")) return;
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey));
    if (saved?.token !== token || saved.workspaceKey !== workspaceKey || !Array.isArray(saved.entries)) return;
    const entries = new Map();
    for (const entry of saved.entries) {
      if (!entry || !casePattern.test(entry.id) || entries.has(entry.id) ||
          !Number.isSafeInteger(entry.row) || entry.row < 0 || !casePattern.test(entry.key)) return;
      entries.set(entry.id, entry);
    }
    if (entries.has(params.get("case"))) return entries;
  } catch { /* The queue may be unavailable in this tab. */ }
}
