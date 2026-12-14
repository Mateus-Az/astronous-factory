/**
 * Draws the files of public/ that come from the brand: the icons, and the image a shared link shows, one per page and language.
 * Run it after a change of a `sentence` in a locale, of the brand or of the poster: `node --experimental-strip-types scripts/share_images.mjs`.
 * It needs Chrome, which shapes every script, and ImageMagick. The results are stored because the container build has neither.
 */
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { PAGES } from "../src/content/pages.ts";
import { loadRoutes } from "../src/seo/routes.ts";
import { escapeHtml, SHARE_IMAGE, shareImageOf } from "../src/seo/site.ts";

const fileOf = (path) => fileURLToPath(new URL(`../${path}`, import.meta.url));
const chrome = process.env.CHROME ?? "google-chrome";
const workspace = mkdtempSync(join(tmpdir(), "share-images-"));

/** A screenshot of `body` with exactly this size. Chrome keeps its own profile in the workspace, away from the one of the person. */
function draw(name, width, height, body, styles = "") {
  const source = join(workspace, `${name}.html`);
  const picture = join(workspace, `${name}.png`);
  writeFileSync(source, `<!doctype html><meta charset="utf-8"><style>*{margin:0;box-sizing:border-box}body{width:${width}px;height:${height}px;overflow:hidden}${styles}</style>${body}`);
  execFileSync(chrome, [
    "--headless", "--disable-gpu", "--hide-scrollbars", "--allow-file-access-from-files", "--force-device-scale-factor=1",
    "--default-background-color=00000000", `--user-data-dir=${join(workspace, "profile")}`, `--window-size=${width},${height}`, `--screenshot=${picture}`, `file://${source}`,
  ], { stdio: "ignore", timeout: 60_000 });
  return picture;
}

function drawIcon(path, size, { corners = false, scale = 1 } = {}) {
  const symbol = readFileSync(fileOf("public/favicon.svg"), "utf8").replace('rx="6"', corners ? 'rx="6"' : 'rx="0"');
  const picture = draw(`icon-${size}-${scale}`, size, size, symbol, `body{background:${corners ? "none" : "#071314"}}svg{display:block;width:100%;height:100%;transform:scale(${scale})}`);
  execFileSync("magick", [picture, "-strip", fileOf(path)]);
}

const SHARE_STYLES = `
  @font-face{font-family:Urbanist;src:url("file://${fileOf("fonts/Urbanist-latin.woff2")}");font-weight:100 900}
  body{background:#050b0c;color:#eef5f6;font-family:Urbanist,"Noto Sans CJK SC","Noto Sans Devanagari","Noto Sans Arabic",sans-serif}
  .glass{position:absolute;inset:0 0 0 auto;width:1120px;height:630px;object-fit:cover}
  .shade{position:absolute;inset:0;background:linear-gradient(90deg,#050b0c 18%,#050b0cb0 46%,#050b0c00 78%)}
  .text{position:absolute;inset:64px;display:flex;flex-direction:column;justify-content:space-between;align-items:flex-start}
  .text svg{width:400px;height:auto}
  h1{max-width:540px;font-size:72px;font-weight:500;line-height:1.08;text-wrap:balance;text-align:left}
  h1:lang(en),h1:lang(pt),h1:lang(es){letter-spacing:-.03em}
  h1:lang(hi),h1:lang(ar){line-height:1.35}`;

function drawShareImage({ page, language, text }) {
  const { sentence } = text.meta[page];
  const { width, height } = SHARE_IMAGE;
  const lockup = readFileSync(fileOf("src/seo/brand/lockup.svg"), "utf8");
  const body = `<img class="glass" src="file://${fileOf("src/seo/brand/glass.jpg")}"><div class="shade"></div><div class="text">${lockup}<h1 lang="${language.code}" dir="${language.direction}">${escapeHtml(sentence)}</h1></div>`;
  const picture = draw(`share-${language.code}-${page}`, width, height, body, SHARE_STYLES);
  // The comment says which sentence was drawn, so a test finds an image that is out of date.
  execFileSync("magick", [picture, "-strip", "-set", "comment", sentence, "-quality", "86", fileOf(`public/${shareImageOf(language, page)}`)]);
}

try {
  drawIcon("public/apple-touch-icon.png", 180);
  drawIcon("public/icon-192.png", 192, { corners: true });
  drawIcon("public/icon-512.png", 512, { corners: true });
  // A maskable icon may lose everything outside the middle 80 %.
  drawIcon("public/icon-maskable-512.png", 512, { scale: 0.75 });
  for (const route of await loadRoutes(PAGES)) drawShareImage(route);
} finally {
  rmSync(workspace, { recursive: true, force: true });
}
