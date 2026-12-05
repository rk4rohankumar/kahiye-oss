// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import SettingsPage from "@/app/(app)/[tenant]/settings/page";
import { LookupIntegration } from "@/components/settings/LookupIntegration";
import { TenantProvider } from "@/components/shell/TenantContext";
import type { Role } from "@/lib/tenant";

const GET = vi.fn();
let role: Role = "admin";
vi.mock("@/lib/api/resolve", () => ({ resolveTenant: async () => ({ tenantId: "t1", role, status: "active" }) }));
vi.mock("@/lib/api/server", () => ({ serverApi: async () => ({ GET }) }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn(), push: vi.fn() }) }));

const TENANT = "0198a000-0000-7000-8000-000000000001";
const NETWORK = "Could not reach the server. Try again.";
const SECRET = "whsec_test_signing_secret_value";
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const VIEW = {
  id: "0198a000-0000-7000-8000-0000000000d1",
  url: "https://crm.example.test/lookup",
  auth_type: "bearer",
  header_name: null,
  enabled: false,
  conformance_passed_at: null,
  signing_secret: null,
} as const;
const SETTINGS = {
  settings: { default_language: "en-IN", personal_data_enabled: true },
  retention_floor: { from: "2026-01-01T00:00:00Z", days: 30 },
};

