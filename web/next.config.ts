import type { NextConfig } from "next";

const config: NextConfig = {
  output: "standalone",
  poweredByHeader: false,
  // The /api proxy's default 30 s timeout would cut off "Test connection" (up to 45 s). Its default 10 MiB body
  // buffer equals the import limit and would truncate a file at the limit; 11 MB lets the api answer 413 itself.
  experimental: { proxyTimeout: 60_000, proxyClientMaxBodySize: "11mb" },
  async headers() {
    const tokenPage = [
      { key: "Referrer-Policy", value: "no-referrer" },
      { key: "Cache-Control", value: "no-store" },
    ];
    return [
      { source: "/:path*", headers: [{ key: "Referrer-Policy", value: "strict-origin-when-cross-origin" }] },
      { source: "/invite/:path*", headers: tokenPage },
      { source: "/reset/:path*", headers: tokenPage },
    ];
  },
};

export default config;
