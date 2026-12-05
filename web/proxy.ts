import { NextResponse, type NextRequest } from "next/server";
import { apiInternalUrl } from "@/lib/api/internal";
import { isOpenPath, SESSION_COOKIES } from "@/lib/session";

const API = /^\/api(\/|$)/;
const API_V1 = /^\/api\/v1\//;

export function proxy(request: NextRequest) {
  const { pathname, search } = request.nextUrl;
  // The api address is read per request, so one build runs against any KAHIYE_API_INTERNAL_URL.
  if (API.test(pathname)) {
    if (!API_V1.test(pathname)) return new NextResponse(null, { status: 404 });
    return NextResponse.rewrite(new URL(`${apiInternalUrl()}${pathname}${search}`));
  }
  if (!isOpenPath(pathname) && !SESSION_COOKIES.some((name) => request.cookies.has(name))) {
    const url = request.nextUrl.clone();
    url.pathname = "/login";
    url.search = `?next=${encodeURIComponent(pathname + search)}`;
    return NextResponse.redirect(url);
  }
  const forwarded = new Headers(request.headers);
  forwarded.set("x-kahiye-path", pathname + search);
  return NextResponse.next({ request: { headers: forwarded } });
}

export const config = { matcher: ["/((?!_next/static|_next/image).*)"] };
