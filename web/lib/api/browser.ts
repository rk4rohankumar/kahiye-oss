import createClient, { type Middleware } from "openapi-fetch";
import { isAuthPage, readCsrf } from "@/lib/session";
import type { paths } from "./schema";

const UNAUTH_CALLS = /\/v1\/auth\/(login|password-reset|invitations)(\/|$)/;

export function browserApi(tenantId?: string) {
  const client = createClient<paths>({ baseUrl: new URL("/api", document.baseURI).href });
  const middleware: Middleware = {
    onRequest({ request }) {
      if (tenantId) request.headers.set("X-Kahiye-Tenant", tenantId);
      if (request.method !== "GET" && request.method !== "HEAD") {
        const csrf = readCsrf(document.cookie);
        if (csrf) request.headers.set("X-Kahiye-CSRF", csrf);
      }
      return request;
    },
    onResponse({ request, response }) {
      if (response.status === 401 && !UNAUTH_CALLS.test(new URL(request.url).pathname) && !isAuthPage(window.location.pathname)) {
        // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- full navigation clears stale client state
        window.location.href = "/login?next=" + encodeURIComponent(window.location.pathname);
      }
      return response;
    },
  };
  client.use(middleware);
  return client;
}
