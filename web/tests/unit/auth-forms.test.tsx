// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AcceptInviteForm } from "@/components/auth/AcceptInviteForm";
import { LoginForm } from "@/components/auth/LoginForm";
import { ResetConfirmForm } from "@/components/auth/ResetConfirmForm";
import { RESET_SENT, ResetRequestForm } from "@/components/auth/ResetRequestForm";
import { safeNext } from "@/lib/auth";

let fetchMock: ReturnType<typeof vi.fn>;
const assign = vi.fn();
const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json", ...headers } });

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "location", { value: { assign, href: "", pathname: "/login" }, configurable: true });
});
afterEach(() => {
  cleanup();
  assign.mockReset();
  vi.unstubAllGlobals();
});

async function signIn(next?: string) {
  const user = userEvent.setup();
  render(<LoginForm next={next} />);
  await user.type(screen.getByLabelText("Email"), "a@example.test");
  await user.type(screen.getByLabelText("Password"), "whatever password");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("auth forms", () => {
  it("login shows the single invalid-credentials message for any 401", async () => {
    fetchMock.mockResolvedValue(json(401, { code: "invalid_credentials", message: "invalid email or password" }));
    await signIn();
    expect((await screen.findByRole("alert")).textContent).toBe("Invalid email or password.");
    expect(assign).not.toHaveBeenCalled();
    expect(window.location.href).toBe("");
  });

  it("login refuses an off-site next parameter", async () => {
    fetchMock.mockResolvedValue(json(200, { user: {}, memberships: [] }));
    await signIn("//evil.test");
    await waitFor(() => expect(assign).toHaveBeenCalledWith("/"));
    expect(safeNext("https://evil.test")).toBe("/");
    expect(safeNext("/\\evil.test")).toBe("/");
    expect(safeNext("/acme/agents?x=1")).toBe("/acme/agents?x=1");
  });

  it("accept invite maps a breached password onto the password field", async () => {
    fetchMock.mockResolvedValue(
      json(422, {
        code: "password_rejected",
        message: "this password appears in a list of commonly used passwords",
        errors: [{ loc: ["body", "password"], msg: "this password appears in a list of commonly used passwords", type: "breached" }],
      }),
    );
    const user = userEvent.setup();
    render(<AcceptInviteForm token="tok" />);
    await user.type(screen.getByLabelText("Your name"), "Ana");
    await user.type(screen.getByLabelText("Choose a password"), "password1234");
    await user.click(screen.getByRole("button", { name: "Create account" }));
    const field = await screen.findByLabelText("Choose a password");
    await waitFor(() => expect(field.getAttribute("aria-invalid")).toBe("true"));
    expect(document.getElementById("password-error")?.textContent).toContain("commonly used");
  });

  it("reset request shows the same text for 202 and unknown emails", async () => {
    for (const status of [202, 200]) {
      fetchMock.mockResolvedValueOnce(json(status, { accepted: true }));
      const user = userEvent.setup();
      const { unmount } = render(<ResetRequestForm />);
      await user.type(screen.getByLabelText("Email"), "nobody@example.test");
      await user.click(screen.getByRole("button", { name: "Send reset link" }));
      expect((await screen.findByRole("status")).textContent).toBe(RESET_SENT);
      unmount();
    }
  });

  it("429 shows the retry minutes from Retry-After", async () => {
    fetchMock.mockResolvedValue(json(429, { code: "rate_limited", message: "too many attempts; try again later" }, { "Retry-After": "290" }));
    await signIn();
    expect((await screen.findByRole("alert")).textContent).toBe("Too many attempts. Try again in 5 minutes.");
  });

  it("reset request shows no confirmation on a server error", async () => {
    fetchMock.mockResolvedValue(json(500, { code: "internal", message: "boom" }));
    const user = userEvent.setup();
    render(<ResetRequestForm />);
    await user.type(screen.getByLabelText("Email"), "a@example.test");
    await user.click(screen.getByRole("button", { name: "Send reset link" }));
    expect((await screen.findByRole("alert")).textContent).toBe("Could not send the reset link. Try again.");
    expect(screen.queryByText(RESET_SENT)).toBeNull();
  });

  it("reset confirm offers a new link on token_invalid", async () => {
    fetchMock.mockResolvedValue(json(400, { code: "token_invalid", message: "this link is invalid or has expired" }));
    const user = userEvent.setup();
    render(<ResetConfirmForm token="t" />);
    await user.type(screen.getByLabelText("New password"), "long enough password");
    await user.click(screen.getByRole("button", { name: "Set new password" }));
    expect((await screen.findByRole("link", { name: "Request a new link" })).getAttribute("href")).toBe("/reset");
  });
});
