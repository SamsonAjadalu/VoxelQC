const storageKey = "voxelqc.reviewQueue";
const casePattern = /^[a-f0-9]{24}$/;

export async function saveReviewQueue(workspaceKey, entries, revision, selection, persist) {
  const token = crypto.randomUUID();
  const order = entries.map(({id, key, row}) => ({id, key, row}));
  // Check storage before replacing a workspace queue. A failed write keeps
  // the tab's previous token usable, including after a rejected launch.
  const previous = sessionStorage.getItem(storageKey);
  const value = JSON.stringify({token, workspaceKey, revision, entries:order, selection});
  sessionStorage.setItem(storageKey, value);
  if (persist) {
    try {
      await persist();
    } catch (error) {
      if (sessionStorage.getItem(storageKey) === value) {
        if (previous === null) sessionStorage.removeItem(storageKey);
        else sessionStorage.setItem(storageKey, previous);
      }
      throw error;
    }
  }
  return token;
}

export function loadReviewQueue(params, {candidates, selection} = {}) {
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
    if (!entries.has(params.get("case"))) return;
    if (candidates) {
      // A frozen unreviewed queue must still be an ordered subset of the
      // same selection. Today's decisions cannot reconstruct that subset.
      if (saved.selection !== undefined) {
        if (saved.selection !== selection) return;
        candidates = candidates.filter(entry => entries.has(entry.id));
      }
      if (candidates.length !== entries.size || candidates.some(({id, key, row}, i) => {
        const entry = saved.entries[i];
        return id !== entry.id || key !== entry.key || row !== entry.row;
      })) return;
    }
    return entries;
  } catch { /* The queue may be unavailable in this tab. */ }
}
