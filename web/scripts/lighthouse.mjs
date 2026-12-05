import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { chromium } from "@playwright/test";
import * as chromeLauncher from "chrome-launcher";
import lighthouse from "lighthouse";
import { CATEGORIES, verdict } from "./lighthouse-gate.ts";

const OWNER = { email: "owner@example.test", password: "Tenant lead pass 42" };
const TENANT = "acme";
const OUT = ".lighthouse";
const RUNS = 3;

const { webUrl } = JSON.parse(readFileSync("test-results/stack.json", "utf8"));

const login = await fetch(`${webUrl}/api/v1/auth/login`, {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify(OWNER),
});
if (!login.ok) throw new Error(`login failed: ${login.status} ${await login.text()}`);
const cookie = login.headers
  .getSetCookie()
  .map((c) => c.split(";")[0])
  .join("; ");

async function get(path, tenantId) {
  const response = await fetch(`${webUrl}/api/v1${path}`, { headers: { cookie, ...(tenantId ? { "X-Kahiye-Tenant": tenantId } : {}) } });
  if (!response.ok) throw new Error(`GET ${path}: ${response.status}`);
  return response.json();
}

const me = await get("/me");
const tenantId = me.memberships.find((m) => m.slug === TENANT).tenant_id;
const persona = (await get("/personas", tenantId)).find((p) => p.slug === "journey_persona");
const agent = (await get("/agents", tenantId)).find((a) => a.slug === "journey_agent");
if (!persona || !agent) throw new Error("run the builder journey first (PW_KEEP_STACK=1 yarn e2e)");

const pages = [
  ["personas", `/${TENANT}/personas`],
  ["persona", `/${TENANT}/personas/${persona.id}`],
  ["agents", `/${TENANT}/agents`],
  ["agent", `/${TENANT}/agents/${agent.id}`],
  ["agent-flow", `/${TENANT}/agents/${agent.id}/flow`],
  ["routing", `/${TENANT}/routing`],
  ["contacts", `/${TENANT}/contacts`],
  ["contacts-attributes", `/${TENANT}/contacts/attributes`],
];

mkdirSync(OUT, { recursive: true });
const chrome = await chromeLauncher.launch({ chromePath: chromium.executablePath(), chromeFlags: ["--headless=new", "--no-sandbox"] });
let failed = false;
try {
  for (const [name, path] of pages) {
    // Shared CI runners swing performance by several points run to run; gate the median run.
    const runs = [];
    for (let i = 0; i < RUNS; i++) {
      const run = await lighthouse(
        `${webUrl}${path}`,
        { port: chrome.port, output: "html", logLevel: "error", onlyCategories: CATEGORIES, extraHeaders: { Cookie: cookie } },
      );
      if (!run) throw new Error(`no lighthouse result for ${path}`);
      runs.push(run);
    }
    runs.sort((a, b) => (a.lhr.categories.performance?.score ?? 0) - (b.lhr.categories.performance?.score ?? 0));
    const result = runs[Math.floor(runs.length / 2)];
    writeFileSync(`${OUT}/${name}.html`, result.report);
    writeFileSync(`${OUT}/${name}.json`, JSON.stringify(result.lhr, null, 2));
    const { ok, line, reasons } = verdict(result.lhr, path);
    if (!ok) failed = true;
    console.log(`${ok ? "ok  " : "FAIL"} ${path}  ${line}`);
    for (const reason of reasons) console.log(`     ${reason}`);
  }
} finally {
  chrome.kill();
}
process.exit(failed ? 1 : 0);
