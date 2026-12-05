import { resolve } from "node:path";
import { defineConfig, devices } from "@playwright/test";

const FAKE_MIC = resolve(import.meta.dirname, "test-results/fake-mic.wav");

export default defineConfig({
  testDir: "tests/e2e",
  outputDir: "test-results/pw",
  globalSetup: "./tests/e2e/global-setup.ts",
  globalTeardown: "./tests/e2e/global-teardown.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: !!process.env.CI,
  timeout: 60_000,
  expect: { timeout: 10_000 },
  reporter: [["list"], ["html", { outputFolder: "playwright-report", open: "never" }]],
  use: {
    ...devices["Desktop Chrome"],
    baseURL: process.env.KAHIYE_PW_WEB_URL,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    permissions: ["microphone"],
    launchOptions: {
      // Linux CI may hide host ICE candidates behind mDNS names that the engine's aioice cannot resolve.
      args: [
        "--use-fake-ui-for-media-stream",
        "--use-fake-device-for-media-stream",
        `--use-file-for-fake-audio-capture=${FAKE_MIC}`,
        "--disable-features=WebRtcHideLocalIpsWithMdns",
      ],
    },
  },
});
