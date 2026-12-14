/** Starts the site. Reads the environment once: PORT, HOST and SITE_URL, the absolute address for canonical links and the sitemap. */
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { loadRoutes, type Route } from "../src/seo/routes.ts";
import { readSiteUrl } from "../src/seo/site.ts";
import { newApp, stopApp } from "./app.ts";
import { render } from "./render.tsx";

/** Written by server/vite.config.ts: when the sources of each language last changed. */
declare const MODIFIED: Record<string, string>;

const STOP_GRACE_MS = 8_000;
const log = (line: Record<string, string>): void => console.log(JSON.stringify({ time: new Date().toISOString(), ...line }));

const clientFolder = fileURLToPath(new URL("../client", import.meta.url));
const site = readSiteUrl(process.env.SITE_URL);
const routes = await loadRoutes();
const modifiedOf = ({ language }: Route): Date => new Date(MODIFIED[language.code] ?? Number.NaN);
const server = newApp({ clientFolder, template: readFileSync(`${clientFolder}/index.html`, "utf8"), routes, modifiedOf, site, render, log });

// The first visitor should not wait for the first drawing, and a page that cannot be drawn must stop the start.
const port = Number(process.env.PORT ?? 3000);
for (const route of routes) await render(route);
server.listen(port, process.env.HOST ?? "0.0.0.0", () => log({ level: "info", event: "started", port: String(port), site: site ?? "not set: absolute tags are left out" }));

for (const signal of ["SIGTERM", "SIGINT"] as const) {
  process.once(signal, () => {
    log({ level: "info", event: "stopping", signal });
    void stopApp(server, STOP_GRACE_MS).then(() => process.exit(0));
  });
}
