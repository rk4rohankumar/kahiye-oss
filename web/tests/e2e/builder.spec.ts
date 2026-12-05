import { expect, test, type Page } from "@playwright/test";
import { STATE, TENANT } from "./stack.ts";

test.use({ storageState: STATE.owner });

async function publish(page: Page) {
  await page.getByRole("button", { name: "Publish…" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator("li code").first()).toBeVisible();
  await dialog.getByRole("button", { name: "Confirm publish" }).click();
  await expect(dialog).toBeHidden();
}

function versionRow(page: Page, n: number) {
  return page.getByRole("listitem").filter({ has: page.getByText(`Version ${n}`, { exact: true }) });
}

test("create persona and agent, preview, publish, roll back", async ({ page }) => {
  await page.goto(`/${TENANT}/personas/new`);
  await page.locator("#persona-name").fill("Journey Persona");
  await page.locator("#persona-slug").fill("journey_persona");
  await page.locator("#display-name").fill("Asha");
  await page.locator("#languages").fill("hi-IN");
  await page.getByRole("radiogroup", { name: "Voices for hi-IN" }).getByLabel(/Shreya/).check();
  await page.getByRole("button", { name: "Play sample for hi-IN" }).click();
  await expect(page.getByLabel("Voice sample for hi-IN")).toBeVisible();
  await page.getByRole("button", { name: "Create persona" }).click();
  await expect(page).toHaveURL(new RegExp(`/${TENANT}/personas/[0-9a-f-]{36}$`));
  await publish(page);
  await expect(versionRow(page, 1).getByText("Current")).toBeVisible();

  await page.goto(`/${TENANT}/agents/new`);
  await page.locator("#agent-name").fill("Journey Agent");
  await page.locator("#agent-slug").fill("journey_agent");
  await page.locator("#purpose").selectOption("service");
  await page.locator("#allowed-languages").fill("hi-IN");
  await page.locator("#disclosure-hi-IN").fill("help with your order");
  await page.locator("#instructions").fill("Help the caller with their order.");
  await page.locator("#default-persona").selectOption({ label: "Journey Persona" });
  await page.getByRole("button", { name: "Create agent" }).click();
  await expect(page).toHaveURL(new RegExp(`/${TENANT}/agents/[0-9a-f-]{36}$`));
  const agentUrl = new URL(page.url()).pathname;

  await page.getByRole("link", { name: "Preview" }).click();
  await page.getByRole("button", { name: "Run preview" }).click();
  await expect(page.getByRole("heading", { name: "Role message" })).toBeVisible();
  await expect(page.locator("pre").first()).toContainText("Help the caller with their order.");

  await page.goto(agentUrl);
  await publish(page);
  await page.goto(`${agentUrl}/versions`);
  await expect(versionRow(page, 1).getByText("Current")).toBeVisible();

  await page.goto(agentUrl);
  await page.locator("#instructions").fill("Help the caller with their order, politely.");
  await page.getByRole("button", { name: "Save draft" }).click();
  await expect(page.getByText("Draft saved.")).toBeVisible();
  await publish(page);
  await page.goto(`${agentUrl}/versions`);
  await expect(versionRow(page, 2).getByText("Current")).toBeVisible();

  await versionRow(page, 1).getByRole("button", { name: "Roll back to version 1" }).click();
  await page.getByRole("button", { name: "Confirm roll back to version 1" }).click();
  await expect(versionRow(page, 1).getByText("Current")).toBeVisible();
  await expect(versionRow(page, 2).getByText("Current")).toBeHidden();

  await page.goto(agentUrl);
  await expect(page.getByText(/^Audio (ready|pending)/)).toBeVisible();
});
