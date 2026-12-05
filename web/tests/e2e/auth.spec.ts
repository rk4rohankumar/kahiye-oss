import { expect, test, type Page } from "@playwright/test";
import { lastLink } from "./mail.ts";
import { acceptInvite, apiAs, STATE, TENANT, tenantIdOf } from "./stack.ts";

const INVALID = "Invalid email or password.";

async function signIn(page: Page, email: string, password: string) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

test.describe("owner session", () => {
  test.use({ storageState: STATE.owner });

  test("invite → accept → login", async ({ page, browser }) => {
    const email = "editor@example.test";
    const password = "Invited journey pass 42";
    await page.goto(`/${TENANT}/members`);
    await page.locator("#invite-email").fill(email);
    await page.locator("#invite-role").selectOption("editor");
    await page.getByRole("button", { name: "Send invitation" }).click();
    await expect(page.getByText(`Invitation sent to ${email}.`)).toBeVisible();

    const link = await lastLink(email, "invite");
    const context = await browser.newContext({ storageState: { cookies: [], origins: [] } });
    const invitee = await context.newPage();
    await invitee.goto(link);
    await invitee.getByLabel("Your name").fill("Editor Journey");
    await invitee.getByLabel("Choose a password").fill(password);
    await invitee.getByRole("button", { name: "Create account" }).click();
    await expect(invitee).toHaveURL(new RegExp(`/${TENANT}/agents$`));

    await invitee.getByRole("button", { name: "Sign out" }).click();
    await expect(invitee).toHaveURL(/\/login$/);
    await signIn(invitee, email, password);
    await expect(invitee).toHaveURL(new RegExp(`/${TENANT}/agents$`));
    await expect(invitee.getByRole("heading", { level: 1 })).toBeVisible();
    await context.close();
  });

  test("an expired session redirects to login with next", async ({ page, context }) => {
    await page.goto(`/${TENANT}/agents`);
    await expect(page).toHaveURL(new RegExp(`/${TENANT}/agents$`));
    await context.clearCookies();
    await page.reload();
    await expect(page).toHaveURL(`/login?next=%2F${TENANT}%2Fagents`);
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  });
});

test("five failed logins lock the account and a reset unlocks it", async ({ page }) => {
  const email = "locked@example.test";
  const password = "Lockout journey pass 42";
  const owner = await apiAs(STATE.owner, await tenantIdOf(await apiAs(STATE.owner)));
  const invited = await owner.post("/api/v1/members", { data: { email, role: "viewer" } });
  expect(invited.status()).toBe(201);
  await (await acceptInvite(await lastLink(email, "invite"), "Locked Journey", password)).dispose();

  for (let i = 0; i < 5; i++) {
    await signIn(page, email, `Wrong password ${i} attempt`);
    await expect(page.getByRole("alert").filter({ hasText: INVALID })).toBeVisible();
  }
  await signIn(page, email, password);
  await expect(page.getByRole("alert").filter({ hasText: INVALID })).toBeVisible();
  await expect(page).toHaveURL(/\/login/);

  await page.goto("/reset");
  await page.getByLabel("Email").fill(email);
  await page.getByRole("button", { name: "Send reset link" }).click();
  await expect(page.getByText("If an account exists for that email, a reset link is on its way.")).toBeVisible();
  await page.goto(await lastLink(email, "reset"));
  const fresh = "Recovered journey pass 42";
  await page.getByLabel("New password").fill(fresh);
  await page.getByRole("button", { name: "Set new password" }).click();
  await expect(page.getByText("Your password has been changed.")).toBeVisible();

  await signIn(page, email, fresh);
  await expect(page).toHaveURL(new RegExp(`/${TENANT}/agents$`));
  await owner.dispose();
});

