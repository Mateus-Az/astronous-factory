/** Proves the server on real sockets, with the real locales and a drawn page that does not need React. `npm run build` checks the real pages. */
import assert from "node:assert/strict";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { get, request, type IncomingMessage, type Server } from "node:http";
import { connect, type AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { brotliDecompressSync, gunzipSync } from "node:zlib";
import { languageOf } from "../src/content/locales/index.ts";
import { PAGES } from "../src/content/pages.ts";
import { loadRoutes } from "../src/seo/routes.ts";
import { newApp, stopApp } from "./app.ts";
import { newDocuments, type Render } from "./documents.ts";
import { encodingOf, rangeOf } from "./negotiation.ts";

const SITE = "https://example.test";
const VIDEO = Buffer.from(Array.from({ length: 1000 }, (_, index) => index % 256));
const SCRIPT = "/assets/main-AbCd_123.js";
const template = readFileSync(new URL("../index.html", import.meta.url), "utf8").replace("/src/main.tsx", SCRIPT);
const routes = await loadRoutes(PAGES);
const modifiedOf = () => new Date("2026-01-02T03:04:05Z");

const workspace = mkdtempSync(join(tmpdir(), "site-server-"));
const clientFolder = join(workspace, "client");
mkdirSync(join(clientFolder, "assets"), { recursive: true });
writeFileSync(join(workspace, "private.txt"), "private");
writeFileSync(join(clientFolder, "index.html"), template);
writeFileSync(join(clientFolder, "favicon.svg"), "<svg/>");
writeFileSync(join(clientFolder, SCRIPT), "script");
writeFileSync(join(clientFolder, `${SCRIPT}.br`), "brotli");
writeFileSync(join(clientFolder, `${SCRIPT}.gz`), "gzip");
writeFileSync(join(clientFolder, "assets/hero-1-AbCd_123.mp4"), VIDEO);

const servers: Server[] = [];
after(() => {
  for (const server of servers) server.close().closeAllConnections();
  rmSync(workspace, { recursive: true });
});

const draw: Render = async ({ path }) => `<main><h1>${path}</h1></main>`;

async function start(render: Render = draw, log: (line: Record<string, string>) => void = () => undefined) {
  const server = newApp({ clientFolder, template, routes, modifiedOf, site: SITE, render, log });
  servers.push(server.listen(0, "127.0.0.1"));
  await once(server, "listening");
  return { server, port: (server.address() as AddressInfo).port };
}

type Answer = { status: number | undefined; headers: IncomingMessage["headers"]; body: Buffer };

/** Plain `http`, because `fetch` rewrites paths and hides compression. */
async function ask(port: number, path: string, headers: Record<string, string> = {}, method = "GET"): Promise<Answer> {
  const [response] = (await once(request({ host: "127.0.0.1", port, path, headers, method, agent: false }).end(), "response")) as [IncomingMessage];
  const parts: Buffer[] = [];
  for await (const part of response) parts.push(part as Buffer);
  return { status: response.statusCode, headers: response.headers, body: Buffer.concat(parts) };
}

const { port } = await start();

test("every page answers at its own address in every language", async () => {
  for (const { path, page, language } of routes) {
    const { status, headers, body } = await ask(port, path, { "Accept-Language": "fr" });
    assert.equal(status, 200);
    assert.equal(headers["content-type"], "text/html; charset=utf-8");
    assert.equal(headers["cache-control"], "public, max-age=0, s-maxage=60, stale-while-revalidate=300");
    assert.ok(body.includes(`<html lang="${language.code}" dir="${language.direction}" data-page="${page}">`));
    assert.ok(body.includes(`<link rel="canonical" href="${SITE}${path}" />`));
  }
});

test("a page has one address: the others lead to it and keep the query", async () => {
  const moves = { "/en": "/en/", "/en?a=1": "/en/?a=1", "/en/index.html": "/en/", "/index.html": "/", "/en//": "/en/", "//en/": "/en/", "//": "/", "/arquitetura": "/arquitetura/", "/en/architecture/index.html": "/en/architecture/" };
  for (const [from, to] of Object.entries(moves)) {
    const { status, headers } = await ask(port, from);
    assert.deepEqual([from, status, headers.location], [from, 301, to]);
  }
});

test("a wrong address answers 404 in the language of its folder", async () => {
  const wrong = { "/nothing": "pt-BR", "/en/nothing/deep": "en", "//other.example/": "pt-BR", "/404.html": "pt-BR", "/favicon.svg/": "pt-BR", [`${SCRIPT}.br`]: "pt-BR" };
  for (const [path, code] of Object.entries(wrong)) {
    const { status, body } = await ask(port, path);
    assert.deepEqual([path, status], [path, 404]);
    assert.ok(body.includes(`<html lang="${code}"`) && body.includes((await languageOf(code).load()).notFound.title), path);
    assert.ok(body.includes("noindex") && !body.includes("<script"), path);
  }
});

test("no path leaves the public folder", async () => {
  for (const path of ["/../private.txt", "/assets/../../private.txt", "/%2e%2e/private.txt", "/..%2fprivate.txt", "/assets/..%5c..%5cprivate.txt", "/%00", "/%E0%A4%A"]) {
    const { status, body } = await ask(port, path);
    assert.deepEqual([path, status], [path, 404]);
    assert.ok(!body.includes("private.txt") && !body.includes("private\n"));
  }
});

test("robots.txt and the sitemap carry the address of the site", async () => {
  assert.ok((await ask(port, "/robots.txt")).body.includes(`Sitemap: ${SITE}/sitemap.xml`));
  const { headers, body } = await ask(port, "/sitemap.xml");
  assert.equal(headers["content-type"], "application/xml; charset=utf-8");
  for (const { path } of routes) assert.ok(body.includes(`<loc>${SITE}${path}</loc>`));
});

test("every answer has the security headers, and the policy has no exception", async () => {
  for (const path of ["/", "/en", "/nothing", "/favicon.svg", "/healthz", SCRIPT]) {
    const { headers } = await ask(port, path);
    const policy = String(headers["content-security-policy"]);
    assert.match(policy, /^default-src 'none'; script-src 'self'; style-src 'self';/);
    assert.doesNotMatch(policy, /unsafe|\*|https?:/);
    assert.equal(headers["x-content-type-options"], "nosniff");
    assert.equal(headers["x-frame-options"], "DENY");
    assert.equal(headers["referrer-policy"], "no-referrer");
    assert.equal(headers["cross-origin-opener-policy"], "same-origin");
    assert.equal(headers["x-powered-by"], undefined);
  }
});

test("pages are compressed and answer 304 to a browser that has them", async () => {
  const plain = await ask(port, "/");
  const brotli = await ask(port, "/", { "Accept-Encoding": "gzip, deflate, br" });
  const gzipped = await ask(port, "/", { "Accept-Encoding": "gzip" });
  assert.deepEqual([brotli.headers["content-encoding"], gzipped.headers["content-encoding"]], ["br", "gzip"]);
  assert.deepEqual(brotliDecompressSync(brotli.body), plain.body);
  assert.deepEqual(gunzipSync(gzipped.body), plain.body);
  assert.equal(plain.headers.vary, "Accept-Encoding");
  const again = await ask(port, "/", { "If-None-Match": String(plain.headers.etag) });
  assert.deepEqual([again.status, again.body.length], [304, 0]);
  assert.equal((await ask(port, "/", { "If-None-Match": '"other"' })).status, 200);
});

test("hashed files stay a year and use the copies made at build", async () => {
  const { headers, body } = await ask(port, SCRIPT, { "Accept-Encoding": "br, gzip" });
  assert.equal(headers["cache-control"], "public, max-age=31536000, immutable");
  assert.deepEqual([headers["content-encoding"], body.toString()], ["br", "brotli"]);
  assert.equal((await ask(port, SCRIPT, { "Accept-Encoding": "br;q=0, gzip" })).body.toString(), "gzip");
  assert.equal((await ask(port, SCRIPT)).body.toString(), "script");
  assert.equal((await ask(port, "/favicon.svg")).headers["cache-control"], "public, max-age=3600");
});

test("a video is sent in parts", async () => {
  const path = "/assets/hero-1-AbCd_123.mp4";
  const whole = await ask(port, path);
  assert.deepEqual([whole.status, whole.headers["accept-ranges"], whole.headers["content-type"]], [200, "bytes", "video/mp4"]);
  const cases: [string, number, number][] = [["bytes=0-1", 0, 1], ["bytes=10-", 10, 999], ["bytes=-5", 995, 999], ["bytes=990-5000", 990, 999]];
  for (const [range, first, last] of cases) {
    const part = await ask(port, path, { Range: range });
    assert.deepEqual([part.status, part.headers["content-range"], part.headers["content-length"]], [206, `bytes ${first}-${last}/1000`, String(last - first + 1)]);
    assert.deepEqual(part.body, VIDEO.subarray(first, last + 1));
  }
  const beyond = await ask(port, path, { Range: "bytes=1000-" });
  assert.deepEqual([beyond.status, beyond.headers["content-range"]], [416, "bytes */1000"]);
  assert.equal((await ask(port, path, { Range: "bytes=0-1", "If-Range": '"old"' })).status, 200);
  assert.equal((await ask(port, path, { Range: "bytes=0-1", "If-Range": String(whole.headers.etag) })).status, 206);
});

test("HEAD answers the headers of GET without a body, and other methods are refused", async () => {
  for (const path of ["/", "/nothing", SCRIPT, "/assets/hero-1-AbCd_123.mp4"]) {
    const [full, head] = [await ask(port, path), await ask(port, path, {}, "HEAD")];
    assert.deepEqual([head.status, head.headers["content-length"], head.body.length], [full.status, full.headers["content-length"], 0]);
  }
  const { status, headers } = await ask(port, "/", {}, "POST");
  assert.deepEqual([status, headers.allow], [405, "GET, HEAD"]);
});

test("200 requests at once draw the page once", async () => {
  let drawn = 0;
  const busy = await start(async (route) => { drawn++; return draw(route); });
  const answers = await Promise.all(Array.from({ length: 200 }, () => ask(busy.port, "/en/")));
  assert.deepEqual([answers.filter(({ status }) => status === 200).length, drawn], [200, 1]);
});

test("the memory of pages expires and does not grow with the addresses asked", async () => {
  let time = 0;
  let drawn = 0;
  const documents = newDocuments({ template, routes, modifiedOf, site: SITE, now: () => time, render: async (route) => { drawn++; return draw(route); } });
  await documents.find("/");
  await documents.find("/");
  assert.equal(drawn, 1);
  time = 60_000;
  await documents.find("/");
  assert.equal(drawn, 2);
  for (let index = 0; index < 500; index++) await documents.notFound(`/en/${index}`);
  assert.equal(documents.keptCount(), 2);
});

test("a page that cannot be drawn shows nothing of the inside, and the next request tries again", async () => {
  const lines: Record<string, string>[] = [];
  let isBroken = true;
  const broken = await start(async (route) => { if (isBroken) throw new Error("secret detail"); return draw(route); }, (line) => lines.push(line));
  const { status, headers, body } = await ask(broken.port, "/?name=visitor");
  assert.deepEqual([status, headers["cache-control"]], [500, "no-store"]);
  assert.doesNotMatch(body.toString(), /secret|Error|at /);
  assert.equal(lines.length, 1);
  assert.doesNotMatch(JSON.stringify(lines), /visitor/);
  isBroken = false;
  assert.equal((await ask(broken.port, "/")).status, 200);
});

test("a header that is too large and a request that is not HTTP are refused", async () => {
  assert.equal((await ask(port, "/", { "X-Large": "a".repeat(10_000) })).status, 431);
  const socket = connect(port, "127.0.0.1").end("nonsense\r\n\r\n");
  const [data] = (await once(socket, "data")) as [Buffer];
  assert.match(data.toString(), /^HTTP\/1\.1 400 /);
});

test("a stop lets the answer in progress end and takes no new request", async () => {
  let release = (): void => undefined;
  const isReady = new Promise<void>((resolve) => { release = resolve; });
  let hasStarted = (): void => undefined;
  const isDrawing = new Promise<void>((resolve) => { hasStarted = resolve; });
  const slow = await start(async (route) => { hasStarted(); await isReady; return draw(route); });
  const pending = ask(slow.port, "/", { Connection: "keep-alive" });
  await isDrawing;
  const stopped = stopApp(slow.server, 5_000);
  await assert.rejects(once(get({ host: "127.0.0.1", port: slow.port, agent: false }), "response"), /ECONNREFUSED/);
  release();
  assert.equal((await pending).status, 200);
  await stopped;
});

test("a stop does not wait for ever", async () => {
  const stuck = await start(() => new Promise(() => undefined));
  const pending = ask(stuck.port, "/").catch((error: NodeJS.ErrnoException) => error.code);
  await once(stuck.server, "request");
  await stopApp(stuck.server, 50);
  assert.equal(await pending, "ECONNRESET");
});

test("encodings and ranges are read as the standard says", () => {
  assert.equal(encodingOf(undefined), "identity");
  assert.equal(encodingOf("GZIP;q=0.5"), "gzip");
  assert.equal(encodingOf("br;q=0.0, deflate"), "identity");
  for (const ignored of [undefined, "bytes=-", "bytes=5-1", "bytes=0-1,4-5", "items=0-1"]) assert.equal(rangeOf(ignored, 10), undefined);
  assert.equal(rangeOf("bytes=-0", 10), "unsatisfiable");
});
