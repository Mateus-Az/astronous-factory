/** The design decisions the architecture page lists, in the order of `docs/DECISIONS.md`, each with where to see it in the code. */

export const DECISION_SOURCES = {
  pure: "engine/decide.py",
  threeStates: "engine/facts.py",
  bound: "engine/flow_checks.py",
  flowIsData: "engine/actions.py",
  activation: "astronous activate",
  orderKey: "engine/orders.py",
  oneWriter: "coordinator/writer.py",
  leasePerMachine: "coordinator/leases.py",
  observe: "coordinator/sync.py",
  twoBudgets: "coordinator/results.py",
  gitDecides: "engine/state/transitions.py",
  outside: "cli/scaffold.py",
} as const;

export type DecisionId = keyof typeof DECISION_SOURCES;
export const DECISION_IDS = Object.keys(DECISION_SOURCES) as DecisionId[];

/** The layers of trust, from the one that can do least to the one that answers for everything. */
export const TRUST_LAYERS = ["agent", "worker", "coordinator", "person"] as const;
export type TrustLayer = (typeof TRUST_LAYERS)[number];

/**
 * Limits and defaults written in the code and in `docs/ARCHITECTURE.md`. They are not results: the page says so beside them.
 * `agentsPerMachine` is only an example, to draw machines for a number of agents.
 */
export const SCALE = { target: 1000, agentsPerMachine: 20, subjectsPerCycle: 500, wokenByFreePlace: 50, commitsPerGroup: 64 } as const;
