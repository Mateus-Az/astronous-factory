import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  // Relative, so the page works at the root of a domain or under any path.
  base: "./",
  // An inlined photograph would be in every srcset and in the script: each one must stay a file.
  build: { assetsInlineLimit: 0 },
  plugins: [react(), tailwindcss()],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
});
