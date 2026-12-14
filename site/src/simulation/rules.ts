/**
 * The rule table: stage + facts → action. Data only; `engine.ts` reads it and the locales say what each rule does, by its id.
 * The first rule that matches wins.
 */
import type { Limits } from "./projects.ts";
import type { Stage } from "./stages.ts";

export type FactName =
  | "accounts with quota" | "account" | "agent" | "crashes in a row" | "machine" | "checks" | "verdict" | "merge" | "tests"
  | "repeat" | "images" | "main" | "answer" | "returns so far";

export type FactWord =
  | "has quota" | "out of quota" | "delivered" | "crashed" | "up" | "down" | "passed" | "failed" | "missing" | "changes needed"
  | "approved" | "clean" | "conflict" | "green" | "red" | "not done" | "always fails" | "passes sometimes" | "no new error"
  | "new error" | "unchanged" | "moved" | "none" | "rejected" | "sent back";

export type RuleId =
  | "Q1" | "Q2" | "B1" | "B2" | "B3" | "B4" | "G1" | "G2" | "G3" | "R1" | "R2" | "R3" | "M1" | "M2" | "T1" | "T2" | "T3" | "T4"
  | "T5" | "E1" | "E2" | "E3" | "A1" | "A2" | "A3" | "A4" | "X1" | "X2" | "H1" | "H2";

export type FactValue = FactWord | number;
export type Facts = Partial<Record<FactName, FactValue>>;
export type Condition = FactValue | readonly ["<" | "≥", number | keyof Limits];

export type Request = {
  readonly accounts: number;
  readonly crashes: number;
  readonly returns: number;
  readonly repeated: boolean;
  readonly answer: FactWord;
};

export type Rule = {
  id: RuleId;
  stage: Stage;
  when: Readonly<Partial<Record<FactName, Condition>>>;
  to: Stage | "next";
  update?: (request: Request) => Partial<Request>;
  /** The fault that triggered this rule still holds on the next step. */
  keepsFault?: true;
  /** Nothing moves until a person answers. */
  waitsForPerson?: true;
};

const machineDown = (id: RuleId, stage: Stage): Rule => ({
  id, stage, when: { machine: "down" }, to: stage,
});

export const RULES: readonly Rule[] = [
  { id: "Q1", stage: "queue", when: { "accounts with quota": ["<", 1] }, to: "queue", update: () => ({ accounts: 2 }) },
  { id: "Q2", stage: "queue", when: { "accounts with quota": ["≥", 1] }, to: "next" },

  { id: "B1", stage: "build", when: { account: "out of quota" }, to: "queue", update: ({ accounts }) => ({ accounts: accounts - 1 }) },
  { id: "B2", stage: "build", when: { agent: "crashed", "crashes in a row": ["<", "attempts"] }, to: "queue", update: ({ crashes }) => ({ crashes: crashes + 1 }) },
  { id: "B3", stage: "build", when: { agent: "crashed", "crashes in a row": ["≥", "attempts"] }, to: "person" },
  { id: "B4", stage: "build", when: { agent: "delivered" }, to: "next", update: () => ({ crashes: 0 }) },

  machineDown("G1", "gate"),
  { id: "G2", stage: "gate", when: { checks: "failed" }, to: "returned" },
  { id: "G3", stage: "gate", when: { checks: "passed" }, to: "next" },

  { id: "R1", stage: "review", when: { verdict: "missing" }, to: "review" },
  { id: "R2", stage: "review", when: { verdict: "changes needed" }, to: "returned" },
  { id: "R3", stage: "review", when: { verdict: "approved" }, to: "next" },

  { id: "M1", stage: "batch", when: { merge: "conflict" }, to: "returned" },
  { id: "M2", stage: "batch", when: { merge: "clean" }, to: "next" },

  machineDown("T1", "tests"),
  { id: "T2", stage: "tests", when: { tests: "red", repeat: "not done" }, to: "tests", keepsFault: true, update: () => ({ repeated: true }) },
  { id: "T3", stage: "tests", when: { tests: "red", repeat: "always fails" }, to: "returned" },
  { id: "T4", stage: "tests", when: { tests: "red", repeat: "passes sometimes" }, to: "next" },
  { id: "T5", stage: "tests", when: { tests: "green" }, to: "next" },

  machineDown("E1", "evidence"),
  { id: "E2", stage: "evidence", when: { images: "new error" }, to: "person" },
  { id: "E3", stage: "evidence", when: { images: "no new error" }, to: "next" },

  { id: "A1", stage: "approval", when: { main: "moved" }, to: "batch" },
  { id: "A2", stage: "approval", when: { answer: "none" }, to: "approval", waitsForPerson: true },
  { id: "A3", stage: "approval", when: { answer: "rejected" }, to: "returned" },
  { id: "A4", stage: "approval", when: { answer: "approved" }, to: "main" },

  { id: "X1", stage: "returned", when: { "returns so far": ["<", "returns"] }, to: "queue", update: ({ returns }) => ({ returns: returns + 1, crashes: 0 }) },
  { id: "X2", stage: "returned", when: { "returns so far": ["≥", "returns"] }, to: "person" },

  { id: "H1", stage: "person", when: { answer: "none" }, to: "person", waitsForPerson: true },
  { id: "H2", stage: "person", when: { answer: "sent back" }, to: "queue", update: () => ({ returns: 0, crashes: 0 }) },
];

export const conditionsOf = (rule: Rule): [FactName, Condition][] => Object.entries(rule.when) as [FactName, Condition][];

export const rulesOf = (stage: Stage): Rule[] => RULES.filter((rule) => rule.stage === stage);
