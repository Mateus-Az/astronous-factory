/** Proves that no language can be published without its search and share tags. It reads the real locales, images and configuration. */
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import test from "node:test";
import { LANGUAGES } from "../content/locales/index.ts";
import { PAGES } from "../content/pages.ts";
import { STATUS } from "../content/status.ts";
import { problemsOf } from "./audit.ts";
import { robotsOf, sitemapOf } from "./files.ts";
import { headOf, htmlTagOf } from "./head.ts";
import { notFoundHeadOf, notFoundMarkupOf } from "./not-found.ts";
import { loadRoutes, type Route } from "./routes.ts";
import { pathOf, readSiteUrl, SHARE_IMAGE, shareImageOf } from "./site.ts";
import { structuredDataOf } from "./structured-data.ts";

const SITE = "https://example.test";
const MODIFIED = new Date("2026-01-02T03:04:05Z");
const read = (path: string): Buffer => readFileSync(new URL(`../../${path}`, import.meta.url));
// Every page, also the ones that are not published yet, so nothing is missing on the day one is.
const routes = await loadRoutes(PAGES);
const homes = routes.filter(({ page }) => page === "home");
const [first] = routes;
assert.ok(first);

const MARKUP = '<main><h1>A</h1><h2>B</h2><picture><source type="image/avif" srcSet="a.avif 800w" sizes="100vw"/><img src="a.webp" alt="" width="1" height="1" fetchPriority="high"/></picture></main>';
const template = read("index.html").toString();

const pageOf = (route: Route, site: string | undefined): string =>
  template
    .replace('<html lang="pt-BR">', htmlTagOf(route))
    .replace("<!--head-->", () => headOf({ route, routes, markup: MARKUP, modified: MODIFIED, site }).join("\n"))
    .replace("<!--app-->", MARKUP.replace("</main>", `<a href="${pathOf(route.language)}">Home</a></main>`));

test("every page is complete in every language, with and without an absolute address", () => {
  for (const route of routes) {
    for (const site of [SITE, undefined]) assert.deepEqual(problemsOf(pageOf(route, site), { route, routes, site }), [], route.path);
  }
});

test("every page has its own address in every language", () => {
  assert.equal(routes.length, PAGES.length * LANGUAGES.length);
  assert.equal(new Set(routes.map(({ path }) => path)).size, routes.length);
  for (const { path } of routes) assert.match(path, /^\/([a-z-]+\/)*$/);
  assert.equal(pathOf(LANGUAGES[0]), "/");
});

test("titles and descriptions are not repeated", () => {
  for (const key of ["title", "description"] as const) assert.equal(new Set(routes.map(({ page, text }) => text.meta[page][key])).size, routes.length);
});

test("every page has a share image of the right size that draws its current sentence", () => {
  for (const { page, language, text } of routes) {
    const path = `public/${shareImageOf(language, page)}`;
    assert.ok(existsSync(new URL(`../../${path}`, import.meta.url)), `${path} is missing: run scripts/share_images.mjs`);
    const image = read(path);
    assert.ok(image.includes(text.meta[page].sentence), `${path} shows an old sentence: run scripts/share_images.mjs`);
    assert.ok(image.length <= SHARE_IMAGE.byteLimit, `${path} has ${image.length} bytes`);
    const frame = image.indexOf(Buffer.from([0xff, 0xc0]));
    assert.deepEqual([image.readUInt16BE(frame + 7), image.readUInt16BE(frame + 5)], [SHARE_IMAGE.width, SHARE_IMAGE.height]);
  }
});

test("the audit finds what a page lost", () => {
  const expected = { route: first, routes, site: SITE };
  const good = pageOf(first, SITE);
  const losses: [RegExp, RegExp][] = [
    [/<title>.*<\/title>/, /title/],
    [/<meta name="description".*\/>/, /description/],
    [/<link rel="canonical".*\/>/, /canonical/],
    [/<link rel="alternate" hreflang="x-default".*\/>/, /hreflang/],
    [/<meta property="og:image" .*\/>/, /og:image/],
    [/<script type="application.*<\/script>/, /structured data/],
    [/<link rel="preload".*\/>/, /preload/],
    [/<link rel="manifest".*\/>/, /manifest/],
    [/<h1>A<\/h1>/, /h1/],
    [/ alt=""/, /without alt/],
  ];
  for (const [lost, problem] of losses) {
    assert.match(good, lost);
    assert.match(problemsOf(good.replace(lost, ""), expected).join("\n"), problem);
  }
  const inner = routes.find(({ page }) => page !== "home");
  assert.ok(inner);
  assert.match(problemsOf(pageOf(inner, SITE).replace(/<a .*<\/a>/, ""), { ...expected, route: inner }).join("\n"), /no link to the home page/);
  assert.match(problemsOf(good.replace("<h2>", "<h3>"), expected).join("\n"), /h3 after h1/);
  assert.match(problemsOf(good.replace("</main>", '<a href="/x"><svg></svg></a></main>'), expected).join("\n"), /link without text/);
});

test("structured data cannot close its script element", () => {
  const home = { ...first.text.meta.home, description: "</script><b>" };
  const route = { ...first, text: { ...first.text, meta: { ...first.text.meta, home } } };
  const data = headOf({ route, routes, markup: MARKUP, modified: MODIFIED, site: SITE }).at(-1) ?? "";
  assert.equal(data.match(/<\/script>/g)?.length, 1);
});

test("the structured data names the public repository and its license", () => {
  const entries = structuredDataOf(first, MODIFIED, SITE)["@graph"];
  const code = entries.find((entry) => entry["@type"] === "SoftwareSourceCode");
  assert.equal(code?.codeRepository, STATUS.repository);
  assert.equal(code?.license, "https://www.apache.org/licenses/LICENSE-2.0");
  assert.equal(JSON.parse(read("package.json").toString()).license, "Apache-2.0");
});

test("the sitemap has every page, its other languages and its date", () => {
  const sitemap = sitemapOf(routes, () => MODIFIED, SITE);
  for (const { path } of routes) assert.ok(sitemap.includes(`<loc>${SITE}${path}</loc>`));
  assert.equal(sitemap.match(/<lastmod>2026-01-02T03:04:05Z<\/lastmod>/g)?.length, routes.length);
  assert.equal(sitemap.match(/<xhtml:link /g)?.length, routes.length * (LANGUAGES.length + 1));
});

test("robots.txt allows everything and names the sitemap only when there is one", () => {
  assert.equal(robotsOf(SITE), `User-agent: *\nAllow: /\n\nSitemap: ${SITE}/sitemap.xml\n`);
  assert.equal(robotsOf(undefined), "User-agent: *\nAllow: /\n");
});

test("SITE_URL loses its final slash and refuses what is not an address", () => {
  assert.equal(readSiteUrl(`${SITE}/`), SITE);
  assert.equal(readSiteUrl(""), undefined);
  assert.throws(() => readSiteUrl("example.test"));
  assert.throws(() => readSiteUrl(`${SITE}/path`));
  assert.throws(() => readSiteUrl(`${SITE}/?a=1`));
});

test("the not-found page stays out of search and links to every language", () => {
  for (const home of homes) {
    assert.ok(notFoundHeadOf(home.text).some((tag) => tag.includes("noindex")));
    for (const { path } of homes) assert.ok(notFoundMarkupOf(home, homes).includes(`href="${path}"`));
  }
});

test("every file the manifest names exists", () => {
  const { icons } = JSON.parse(read("public/site.webmanifest").toString()) as { icons: { src: string }[] };
  for (const { src } of icons) assert.ok(existsSync(new URL(`../../public/${src}`, import.meta.url)), src);
});
