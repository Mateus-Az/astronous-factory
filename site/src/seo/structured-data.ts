/**
 * Facts for search engines, in schema.org terms. Only what the page shows and is true today: no rating, price, customer, person or
 * release.
 */
import type { PageId } from "../content/pages.ts";
import { STATUS } from "../content/status.ts";
import type { Route } from "./routes.ts";
import { pathOf, shareImageOf, SITE_NAME } from "./site.ts";

const LICENSE = "https://www.apache.org/licenses/LICENSE-2.0";

type Entry = { "@type": string; [name: string]: unknown };

export function structuredDataOf({ page, language, path, text }: Route, modified: Date, site: string): { "@context": string; "@graph": Entry[] } {
  const { name, title, description, sentence } = text.meta[page];
  const home = site + pathOf(language);
  const address = site + path;
  const organization = { "@id": `${site}/#organization` };
  const software = { "@id": `${home}#software` };
  const shared = { description, url: address, inLanguage: language.code, publisher: organization };

  const ENTRIES: Record<PageId, () => Entry[]> = {
    home: () => [{
      "@type": "SoftwareSourceCode",
      ...software,
      name: SITE_NAME,
      ...shared,
      codeRepository: STATUS.repository,
      license: LICENSE,
      programmingLanguage: "Python",
      runtimePlatform: "Python 3.11 or newer",
      creativeWorkStatus: "Under construction",
    }],
    architecture: () => [
      {
        "@type": "TechArticle",
        "@id": `${address}#article`,
        headline: sentence,
        alternativeHeadline: title,
        ...shared,
        image: `${site}/${shareImageOf(language, page)}`,
        dateModified: modified.toISOString(),
        mainEntityOfPage: address,
        about: { "@type": "SoftwareSourceCode", ...software, name: SITE_NAME },
      },
      {
        "@type": "BreadcrumbList",
        "@id": `${address}#breadcrumb`,
        itemListElement: [
          { "@type": "ListItem", position: 1, name: text.meta.home.name, item: home },
          { "@type": "ListItem", position: 2, name, item: address },
        ],
      },
    ],
  };

  return {
    "@context": "https://schema.org",
    "@graph": [
      { "@type": "Organization", ...organization, name: SITE_NAME, url: `${site}/`, logo: `${site}/icon-512.png`, sameAs: [STATUS.repository] },
      { "@type": "WebSite", "@id": `${home}#website`, name: SITE_NAME, url: home, inLanguage: language.code, publisher: organization },
      ...ENTRIES[page](),
    ],
  };
}
