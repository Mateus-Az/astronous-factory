/** The two builds of the site: the files for the browser, and one server that carries its libraries, so it runs without node_modules. */
import { fileURLToPath } from "node:url";
import { defineConfig, mergeConfig } from "vite";
import { LANGUAGES } from "../src/content/locales/index.ts";
import shared from "../vite.config.ts";
import { modifiedOf } from "./modified.ts";

const folder = fileURLToPath(new URL("..", import.meta.url));

export default defineConfig(({ isSsrBuild }) => mergeConfig(shared, {
  // The same address in both builds: the browser must find in the HTML exactly what it would draw.
  base: "/",
  ...(isSsrBuild && {
    build: { copyPublicDir: false, target: "node22" },
    define: {
      MODIFIED: JSON.stringify(Object.fromEntries(LANGUAGES.map(({ code }) => [code, modifiedOf(folder, code).toISOString()]))),
      "process.env.NODE_ENV": JSON.stringify("production"),
    },
    ssr: { noExternal: true },
  }),
}));
