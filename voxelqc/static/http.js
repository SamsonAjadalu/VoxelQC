export async function fetchOk(url, options) {
  const response = await fetch(url, options);
  if (response.ok) return response;
  const body = response.headers.get("Content-Type")?.includes("json")
    ? await response.json().catch(() => null) : null;
  const message = typeof body?.error === "string" && body.error
    ? body.error : `HTTP ${response.status} ${response.statusText}`.trim();
  const error = new Error(message);
  error.status = response.status;
  error.body = body;
  throw error;
}

export function workspaceOptions(workspace, options, instance) {
  if (!workspace) return options;
  const headers = new Headers(options?.headers);
  headers.set("X-VoxelQC-Workspace", workspace);
  if (instance) headers.set("X-VoxelQC-Workspace-Instance", instance);
  return {...options, headers};
}