let fetchMock: ReturnType<typeof vi.fn>;
beforeEach(() => {
  role = "admin";
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/settings" }, configurable: true });
});
afterEach(() => {
  cleanup();
  GET.mockReset();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

const inTenant = (ui: React.ReactElement, as: Role = "admin") =>
  render(<TenantProvider value={{ tenantId: TENANT, slug: "acme", role: as, status: "active" }}>{ui}</TenantProvider>);

describe("lookup integration card", () => {
  it("shows the signing secret once and hides it after navigation", async () => {
    fetchMock.mockResolvedValue(json(201, { ...VIEW, signing_secret: SECRET }));
    const first = inTenant(<LookupIntegration initial={null} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Endpoint URL"), VIEW.url);
    await user.selectOptions(screen.getByLabelText("Authentication"), "bearer");
    await user.type(screen.getByLabelText("Token"), "tok_1");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(SECRET)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Copy secret" })).toBeTruthy();
    const request = fetchMock.mock.calls[0]![0] as Request;
    expect(request.method).toBe("PUT");
    expect(await request.json()).toEqual({ url: VIEW.url, auth: { type: "bearer", header_name: null, token: "tok_1" } });
    expect(screen.getByText("Needs a passing test")).toBeTruthy();
    expect((screen.getByLabelText("Token") as HTMLInputElement).value).toBe("");
    first.unmount();

    // Back on the page: the server's GET never carries the secret again.
    inTenant(<LookupIntegration initial={VIEW} />);
    expect(screen.queryByText(SECRET)).toBeNull();
    expect(screen.getByText(/Leave blank to keep/)).toBeTruthy();
  });

  it("rotating shows the new secret once with the update warning", async () => {
    fetchMock.mockResolvedValue(json(200, { ...VIEW, signing_secret: SECRET }));
    inTenant(<LookupIntegration initial={VIEW} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Rotate signing secret" }));
    expect(await screen.findByText(SECRET)).toBeTruthy();
    expect(screen.getByText(/Update your endpoint with the new secret before testing/)).toBeTruthy();
    await userEvent.setup().click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(SECRET)).toBeNull();
  });

  it("lists failed conformance cases with their detail", async () => {
    fetchMock.mockResolvedValue(
      json(200, {
        passed: false,
        checked_at: "2026-10-25T10:00:00Z",
        cases: [
          { name: "unknown_number_unmatched", passed: true, detail: "404 in 120 ms" },
          { name: "signed_request_schema_valid", passed: false, detail: "the response is not valid lookup.v1: candidates is required" },
        ],
      }),
    );
    inTenant(<LookupIntegration initial={{ ...VIEW, enabled: true, conformance_passed_at: "2026-10-24T10:00:00Z" }} />);
    expect(screen.getByText("Enabled")).toBeTruthy();
    await userEvent.setup().click(screen.getByRole("button", { name: "Test connection" }));
    const results = await screen.findByRole("list", { name: "Test results" });
    const failed = within(results).getByText("signed_request_schema_valid").closest("li")!;
    expect(failed.textContent).toContain("Fail");
    expect(failed.textContent).toContain("candidates is required");
    expect(within(results).getByText("unknown_number_unmatched").closest("li")!.textContent).toContain("Pass");
    expect(screen.getByText("1 of 2 checks failed.")).toBeTruthy();
    expect(screen.getByText("Enabled")).toBeTruthy();
    expect(new URL((fetchMock.mock.calls[0]![0] as Request).url).pathname).toBe("/api/v1/integrations/lookup/test");
  });

  it("shows progress while testing and keeps Save usable", async () => {
    let finish: (r: Response) => void = () => undefined;
    fetchMock.mockReturnValue(new Promise<Response>((resolve) => (finish = resolve)));
    inTenant(<LookupIntegration initial={VIEW} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Test connection" }));
    expect(screen.getByText(/can take up to 45 seconds/)).toBeTruthy();
    expect(screen.getByRole("progressbar")).toBeTruthy();
    expect((screen.getByRole("button", { name: /Testing/ }) as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByRole("button", { name: "Save" }) as HTMLButtonElement).disabled).toBe(false);
    finish(json(200, { passed: true, checked_at: "2026-10-25T10:00:00Z", cases: [{ name: "a", passed: true, detail: "ok" }] }));
    expect(await screen.findByText("All 1 checks passed.")).toBeTruthy();
    expect(screen.getByText("Enabled")).toBeTruthy();
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("reports a network failure on Test connection and re-enables it", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    inTenant(<LookupIntegration initial={VIEW} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText(NETWORK)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Test connection" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("maps unsafe_url and header errors onto their fields", async () => {
    fetchMock.mockResolvedValue(
      json(422, {
        code: "unsafe_url",
        message: "private.example.test resolves to a blocked address 10.0.0.5",
        errors: [{ loc: ["body", "url"], msg: "private.example.test resolves to a blocked address 10.0.0.5", type: "unsafe_url" }],
      }),
    );
    inTenant(<LookupIntegration initial={VIEW} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/blocked address/)).toBeTruthy();
    expect(screen.getByLabelText("Endpoint URL").getAttribute("aria-invalid")).toBe("true");
    const sent = await (fetchMock.mock.calls[0]![0] as Request).json();
    expect(sent.auth).toEqual({ type: "bearer", header_name: null, token: null });

    fetchMock.mockResolvedValue(
      json(422, {
        code: "validation_failed",
        message: "the request is invalid",
        errors: [{ loc: ["body", "auth", "header_name"], msg: "header X-Kahiye-Key is reserved", type: "reserved_header" }],
      }),
    );
    await user.selectOptions(screen.getByLabelText("Authentication"), "header");
    expect(screen.getByLabelText("Token").hasAttribute("required")).toBe(true);
    await user.type(screen.getByLabelText("Header name"), "X-Kahiye-Key");
    await user.type(screen.getByLabelText("Token"), "tok_2");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("header X-Kahiye-Key is reserved")).toBeTruthy();
    expect(screen.getByLabelText("Header name").getAttribute("aria-invalid")).toBe("true");
    const second = await (fetchMock.mock.calls[1]![0] as Request).json();
    expect(second.auth).toEqual({ type: "header", header_name: "X-Kahiye-Key", token: "tok_2" });
  });
});

describe("settings page", () => {
  const routes = (lookup: unknown) => async (path: string) => {
    if (path === "/v1/integrations/lookup") return lookup;
    if (path === "/v1/api-keys") return { data: [], response: new Response(null, { status: 200 }) };
    return { data: SETTINGS, response: new Response(null, { status: 200 }) };
  };

  it("hides the lookup card from editors", async () => {
    role = "editor";
    GET.mockImplementation(routes({ data: VIEW, response: new Response(null, { status: 200 }) }));
    inTenant(await SettingsPage({ params: Promise.resolve({ tenant: "acme" }) }), "editor");
    expect(screen.queryByRole("heading", { name: "Lookup integration" })).toBeNull();
    expect(GET.mock.calls.map((c) => c[0])).not.toContain("/v1/integrations/lookup");
  });

  it("shows admins the card, empty when not configured", async () => {
    GET.mockImplementation(routes({ data: undefined, error: { code: "not_found", message: "no lookup integration is configured" }, response: new Response(null, { status: 404 }) }));
    inTenant(await SettingsPage({ params: Promise.resolve({ tenant: "acme" }) }));
    expect(screen.getByRole("heading", { name: "Lookup integration" })).toBeTruthy();
    expect(screen.getByText("Not configured")).toBeTruthy();
    expect((screen.getByLabelText("Endpoint URL") as HTMLInputElement).value).toBe("");
  });

  it("shows the gate notice inside the card when personal data is off", async () => {
    const message = "Contacts and lookups are off for this workspace until its data agreement is signed. A platform admin turns them on.";
    GET.mockImplementation(routes({ data: undefined, error: { code: "personal_data_disabled", message }, response: new Response(null, { status: 403 }) }));
    inTenant(await SettingsPage({ params: Promise.resolve({ tenant: "acme" }) }));
    expect(screen.getByText(message)).toBeTruthy();
    expect(screen.queryByLabelText("Endpoint URL")).toBeNull();
  });
});
