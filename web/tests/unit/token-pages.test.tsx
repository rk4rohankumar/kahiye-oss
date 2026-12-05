// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import InviteLinkPage from "@/app/(auth)/invite/page";
import ResetPage from "@/app/(auth)/reset/page";
import { AcceptInviteForm } from "@/components/auth/AcceptInviteForm";
import { ResetConfirmForm } from "@/components/auth/ResetConfirmForm";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("token pages after the token leaves the url", () => {
  it("the token forms replace the url with a bare page that explains itself", () => {
    const replace = vi.spyOn(history, "replaceState");
    render(<AcceptInviteForm token="t" />);
    expect(replace).toHaveBeenLastCalledWith(null, "", "/invite");
    cleanup();
    render(<ResetConfirmForm token="t" />);
    expect(replace).toHaveBeenLastCalledWith(null, "", "/reset?from=email");
  });

  it("bare /invite asks to open the link from the email again", () => {
    render(<InviteLinkPage />);
    expect(screen.getByRole("heading", { level: 1 }).textContent).toMatch(/invitation/i);
    expect(screen.getByText(/open the invitation link from your email again/i)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Go to sign in" }).getAttribute("href")).toBe("/login");
  });

  it("/reset after a reload explains the link, and still offers a new one", async () => {
    render(await ResetPage({ searchParams: Promise.resolve({ from: "email" }) }));
    expect(screen.getByText(/open the link from your email again/i)).toBeTruthy();
    expect(screen.getByLabelText("Email")).toBeTruthy();
  });

  it("plain /reset is the request form only", async () => {
    render(await ResetPage({ searchParams: Promise.resolve({}) }));
    expect(screen.queryByText(/open the link from your email again/i)).toBeNull();
    expect(screen.getByLabelText("Email")).toBeTruthy();
  });
});
