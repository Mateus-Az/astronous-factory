/** The files crawlers ask for by name. */
import { versionsOf, type Route } from "./routes.ts";
import { escapeHtml } from "./site.ts";

/** `modifiedOf` says when the sources of a page last changed. */
export function sitemapOf(routes: readonly Route[], modifiedOf: (route: Route) => Date, site: string): string {
  const alternate = (code: string, path: string): string => `    <xhtml:link rel="alternate" hreflang="${code}" href="${escapeHtml(site + path)}"/>`;
  const pages = routes.map((route) => {
    const versions = versionsOf(route, routes);
    return [
      "  <url>",
      `    <loc>${escapeHtml(site + route.path)}</loc>`,
      `    <lastmod>${modifiedOf(route).toISOString().slice(0, 19)}Z</lastmod>`,
      ...versions.map(({ language, path }) => alternate(language.code, path)),
      ...versions.slice(0, 1).map(({ path }) => alternate("x-default", path)),
      "  </url>",
    ].join("\n");
  });
  return [
    '<?xml version="1.0" encoding="UTF-8"?>',
    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">',
    ...pages,
    "</urlset>",
    "",
  ].join("\n");
}

export const robotsOf = (site: string | undefined): string =>
  ["User-agent: *", "Allow: /", ...(site === undefined ? [] : ["", `Sitemap: ${site}/sitemap.xml`]), ""].join("\n");
