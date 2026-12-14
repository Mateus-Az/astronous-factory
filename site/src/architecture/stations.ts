/** The stages a reader can try on the architecture page, each with the facts of an ordinary moment in it. */
import { known, type Facts, type Station } from "./decide.ts";

const ABSENT = { status: "absent" } as const;

export const STATIONS = {
  queue: {
    subject: "request", stage: "queue",
    facts: { "cancel.requested": known(false), "plan.status": known("accepted"), "dependencies.cancelled": known([]), "dependencies.open": known([]) },
  },
  build: {
    subject: "request", stage: "build",
    facts: { "cancel.requested": known(false), "delivery.status": known("delivered"), "agent.advice": known("continue"), "message.overdue": known(false) },
  },
  gate: {
    subject: "request", stage: "gate",
    facts: { "cancel.requested": known(false), "git.merged": known(false), "gate.result": known("passed"), "review.missing": known(["code"]), "review.result": ABSENT },
  },
  review: {
    subject: "request", stage: "review",
    facts: { "cancel.requested": known(false), "git.merged": known(false), "gate.result": known("passed"), "review.missing": known([]), "review.result": known("approve") },
  },
  approval: {
    subject: "batch", stage: "approval",
    facts: { "git.merged": known(false), "after.declared": known(false), "members.changed": known(false), "base.current": known(true), "approval.answer": known("approve") },
  },
} as const satisfies Record<string, Station & { facts: Facts }>;

export type StationId = keyof typeof STATIONS;
export const STATION_IDS = Object.keys(STATIONS) as StationId[];
