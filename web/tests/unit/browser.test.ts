// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { browserApi } from "@/lib/api/browser";

const TENANT = "00000000-0000-4000-8000-000000000001";
let fetchMock: ReturnType<typeof vi.fn>;
const lastRequest = (): Request => fetchMock.mock.calls.at(-1)![0] as Request;

beforeEach(() => {
  fetchMock = vi.fn(async () => new Response("{}", { status: 200, headers: { "content-type": "application/json" } }));
  vi.stubGlobal("fetch", fetchMock);
  document.cookie = "kahiye_csrf=tok123";
});
afterEach(() => {
  vi.unstubAllGlobals();
  document.cookie = "kahiye_csrf=; max-age=0";
});

describe("browserApi", () => {
  it("adds the CSRF and tenant headers on POST only", async () => {
    const api = browserApi(TENANT);
    await api.GET("/v1/me");
    expect(lastRequest().headers.get("X-Kahiye-CSRF")).toBeNull();
    expect(lastRequest().headers.get("X-Kahiye-Tenant")).toBe(TENANT);
    expect(new URL(lastRequest().url).pathname).toBe("/api/v1/me");

    await api.POST("/v1/auth/logout");
    expect(lastRequest().headers.get("X-Kahiye-CSRF")).toBe("tok123");
    expect(lastRequest().headers.get("X-Kahiye-Tenant")).toBe(TENANT);
  });

  it("redirects to login on 401", async () => {
    const location = { href: "", pathname: "/agents/x" };
    vi.stubGlobal("location", location);
    Object.defineProperty(window, "location", { value: location, configurable: true });
    fetchMock.mockResolvedValueOnce(new Response("{}", { status: 401, headers: { "content-type": "application/json" } }));
    await browserApi().GET("/v1/me");
    expect(location.href).toBe("/login?next=%2Fagents%2Fx");
  });

  it("does not redirect a 401 from the login call or while on an auth page", async () => {
    const location = { href: "", pathname: "/login" };
    Object.defineProperty(window, "location", { value: location, configurable: true });
    const unauthorized = () => new Response("{}", { status: 401, headers: { "content-type": "application/json" } });
    fetchMock.mockResolvedValueOnce(unauthorized());
    await browserApi().POST("/v1/auth/login", { body: { email: "a@b.test", password: "x" } });
    expect(location.href).toBe("");

    location.pathname = "/agents";
    fetchMock.mockResolvedValueOnce(unauthorized());
    await browserApi().POST("/v1/auth/login", { body: { email: "a@b.test", password: "x" } });
    expect(location.href).toBe("");

    location.pathname = "/invite/abc";
    fetchMock.mockResolvedValueOnce(unauthorized());
    await browserApi().GET("/v1/me");
    expect(location.href).toBe("");
  });
});
