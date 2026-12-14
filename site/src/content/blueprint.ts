/**
 * The system as the blueprint draws it: its parts, the lines between them and the trip of one request over those lines. Names and
 * texts are in the locales; where each thing sits on the sheet is in `components/architecture/blueprint-drawing.tsx`.
 */
import type { Actor } from "@/simulation/stages.ts";

export const PARTS = ["person", "cli", "coordinator", "flow", "engine", "ledger", "worker", "adapter", "agent", "account", "git"] as const;
export type PartId = (typeof PARTS)[number];

/** Whose colour a part wears. An account is drawn as a person's: only a person enables one. */
export const PART_ACTORS: Record<PartId, Actor> = {
  person: "person", cli: "code", coordinator: "code", flow: "code", engine: "code", ledger: "code",
  worker: "code", adapter: "code", agent: "agent", account: "person", git: "code",
};

/** Where a part lives in the repository. Identifiers, the same in every language. */
export const PART_SOURCES: Record<PartId, string> = {
  person: "astronous.yaml: people",
  cli: "astronous.cli",
  coordinator: "astronous.coordinator",
  flow: "astronous.engine.flows",
  engine: "astronous.engine",
  ledger: "astronous.coordinator.ledger",
  worker: "astronous.worker",
  adapter: "astronous.adapters",
  agent: "astronous.yaml: adapters",
  account: "astronous.routing",
  git: "astronous.engine.state",
};

/** Three machines stand for any number of them. The third one runs commands, which need no account. */
export const MACHINES = ["a", "b", "c"] as const;
export type MachineId = (typeof MACHINES)[number];

/** A line of the drawing and the parts at its ends. */
export const WIRES = {
  "person-cli": ["person", "cli"],
  "cli-coordinator": ["cli", "coordinator"],
  "flow-engine": ["flow", "engine"],
  "facts-engine": ["coordinator", "engine", "ledger"],
  "engine-ledger": ["engine", "ledger"],
  "coordinator-worker-a": ["coordinator", "worker"],
  "coordinator-worker-b": ["coordinator", "worker"],
  "coordinator-worker-c": ["coordinator", "worker"],
  "work-a": ["worker", "adapter", "agent"],
  "work-b": ["worker", "adapter", "agent"],
  "work-c": ["worker", "adapter", "agent"],
  "machine-git-a": ["worker", "git"],
  "machine-git-b": ["worker", "git"],
  "machine-git-c": ["worker", "git"],
  "git-main": ["git"],
} as const satisfies Record<string, readonly PartId[]>;

export type WireId = keyof typeof WIRES;

/** What a part touches besides the ends of its own lines. */
const NEIGHBOURS: Partial<Record<PartId, readonly PartId[]>> = { agent: ["account"], account: ["agent", "person"], coordinator: ["flow"] };

export const wiresOf = (part: PartId): WireId[] => (Object.keys(WIRES) as WireId[]).filter((wire) => (WIRES[wire] as readonly PartId[]).includes(part));

/** The part itself and everything it touches. */
export const reachOf = (part: PartId): PartId[] => [...new Set([part, ...wiresOf(part).flatMap((wire) => WIRES[wire]), ...(NEIGHBOURS[part] ?? [])])];

type Leg = readonly [wire: WireId, direction: 1 | -1];
export type Tone = "code" | "agent" | "person";

/** One request from a person to `main`: in each phase a light runs these lines in this order. */
export const JOURNEY = [
  { id: "submit", tone: "person", legs: [["person-cli", 1], ["cli-coordinator", 1]] },
  { id: "decide", tone: "code", legs: [["facts-engine", 1], ["engine-ledger", 1]] },
  { id: "build", tone: "agent", legs: [["coordinator-worker-a", 1], ["work-a", 1], ["work-a", -1], ["machine-git-a", 1]] },
  { id: "report", tone: "code", legs: [["coordinator-worker-a", -1], ["facts-engine", 1], ["engine-ledger", 1]] },
  { id: "gate", tone: "code", legs: [["coordinator-worker-c", 1], ["work-c", 1], ["work-c", -1], ["coordinator-worker-c", -1]] },
  { id: "review", tone: "agent", legs: [["coordinator-worker-b", 1], ["work-b", 1], ["work-b", -1], ["coordinator-worker-b", -1]] },
  { id: "ask", tone: "person", legs: [["facts-engine", 1], ["engine-ledger", 1], ["cli-coordinator", -1], ["person-cli", -1]] },
  { id: "approve", tone: "person", legs: [["person-cli", 1], ["cli-coordinator", 1], ["facts-engine", 1], ["engine-ledger", 1]] },
  { id: "merge", tone: "code", legs: [["coordinator-worker-c", 1], ["machine-git-c", 1], ["git-main", 1]] },
] as const satisfies readonly { id: string; tone: Tone; legs: readonly Leg[] }[];

export type PhaseId = (typeof JOURNEY)[number]["id"];
