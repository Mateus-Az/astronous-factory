/**
 * What the factory does when something breaks, as steps over the blueprint: in each step these parts and lines are the ones at work.
 * One sentence per step is in the locales, in the same order.
 */
import type { PartId, WireId } from "./blueprint.ts";

type Step = { parts: readonly PartId[]; wires: readonly WireId[] };

export const RECOVERIES = {
  machine: [
    { parts: ["worker"], wires: ["coordinator-worker-b"] },
    { parts: ["coordinator", "engine", "ledger"], wires: ["facts-engine", "engine-ledger"] },
    { parts: ["worker", "adapter", "agent"], wires: ["coordinator-worker-a", "work-a"] },
    { parts: ["worker", "coordinator", "ledger"], wires: ["coordinator-worker-b"] },
  ],
  quota: [
    { parts: ["adapter", "agent", "account"], wires: ["work-a"] },
    { parts: ["coordinator", "engine", "ledger"], wires: ["coordinator-worker-a", "facts-engine", "engine-ledger"] },
    { parts: ["worker", "agent", "account"], wires: ["coordinator-worker-b", "work-b"] },
    { parts: ["person", "cli", "account"], wires: ["person-cli", "cli-coordinator"] },
  ],
  test: [
    { parts: ["worker", "adapter", "agent"], wires: ["coordinator-worker-c", "work-c"] },
    { parts: ["coordinator", "engine", "ledger"], wires: ["facts-engine", "engine-ledger"] },
    { parts: ["worker", "git"], wires: ["coordinator-worker-c", "machine-git-c"] },
    { parts: ["engine", "person", "cli"], wires: ["person-cli", "cli-coordinator"] },
  ],
  restart: [
    { parts: ["coordinator", "ledger"], wires: [] },
    { parts: ["ledger", "engine"], wires: ["facts-engine", "engine-ledger"] },
    { parts: ["worker", "coordinator"], wires: ["coordinator-worker-a", "coordinator-worker-b", "coordinator-worker-c"] },
    { parts: ["git"], wires: ["git-main"] },
  ],
} as const satisfies Record<string, readonly [Step, Step, Step, Step]>;

export type RecoveryId = keyof typeof RECOVERIES;
export const RECOVERY_IDS = Object.keys(RECOVERIES) as RecoveryId[];
