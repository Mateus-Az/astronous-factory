/** Decides and applies one step of a request. Pure: no clock, no randomness, no screen. */
import { applyFaults, FAULTS, triggered, type FaultId } from "./faults.ts";
import { pathOf, projectOf, type Limits, type Project, type ProjectId } from "./projects.ts";
import { conditionsOf, rulesOf, type Condition, type Facts, type FactValue, type Request, type Rule, type RuleId } from "./rules.ts";
import { ACTORS, type Stage } from "./stages.ts";

export type Tone = "machine" | "person" | "failed" | "passed";
/** What happened, as data. `content/describe.ts` turns it into a sentence of the reader's language. */
export type RequestDecision = { kind: "request"; project: ProjectId; stage: Stage; to: Stage; rule: RuleId; tone: Tone };

export type Simulation = {
  readonly project: ProjectId;
  readonly stage: Stage;
  readonly request: Request;
  readonly faults: readonly FaultId[];
  readonly faultsPersist: boolean;
  /** Steps in a row that stayed in the same stage. */
  readonly stalled: number;
};

const NEW_REQUEST: Request = { accounts: 2, crashes: 0, returns: 0, repeated: false, answer: "none" };

export const newSimulation = (project: ProjectId): Simulation =>
  ({ project, stage: "queue", request: NEW_REQUEST, faults: [], faultsPersist: false, stalled: 0 });

function healthyFacts(stage: Stage, request: Request): Facts {
  const facts: Record<Stage, Facts> = {
    queue: { "accounts with quota": request.accounts },
    build: { account: "has quota", agent: "delivered" },
    gate: { machine: "up", checks: "passed" },
    review: { verdict: "approved" },
    batch: { merge: "clean" },
    tests: { machine: "up", tests: "green" },
    evidence: { machine: "up", images: "no new error" },
    approval: { main: "unchanged", answer: request.answer },
    main: {},
    returned: { "returns so far": request.returns },
    person: { answer: request.answer },
  };
  return facts[stage];
}

/** Everything the code knows when it decides at this stage. */
export function factsOf({ stage, request, faults }: Simulation): Facts {
  const facts = applyFaults(healthyFacts(stage, request), stage, faults);
  if (facts.agent === "crashed") facts["crashes in a row"] = request.crashes + 1;
  if (facts.tests === "red" && !request.repeated) facts.repeat = "not done";
  return facts;
}

export const limitOf = (limit: number | keyof Limits, limits: Limits): number => (typeof limit === "number" ? limit : limits[limit]);

function holds(condition: Condition, value: FactValue | undefined, limits: Limits): boolean {
  if (typeof condition !== "object") return value === condition;
  const [operator, limit] = condition;
  if (typeof value !== "number") return false;
  return operator === "<" ? value < limitOf(limit, limits) : value >= limitOf(limit, limits);
}

/** The rule that applies now, or undefined once the request is in main. */
export function decide(simulation: Simulation): Rule | undefined {
  const facts = factsOf(simulation);
  const { limits } = projectOf(simulation.project);
  return rulesOf(simulation.stage).find((rule) => conditionsOf(rule).every(([name, condition]) => holds(condition, facts[name], limits)));
}

export function targetOf(rule: Rule, project: Project): Stage {
  if (rule.to !== "next") return rule.to;
  const path = pathOf(project);
  return path[path.indexOf(rule.stage) + 1];
}

export function toneOf(rule: Rule): Tone {
  if (rule.to === "main") return "passed";
  if (ACTORS[rule.stage] === "person") return "person";
  return rule.stage === "returned" || FAULTS.some((fault) => triggered(fault, rule)) ? "failed" : "machine";
}

function remainingFaults({ faults, faultsPersist }: Simulation, rule: Rule): readonly FaultId[] {
  if (faultsPersist || rule.keepsFault) return faults;
  return faults.filter((id) => !FAULTS.some((fault) => fault.id === id && triggered(fault, rule)));
}

/** Apply the rule that matches now. Returns the next simulation and the decision that explains it. */
export function step(simulation: Simulation): { simulation: Simulation; decision?: RequestDecision } {
  const rule = decide(simulation);
  if (!rule) return { simulation };
  const stage = targetOf(rule, projectOf(simulation.project));
  const stays = stage === simulation.stage;
  const request = { ...simulation.request, repeated: false, answer: "none" as const, ...rule.update?.(simulation.request) };
  const stalled = stays && !rule.keepsFault ? simulation.stalled + 1 : 0;
  return {
    simulation: { ...simulation, stage, request, stalled, faults: remainingFaults(simulation, rule) },
    decision: { kind: "request", project: simulation.project, stage: rule.stage, to: stage, rule: rule.id, tone: toneOf(rule) },
  };
}
