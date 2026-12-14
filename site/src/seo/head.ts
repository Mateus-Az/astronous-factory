/** The tags of one page. Absolute addresses exist only when the server knows the site: a relative canonical or share image is an error. */
import { structuredDataOf } from "./structured-data.ts";
import { versionsOf, type Route } from "./routes.ts";
import { escapeHtml, SHARE_IMAGE, shareImageOf, SITE_NAME } from "./site.ts";

/** `modified` is when the sources of the page last changed. */
export type Page = { route: Route; routes: readonly Route[]; markup: string; modified: Date; site: string | undefined };

const meta = (name: string, content: string): string => `<meta name="${name}" content="${escapeHtml(content)}" />`;
const property = (name: string, content: string | number): string => `<meta property="${name}" content="${escapeHtml(String(content))}" />`;
const link = (attributes: Record<string, string>): string =>
  `<link ${Object.entries(attributes).map(([name, value]) => `${name}="${escapeHtml(value)}"`).join(" ")} />`;

/** The browser script reads the language and the page from here, so no inline script is needed. */
export const htmlTagOf = ({ language, page }: Route): string => `<html lang="${language.code}" dir="${language.direction}" data-page="${page}">`;

/** Open Graph wants a territory: "en" is en_US. */
function openGraphLocale(code: string): string {
  const { language, region } = new Intl.Locale(code).maximize();
  return `${language}_${region}`;
}

/** The poster is the largest element of the first screen, so the browser asks for it before the styles. */
export function posterPreloadOf(markup: string): string[] {
  const poster = markup.match(/<picture.*?<\/picture>/gs)?.find((picture) => /fetchpriority="high"/i.test(picture));
  const [, sourceSet, sizes] = poster?.match(/<source type="image\/avif" srcset="([^"]+)" sizes="([^"]+)"/i) ?? [];
  if (!sourceSet || !sizes) return [];
  return [`<link rel="preload" as="image" type="image/avif" imagesrcset="${sourceSet}" imagesizes="${sizes}" fetchpriority="high" />`];
}

function absoluteTagsOf({ route, routes, modified }: Page, site: string): string[] {
  const versions = versionsOf(route, routes);
  const { path = "/" } = versions[0] ?? {};
  return [
    link({ rel: "canonical", href: site + route.path }),
    ...versions.map((version) => link({ rel: "alternate", hreflang: version.language.code, href: site + version.path })),
    link({ rel: "alternate", hreflang: "x-default", href: site + path }),
    property("og:url", site + route.path),
    property("og:image", `${site}/${shareImageOf(route.language, route.page)}`),
    property("og:image:type", "image/jpeg"),
    property("og:image:width", SHARE_IMAGE.width),
    property("og:image:height", SHARE_IMAGE.height),
    property("og:image:alt", `${SITE_NAME}. ${route.text.meta[route.page].sentence}`),
    // "<" could close the script element early.
    `<script type="application/ld+json">${JSON.stringify(structuredDataOf(route, modified, site)).replaceAll("<", "\\u003c")}</script>`,
  ];
}

export function headOf(page: Page): string[] {
  const { route, routes, markup, site } = page;
  const { title, description } = route.text.meta[route.page];
  return [
    `<title>${escapeHtml(title)}</title>`,
    meta("description", description),
    ...posterPreloadOf(markup),
    property("og:type", route.page === "home" ? "website" : "article"),
    property("og:site_name", SITE_NAME),
    property("og:title", title),
    property("og:description", description),
    property("og:locale", openGraphLocale(route.language.code)),
    ...versionsOf(route, routes).filter((version) => version !== route).map(({ language }) => property("og:locale:alternate", openGraphLocale(language.code))),
    // The other card fields fall back to the Open Graph ones.
    meta("twitter:card", "summary_large_image"),
    ...(site === undefined ? [] : absoluteTagsOf(page, site)),
  ];
}
