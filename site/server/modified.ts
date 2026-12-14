/** When the sources of each language last changed, for the sitemap. Runs at build time, because the container has no sources. */
import { execFileSync } from "node:child_process";
import { readdirSync, statSync } from "node:fs";
import { join } from "node:path";

const TRANSLATION = /^src\/content\/locales\/(?!index|types)/;
const PAGE_SOURCE = /(?<!\.test)\.(tsx?|css)$/;

/**
 * The commit that last touched the page, or the newest file when there is no repository or a change is not committed yet.
 * LIMIT: a container build from a fresh clone has no history and dates every file with the clone; build from a working copy.
 */
export function modifiedOf(folder: string, code: string): Date {
  const own = `src/content/locales/${code.toLowerCase()}.ts`;
  const files = readdirSync(join(folder, "src"), { recursive: true, encoding: "utf8" })
    .map((file) => `src/${file}`)
    .filter((file) => PAGE_SOURCE.test(file) && (!TRANSLATION.test(file) || file === own));
  const git = (...words: string[]): string => execFileSync("git", [...words, "--", ...files], { cwd: folder, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();
  try {
    const committed = git("status", "--porcelain") === "" ? git("log", "-1", "--format=%cI") : "";
    if (committed) return new Date(committed);
  } catch {
    // No git, or no repository: the dates of the files are the best record there is.
  }
  return new Date(Math.max(...files.map((file) => statSync(join(folder, file)).mtimeMs)));
}
