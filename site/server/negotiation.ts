/** Reads the request headers that choose between versions of the same content. Pure. */

export type Encoding = "br" | "gzip" | "identity";
export type ByteRange = { start: number; end: number };

/** The best encoding the client accepts. A weight of zero is a refusal. */
export function encodingOf(accepted: string | undefined): Encoding {
  const names = (accepted ?? "").split(",").map((part) => part.trim().toLowerCase()).filter((part) => !/;\s*q=0(\.0*)?$/.test(part)).map((part) => part.split(";")[0]?.trim());
  if (names.includes("br")) return "br";
  return names.includes("gzip") ? "gzip" : "identity";
}

const opaque = (tag: string): string => tag.trim().replace(/^W\//, "");

export const hasCurrent = (ifNoneMatch: string | undefined, etag: string): boolean =>
  ifNoneMatch !== undefined && (ifNoneMatch.trim() === "*" || ifNoneMatch.split(",").some((tag) => opaque(tag) === opaque(etag)));

/** The one range asked for, "unsatisfiable", or undefined to send the whole file. Several ranges at once are sent as the whole file. */
export function rangeOf(header: string | undefined, size: number): ByteRange | "unsatisfiable" | undefined {
  const [, first = "", last = ""] = /^bytes=(\d*)-(\d*)$/.exec(header?.trim() ?? "") ?? [];
  if (!first && !last) return undefined;
  if (first && last && Number(last) < Number(first)) return undefined;
  const start = first ? Number(first) : Math.max(0, size - Number(last));
  const end = first && last ? Math.min(Number(last), size - 1) : size - 1;
  return start > end ? "unsatisfiable" : { start, end };
}
