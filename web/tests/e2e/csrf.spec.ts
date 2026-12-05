import { expect, request, test } from "@playwright/test";
import { apiAs, readStack, STATE, tenantIdOf } from "./stack.ts";

test.use({ storageState: STATE.owner });

test("a cross-site form POST is refused by the origin check", async ({ page }) => {
  const { webUrl } = readStack();
  const owner = await apiAs(STATE.owner);
  const api = await apiAs(STATE.owner, await tenantIdOf(owner));
  const before = await (await api.get("/api/v1/agents")).json();

  const otherPort = Number(new URL(webUrl).port) === 65535 ? 65534 : Number(new URL(webUrl).port) + 1;
  const attack = `http://localhost:${otherPort}/attack.html`;
  const target = `${webUrl}/api/v1/agents`;
  await page.route(attack, (route) =>
    route.fulfill({
      contentType: "text/html",
      body: `<!doctype html><html lang="en"><title>attack</title><body>
        <form id="f" method="POST" action="${target}" enctype="text/plain">
          <input name='{"name":"pwned","slug":"pwned","config":{},"x":"' value='"}'>
        </form><script>document.getElementById("f").submit()</script></body></html>`,
    }),
  );
  const refused = page.waitForResponse((r) => r.url() === target && r.request().method() === "POST");
  await page.goto(attack);
  const response = await refused;
  expect(response.status()).toBe(403);
  expect(((await response.json()) as { code: string }).code).toBe("origin_refused");

  expect(await (await api.get("/api/v1/agents")).json()).toEqual(before);
  await api.dispose();
  await owner.dispose();
});

test("a same-origin cookie POST without the CSRF header is refused", async () => {
  const { webUrl } = readStack();
  const owner = await apiAs(STATE.owner);
  const tenantId = await tenantIdOf(owner);
  const api = await apiAs(STATE.owner, tenantId);
  const before = await (await api.get("/api/v1/agents")).json();

  const bare = await request.newContext({ baseURL: webUrl, storageState: STATE.owner, extraHTTPHeaders: { Origin: webUrl, "X-Kahiye-Tenant": tenantId } });
  const response = await bare.post("/api/v1/agents", { data: { name: "pwned", slug: "pwned", config: {} } });
  expect(response.status()).toBe(403);
  expect(((await response.json()) as { code: string }).code).toBe("csrf_failed");

  expect(await (await api.get("/api/v1/agents")).json()).toEqual(before);
  await bare.dispose();
  await api.dispose();
  await owner.dispose();
});
