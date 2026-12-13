/**
 * The photographs and loops of the page. A file in `src/media/` is an approved file: until it is there, the page draws a
 * placeholder of the same shape. Names follow `<name>-<width>.<format>`; see `src/media/README.md`.
 */

export type MediaName = "hero" | "queue" | "build" | "gate" | "review" | "batch" | "evidence" | "approval" | "scale";

type Media = { width: number; height: number };

const PANEL = { width: 3, height: 2 };
const WIDE = { width: 16, height: 9 };

export const MEDIA: Record<MediaName, Media> = {
  hero: WIDE,
  queue: PANEL,
  build: PANEL,
  gate: PANEL,
  review: PANEL,
  batch: PANEL,
  evidence: PANEL,
  approval: PANEL,
  scale: WIDE,
};

const files = import.meta.glob<string>("../media/*.{avif,webp,webm,mp4}", { eager: true, query: "?url", import: "default" });

export type MediaFile = { url: string; width: number };

export function filesOf(name: MediaName, format: "avif" | "webp" | "webm" | "mp4"): MediaFile[] {
  const pattern = new RegExp(`/${name}-(\\d+)\\.${format}$`);
  return Object.entries(files)
    .flatMap(([path, url]) => { const width = pattern.exec(path)?.[1]; return width ? [{ url, width: Number(width) }] : []; })
    .sort((a, b) => a.width - b.width);
}
