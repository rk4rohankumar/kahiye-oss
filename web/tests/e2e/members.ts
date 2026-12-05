import { expect, type Browser, type Page } from "@playwright/test";
import { lastLink } from "./mail.ts";
import { acceptInvite, apiAs, STATE, tenantIdOf } from "./stack.ts";

/** A browser page signed in as a fresh member of the journey tenant with `role`, invited by the owner. */
export async function memberPage(browser: Browser, role: string, label: string): Promise<{ page: Page; close(): Promise<void> }> {
  const email = `${label}-${Date.now()}@example.test`;
  const session = await apiAs(STATE.owner);
  const owner = await apiAs(STATE.owner, await tenantIdOf(session));
  expect((await owner.post("/api/v1/members", { data: { email, role } })).status()).toBe(201);
  const member = await acceptInvite(await lastLink(email, "invite"), `Journey ${role}`, "Member journey pass 42");
  const context = await browser.newContext({ storageState: await member.storageState() });
  await Promise.all([session.dispose(), owner.dispose(), member.dispose()]);
  return { page: await context.newPage(), close: () => context.close() };
}
