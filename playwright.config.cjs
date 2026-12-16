const { defineConfig } = require("@playwright/test");
const port = process.env.VOXELQC_TEST_PORT || "18842";
process.env.VOXELQC_TEST_PORT = port;
module.exports = defineConfig({
  testDir: "./tests",
  testMatch: "*.spec.js",
  workers: 1,
  timeout: 45000,
  expect: { timeout: 15000 },
  use: {
    baseURL: "http://127.0.0.1:" + port,
    viewport: { width: 1280, height: 900 },
    launchOptions: { args: ["--enable-unsafe-swiftshader"] },
  },
  webServer: {
    command: ".venv/bin/python tests/serve_demo.py",
    url: "http://127.0.0.1:" + port,
    reuseExistingServer: false,
    stdout: "ignore",
    stderr: "pipe",
  },
});
