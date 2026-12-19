/** Draws one page in one language as HTML that `src/main.tsx` hydrates. */
import { PassThrough } from "node:stream";
import { text as textOf } from "node:stream/consumers";
import { renderToPipeableStream } from "react-dom/server";
import type { Route } from "../src/seo/routes.ts";
import { treeOf } from "../src/tree.tsx";

const TIME_LIMIT_MS = 5_000;

/**
 * The whole page is collected before it is sent: it has no part that waits for data, so a partial answer would arrive no earlier, and
 * the ETag and the compressed forms need the complete text.
 */
async function draw(page: React.ReactNode): Promise<string> {
  const output = new PassThrough();
  const stream = renderToPipeableStream(page, {
    onAllReady: () => stream.pipe(output),
    onShellError: (error) => { output.destroy(error as Error); },
    onError: (error) => { output.destroy(error as Error); },
  });
  const limit = setTimeout(() => stream.abort(new Error("the page took too long to draw")), TIME_LIMIT_MS);
  try {
    return await textOf(output);
  } finally {
    clearTimeout(limit);
  }
}

export async function render({ page, language: { code } }: Route): Promise<string> {
  return draw(await treeOf(code, page));
}
