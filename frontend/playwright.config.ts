import { defineConfig, devices } from "@playwright/test";

// Every test mocks /api/** and the chat WebSocket, so no backend is needed:
// only the built site is served. Not the dev server: it compiles each file when
// a browser asks for it, which is three times slower and fails under load.
const PORT = 5199;
// 127.0.0.1, not localhost: on some machines localhost also resolves to a
// LAN address, and the readiness check hangs on it until it times out.
const HOST = "127.0.0.1";

export default defineConfig({
  testDir: "e2e",
  fullyParallel: true,
  workers: "50%",
  expect: { timeout: 15_000 },
  reporter: [["list"], ["html", { open: "never" }]],
  use: {
    baseURL: `http://${HOST}:${PORT}`,
    trace: "retain-on-failure",
  },
  projects: [
    {
      name: "desktop",
      use: { ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 } },
    },
    {
      name: "mobile",
      use: { ...devices["Desktop Chrome"], viewport: { width: 390, height: 844 }, hasTouch: true },
    },
  ],
  webServer: {
    command: `pnpm build && pnpm exec vite preview --host ${HOST} --port ${PORT} --strictPort`,
    url: `http://${HOST}:${PORT}`,
    reuseExistingServer: true,
    timeout: 60_000,
  },
});
