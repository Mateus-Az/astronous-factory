/**
 * The part of the packaged flow that the architecture page lets a reader try: facts, rules and the stages they belong to. It is a copy
 * of `src/astronous/engine/flows/default.yaml`, kept in the same words; a test compares the two. It decides nothing: see `decide.ts`.
 */

export type Operator = "==" | "!=" | "absent";
export type Literal = string | boolean | readonly string[];
export type Condition = readonly [fact: FactName, operator: Operator, literal?: Literal];
/** The kinds of action this part of the flow orders. A rule with only `to` is a `move`; `wait` is what happens when no rule can act. */
export type ActionKind = "move" | "start_agent" | "run" | "stop_work" | "ask_person" | "wait";
export type Rule = {
  readonly id: string;
  readonly when: readonly Condition[];
  readonly to?: string;
  readonly do?: Exclude<ActionKind, "move" | "wait">;
  readonly job?: string;
  /** Stages in which an `always` rule is not tried. */
  readonly except?: readonly string[];
};

/** `bound` is what the fact describes; about another commit, round or piece of work it counts as absent. */
export const FACTS = {
  "cancel.requested": { values: [true, false] },
  "git.merged": { values: [true, false], bound: "commit" },
  "base.current": { values: [true, false], bound: "commit" },
  "plan.status": { values: ["accepted", "refused"], bound: "round" },
  "dependencies.open": { values: [[], ["request-7"]] },
  "dependencies.cancelled": { values: [[], ["request-7"]] },
  "delivery.status": { values: ["delivered", "blocked"], bound: "round" },
  "agent.advice": { values: ["continue", "stop", "escalate"], bound: "work" },
  "message.overdue": { values: [true, false], bound: "work" },
  "gate.result": { values: ["passed", "failed"], bound: "commit" },
  "review.missing": { values: [[], ["code"]], bound: "commit" },
  "review.result": { values: ["approve", "changes", "unsure"], bound: "commit" },
  "members.changed": { values: [true, false] },
  "after.declared": { values: [true, false] },
  "approval.answer": { values: ["approve", "reject"], bound: "commit" },
} as const satisfies Record<string, FactDefinition>;

type FactDefinition = { readonly values: readonly Literal[]; readonly bound?: "commit" | "round" | "work" };
export type FactName = keyof typeof FACTS;

export const definitionOf = (name: FactName): FactDefinition => FACTS[name];

type Subject = { readonly always: readonly Rule[]; readonly stages: Readonly<Record<string, readonly Rule[]>> };

export const FLOW = {
  request: {
    always: [
      { id: "R1", when: [["cancel.requested", "==", true]], to: "cancelled" },
      { id: "R2", except: ["queue", "build", "rework"], when: [["git.merged", "==", true]], to: "main" },
      { id: "R3", except: ["queue", "build", "rework", "gate", "escalated"], when: [["gate.result", "absent"]], to: "gate" },
    ],
    stages: {
      queue: [
        { id: "R4", when: [["plan.status", "==", "refused"]], to: "escalated" },
        { id: "R5", when: [["dependencies.cancelled", "!=", []]], to: "escalated" },
        { id: "R6", when: [["plan.status", "==", "accepted"], ["dependencies.open", "==", []]], do: "start_agent", job: "builder", to: "build" },
      ],
      build: [
        { id: "R7", when: [["delivery.status", "==", "delivered"]], to: "gate" },
        { id: "R8", when: [["delivery.status", "==", "blocked"]], to: "escalated" },
        { id: "R9", when: [["agent.advice", "==", "escalate"]], to: "escalated" },
        { id: "R10", when: [["agent.advice", "==", "stop"]], do: "stop_work", job: "builder" },
        { id: "R11", when: [["message.overdue", "==", true]], do: "stop_work", job: "builder" },
        { id: "R12", when: [["delivery.status", "absent"]], do: "start_agent", job: "builder" },
      ],
      gate: [
        { id: "R13", when: [["gate.result", "==", "failed"]], to: "rework" },
        { id: "R30", when: [["gate.result", "==", "passed"], ["review.missing", "==", []], ["review.result", "==", "changes"]], to: "rework" },
        { id: "R31", when: [["gate.result", "==", "passed"], ["review.missing", "==", []], ["review.result", "==", "unsure"]], to: "escalated" },
        { id: "R14", when: [["gate.result", "==", "passed"], ["review.missing", "==", []]], to: "batch" },
        { id: "R15", when: [["gate.result", "==", "passed"]], to: "review" },
        { id: "R16", when: [["gate.result", "absent"]], do: "run", job: "gate" },
      ],
      review: [
        { id: "R32", when: [["gate.result", "==", "failed"]], to: "rework" },
        { id: "R17", when: [["review.missing", "!=", []]], do: "start_agent", job: "reviewer" },
        { id: "R18", when: [["review.result", "==", "changes"]], to: "rework" },
        { id: "R19", when: [["review.result", "==", "unsure"]], to: "escalated" },
        { id: "R20", when: [["review.result", "==", "approve"]], to: "batch" },
      ],
    },
  },
  batch: {
    always: [
      { id: "B27", except: ["batch", "tests", "evidence", "isolate", "after", "unfinished"], when: [["git.merged", "==", true], ["after.declared", "==", true]], to: "after" },
      { id: "B2", except: ["batch", "tests", "evidence", "isolate", "after", "unfinished"], when: [["git.merged", "==", true]], to: "main" },
      { id: "B1", except: ["merge", "after", "unfinished"], when: [["members.changed", "==", true]], to: "closed" },
      { id: "B3", except: ["batch", "isolate", "escalated", "after", "unfinished"], when: [["base.current", "==", false]], to: "batch" },
    ],
    stages: {
      approval: [
        { id: "B16", when: [["approval.answer", "==", "approve"], ["base.current", "==", true]], to: "merge" },
        { id: "B17", when: [["approval.answer", "==", "reject"]], to: "closed" },
        { id: "B18", when: [["approval.answer", "absent"]], do: "ask_person", job: "approve_batch" },
      ],
    },
  },
} as const satisfies Record<string, Subject>;

export type SubjectKind = keyof typeof FLOW;
