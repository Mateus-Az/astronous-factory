/** Ends a build: compresses the text files of dist/client, then starts the built server once and reads every page as a crawler does. */
import { spawn } from "node:child_process";
import { copyFileSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { once } from "node:events";
import { createServer, type AddressInfo } from "node:net";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { brotliCompressSync, gzipSync } from "node:zlib";
import { problemsOf } from "../src/seo/audit.ts";
import { loadRoutes } from "../src/seo/routes.ts";
import { shareImageOf } from "../src/seo/site.ts";

const SITE = "https://example.test";
const client = fileURLToPath(new URL("../dist/client", import.meta.url));

function compress(): void {
  copyFileSync(fileURLToPath(new URL("../fonts/OFL.txt", import.meta.url)), join(client, "assets/OFL.txt"));
  for (const name of readdirSync(client, { recursive: true, encoding: "utf8" })) {
    if (!/\.(js|css|svg|txt|webmanifest)$/.test(name)) continue;
    const content = readFileSync(join(client, name));
    if (content.length < 1024) continue;
    writeFileSync(join(client, `${name}.br`), brotliCompressSync(content));
    writeFileSync(join(client, `${name}.gz`), gzipSync(content, { level: 9 }));
  }
}

async function freePort(): Promise<number> {
  const probe = createServer().listen(0, "127.0.0.1");
  await once(probe, "listening");
  const { port } = probe.address() as AddressInfo;
  probe.close();
  return port;
}

async function listProblems(origin: string): Promise<string[]> {
  const problems: string[] = [];
  const routes = await loadRoutes();
  for (const route of routes) {
    const page = await (await fetch(origin + route.path)).text();
    problems.push(...problemsOf(page, { route, routes, site: SITE }).map((problem) => `${route.path}: ${problem}`));
    const local = [...page.matchAll(/(?:src|href)="(\/[^"]*)"/g)].map(([, path = ""]) => path);
    for (const path of new Set([...local, `/${shareImageOf(route.language, route.page)}`])) {
      const { status } = await fetch(origin + path, { method: "HEAD" });
      if (status !== 200) problems.push(`${route.path}: ${path} answers ${status}`);
    }
  }
  const sitemap = await (await fetch(`${origin}/sitemap.xml`)).text();
  const listed = [...sitemap.matchAll(/<loc>(.*?)<\/loc>/g)].map(([, address]) => address);
  if (listed.join() !== routes.map(({ path }) => SITE + path).join()) problems.push(`sitemap.xml lists ${listed.join(", ")}`);
  return problems;
}

compress();
const port = await freePort();
const server = spawn(process.execPath, [fileURLToPath(new URL("../dist/server/main.js", import.meta.url))], {
  env: { ...process.env, HOST: "127.0.0.1", PORT: String(port), SITE_URL: SITE },
  stdio: ["ignore", "pipe", "inherit"],
});
try {
  await Promise.race([once(server.stdout, "data"), once(server, "exit").then(() => Promise.reject(new Error("the built server did not start")))]);
  const problems = await listProblems(`http://127.0.0.1:${port}`);
  if (problems.length > 0) {
    console.error(`The pages are not ready:\n- ${problems.join("\n- ")}`);
    process.exitCode = 1;
  }
} finally {
  server.kill();
}
