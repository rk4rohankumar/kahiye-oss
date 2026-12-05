// @vitest-environment jsdom
import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import AttributesPage from "@/app/(app)/[tenant]/contacts/attributes/page";
import ContactsPage from "@/app/(app)/[tenant]/contacts/page";
import { AttributesForm } from "@/components/contacts/AttributesForm";
import { ImportForm } from "@/components/contacts/ImportForm";
import { AppNav } from "@/components/shell/AppNav";
import { TenantProvider } from "@/components/shell/TenantContext";
import { templateHref, type AttributeDef } from "@/lib/contacts";
import type { Role } from "@/lib/tenant";

const GET = vi.fn();
let role: Role = "editor";
vi.mock("@/lib/api/resolve", () => ({ resolveTenant: async () => ({ tenantId: "t1", role, status: "active" }) }));
vi.mock("@/lib/api/server", () => ({ serverApi: async () => ({ GET }) }));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ refresh: vi.fn() }),
  notFound: () => {
    throw new Error("not found");
  },
}));

const TENANT = "0198a000-0000-7000-8000-000000000001";
const GATE = "Contacts and lookups are off for this workspace until its data agreement is signed. A platform admin turns them on.";
const NETWORK = "Could not reach the server. Try again.";
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const gated = { data: undefined, error: { code: "personal_data_disabled", message: GATE }, response: new Response(null, { status: 403 }) };
const ok = (data: unknown) => ({ data, error: undefined, response: new Response(null, { status: 200 }) });

const CONTACT = {
  id: "0198a000-0000-7000-8000-0000000000c1",
  phone_e164: "+919000000011",
  external_id: "crm-11",
  name: "Asha Rao",
  language: null,
  timezone: null,
  source: "csv",
  calls_count: 3,
  last_called_at: null,
  last_outcome: null,
  attributes: {},
  created_at: "2026-10-20T10:00:00Z",
  updated_at: "2026-10-20T10:00:00Z",
};
const SEGMENT: AttributeDef = { key: "segment", label: "Segment", type: "enum", enum_values: ["basic", "premium"], prompt_visible: true, sensitive: false, pii: false };

let fetchMock: ReturnType<typeof vi.fn>;
beforeEach(() => {
  role = "editor";
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/contacts" }, configurable: true });
});
afterEach(() => {
  cleanup();
  GET.mockReset();
  vi.unstubAllGlobals();
});

const inTenant = (ui: React.ReactElement, as: Role = "editor") =>
  render(<TenantProvider value={{ tenantId: TENANT, slug: "acme", role: as, status: "active" }}>{ui}</TenantProvider>);
const params = Promise.resolve({ tenant: "acme" });

