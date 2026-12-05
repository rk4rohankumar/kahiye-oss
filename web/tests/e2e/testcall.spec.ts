import { expect, test, type APIRequestContext, type Browser, type Page } from "@playwright/test";
import { lastLink } from "./mail.ts";
import { acceptInvite, apiAs, STATE, TENANT, tenantIdOf } from "./stack.ts";

test.use({ storageState: STATE.owner });

type Agent = { id: string; slug: string; draft_config: Record<string, unknown> };

const BUSY = "All test lines are busy. Try again in a few seconds.";
let owner: APIRequestContext;
let agentId: string;
let hangUpAgentId: string;

/** A fresh agent copied from the tenant's starter agent; `maxDurationS` makes the engine hang up on its own. */
async function agentFrom(api: APIRequestContext, slug: string, maxDurationS = 600): Promise<string> {
  const agents = (await (await api.get("/api/v1/agents")).json()) as Agent[];
  const existing = agents.find((a) => a.slug === slug);
  if (existing) return existing.id;
  const starter = agents.find((a) => a.slug === "starter");
  if (!starter) throw new Error("no starter agent");
  const limits = { ...(starter.draft_config.limits as object), max_duration_s: maxDurationS };
  const response = await api.post("/api/v1/agents", { data: { slug, name: slug.replace("_", " "), config: { ...starter.draft_config, limits } } });
  if (!response.ok()) throw new Error(`create agent ${slug}: ${response.status()} ${await response.text()}`);
  return ((await response.json()) as Agent).id;
}

/**
 * A page signed in as a fresh editor. A call whose offer never succeeds stays `answering` until the reconciler sweeps
 * it (330 s), and a requester runs one test call at a time, so each such test gets its own author.
 */
async function freshEditor(browser: Browser, label: string): Promise<{ page: Page; close(): Promise<void> }> {
  const email = `testcall-${label}-${Date.now()}@example.test`;
  expect((await owner.post("/api/v1/members", { data: { email, role: "editor" } })).status()).toBe(201);
  const editor = await acceptInvite(await lastLink(email, "invite"), `Test-call ${label}`, "Testcall journey pass 42");
  const context = await browser.newContext({ storageState: await editor.storageState() });
  return {
    page: await context.newPage(),
    async close() {
      await context.close();
      await editor.dispose();
    },
  };
}

test.beforeAll(async () => {
  const session = await apiAs(STATE.owner);
  owner = await apiAs(STATE.owner, await tenantIdOf(session));
  await session.dispose();
  agentId = await agentFrom(owner, "testcall_agent");
  hangUpAgentId = await agentFrom(owner, "hangup_agent", 6);
});

test.afterAll(async () => {
  await owner.dispose();
});

/**
 * Records every microphone track the page opens (and any clone of one) so a test can prove they were all stopped.
 * Also lifts what the widget's level meter reads by 20 dB: the fake TTS is a −54 dBFS square wave, below the
 * meter's −50 dBFS speech threshold, while real TTS speaks around −20 dBFS. Silence stays silence, so
 * "Hearing the agent" still needs real agent audio to arrive on the page.
 */
async function instrument(page: Page) {
  await page.addInitScript(() => {
    const read = AnalyserNode.prototype.getFloatTimeDomainData;
    AnalyserNode.prototype.getFloatTimeDomainData = function (this: AnalyserNode, buf: Float32Array<ArrayBuffer>) {
      read.call(this, buf);
      for (let i = 0; i < buf.length; i++) buf[i] = buf[i]! * 10;
    };
    const opened: MediaStreamTrack[] = [];
    (window as unknown as { __mic: MediaStreamTrack[] }).__mic = opened;
    const getUserMedia = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
    navigator.mediaDevices.getUserMedia = async (constraints) => {
      const stream = await getUserMedia(constraints);
      opened.push(...stream.getAudioTracks());
      return stream;
    };
    const clone = MediaStreamTrack.prototype.clone;
    MediaStreamTrack.prototype.clone = function (this: MediaStreamTrack) {
      const copy = clone.call(this);
      if (copy.kind === "audio" && opened.includes(this)) opened.push(copy);
      return copy;
    };
  });
}

/** How many microphone tracks were opened, and how many of those are still live. */
async function mic(page: Page): Promise<{ opened: number; live: number }> {
  return page.evaluate(() => {
    const opened = (window as unknown as { __mic: MediaStreamTrack[] }).__mic;
    return { opened: opened.length, live: opened.filter((t) => t.readyState !== "ended").length };
  });
}

async function expectMicReleased(page: Page, atLeast = 1) {
  await expect.poll(() => mic(page), { timeout: 5_000 }).toEqual({ opened: expect.any(Number), live: 0 });
  expect((await mic(page)).opened).toBeGreaterThanOrEqual(atLeast);
}

/** The <audio> element carries a live remote track from the engine. */
async function botTrackLive(page: Page): Promise<boolean> {
  return page.locator("audio").evaluate((el: HTMLAudioElement) => {
    const stream = el.srcObject as MediaStream | null;
    return !!stream && stream.getAudioTracks().some((t) => t.readyState === "live" && !t.muted);
  });
}

function widget(page: Page) {
  const region = page.getByRole("region", { name: "Browser test call" });
  return { region, status: region.getByRole("status"), start: region.getByRole("button", { name: "Test call" }), end: region.getByRole("button", { name: "End call" }) };
}

/** Clicks "Test call" and waits for the connect and the agent's audio; returns the connect time in seconds. */
async function connect(page: Page): Promise<number> {
  const w = widget(page);
  await w.start.click();
  await expect(w.status).toHaveText(/Connected in \d+\.\d s/, { timeout: 10_000 });
  const connectS = Number(/Connected in (\d+\.\d) s/.exec((await w.status.textContent()) ?? "")?.[1]);
  await expect(w.status).toContainText("Hearing the agent", { timeout: 5_000 });
  expect(await botTrackLive(page)).toBe(true);
  return connectS;
}

