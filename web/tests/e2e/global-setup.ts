import { chromium, type APIRequestContext } from "@playwright/test";
import { writeFakeMic } from "./fake-mic.ts";
import { lastLink } from "./mail.ts";
import { acceptInvite, ADMIN, csrfOf, FAKE_MIC, hasStack, kahiye, OWNER, readStack, seedNumber, STATE, startStack, stopQuietly, TENANT, tenantIdOf, ZETA_OWNER, type Stack } from "./stack.ts";

async function createTenant(admin: APIRequestContext, csrf: string, slug: string, ownerEmail: string): Promise<string> {
  const response = await admin.post("/api/v1/platform/tenants", {
    headers: { "X-Kahiye-CSRF": csrf },
    data: { slug, legal_name: `${slug} test workspace`, sector: "other", timezone: "Asia/Kolkata", default_locale: "en-IN", owner_email: ownerEmail },
  });
  if (!response.ok()) throw new Error(`create tenant ${slug}: ${response.status()} ${await response.text()}`);
  return ((await response.json()) as { id: string }).id;
}

/** Gate 0: contacts, attributes and lookups stay 403 until the platform records the tenant's data agreement. */
async function enablePersonalData(admin: APIRequestContext, csrf: string, tenantId: string) {
  const response = await admin.patch(`/api/v1/platform/tenants/${tenantId}`, { headers: { "X-Kahiye-CSRF": csrf }, data: { personal_data_enabled: true } });
  if (!response.ok() || !((await response.json()) as { personal_data_enabled: boolean }).personal_data_enabled) {
    throw new Error(`enable personal data: ${response.status()}`);
  }
}

async function healthy(webUrl: string): Promise<boolean> {
  try {
    return (await fetch(`${webUrl}/healthz`)).ok;
  } catch {
    return false;
  }
}

export default async function globalSetup() {
  writeFakeMic(FAKE_MIC);
  if (hasStack()) {
    // A previous PW_KEEP_STACK=1 run kept its stack: a kept rerun reuses it and its saved sessions; any other run
    // tears it down first so it is not orphaned when stack.json is rewritten.
    const kept = readStack();
    if (process.env.PW_KEEP_STACK && (await healthy(kept.webUrl))) {
      process.env.KAHIYE_PW_WEB_URL = kept.webUrl;
      return;
    }
    await stopQuietly(kept);
  }
  const stack = await startStack();
  try {
    await seed(stack);
    await warmUp();
  } catch (err) {
    await stopQuietly(stack);
    throw err;
  }
}

/**
 * One throwaway browser test call on the starter agent. The first WebRTC session on a cold engine pays one-off costs
 * (imports, codec and model setup) that would otherwise land on whichever journey calls first and break its 3 s bar.
 */
async function warmUp() {
  const browser = await chromium.launch({
    args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", `--use-file-for-fake-audio-capture=${FAKE_MIC}`, "--disable-features=WebRtcHideLocalIpsWithMdns"],
  });
  try {
    const context = await browser.newContext({ baseURL: process.env.KAHIYE_PW_WEB_URL, storageState: STATE.owner, permissions: ["microphone"] });
    const agents = (await (await context.request.get("/api/v1/agents", { headers: { "X-Kahiye-Tenant": await tenantIdOf(context.request) } })).json()) as { id: string; slug: string }[];
    const starter = agents.find((a) => a.slug === "starter");
    if (!starter) throw new Error("warm-up: no starter agent");
    const page = await context.newPage();
    await page.goto(`/${TENANT}/agents/${starter.id}`);
    const region = page.getByRole("region", { name: "Browser test call" });
    await region.getByRole("button", { name: "Test call" }).click();
    await region.getByRole("status").filter({ hasText: /Connected in/ }).waitFor({ timeout: 30_000 });
    await region.getByRole("button", { name: "End call" }).click();
    await region.getByRole("status").filter({ hasText: "Call ended" }).waitFor({ timeout: 15_000 });
  } finally {
    await browser.close();
  }
}

async function seed(stack: Stack) {
  process.env.KAHIYE_PW_WEB_URL = stack.webUrl;
  const granted = kahiye(stack.env, "platform-admin", "grant", "--email", ADMIN.email);
  const adminLink = /invite link \(shown once\): (\S+)/.exec(granted)?.[1];
  if (!adminLink) throw new Error(`no invite link in: ${granted}`);
  const admin = await acceptInvite(adminLink, "Platform admin", ADMIN.password);
  const csrf = csrfOf((await admin.storageState({ path: STATE.admin })).cookies);
  await enablePersonalData(admin, csrf, await createTenant(admin, csrf, TENANT, OWNER.email));
  // zeta keeps the gate off: the gate-notice journey signs in there.
  await createTenant(admin, csrf, "zeta", ZETA_OWNER.email);
  await admin.dispose();
  const zeta = await acceptInvite(await lastLink(ZETA_OWNER.email, "invite"), "Zeta owner", ZETA_OWNER.password);
  await zeta.storageState({ path: STATE.zeta });
  await zeta.dispose();
  const owner = await acceptInvite(await lastLink(OWNER.email, "invite"), "Tenant owner", OWNER.password);
  await owner.storageState({ path: STATE.owner });
  seedNumber(stack.env, await tenantIdOf(owner), "+919000000001");
  await owner.dispose();
}
