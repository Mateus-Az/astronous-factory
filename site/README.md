# Site

The public pages that explain Astronous Factory: the home page, with a simulation of the factory, and the architecture page, with
the system as a drawing to travel. A small Node server draws each page in each language, so the whole text is in the HTML, and
JavaScript adds what moves and what answers.

```sh
npm ci --ignore-scripts
npm run dev      # development, without the server
npm run check    # types
npm test         # the rule table, the search tags and the server
npm run build    # dist/client and dist/server, then reads every page as a crawler does
npm start        # http://localhost:3000
```

| Path | Contents |
|---|---|
| `src/content/status.ts` | What is in use and what is measured. Edit this one when the state of the factory changes |
| `src/content/locales/` | Every text, one file per language; `architecture/` holds the texts of that page, loaded only there |
| `src/content/pages.ts` | The pages, and which of them are published |
| `src/tree.tsx`, `src/site.tsx` | The tree the server draws and the browser hydrates, and the frame every page shares |
| `src/pages/` | One file per page; each is downloaded only when its page is asked for |
| `src/simulation/` | The rule table of the home page and the pure engine that reads it. No screen, no clock |
| `src/simulation/projects.ts` | The example `astronous.yaml` files |
| `src/architecture/` | The real rules of the packaged flow and a small engine that decides as `astronous.engine` does; a test compares them with `default.yaml` |
| `src/components/architecture/` | The chapters of the architecture page; `blueprint-drawing.tsx` draws the system on three sheets |
| `src/motion/director.tsx` | The only file that knows GSAP and Lenis. It loads after the first screen and leaves the page readable without it |
| `src/seo/` | Titles, canonical and language links, share tags, structured data, sitemap, and the audit that the build runs |
| `src/media/` | Approved photographs and the opening film; see its README |
| `src/components/ui/` | shadcn/ui components |
| `fonts/` | Urbanist and Geist Mono, latin subset, with their license (`OFL.txt`) |
| `server/` | The server: pages, files, headers, limits. `node:http` only |
| `public/` | Icons, manifest and share images, drawn by `scripts/share_images.mjs` |

## Run it

`dist/` is complete: it needs Node 22.12 or newer and no `node_modules`. `compose.yaml` is an example of the container, which runs
without root, on a read-only file system, with 256 MB.

| Variable | Default | Use |
|---|---|---|
| `SITE_URL` | none | The public address, such as `https://example.test`. Without it the canonical, language, share image and sitemap addresses are left out |
| `PORT`, `HOST` | `3000`, `0.0.0.0` | Where the server listens |

`GET /healthz` answers `ok`. SIGTERM lets the answers in progress end.

## Rules of the page

- **Only facts.** What the page says comes from `README.md`, `docs/` and the Git history of the repository. Tests compare the module
  list with `docs/MODULES.md`, the rules of the architecture page with the packaged flow, and every file the page names with the
  repository. When one of them fails, the page is behind the code: change the page.
- **Readable without scripts.** Nothing is hidden in the HTML. The starting state of an animation is set by the browser, never by
  the server, and a visitor who prefers reduced motion gets the still page with a button to turn motion on.
- **Strict content security policy.** No inline style or script and no request to another host, so no `style` property in React:
  positions come from classes, SVG attributes and the CSSOM.
- **The server and the browser draw the same tree.** A component reads `window`, `document`, the clock or `matchMedia` only inside
  an effect.

## Libraries and licenses

| Library | Use | License |
|---|---|---|
| React, Vite, Tailwind CSS, tailwind-merge, clsx, Radix UI | The page, the build and the shadcn/ui components | MIT |
| class-variance-authority | Variants of the shadcn/ui components | Apache-2.0 |
| Lenis | Smooth scrolling | MIT |
| GSAP with ScrollTrigger and SplitText, `@gsap/react` | The scroll-driven scenes of the home page, and titles and rows that arrive as they enter the screen | GSAP standard "no charge" license, which is **not** an open source license: <https://gsap.com/standard-license> |
| Urbanist, Geist Mono | Text and code | SIL Open Font License 1.1 |

GSAP is used at no charge under its own terms, not under the Apache License of this repository: read its license before reusing
this code in another product. The drawings of the architecture page need none of these libraries: they move with React state, CSS
and SVG.

## Add a language

1. Create its file in `src/content/locales/` and in `src/content/locales/architecture/`, then add its line to the `index.ts` of each
   folder, with the folder name of each page.
2. Run `node --experimental-strip-types scripts/share_images.mjs`, which needs Chrome and ImageMagick.
3. Run `npm run check`, `npm test` and `npm run build`. The address, the menu, the language links and the sitemap follow.

## Add a page

1. Add its name to `PAGES` in `src/content/pages.ts`. `npm run check` then lists what is missing: folder, texts, structured data.
2. Draw it in a file of `src/pages/`, add its line to `CONTENT` in `src/tree.tsx`, and run the share image script as above.
3. Add its name to `PUBLISHED`. Until then its address answers 404 and no sitemap or language link names it.
