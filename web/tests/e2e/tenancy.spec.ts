import { expect, test } from "@playwright/test";
import { lastLink } from "./mail.ts";
import { acceptInvite, apiAs, STATE, TENANT, tenantIdOf } from "./stack.ts";

test("foreign tenant slug is a 404", async ({ browser }) => {
  const email = "tenancy-editor@example.test";
  const owner = await apiAs(STATE.owner);
  const api = await apiAs(STATE.owner, await tenantIdOf(owner));
  expect((await api.post("/api/v1/members", { data: { email, role: "editor" } })).status()).toBe(201);
  const editor = await acceptInvite(await lastLink(email, "invite"), "Tenancy Editor", "Tenancy journey pass 42");
  const context = await browser.newContext({ storageState: await editor.storageState() });
  const page = await context.newPage();

  await page.goto(`/${TENANT}/agents`);
  await expect(page).toHaveURL(new RegExp(`/${TENANT}/agents$`));
  const response = await page.goto("/zeta/agents");
  expect(response?.status()).toBe(404);
  await expect(page.getByRole("heading", { name: "Page not found" })).toBeVisible();
  await expect(page.getByText("zeta test workspace")).toHaveCount(0);

  await context.close();
  await Promise.all([editor.dispose(), api.dispose(), owner.dispose()]);
});
