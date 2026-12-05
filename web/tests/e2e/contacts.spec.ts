import { expect, test } from "@playwright/test";
import { appendRules, ensureAttribute, ensureJourneyAgent, freshPhones, ownerApi, runId } from "./api.ts";
import { memberPage } from "./members.ts";
import { STATE, TENANT } from "./stack.ts";

test("an editor declares an attribute and imports a CSV with one bad row", async ({ browser }) => {
  const run = runId();
  const key = `grade_${run}`;
  const api = await ownerApi();
  const [first, second] = (await freshPhones(api, 2)) as [string, string];
  await api.dispose();
  const { page, close } = await memberPage(browser, "editor", "contacts-editor");

  await page.goto(`/${TENANT}/contacts/attributes`);
  await expect(page.getByRole("heading", { name: "Contact attributes", level: 1 })).toBeVisible();
  await page.getByRole("button", { name: "Add attribute" }).click();
  const added = page.getByRole("group", { name: /^Attribute \d+$/ }).last();
  await added.getByLabel("Key", { exact: true }).fill(key);
  await added.getByLabel("Label", { exact: true }).fill(`Grade ${run}`);
  await added.getByLabel("Type", { exact: true }).selectOption("enum");
  await added.getByLabel("Enum values", { exact: true }).fill("premium, standard");
  await page.getByRole("button", { name: "Save attributes" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Attributes saved." })).toBeVisible();
  await page.reload();
  const saved = page.getByRole("group").filter({ has: page.getByRole("button", { name: `Remove ${key}`, exact: true }) });
  await expect(saved.getByLabel("Enum values", { exact: true })).toHaveValue("premium, standard");

  await page.goto(`/${TENANT}/contacts`);
  // Spreadsheet line numbers: the header is line 1, so the third data row ("abc") is row 4.
  const csv = `phone,name,${key}\n${first},Premium ${run},premium\n${second},Standard ${run},standard\nabc,Not a phone ${run},standard\n`;
  await page.getByLabel("CSV file", { exact: true }).setInputFiles({ name: "contacts.csv", mimeType: "text/csv", buffer: Buffer.from(csv) });
  await page.getByRole("button", { name: "Import" }).click();
  const result = page.getByRole("region", { name: "Import finished" });
  await expect(result).toBeVisible();
  const count = (label: string) => result.locator("dl > div").filter({ has: page.locator("dt", { hasText: new RegExp(`^${label}$`) }) }).locator("dd");
  await expect(count("Inserted")).toHaveText("2");
  await expect(count("Updated")).toHaveText("0");
  await expect(count("Rejected")).toHaveText("1");
  const issues = result.getByRole("table", { name: "Rows with problems" }).locator("tbody tr");
  await expect(issues).toHaveCount(1);
  await expect(issues.first().locator("td")).toHaveText(["4", "phone", /^Not a phone number/]);
  await expect(result.getByText(/Ignored columns/)).toHaveCount(0);

  for (const [phone, name] of [[first, `Premium ${run}`], [second, `Standard ${run}`]] as const) {
    await page.goto(`/${TENANT}/contacts?phone=${encodeURIComponent(phone)}`);
    await expect(page.getByRole("table", { name: "Contacts" }).getByRole("row", { name: new RegExp(`${name} \\${phone}`) })).toBeVisible();
  }
  await close();
});

test("removing an attribute a routing rule uses is refused with the rule's name", async ({ browser }) => {
  const run = runId();
  const key = `aux_${run}`;
  const ruleName = `Uses aux ${run}`;
  const api = await ownerApi();
  await ensureAttribute(api, { key, type: "string", label: `Aux ${run}` });
  // No contact carries this attribute, so the rule never matches another journey's simulation.
  await appendRules(api, [{ name: ruleName, conditions: { all: [{ field: `callee.attributes.${key}`, op: "eq", value: "x" }] }, agent_id: await ensureJourneyAgent(api) }]);
  await api.dispose();
  const { page, close } = await memberPage(browser, "editor", "contacts-in-use");

  await page.goto(`/${TENANT}/contacts/attributes`);
  await page.getByRole("button", { name: `Remove ${key}`, exact: true }).click();
  await expect(page.getByRole("button", { name: `Remove ${key}`, exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "Save attributes" }).click();
  await expect(page.getByRole("alert").filter({ hasText: `${key} (rules: ${ruleName})` })).toBeVisible();
  await expect(page.getByRole("status").filter({ hasText: "Attributes saved." })).toHaveCount(0);

  await page.reload();
  const kept = page.getByRole("group").filter({ has: page.getByRole("button", { name: `Remove ${key}`, exact: true }) });
  await expect(kept.getByLabel("Label", { exact: true })).toHaveValue(`Aux ${run}`);
  await close();
});

test("a tenant without the data agreement sees the gate notice", async ({ browser }) => {
  const context = await browser.newContext({ storageState: STATE.zeta });
  const page = await context.newPage();
  for (const path of ["/zeta/contacts", "/zeta/contacts/attributes"]) {
    await page.goto(path);
    await expect(page.getByText("Contacts and lookups are turned off")).toBeVisible();
    await expect(page.getByText(/until its data agreement is signed/)).toBeVisible();
    await expect(page.getByLabel("CSV file")).toHaveCount(0);
    await expect(page.getByRole("button", { name: "Add attribute" })).toHaveCount(0);
  }
  // The journey tenant has the agreement, so the same page shows its content there.
  const acme = await browser.newContext({ storageState: STATE.owner });
  const acmePage = await acme.newPage();
  await acmePage.goto(`/${TENANT}/contacts`);
  await expect(acmePage.getByRole("heading", { name: "Import contacts" })).toBeVisible();
  await expect(acmePage.getByText("Contacts and lookups are turned off")).toHaveCount(0);
  await Promise.all([acme.close(), context.close()]);
});
