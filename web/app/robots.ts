import type { MetadataRoute } from "next";

// App pages sit behind the session and redirect crawlers to /login; only the token links and the api are kept out.
export default function robots(): MetadataRoute.Robots {
  return { rules: { userAgent: "*", disallow: ["/invite/", "/reset/", "/api/"] } };
}
