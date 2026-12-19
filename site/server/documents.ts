/**
 * The texts the server writes itself: pages, not-found pages, sitemap.xml and robots.txt. Each one is made when first asked for and kept
 * for a short time with its compressed forms. The memory is bounded by the list of documents: an address outside it is never kept.
 */
import { createHash } from "node:crypto";
import { promisify } from "node:util";
import { brotliCompress, constants, gzip } from "node:zlib";
import { robotsOf, sitemapOf } from "../src/seo/files.ts";
import { headOf, htmlTagOf } from "../src/seo/head.ts";
import { notFoundHeadOf, notFoundMarkupOf } from "../src/seo/not-found.ts";
import type { Route } from "../src/seo/routes.ts";
import { CACHE } from "./headers.ts";
import type { Encoding } from "./negotiation.ts";

export type Render = (route: Route) => Promise<string>;
export type Content = { status: number; type: string; cacheControl: string; etag: string; bodies: Record<Encoding, Buffer> };

export type Site = {
  template: string;
  routes: readonly Route[];
  /** When the sources of a page last changed. */
  modifiedOf: (route: Route) => Date;
  /** The absolute address, without a final slash. */
  site: string | undefined;
  render: Render;
  now: () => number;
};
type Draft = Pick<Content, "status" | "type" | "cacheControl"> & { body: string };

const LIFETIME_MS = 60_000;
const LIGHT = "#f4f7f7";
const HTML = "text/html; charset=utf-8";

const compressBrotli = promisify(brotliCompress);
const compressGzip = promisify(gzip);

async function finish({ body, ...rest }: Draft): Promise<Content> {
  const identity = Buffer.from(body);
  // The highest levels take a hundred times longer for a few percent.
  const options = { params: { [constants.BROTLI_PARAM_QUALITY]: 5, [constants.BROTLI_PARAM_SIZE_HINT]: identity.length } };
  const [br, compressed] = await Promise.all([compressBrotli(identity, options), compressGzip(identity)]);
  // Weak, because the compressed forms share it.
  return { ...rest, etag: `W/"${createHash("sha256").update(identity).digest("base64url").slice(0, 22)}"`, bodies: { identity, br, gzip: compressed } };
}

function replaceOnce(page: string, marker: string, text: string): string {
  if (!page.includes(marker)) throw new Error(`index.html has no ${marker}; put it back`);
  return page.replace(marker, () => text);
}

export function newDocuments({ template, routes, modifiedOf, site, render, now }: Site) {
  const homes = routes.filter(({ page }) => page === "home");
  const [defaultHome] = homes;
  if (!defaultHome) throw new Error("the site has no home page");

  const fill = (route: Route, head: string[], markup: string): string => {
    const page = replaceOnce(template, '<html lang="pt-BR">', htmlTagOf(route));
    return replaceOnce(replaceOnce(page, "<!--head-->", head.join("\n    ")), "<!--app-->", markup);
  };
  const drawPage = async (route: Route): Promise<Draft> => {
    const markup = await render(route);
    return { status: 200, type: HTML, cacheControl: CACHE.page, body: fill(route, headOf({ route, routes, markup, modified: modifiedOf(route), site }), markup) };
  };
  const drawNotFound = async (home: Route): Promise<Draft> => {
    const page = fill(home, notFoundHeadOf(home.text), notFoundMarkupOf(home, homes));
    const still = page.replaceAll(/\s*<(script type="module"[^>]*><\/script|link rel="modulepreload"[^>]*)>/g, "");
    // The colour of the browser bar belongs to the dark opening of the pages; this one is light from the top.
    return { status: 404, type: HTML, cacheControl: "no-cache", body: still.replace(/(name="theme-color" content=")[^"]+/, `$1${LIGHT}`) };
  };
  const drawFile = (type: string, body: string) => async (): Promise<Draft> => ({ status: 200, type, cacheControl: CACHE.named, body });

  const pages = new Map(routes.map((route) => [route.path, () => drawPage(route)]));
  const files = new Map([
    ["/robots.txt", drawFile("text/plain; charset=utf-8", robotsOf(site))],
    ...(site === undefined ? [] : [["/sitemap.xml", drawFile("application/xml; charset=utf-8", sitemapOf(routes, modifiedOf, site))] as const]),
  ]);

  const kept = new Map<string, { until: number; content: Promise<Content> }>();
  function keep(key: string, draw: () => Promise<Draft>): Promise<Content> {
    const current = kept.get(key);
    if (current && current.until > now()) return current.content;
    const content = draw().then(finish);
    kept.set(key, { until: now() + LIFETIME_MS, content });
    // A failure is not kept: the next request tries again.
    content.catch(() => kept.delete(key));
    return content;
  }

  return {
    isPage: (path: string): boolean => pages.has(path),
    find(path: string): Promise<Content> | undefined {
      const draw = pages.get(path) ?? files.get(path);
      return draw && keep(path, draw);
    },
    /** In the language of the folder the address starts with. */
    notFound(path: string): Promise<Content> {
      const home = homes.find((candidate) => candidate.path !== "/" && path.startsWith(candidate.path)) ?? defaultHome;
      return keep(`404 ${home.path}`, () => drawNotFound(home));
    },
    keptCount: (): number => kept.size,
  };
}
