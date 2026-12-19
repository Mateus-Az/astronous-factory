/** The stages a request can be in, and who acts in each one. Names and summaries live in the locales. */

export type Stage =
  | "queue" | "build" | "gate" | "review" | "batch" | "tests" | "evidence" | "approval" | "main"
  | "returned" | "person";

export type Actor = "code" | "agent" | "person";

export const ACTORS: Record<Stage, Actor> = {
  queue: "code",
  build: "agent",
  gate: "code",
  review: "agent",
  batch: "code",
  tests: "code",
  evidence: "code",
  approval: "person",
  main: "code",
  returned: "code",
  person: "person",
};

export const STAGES = Object.keys(ACTORS) as Stage[];
