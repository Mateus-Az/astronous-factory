/**
 * The files of dist/client. They are listed once, at the start, and a request can only name a file of that list: no path of a request
 * ever reaches the file system, so there is no way out of the folder.
 */
import { createReadStream, readdirSync, statSync } from "node:fs";
import type { IncomingMessage, ServerResponse } from "node:http";
import { extname, join } from "node:path";
import { pipeline } from "node:stream/promises";
import { CACHE } from "./headers.ts";
import { encodingOf, hasCurrent, rangeOf, type Encoding } from "./negotiation.ts";

type Version = { file: string; size: number; etag: string };
export type StaticFile = { type: string; cacheControl: string; versions: Partial<Record<Encoding, Version>> & { identity: Version } };

const TYPES: Record<string, string> = {
  ".avif": "image/avif",
  ".css": "text/css; charset=utf-8",
  ".jpg": "image/jpeg",
  ".js": "text/javascript; charset=utf-8",
  ".mp4": "video/mp4",
  ".png": "image/png",
  ".svg": "image/svg+xml",
  ".txt": "text/plain; charset=utf-8",
  ".webm": "video/webm",
  ".webmanifest": "application/manifest+json",
  ".webp": "image/webp",
  ".woff2": "font/woff2",
};
const HASHED = /^\/assets\/.+-[\w-]{8}\.\w+$/;

function versionOf(file: string, encoding: Encoding): Version {
  const { size, mtimeMs } = statSync(file);
  return { file, size, etag: `"${size.toString(36)}-${Math.round(mtimeMs).toString(36)}-${encoding}"` };
}

/** Every public file by its address. The page template and the compressed copies have no address of their own. */
export function listFiles(folder: string): ReadonlyMap<string, StaticFile> {
  const names = new Set(readdirSync(folder, { recursive: true, withFileTypes: true }).filter((entry) => entry.isFile()).map((entry) => join(entry.parentPath, entry.name).slice(join(folder, "/").length)));
  const files = new Map<string, StaticFile>();
  for (const name of names) {
    if (name === "index.html" || /\.(br|gz)$/.test(name)) continue;
    const type = TYPES[extname(name)];
    if (!type) throw new Error(`${name} has no known content type; add it to server/static-files.ts`);
    const address = `/${name}`;
    files.set(address, {
      type,
      cacheControl: HASHED.test(address) ? CACHE.hashed : CACHE.named,
      versions: {
        identity: versionOf(join(folder, name), "identity"),
        ...(names.has(`${name}.br`) && { br: versionOf(join(folder, `${name}.br`), "br") }),
        ...(names.has(`${name}.gz`) && { gzip: versionOf(join(folder, `${name}.gz`), "gzip") }),
      },
    });
  }
  return files;
}

/** Send a file, or the part of it that the request asks for. Safari plays no video without parts. */
export async function sendFile(request: IncomingMessage, response: ServerResponse, { type, cacheControl, versions }: StaticFile): Promise<void> {
  const accepted = request.headers.range ? "identity" : encodingOf(request.headers["accept-encoding"]);
  const encoding = versions[accepted] ? accepted : "identity";
  const { file, size, etag } = versions[encoding] ?? versions.identity;
  const isCompressible = versions.br !== undefined || versions.gzip !== undefined;
  const headers = {
    "Cache-Control": cacheControl,
    ETag: etag,
    "Accept-Ranges": "bytes",
    ...(isCompressible && { Vary: "Accept-Encoding" }),
  };
  if (hasCurrent(request.headers["if-none-match"], etag)) return void response.writeHead(304, headers).end();

  const isSameFile = [undefined, etag].includes(request.headers["if-range"] as string | undefined);
  const range = isSameFile ? rangeOf(request.headers.range, size) : undefined;
  if (range === "unsatisfiable") return void response.writeHead(416, { ...headers, "Cache-Control": CACHE.never, "Content-Range": `bytes */${size}` }).end();

  response.writeHead(range ? 206 : 200, {
    ...headers,
    "Content-Type": type,
    "Content-Length": range ? range.end - range.start + 1 : size,
    ...(range && { "Content-Range": `bytes ${range.start}-${range.end}/${size}` }),
    ...(encoding !== "identity" && { "Content-Encoding": encoding }),
  });
  if (request.method === "HEAD") return void response.end();
  await pipeline(createReadStream(file, range), response);
}
