/**
 * The scenes of "how it works": one photograph each, covering one or two stages of the path. `side` is the corner of the
 * photograph dark enough for text; `focus` keeps the subject in view when a tall screen crops the sides.
 */
import type { MediaName } from "@/content/media.ts";
import type { Stage } from "@/simulation/stages.ts";

export type SceneName = Exclude<MediaName, "hero" | "scale">;
export type Scene = { media: SceneName; stages: readonly Stage[]; side: "start" | "end"; focus: string };

export const SCENES: readonly Scene[] = [
  { media: "queue", stages: ["queue"], side: "end", focus: "object-[26%_50%]" },
  { media: "build", stages: ["build"], side: "start", focus: "object-center" },
  { media: "gate", stages: ["gate"], side: "start", focus: "object-center" },
  { media: "review", stages: ["review"], side: "start", focus: "object-[64%_50%]" },
  { media: "batch", stages: ["batch", "tests"], side: "end", focus: "object-[24%_50%]" },
  { media: "evidence", stages: ["evidence"], side: "end", focus: "object-center" },
  { media: "approval", stages: ["approval", "main"], side: "end", focus: "object-[60%_50%]" },
];

/** Every stage the scenes tell, in order: the whole path of a request. */
export const BEATS: readonly Stage[] = SCENES.flatMap(({ stages }) => stages);
