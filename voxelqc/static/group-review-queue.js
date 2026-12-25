const storageKey = "voxelqc.reviewQueue";
const casePattern = /^[a-f0-9]{24}$/;

export function saveReviewQueue(workspaceKey, entries, revision) {
  const token = crypto.randomUUID();
  const order = entries.map(({id, key, row}) => ({id, key, row}));
  sessionStorage.setItem(storageKey, JSON.stringify({token, workspaceKey, revision, entries:order}));
  return token;
}

export function loadReviewQueue(params) {
  const token = params.get("review_queue");
  const workspaceKey = params.get("workspace_key");
  if (!/^[a-f0-9-]{36}$/.test(token ?? "") || !casePattern.test(workspaceKey ?? "")) return;
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey));
    if (saved?.token !== token || saved.workspaceKey !== workspaceKey || !Array.isArray(saved.entries)) return;
    if (saved.revision && saved.revision !== params.get("queue_revision")) return;
    const entries = new Map();
    for (const entry of saved.entries) {
      if (!entry || !casePattern.test(entry.id) || entries.has(entry.id) ||
          !Number.isSafeInteger(entry.row) || entry.row < 0 || !casePattern.test(entry.key)) return;
      entries.set(entry.id, entry);
    }
    if (entries.has(params.get("case"))) return entries;
  } catch { /* The queue may be unavailable in this tab. */ }
}
