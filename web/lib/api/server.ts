import createClient, { type Middleware } from "openapi-fetch";
import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";
import { cache } from "react";
import { apiInternalUrl } from "@/lib/api/internal";
import { isAuthPage, readCsrf } from "@/lib/session";
import type { Me } from "@/lib/tenant";
import type { paths } from "./schema";

export async function serverApi(tenantId?: string) {
  const cookie = (await cookies()).toString();
  const path = (await headers()).get("x-kahiye-path") ?? "/";
  const client = createClient<paths>({ baseUrl: `${apiInternalUrl()}/api`, cache: "no-store" });
  const middleware: Middleware = {
    onRequest({ request }) {
      if (cookie) request.headers.set("cookie", cookie);
      if (request.method !== "GET" && request.method !== "HEAD") {
        const csrf = readCsrf(cookie);
        if (csrf) request.headers.set("X-Kahiye-CSRF", csrf);
      }
      if (tenantId) request.headers.set("X-Kahiye-Tenant", tenantId);
      return request;
    },
    onResponse({ response }) {
      if (response.status === 401 && !isAuthPage(path.split("?")[0] ?? path)) redirect("/login?next=" + encodeURIComponent(path));
      return response;
    },
  };
  client.use(middleware);
  return client;
}

export const getMe = cache(async (): Promise<Me> => {
  const { data } = await (await serverApi()).GET("/v1/me");
  if (!data) throw new Error("GET /v1/me returned no body");
  return data;
});
