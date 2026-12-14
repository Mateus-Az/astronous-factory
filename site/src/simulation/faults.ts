/** Faults a visitor can cause. Each one only replaces facts; the rule table decides what to do about it. */
import { pathOf, type Project } from "./projects.ts";
import { conditionsOf, type Facts, type Rule } from "./rules.ts";
import type { Stage } from "./stages.ts";

export type FaultId =
  | "agent" | "test" | "quota" | "machine" | "gate" | "reviewer" | "conflict" | "flaky" | "image" | "main";

type Fault = { id: FaultId; facts: Partial<Record<Stage, Facts>> };

/** In priority order: when two faults touch the same fact, the first one wins. */
export const FAULTS: readonly Fault[] = [
  { id: "agent", facts: { build: { agent: "crashed" }, review: { verdict: "missing" } } },
  { id: "test", facts: { tests: { tests: "red", repeat: "always fails" } } },
  { id: "quota", facts: { build: { account: "out of quota" } } },
  { id: "machine", facts: { gate: { machine: "down" }, tests: { machine: "down" }, evidence: { machine: "down" } } },
  { id: "gate", facts: { gate: { checks: "failed" } } },
  { id: "reviewer", facts: { review: { verdict: "changes needed" } } },
  { id: "conflict", facts: { batch: { merge: "conflict" } } },
  { id: "flaky", facts: { tests: { tests: "red", repeat: "passes sometimes" } } },
  { id: "image", facts: { evidence: { images: "new error" } } },
  { id: "main", facts: { approval: { main: "moved" } } },
];

export const faultStages = (fault: Fault, project: Project): Stage[] => pathOf(project).filter((stage) => fault.facts[stage]);

/** Only the faults that some stage of this project can notice. */
export const faultsOf = (project: Project): Fault[] => FAULTS.filter((fault) => faultStages(fault, project).length > 0);

export function applyFaults(facts: Facts, stage: Stage, active: readonly FaultId[]): Facts {
  const replacements = FAULTS.filter(({ id }) => active.includes(id)).map((fault) => fault.facts[stage]);
  return Object.assign({}, facts, ...replacements.reverse());
}

/** Whether the rule fired because of a fact this fault replaced. */
export const triggered = (fault: Fault, rule: Rule): boolean =>
  conditionsOf(rule).some(([name, condition]) => fault.facts[rule.stage]?.[name] === condition);
