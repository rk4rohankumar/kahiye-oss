import { expect, test, type Page } from "@playwright/test";
import { appendRules, ensureAttribute, ensureJourneyAgent, freshPhones, ownerApi, runId, upsertContacts } from "./api.ts";
import { memberPage } from "./members.ts";
import { STATE, TENANT } from "./stack.ts";

// The simulator's date-time input is the browser's local time; pin it to the tenant's zone so 12:00 is noon there on any runner.
test.use({ storageState: STATE.owner, timezoneId: "Asia/Kolkata" });

const ruleCards = (page: Page) => page.getByRole("region", { name: /^Rule \d+: / });
const rule = (page: Page, n: number, name: string) => page.getByRole("region", { name: `Rule ${n}: ${name}`, exact: true });

test.describe("editor", () => {
  const run = runId();
  const tier = { key: `tier_${run}`, type: "enum", enum_values: ["premium", "standard"], label: `Tier ${run}` };
  const premiumName = `Premium ${run}`;
  const nightName = `Night ${run}`;
  let phone: string;

  test.beforeAll(async () => {
    const api = await ownerApi();
    await ensureJourneyAgent(api);
    await ensureAttribute(api, tier);
    [phone] = (await freshPhones(api, 1)) as [string];
    await upsertContacts(api, [{ phone, name: `Routing premium ${run}`, attributes: { [tier.key]: "premium" } }]);
    await api.dispose();
  });

  test("an editor builds two rules, reorders them by keyboard and the simulator follows", async ({ browser }) => {
    const { page, close } = await memberPage(browser, "editor", "routing-editor");
    await page.goto(`/${TENANT}/routing`);
    await expect(page.getByRole("heading", { name: "Rules", level: 2, exact: true })).toBeVisible();
    const before = await ruleCards(page).count();
    const [p, n] = [before + 1, before + 2];

    await page.getByRole("button", { name: "Add rule" }).click();
    await rule(page, p, "unnamed").getByLabel("Name", { exact: true }).fill(premiumName);
    const premium = rule(page, p, premiumName);
    await premium.getByLabel("Field", { exact: true }).selectOption({ label: tier.label });
    await premium.getByLabel("Operator", { exact: true }).selectOption("eq");
    await premium.getByLabel("Value", { exact: true }).selectOption("premium");
    await premium.getByLabel("Agent", { exact: true }).selectOption({ label: "Journey Agent" });

    await page.getByRole("button", { name: "Add rule" }).click();
    await rule(page, n, "unnamed").getByLabel("Name", { exact: true }).fill(nightName);
    const night = rule(page, n, nightName);
    await night.getByLabel("Field", { exact: true }).selectOption({ label: "Local time" });
    await expect(night.getByLabel("Operator", { exact: true })).toHaveValue("time_between");
    await night.getByLabel("From", { exact: true }).fill("22:00");
    await night.getByLabel("To", { exact: true }).fill("06:00");

    // Keyboard path: focus Move up and press Enter; focus stays on Move up (or Move down once the rule is first).
    await night.getByRole("button", { name: `Move up: ${nightName}` }).focus();
    await page.keyboard.press("Enter");
    await expect(rule(page, p, nightName)).toBeVisible();
    await expect(rule(page, n, premiumName)).toBeVisible();
    await expect(page.getByRole("button", { name: `Move ${before === 0 ? "down" : "up"}: ${nightName}` })).toBeFocused();
    await expect(page.getByRole("status").filter({ hasText: `Moved ${nightName} to position ${p} of ${n}.` })).toBeAttached();

    await page.getByRole("button", { name: "Save rules" }).click();
    await expect(page.getByText("Rules saved.")).toBeVisible();

    await page.reload();
    await expect(rule(page, p, nightName).getByLabel("From", { exact: true })).toHaveValue("22:00");
    await expect(rule(page, p, nightName).getByLabel("To", { exact: true })).toHaveValue("06:00");
    await expect(rule(page, n, premiumName).getByLabel("Value", { exact: true })).toHaveValue("premium");

    const simulator = page.getByRole("region", { name: "Simulator" });
    await simulator.getByLabel("Direction", { exact: true }).selectOption("inbound");
    await simulator.getByLabel("Caller phone", { exact: true }).fill(phone);
    await simulator.getByLabel("Date and time", { exact: true }).fill("2026-10-26T12:00");
    await simulator.getByRole("button", { name: "Run" }).click();
    const decision = (term: string) => simulator.locator("dl > div").filter({ has: page.locator("dt", { hasText: `${term}:` }) }).locator("dd");
    await expect(decision("Chosen by")).toHaveText("A rule (rank 3)");
    await expect(decision("Agent")).toHaveText("Journey Agent");
    // Rules other journeys saved come first and cannot match this fresh contact; ours are the last two checked.
    const trace = simulator.getByRole("table", { name: "Rule trace" }).locator("tbody tr");
    await expect(trace.nth(-2).locator("td").nth(0)).toHaveText(nightName);
    await expect(trace.nth(-2).locator("td").nth(1)).toHaveText("No");
    await expect(trace.nth(-1).locator("td").nth(0)).toHaveText(premiumName);
    await expect(trace.nth(-1).locator("td").nth(1)).toHaveText("Yes");
    await close();
  });
});

test.describe("viewer", () => {
  const name = `Viewer ${runId()}`;

  test.beforeAll(async () => {
    const api = await ownerApi();
    const agentId = await ensureJourneyAgent(api);
    // Outbound only: it never matches the editor journey's inbound simulation.
    await appendRules(api, [{ name, conditions: { all: [{ field: "call.direction", op: "eq", value: "outbound" }] }, agent_id: agentId }]);
    await api.dispose();
  });

  test("a viewer sees the rules read-only", async ({ browser }) => {
    const { page, close } = await memberPage(browser, "viewer", "routing-viewer");
    await page.goto(`/${TENANT}/routing`);
    await expect(page.getByText("You can view the rules. Editors and admins can change them.")).toBeVisible();
    const card = page.getByRole("region", { name: new RegExp(`^Rule \\d+: ${name}$`) });
    await expect(card.getByLabel("Name", { exact: true })).toHaveValue(name);
    await expect(card.getByLabel("Name", { exact: true })).toBeDisabled();
    await expect(card.getByLabel("Agent", { exact: true })).toBeDisabled();
    await expect(card.getByLabel("Field", { exact: true })).toBeDisabled();
    await expect(page.getByLabel("Default agent", { exact: true })).toBeDisabled();
    for (const button of ["Save rules", "Add rule", `Move up: ${name}`, `Move down: ${name}`, `Delete rule: ${name}`, "Add condition"]) {
      await expect(page.getByRole("button", { name: button })).toHaveCount(0);
    }
    await expect(page.getByRole("img", { name: /Drag handle/ })).toHaveCount(0);
    await expect(page.getByRole("region", { name: "Simulator" })).toHaveCount(0);
    // Viewers have config:read but not contacts:read (lib/permissions.json), so the nav has Routing and no Contacts.
    const nav = page.getByRole("navigation", { name: "Main" });
    await expect(nav.getByRole("link", { name: "Routing", exact: true })).toBeVisible();
    await expect(nav.getByRole("link", { name: "Contacts", exact: true })).toHaveCount(0);
    await close();
  });
});
