/**
 * Reads a finished page the way a crawler does, without JavaScript, and lists what is wrong with it. The build stops on any problem,
 * so a new language or component cannot lose a tag. It knows only the HTML this server writes; it is not a general HTML parser.
 */
import type { PageId } from "../content/pages.ts";
import { htmlTagOf } from "./head.ts";
import { versionsOf, type Route } from "./routes.ts";
import { DESCRIPTION_LIMIT, pathOf, shareImageOf, TITLE_LIMIT } from "./site.ts";

type Expected = { route: Route; routes: readonly Route[]; site: string | undefined };
type Tag = Record<string, string>;

const tagsOf = (html: string, name: string): Tag[] =>
  [...html.matchAll(new RegExp(`<${name}\\b([^>]*)>`, "gi"))].map(([, attributes = ""]) =>
    Object.fromEntries([...attributes.matchAll(/([\w:-]+)(?:="([^"]*)")?/g)].map(([, key = "", value = ""]) => [key.toLowerCase(), value])));

const textOf = (html: string): string => html.replace(/<[^>]+>/g, "").trim();
const lengthOf = (escaped: string): number => [...escaped.replace(/&\w+;/g, "&")].length;

function textProblems(html: string): string[] {
  const titles = [...html.matchAll(/<title>(.*?)<\/title>/gs)].map(([, title = ""]) => title);
  const descriptions = tagsOf(html, "meta").filter(({ name }) => name === "description").map(({ content = "" }) => content);
  return [
    ...(titles.length === 1 ? [] : [`${titles.length} <title> elements, expected 1`]),
    ...titles.filter((title) => !title || lengthOf(title) > TITLE_LIMIT).map((title) => `title is empty or over ${TITLE_LIMIT} characters: ${title}`),
    ...(descriptions.length === 1 ? [] : [`${descriptions.length} descriptions, expected 1`]),
    ...descriptions.filter((text) => !text || lengthOf(text) > DESCRIPTION_LIMIT).map((text) => `description is empty or over ${DESCRIPTION_LIMIT} characters: ${text}`),
  ];
}

function headingProblems(html: string): string[] {
  const levels = [...html.matchAll(/<h([1-6])\b/g)].map(([, level]) => Number(level));
  const jumps = levels.flatMap((level, index) => (level > (levels[index - 1] ?? 0) + 1 ? [`heading ${index + 1} is h${level} after h${levels[index - 1] ?? 0}`] : []));
  const mains = levels.filter((level) => level === 1).length;
  return mains === 1 ? jumps : [`${mains} h1 elements, expected 1`, ...jumps];
}

function bodyProblems(html: string): string[] {
  const links = [...html.matchAll(/<a\b([^>]*)>(.*?)<\/a>/gs)];
  return [
    ...links.filter(([, attributes = "", content = ""]) => !textOf(content) && !/aria-label="[^"]|alt="[^"]/.test(attributes + content)).map(([tag]) => `link without text: ${tag.slice(0, 120)}`),
    ...links.filter(([, attributes = ""]) => !/href="[^"]/.test(attributes)).map(([tag]) => `link without address: ${tag.slice(0, 120)}`),
    ...tagsOf(html, "img").filter((image) => !("alt" in image && image.width && image.height)).map(({ src }) => `image without alt, width or height: ${src}`),
  ];
}

const DATA_TYPES: Record<PageId, string[]> = {
  home: ["Organization", "WebSite", "SoftwareSourceCode"],
  architecture: ["Organization", "WebSite", "TechArticle", "BreadcrumbList"],
};

function dataProblems(data: string | undefined, page: PageId): string[] {
  const entries = data ? ((JSON.parse(data) as { "@graph"?: { "@type": string }[] })["@graph"] ?? []) : [];
  const types = entries.map((entry) => entry["@type"]);
  return DATA_TYPES[page].filter((type) => !types.includes(type)).map((type) => `structured data has no ${type}`);
}

function absoluteProblems(html: string, { route, routes, site }: Expected): string[] {
  const links = tagsOf(html, "link");
  const properties = new Map(tagsOf(html, "meta").flatMap(({ property, content }) => (property && content ? [[property, content]] : [])));
  const canonical = links.filter(({ rel }) => rel === "canonical").map(({ href }) => href);
  const alternates = links.filter(({ rel }) => rel === "alternate").map(({ hreflang, href }) => `${hreflang} ${href}`);
  const data = html.match(/<script type="application\/ld\+json">(.*?)<\/script>/s)?.[1];
  if (site === undefined) return canonical.length + alternates.length > 0 || properties.has("og:image") || data ? ["absolute tags without SITE_URL"] : [];

  const versions = versionsOf(route, routes);
  const expected = [...versions.map(({ language, path }) => `${language.code} ${site}${path}`), `x-default ${site}${versions[0]?.path}`];
  const address = site + route.path;
  return [
    ...(canonical.length === 1 && canonical[0] === address ? [] : [`canonical is ${canonical.join(", ") || "missing"}, expected ${address}`]),
    ...(alternates.join("\n") === expected.join("\n") ? [] : [`hreflang links are\n${alternates.join("\n")}\nexpected\n${expected.join("\n")}`]),
    ...(properties.get("og:url") === address ? [] : ["og:url is not the canonical address"]),
    ...(properties.get("og:image") === `${site}/${shareImageOf(route.language, route.page)}` ? [] : ["og:image is missing or of another page"]),
    ...["og:image:width", "og:image:height", "og:image:alt"].filter((name) => !properties.has(name)).map((name) => `${name} is missing`),
    ...dataProblems(data, route.page),
  ];
}

export function problemsOf(html: string, expected: Expected): string[] {
  const { page, language } = expected.route;
  const properties = tagsOf(html, "meta").map(({ property, name }) => property ?? name);
  const links = tagsOf(html, "link").map(({ rel }) => rel);
  return [
    ...(html.includes(htmlTagOf(expected.route)) ? [] : [`the page must start with ${htmlTagOf(expected.route)}`]),
    ...textProblems(html),
    ...["og:type", "og:site_name", "og:title", "og:description", "og:locale", "twitter:card", "theme-color", "viewport"].filter((name) => !properties.includes(name)).map((name) => `${name} is missing`),
    ...["icon", "apple-touch-icon", "manifest", ...(page === "home" || /fetchpriority="high"/i.test(html.replace(/<link[^>]*>/g, "")) ? ["preload"] : [])].filter((rel) => !links.includes(rel)).map((rel) => `link rel="${rel}" is missing`),
    ...(page === "home" || html.includes(`href="${pathOf(language)}"`) ? [] : ["no link to the home page, which the breadcrumb names"]),
    ...headingProblems(html),
    ...bodyProblems(html),
    ...absoluteProblems(html, expected),
  ];
}
