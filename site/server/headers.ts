/** The headers of every answer. No page has an inline script or style, so the policy needs no exception and no nonce. */

const CONTENT_POLICY = [
  "default-src 'none'", "script-src 'self'", "style-src 'self'", "font-src 'self'", "img-src 'self' data:", "media-src 'self'",
  "manifest-src 'self'", "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'",
].join("; ");

export const SECURITY_HEADERS = {
  "Content-Security-Policy": CONTENT_POLICY,
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "no-referrer",
  "Permissions-Policy": "camera=(), geolocation=(), microphone=()",
  "Cross-Origin-Opener-Policy": "same-origin",
} as const;

export const CACHE = {
  /** The browser asks again each time; a shared cache may answer for a minute, and for five more while it asks. */
  page: "public, max-age=0, s-maxage=60, stale-while-revalidate=300",
  /** The name changes with the content. */
  hashed: "public, max-age=31536000, immutable",
  /** Icons, share images, robots.txt, the sitemap: the name stays when the content changes. */
  named: "public, max-age=3600",
  never: "no-store",
} as const;