describe("contacts pages", () => {
  it("shows the gate notice on personal_data_disabled", async () => {
    GET.mockResolvedValue(gated);
    inTenant(await ContactsPage({ params, searchParams: Promise.resolve({}) }));
    expect(screen.getByText(GATE)).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.queryByText(/No contacts/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
    cleanup();

    inTenant(await AttributesPage({ params }));
    expect(screen.getByText(GATE)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Save attributes" })).toBeNull();
  });

  it("lists contacts with search filters and a next page link", async () => {
    GET.mockImplementation(async (path: string) => (path === "/v1/contacts" ? ok({ items: [CONTACT], next_cursor: "n1" }) : ok([SEGMENT])));
    inTenant(await ContactsPage({ params, searchParams: Promise.resolve({ phone: "+919000000011" }) }));
    expect(GET).toHaveBeenCalledWith("/v1/contacts", { params: { query: { phone: "+919000000011", external_id: undefined, cursor: undefined } } });
    const row = within(screen.getByRole("table")).getByText("Asha Rao").closest("tr")!;
    expect(row.textContent).toContain("crm-11");
    expect(row.textContent).toContain("csv");
    expect(screen.getByRole("link", { name: "Next page" }).getAttribute("href")).toBe("/acme/contacts?phone=%2B919000000011&cursor=n1");
    expect(screen.getByRole("link", { name: "Download template" }).getAttribute("href")).toBe(templateHref(["segment"]));
    expect(screen.queryByRole("button", { name: /delete/i })).toBeNull();
  });

  it("alerts and offers no template when the attributes fail to load", async () => {
    const failed = { data: undefined, error: { code: "x", message: "boom" }, response: new Response(null, { status: 500 }) };
    GET.mockImplementation(async (path: string) => (path === "/v1/contacts" ? ok({ items: [], next_cursor: null }) : failed));
    inTenant(await ContactsPage({ params, searchParams: Promise.resolve({}) }));
    expect(screen.getByText(/Could not load the contact attributes/).closest("[role=alert]")).toBeTruthy();
    expect(screen.queryByRole("link", { name: "Download template" })).toBeNull();
    expect(screen.getByRole("button", { name: "Import" })).toBeTruthy();
  });

  it("analysts read contacts without the import form", async () => {
    role = "analyst";
    GET.mockResolvedValue(ok({ items: [], next_cursor: null }));
    inTenant(await ContactsPage({ params, searchParams: Promise.resolve({}) }), "analyst");
    expect(screen.getByText("No contacts match.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Import" })).toBeNull();
  });

  it("refuses viewers", async () => {
    role = "viewer";
    await expect(ContactsPage({ params, searchParams: Promise.resolve({}) })).rejects.toThrow("not found");
    expect(GET).not.toHaveBeenCalled();
  });

  it("nav shows Contacts to analysts but not viewers", () => {
    render(<AppNav slug="acme" role="analyst" />);
    expect(screen.getByRole("link", { name: "Contacts" }).getAttribute("href")).toBe("/acme/contacts");
    cleanup();
    render(<AppNav slug="acme" role="viewer" />);
    expect(screen.queryByRole("link", { name: "Contacts" })).toBeNull();
  });

  it("template is a data URL of the header row", () => {
    expect(decodeURIComponent(templateHref(["segment", "plan"]).split(",").slice(1).join(","))).toBe("phone,external_id,name,language,timezone,segment,plan\r\n");
  });
});

describe("import form", () => {
  const REPORT = {
    inserted: 2,
    updated: 1,
    adopted: 0,
    merged: 0,
    rejected: 1,
    ignored_columns: ["notes", "owner"],
    issues: [{ row: 4, field: "phone", code: "phone_invalid", message: "Enter a 10-digit Indian number or a full +91 number." }],
  };

  async function upload() {
    const user = userEvent.setup();
    await user.upload(screen.getByLabelText("CSV file"), new File(["phone\n+919000000011\n"], "contacts.csv", { type: "text/csv" }));
    await user.click(screen.getByRole("button", { name: "Import" }));
  }

  it("uploads the file as multipart and renders the issues table", async () => {
    fetchMock.mockResolvedValue(json(200, REPORT));
    inTenant(<ImportForm attributeKeys={[]} />);
    await upload();
    const issues = await screen.findByRole("table", { name: "Rows with problems" });
    const request = fetchMock.mock.calls[0]![0] as Request;
    expect(request.method).toBe("POST");
    expect(new URL(request.url).pathname).toBe("/api/v1/contacts/import");
    expect(request.headers.get("content-type")).toMatch(/^multipart\/form-data; boundary=/);
    expect(request.headers.get("X-Kahiye-Tenant")).toBe(TENANT);
    const sent = await request.text();
    // jsdom's File crosses into Node's FormData as a Blob, so the test checks the part, not the file name.
    expect(sent).toContain('Content-Disposition: form-data; name="file"; filename=');
    expect(sent).toContain("Content-Type: text/csv");
    const row = within(issues).getAllByRole("row")[1]!;
    expect(within(row).getAllByRole("cell").map((c) => c.textContent)).toEqual(["4", "phone", "Enter a 10-digit Indian number or a full +91 number."]);
    expect(screen.getAllByText(/Ignored columns/)).toHaveLength(1);
    expect(screen.getByText(/Ignored columns/).textContent).toContain("notes, owner");
    expect(screen.getByText("Inserted").nextElementSibling?.textContent).toBe("2");
  });

  it("shows the server message for an invalid file", async () => {
    fetchMock.mockResolvedValue(json(422, { code: "csv_invalid", message: "The header row needs a phone column." }));
    inTenant(<ImportForm attributeKeys={[]} />);
    await upload();
    expect(await screen.findByText("The header row needs a phone column.")).toBeTruthy();
  });

  it("refuses a file over 10 MB without uploading it", async () => {
    inTenant(<ImportForm attributeKeys={[]} />);
    const user = userEvent.setup();
    const big = new File(["phone\n"], "big.csv", { type: "text/csv" });
    Object.defineProperty(big, "size", { value: 10 * 1024 * 1024 + 1 });
    await user.upload(screen.getByLabelText("CSV file"), big);
    await user.click(screen.getByRole("button", { name: "Import" }));
    expect(await screen.findByText("The file is larger than 10 MB.")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalled();
    expect((screen.getByRole("button", { name: "Import" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("reports a network failure and re-enables Import", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    inTenant(<ImportForm attributeKeys={[]} />);
    await upload();
    expect(await screen.findByText(NETWORK)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Import" }) as HTMLButtonElement).disabled).toBe(false);
  });
});

describe("attributes form", () => {
  it("saves the full list with enum values and flags", async () => {
    fetchMock.mockImplementation(async (req: Request) => json(200, await req.clone().json()));
    inTenant(<AttributesForm initial={[SEGMENT]} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Add attribute" }));
    const second = screen.getByRole("group", { name: "Attribute 2" });
    await user.type(within(second).getByLabelText("Key"), "plan");
    await user.type(within(second).getByLabelText("Label"), "Plan");
    await user.click(within(second).getByLabelText("Personal data"));
    await user.click(screen.getByRole("button", { name: "Save attributes" }));
    expect(await screen.findByText("Attributes saved.")).toBeTruthy();
    const request = fetchMock.mock.calls[0]![0] as Request;
    expect(request.method).toBe("PUT");
    expect(await request.json()).toEqual([
      SEGMENT,
      { key: "plan", label: "Plan", type: "string", enum_values: null, prompt_visible: false, sensitive: false, pii: true },
    ]);
  });

  it("maps attribute_in_use to the rule names", async () => {
    fetchMock.mockResolvedValue(json(409, { code: "attribute_in_use", message: "Routing rules use these attributes: segment (rules: VIP callers, Night shift)." }));
    inTenant(<AttributesForm initial={[SEGMENT]} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Remove segment" }));
    await user.click(screen.getByRole("button", { name: "Save attributes" }));
    const alert = (await screen.findByText(/VIP callers/)).closest("[role=alert]")!;
    expect(alert.textContent).toContain("Night shift");
  });

  it("maps 422 errors onto the row fields", async () => {
    fetchMock.mockResolvedValue(
      json(422, { code: "validation_failed", message: "the request is invalid", errors: [{ loc: ["body", 0, "key"], msg: "segment is declared twice", type: "duplicate_key" }] }),
    );
    inTenant(<AttributesForm initial={[SEGMENT]} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Save attributes" }));
    const key = within(screen.getByRole("group", { name: "Attribute 1" })).getByLabelText("Key");
    expect(await screen.findByText("segment is declared twice")).toBeTruthy();
    expect(key.getAttribute("aria-invalid")).toBe("true");
  });

  it("keeps a field error on its own row when rows are removed or added", async () => {
    const PLAN: AttributeDef = { key: "plan", label: "Plan", type: "string", enum_values: null, prompt_visible: false, sensitive: false, pii: false };
    fetchMock.mockResolvedValue(
      json(422, { code: "validation_failed", message: "the request is invalid", errors: [{ loc: ["body", 1, "key"], msg: "plan is reserved", type: "x" }] }),
    );
    inTenant(<AttributesForm initial={[SEGMENT, PLAN]} />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Save attributes" }));
    expect(await screen.findByText("plan is reserved")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Remove segment" }));
    const only = screen.getByRole("group", { name: "Attribute 1" });
    expect((within(only).getByLabelText("Key") as HTMLInputElement).value).toBe("plan");
    expect(within(only).getByText("plan is reserved")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Add attribute" }));
    expect(within(screen.getByRole("group", { name: "Attribute 2" })).queryByText("plan is reserved")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Remove plan" }));
    expect(screen.queryByText("plan is reserved")).toBeNull();
  });

  it("reports a network failure and keeps Save usable", async () => {
    fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));
    inTenant(<AttributesForm initial={[SEGMENT]} />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Save attributes" }));
    expect(await screen.findByText(NETWORK)).toBeTruthy();
    expect((screen.getByRole("button", { name: "Save attributes" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("is read-only for analysts", () => {
    inTenant(<AttributesForm initial={[SEGMENT]} />, "analyst");
    expect(screen.queryByRole("button", { name: "Save attributes" })).toBeNull();
    expect((within(screen.getByRole("group", { name: "Attribute 1" })).getByLabelText("Key") as HTMLInputElement).disabled).toBe(true);
  });
});
