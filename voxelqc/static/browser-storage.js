export function migrateBrowserStorage() {
  for (const name of ["localStorage", "sessionStorage"]) {
    try {
      const storage = window[name];
      const marker = "voxelqc.storageMigrated";
      if (storage.getItem(marker) === "1") continue;
      for (const key of Object.keys(storage)) {
        if (!key.startsWith("neuroqc.")) continue;
        const renamed = "voxelqc" + key.slice("neuroqc".length);
        if (storage.getItem(renamed) === null) storage.setItem(renamed, storage.getItem(key));
      }
      storage.setItem(marker, "1");
    } catch { /* Review and navigation still work when browser storage is unavailable. */ }
  }
}
