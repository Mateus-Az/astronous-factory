/** Answers every request: health, pages, files, redirects to the one address of a page, and errors that show nothing of the inside. */
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { newDocuments, type Content, type Site } from "./documents.ts";
import { CACHE, SECURITY_HEADERS } from "./headers.ts";
import { encodingOf, hasCurrent } from "./negotiation.ts";
import { listFiles, sendFile } from "./static-files.ts";

type App = Omit<Site, "now"> & {
  clientFolder: string;
  /** One line per failure. It never receives an address, a header or anything else a visitor sent. */
  log: (line: Record<string, string>) => void;
  now?: () => number;
};

const LIMITS = { maxHeaderSize: 8_192, headersTimeout: 5_000, requestTimeout: 10_000, keepAliveTimeout: 10_000, connectionsCheckingInterval: 2_000 };
/** A connection that moves no byte for this long is closed, also in the middle of an answer. */
const SILENCE_LIMIT_MS = 30_000;
const PLAIN = "text/plain; charset=utf-8";

function sendText(response: ServerResponse, status: number, text: string, headers: Record<string, string> = {}): void {
  response.writeHead(status, { "Content-Type": PLAIN, "Content-Length": Buffer.byteLength(text), "Cache-Control": CACHE.never, ...headers }).end(text);
}

function sendContent(request: IncomingMessage, response: ServerResponse, { status, type, cacheControl, etag, bodies }: Content): void {
  const headers = { "Cache-Control": cacheControl, ETag: etag, Vary: "Accept-Encoding" };
  if (status === 200 && hasCurrent(request.headers["if-none-match"], etag)) return void response.writeHead(304, headers).end();
  const encoding = encodingOf(request.headers["accept-encoding"]);
  const body = bodies[encoding];
  response.writeHead(status, { ...headers, "Content-Type": type, "Content-Length": body.length, ...(encoding !== "identity" && { "Content-Encoding": encoding }) });
  response.end(body);
}

/** The address this one should have been: single slashes, no index.html, a final slash. */
const tidy = (path: string): string => `${path}/`.replaceAll(/\/{2,}/g, "/").replace(/\/index\.html\/$/, "/");

export function newApp({ clientFolder, log, now = Date.now, ...site }: App): Server {
  const files = listFiles(clientFolder);
  const documents = newDocuments({ ...site, now });

  async function answer(request: IncomingMessage, response: ServerResponse): Promise<void> {
    if (request.method !== "GET" && request.method !== "HEAD") return sendText(response, 405, "Method not allowed\n", { Allow: "GET, HEAD" });
    const [path = "", ...query] = (request.url ?? "").split("?");
    if (!path.startsWith("/")) return sendText(response, 400, "Bad request\n");
    if (path === "/healthz") return sendText(response, 200, "ok\n");

    const file = files.get(path);
    if (file) return sendFile(request, response, file);
    const document = documents.find(path);
    if (document) return sendContent(request, response, await document);
    // Only to a page that exists, so an address such as "//other.example" cannot lead to another site.
    if (documents.isPage(tidy(path))) return sendText(response, 301, "", { Location: [tidy(path), ...query].join("?"), "Cache-Control": CACHE.named });
    return sendContent(request, response, await documents.notFound(path));
  }

  const server = createServer(LIMITS, (request, response) => {
    for (const [name, value] of Object.entries(SECURITY_HEADERS)) response.setHeader(name, value);
    answer(request, response).catch((error: unknown) => {
      // The visitor left in the middle of a file: not a failure of the server.
      if (response.destroyed || response.headersSent) return void response.destroy();
      log({ level: "error", event: "answer_failed", error: error instanceof Error ? `${error.name}: ${error.message}` : "unknown" });
      sendText(response, 500, "The page could not be shown. Please try again in a moment.\n");
    });
  });
  return server.setTimeout(SILENCE_LIMIT_MS);
}

/** Take no new connection, let the answers in progress end, and close what is left after `graceMs`. */
export function stopApp(server: Server, graceMs: number): Promise<void> {
  return new Promise((resolve) => {
    const closeIdle = setInterval(() => server.closeIdleConnections(), 100);
    const closeAll = setTimeout(() => server.closeAllConnections(), graceMs);
    server.close(() => {
      clearInterval(closeIdle);
      clearTimeout(closeAll);
      resolve();
    });
  });
}