test("a draft test call connects within 3 s with phone-line audio on", async ({ page }) => {
  await instrument(page);
  await page.goto(`/${TENANT}/agents/${agentId}`);
  const w = widget(page);
  await expect(w.region.getByLabel("Phone-line audio (8 kHz)")).toBeChecked();

  expect(await connect(page)).toBeLessThan(3.0);
  await w.end.click();
  await expect(w.status).toHaveText("Call ended");
  await expectMicReleased(page);

  await page.goto(`/${TENANT}/calls`);
  const newest = page.getByRole("table", { name: "Calls" }).getByRole("row").nth(1);
  await expect(newest.getByText("Test", { exact: true })).toBeVisible();
  await expect(newest.getByRole("cell", { name: "web", exact: true })).toBeVisible();
  await newest.getByRole("link").click();
  await expect(page.getByRole("heading", { name: /^Call [0-9a-f]{8}$/ })).toBeVisible();
  const facts = page.getByRole("region", { name: "Details" });
  await expect(facts.locator("dt", { hasText: "Test call" }).locator("+ dd")).toHaveText("Yes");
});

test("two calls in a row without a reload each release the microphone", async ({ page }) => {
  await instrument(page);
  await page.goto(`/${TENANT}/agents/${agentId}`);
  const w = widget(page);
  for (let n = 1; n <= 2; n++) {
    await connect(page);
    await w.end.click();
    await expect(w.status).toHaveText("Call ended");
    await expectMicReleased(page, n);
  }
});

test("cancelling while connecting releases the microphone", async ({ browser }) => {
  const editor = await freshEditor(browser, "cancel");
  const page = editor.page;
  await instrument(page);
  await page.goto(`/${TENANT}/agents/${agentId}`);
  const w = widget(page);
  // Hold the offer so the call is still connecting when the author cancels.
  let release!: () => void;
  const held = new Promise<void>((r) => (release = r));
  await page.route("**/webrtc/*/offer?**", async (route) => {
    if (route.request().method() === "POST") await held;
    await route.fallback();
  });
  await w.start.click();
  await expect(w.status).toHaveText("Connecting…");
  await expect.poll(async () => (await mic(page)).opened).toBeGreaterThan(0);
  await w.end.click();
  await expect(w.status).toHaveText("Call ended");
  release();
  await expectMicReleased(page);
  await page.waitForTimeout(1_000);
  await expect(w.status).toHaveText("Call ended");
  expect((await mic(page)).live).toBe(0);
  await editor.close();
});

test("an agent-side hang-up shows Call ended", async ({ page }) => {
  await instrument(page);
  await page.goto(`/${TENANT}/agents/${hangUpAgentId}`);
  const w = widget(page);
  await connect(page);
  const connectedAt = Date.now();
  // The agent's 6 s limit ends the call from the engine (farewell included); the author never clicks End call.
  await expect(w.status).toHaveText("Call ended", { timeout: 20_000 });
  expect(Date.now() - connectedAt).toBeLessThan(15_000);
  await expect(w.region.getByRole("alert")).toHaveCount(0);
  await expect(w.region).not.toContainText("expired");
  await expectMicReleased(page);
});

test("a busy engine shows the busy message", async ({ browser }) => {
  const editor = await freshEditor(browser, "busy");
  const page = editor.page;
  await instrument(page);
  await page.goto(`/${TENANT}/agents/${agentId}`);
  const w = widget(page);
  await page.route("**/webrtc/*/offer?**", (route) =>
    route.request().method() === "POST"
      ? route.fulfill({
          status: 503,
          headers: { "Retry-After": "5", "Access-Control-Allow-Origin": new URL(page.url()).origin },
          contentType: "application/json",
          body: JSON.stringify({ code: "capacity", message: "All browser lines on this replica are busy." }),
        })
      : route.fallback(),
  );
  await w.start.click();
  // The transport retries a 5xx offer for a few seconds before it gives up.
  await expect(w.region.getByRole("alert")).toHaveText(BUSY, { timeout: 15_000 });
  await expect(w.start).toBeEnabled();
  await expectMicReleased(page);
  await editor.close();
});

test("unsaved edits disable the test call", async ({ page }) => {
  await page.goto(`/${TENANT}/agents/${agentId}`);
  const w = widget(page);
  await expect(w.start).toBeEnabled();
  await page.locator("#instructions").fill("An edit that is not saved yet.");
  await expect(w.start).toBeDisabled();
  await expect(w.region.getByText("Save the draft to test it")).toBeVisible();
  await expect(w.start).toHaveAccessibleDescription("Save the draft to test it");
});

test("a viewer sees no test-call button", async ({ browser }) => {
  const email = `testcall-viewer-${Date.now()}@example.test`;
  expect((await owner.post("/api/v1/members", { data: { email, role: "viewer" } })).status()).toBe(201);
  const viewer = await acceptInvite(await lastLink(email, "invite"), "Test-call Viewer", "Testcall journey pass 42");
  const context = await browser.newContext({ storageState: await viewer.storageState() });
  const page = await context.newPage();

  await page.goto(`/${TENANT}/agents/${agentId}`);
  await expect(page.locator("#instructions")).toBeVisible();
  await expect(page.getByRole("button", { name: "Test call" })).toHaveCount(0);
  await expect(page.getByRole("region", { name: "Browser test call" })).toHaveCount(0);

  await context.close();
  await viewer.dispose();
});
