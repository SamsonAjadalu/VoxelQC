import {fetchOk, workspaceOptions} from "./http.js";
import {saveReviewQueue} from "./group-review-queue.js";

const endpoint = "/api/group/saved-queue";
const byId = id => document.getElementById(id);

// A tab holds its active queue. The workspace holds the last queue explicitly
// started, so restoring it cannot change what another tab is currently reviewing.
export function bindSavedQueue(data, task, caseURL) {
  const panel = byId("saved-queue"), summary = byId("saved-progress");
  const resume = byId("saved-continue"), dismiss = byId("saved-dismiss"), retry = byId("saved-retry");
  let current, busy = false, generation = 0;

  async function request(method, body) {
    const query = method === "POST" && task !== null ? "?" + new URLSearchParams({task}) : "";
    const options = {method, signal:AbortSignal.timeout(30_000)};
    if (body) {
      options.headers = {"Content-Type":"application/json"};
      options.body = JSON.stringify(body);
    }
    const response = await fetchOk(endpoint + query, workspaceOptions(data.workspace_key, options, data.workspace_instance));
    return (await response.json()).queue;
  }
  function show(queue) {
    current = queue;
    panel.hidden = !queue;
    retry.hidden = true;
    if (!queue) return;
    dismiss.hidden = false;
    resume.hidden = !!queue.stale;
    if (queue.stale) {
      summary.textContent = `Saved queue · ${queue.name} · The table or scans changed. Check the inputs and rebuild the queue.`;
      return;
    }
    const total = queue.entries.length;
    const left = queue.entries.filter(entry => unfinished(queue, entry)).length;
    summary.textContent = `Saved queue · ${queue.name} · ${total.toLocaleString()} ${total === 1 ? "scan" : "scans"} · ${(total-left).toLocaleString()} reviewed · ${left.toLocaleString()} remaining`;
    resume.textContent = left ? "Continue review" : "Review again";
  }
  function unfinished(queue, entry) {
    return !["Passed", "Flagged"].includes(queue.reviews[entry.id]?.status);
  }
  function fail(error) {
    summary.textContent = "Could not access the saved queue. " + error.message;
    panel.hidden = retry.hidden = false;
    resume.hidden = dismiss.hidden = true;
  }
  function lock(value) {
    busy = resume.disabled = dismiss.disabled = retry.disabled = value;
  }
  async function refresh() {
    if (busy) return;
    const id = ++generation;
    try {
      const queue = await request("GET");
      if (id === generation) show(queue);
    } catch (error) {
      if (id === generation) fail(error);
    }
  }
  async function useSaved(remove) {
    if (busy || !current) return;
    ++generation;
    lock(true);
    try {
      if (remove) {
        await request("DELETE", {token:current.token});
        show(null);
        byId("review-queue").querySelector("summary").focus();
        return;
      }
      // A different tab may have reviewed a case or started a new queue.
      const queue = await request("GET");
      if (!queue || queue.stale || queue.token !== current.token) {
        show(queue);
        return;
      }
      const first = queue.entries.find(entry => unfinished(queue, entry));
      if (!first && current.entries.some(entry => unfinished(current, entry))) {
        show(queue); // A completed queue requires an explicit re-review.
        return;
      }
      const entry = first || queue.entries[0];
      const token = await saveReviewQueue(data.workspace_key, queue.entries, queue.table_revision);
      const params = new URLSearchParams({table_key:queue.table_key, row:entry.row, row_key:entry.key,
        queue_saved:token, queue_case:entry.id});
      if (queue.task) params.set("task", queue.task);
      location.assign(caseURL(entry.id, "/group?" + params, token, queue.table_revision, queue.task));
    } catch (error) {
      fail(error);
    } finally {
      lock(false);
    }
  }
  resume.onclick = () => useSaved(false);
  dismiss.onclick = () => useSaved(true);
  retry.onclick = refresh;
  window.addEventListener("focus", refresh);
  window.addEventListener("pageshow", event => { if (event.persisted) refresh(); });
  void refresh();

  return async (entries, unreviewedOnly) => {
    if (busy) throw new Error("Wait for the saved queue to finish updating.");
    ++generation;
    lock(true);
    // While committing the confirmed subset, keep its task and row selection fixed.
    byId("explorer").inert = true;
    byId("table-select").disabled = true;
    try {
      const queue = await request("POST", {
        table_key:data.table_key, table_revision:data.table_revision,
        entries:entries.map(({id,key,row}) => ({id,key,row})), unreviewed_only:unreviewedOnly,
      });
      show(queue);
    } catch (error) {
      if (error.status === 422) {
        lock(false);
        void refresh();
      } else fail(error);
      throw error;
    } finally {
      byId("explorer").inert = false;
      byId("table-select").disabled = false;
      lock(false);
    }
  };
}
