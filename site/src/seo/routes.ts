/** The table of the site: one row per published page and language. The server, the tags, the sitemap and the checks all read it. */
import { LANGUAGES } from "../content/locales/index.ts";
import { PUBLISHED, type PageId } from "../content/pages.ts";
import { pathOf, type PageLanguage, type PageText } from "./site.ts";

export type Route = { page: PageId; language: PageLanguage; path: string; text: PageText };

export async function loadRoutes(pages: readonly PageId[] = PUBLISHED): Promise<Route[]> {
  const texts = await Promise.all(LANGUAGES.map(async (language) => ({ language, text: (await language.load()) as PageText })));
  return pages.flatMap((page) => texts.map(({ language, text }) => ({ page, language, path: pathOf(language, page), text })));
}

/** The same page in every language, the default language first. */
export const versionsOf = (route: Route, routes: readonly Route[]): Route[] => routes.filter(({ page }) => page === route.page);
