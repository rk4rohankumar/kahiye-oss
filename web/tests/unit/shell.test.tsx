// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiKeyPanel } from "@/components/settings/ApiKeyPanel";
import { TenantSettingsForm } from "@/components/settings/TenantSettingsForm";
import { InviteForm } from "@/components/members/InviteForm";
import { MemberTable } from "@/components/members/MemberTable";
import { UserMenu } from "@/components/shell/UserMenu";
import { AppNav } from "@/components/shell/AppNav";
import { TenantProvider } from "@/components/shell/TenantContext";
import { TenantSwitcher } from "@/components/shell/TenantSwitcher";

const push = vi.fn();
vi.mock("next/navigation", () => ({ useRouter: () => ({ push, refresh: vi.fn() }) }));

let fetchMock: ReturnType<typeof vi.fn>;
const json = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
const TENANT = "0198a000-0000-7000-8000-000000000001";

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme/settings" }, configurable: true });
});
afterEach(() => {
  cleanup();
  push.mockReset();
  vi.unstubAllGlobals();
});

const inTenant = (ui: React.ReactNode, role: "owner" | "editor" = "owner", status = "active") =>
  render(<TenantProvider value={{ tenantId: TENANT, slug: "acme", role, status }}>{ui}</TenantProvider>);

describe("app shell", () => {
  it("nav hides Members and Audit from an editor", () => {
    render(<AppNav slug="acme" role="editor" />);
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(nav.textContent).toContain("Agents");
    expect(nav.textContent).toContain("Settings");
    expect(screen.queryByRole("link", { name: "Members" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Audit" })).toBeNull();
  });

  it("switcher lists memberships and navigates on change", async () => {
    render(
      <TenantSwitcher
        current="acme"
        entries={[
          { slug: "acme", status: "active" },
          { slug: "globex", status: "frozen" },
        ]}
      />,
    );
    const select = screen.getByLabelText("Workspace");
    expect(screen.getByRole("option", { name: "globex (frozen)" })).toBeTruthy();
    await userEvent.setup().selectOptions(select, "globex");
    expect(push).toHaveBeenCalledWith("/globex/agents");
  });

  it("settings form shows retention_below_floor on the recordings field", async () => {
    fetchMock.mockResolvedValue(
      json(422, {
        code: "retention_below_floor",
        message: "retention is below the legal floor",
        errors: [{ loc: ["body", "retention", "recordings_days"], msg: "must be at least 180 days", type: "retention_below_floor" }],
      }),
    );
    const view = {
      settings: { retention: { recordings_days: 90, transcripts_days: 365 }, recording_default: "on", brand: {} },
      legal_name: "Acme",
      timezone: "Asia/Kolkata",
      default_locale: "en-IN",
      retention_floor: { from: "2027-01-01", days: 180, applies: true },
    } as never;
    inTenant(<TenantSettingsForm view={view} />);
    expect(screen.getByText("From 1 Jan 2027, retention cannot be shorter than 180 days.")).toBeTruthy();
    await userEvent.setup().click(screen.getByRole("button", { name: "Save settings" }));
    const field = await screen.findByLabelText("Keep recordings for (days)");
    await waitFor(() => expect(field.getAttribute("aria-invalid")).toBe("true"));
    expect(screen.getByText("must be at least 180 days")).toBeTruthy();
  });

  it("api key secret is shown once and cleared after dismiss", async () => {
    const key = { id: "k1", prefix: "kh_abc", name: "ci", scopes: ["read"], created_at: "2026-10-23T00:00:00Z", last_used_at: null, revoked_at: null };
    fetchMock.mockResolvedValue(json(201, { key, secret: "kh_abc.SECRET-VALUE" }));
    inTenant(<ApiKeyPanel initial={[]} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Key name"), "ci");
    await user.click(screen.getByRole("button", { name: "Create key" }));
    expect(await screen.findByText("kh_abc.SECRET-VALUE")).toBeTruthy();
    expect(screen.getByText(/shown only once/)).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText("kh_abc.SECRET-VALUE")).toBeNull();
    expect(JSON.stringify(window.localStorage)).not.toContain("SECRET");
  });

  it("frozen workspaces disable writes", () => {
    inTenant(<ApiKeyPanel initial={[]} />, "owner", "frozen");
    expect(screen.queryByRole("button", { name: "Create key" })).toBeNull();
  });

  const member = { user_id: "u2", email: "b@example.test", display_name: null, status: "active", role: "viewer", created_at: "2026-10-01T00:00:00Z" };

  it("frozen workspaces disable member writes and invites", () => {
    inTenant(
      <>
        <MemberTable members={[member]} currentUserId="u1" />
        <InviteForm />
      </>,
      "owner",
      "frozen",
    );
    expect(screen.queryByRole("button", { name: /^Remove/ })).toBeNull();
    expect(screen.queryByLabelText("Role for b@example.test")).toBeNull();
    expect((screen.getByRole("button", { name: "Send invitation" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("remove asks for confirmation and shows a network failure", async () => {
    fetchMock.mockRejectedValue(new TypeError("fetch failed"));
    inTenant(<MemberTable members={[member]} currentUserId="u1" />);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /^Remove/ }));
    expect(fetchMock).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: /^Confirm remove/ }));
    expect((await screen.findByRole("alert")).textContent).toBe("Could not reach the server. Try again.");
  });

  it("revoke and sign out report network failures", async () => {
    fetchMock.mockRejectedValue(new TypeError("fetch failed"));
    const key = { id: "k1", prefix: "kh_abc", name: "ci", scopes: ["read"], created_at: "2026-10-23T00:00:00Z", last_used_at: null, revoked_at: null };
    inTenant(
      <>
        <ApiKeyPanel initial={[key]} />
        <UserMenu email="a@example.test" />
      </>,
    );
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /^Revoke/ }));
    expect(await screen.findByText("Could not reach the server. Try again.")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(screen.getAllByText("Could not reach the server. Try again.")).toHaveLength(2));
  });

  it("sign out stays put and shows the server's error when the logout is refused", async () => {
    const assign = vi.fn();
    Object.defineProperty(window, "location", { value: { href: "", pathname: "/acme", assign }, configurable: true });
    fetchMock.mockResolvedValue(json(503, { code: "unavailable", message: "sign-out is unavailable" }));
    render(<UserMenu email="a@example.test" />);
    await userEvent.setup().click(screen.getByRole("button", { name: "Sign out" }));
    expect((await screen.findByRole("alert")).textContent).toBe("sign-out is unavailable");
    expect(assign).not.toHaveBeenCalled();
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    await userEvent.setup().click(screen.getByRole("button", { name: "Sign out" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("/login"));
  });
});
