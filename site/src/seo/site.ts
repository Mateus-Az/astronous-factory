/** Names, limits and addresses shared by every search and share tag. The domain is never here: it comes from SITE_URL when the server starts. */

import type { PageId } from "../content/pages.ts";

export const SITE_NAME = "Astronous Factory";

/** Longer texts are cut in search results. */
export const TITLE_LIMIT = 60;
export const DESCRIPTION_LIMIT = 155;

export const SHARE_IMAGE = { width: 1200, height: 630, byteLimit: 200_000 };

export type PageLanguage = { code: string; path: string; name: string; direction: "ltr" | "rtl"; slugs: Record<PageId, string> };

/** The part of a locale that search engines and shared links show. */
export type PageText = {
  /** `name` is the short name in links; `sentence` is what the share image draws. */
  meta: Record<PageId, { name: string; title: string; description: string; sentence: string }>;
  notFound: { title: string; text: string; home: string };
};

export const escapeHtml = (text: string): string =>
  text.replaceAll("&", "&amp;").replaceAll('"', "&quot;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");

/** "/", "/en/" or "/en/architecture/": always with a final slash. */
export const pathOf = ({ path, slugs }: PageLanguage, page: PageId = "home"): string => ["", path, slugs[page], ""].join("/").replaceAll(/\/{2,}/g, "/");

export const shareImageOf = ({ code }: PageLanguage, page: PageId): string => `share/${code.toLowerCase()}-${page}.jpg`;

/** The origin in SITE_URL, or undefined. Refuses what would write broken addresses into every page. */
export function readSiteUrl(value: string | undefined): string | undefined {
  if (!value) return undefined;
  const address = URL.parse(value);
  if (!address || !/^https?:$/.test(address.protocol) || address.href !== `${address.origin}/`) throw new Error(`SITE_URL must be only a scheme and a host, such as https://example.test, got ${value}`);
  return address.origin;
}
