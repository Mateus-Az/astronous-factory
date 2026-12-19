/**
 * Decides what one subject does next, the way `astronous.engine` does: facts in, the rules read from top to bottom, one action out.
 * Pure: no clock, no randomness, no screen. It covers what the page shows, not the budgets, deadlines and places of the real engine.
 */
import { definitionOf, FLOW, type ActionKind, type Condition, type FactName, type Literal, type Rule, type SubjectKind } from "./flow.ts";

/** Absent: somebody looked and it is not there. Unknown: nobody could look. */
export type FactState = { readonly status: "known"; readonly value: Literal } | { readonly status: "absent" } | { readonly status: "unknown" };
export type Facts = Readonly<Partial<Record<FactName, FactState>>>;
/** `undefined` when a fact the answer needs is unknown. */
export type Answer = boolean | undefined;

export type Station = { readonly subject: SubjectKind; readonly stage: string };
export type Decision = {
  readonly rule: Rule | undefined;
  readonly kind: ActionKind;
  /** The job to start, run or stop, or the purpose of a question. */
  readonly job: string | undefined;
  readonly to: string | undefined;
  readonly because: string;
};

const UNKNOWN: FactState = { status: "unknown" };
const same = (one: Literal, other: Literal): boolean => JSON.stringify(one) === JSON.stringify(other);

export const known = (value: Literal): FactState => ({ status: "known", value });
export const showLiteral = (value: Literal): string => (typeof value === "object" ? `[${value.join(", ")}]` : String(value));
export const showCondition = ([fact, operator, literal]: Condition): string => [fact, operator, ...(literal === undefined ? [] : [showLiteral(literal)])].join(" ");

/** A fact nobody collected is unknown. Every comparison with an absent fact is false, `!=` included. */
export function evaluate([name, operator, literal]: Condition, facts: Facts): Answer {
  const fact = facts[name] ?? UNKNOWN;
  if (fact.status === "unknown") return undefined;
  if (operator === "absent") return fact.status === "absent";
  if (fact.status === "absent" || literal === undefined) return false;
  return same(fact.value, literal) === (operator === "==");
}

/** The conditions are joined by "and": one false is enough, and an unknown one leaves the rule open. */
export function holds(rule: Rule, facts: Facts): Answer {
  const answers = rule.when.map((condition) => evaluate(condition, facts));
  if (answers.includes(false)) return false;
  return answers.includes(undefined) ? undefined : true;
}

/** The rules tried in a stage, in order: the `always` rules that do not exclude it, then its own. */
export function rulesOf({ subject, stage }: Station): { always: readonly Rule[]; own: readonly Rule[] } {
  const flow: { always: readonly Rule[]; stages: Readonly<Record<string, readonly Rule[]>> } = FLOW[subject];
  return { always: flow.always.filter((rule) => !rule.except?.includes(stage)), own: flow.stages[stage] ?? [] };
}

/** The facts a stage reads, in the order its rules name them. */
export function factsOf(station: Station): FactName[] {
  const { always, own } = rulesOf(station);
  return [...new Set([...always, ...own].flatMap((rule) => rule.when.map(([name]) => name)))];
}

const waiting = (rule: Rule | undefined, because: string): Decision => ({ rule, kind: "wait", job: undefined, to: undefined, because });
export const showAction = ({ kind, job, to }: Decision): string => [kind, job, ...(to ? ["->", to] : [])].filter(Boolean).join(" ");
const unknownIn = (rule: Rule, facts: Facts): string =>
  rule.when.filter(([name]) => (facts[name] ?? UNKNOWN).status === "unknown").map(([name]) => `${name} is unknown`).join("; ");

/**
 * The first true rule wins. An unknown `always` rule is skipped, so it cannot hold a subject that can go on without it; an unknown
 * rule of the stage makes the subject wait, and the reason names the fact.
 */
export function decide(station: Station, facts: Facts): Decision {
  const { always, own } = rulesOf(station);
  for (const rule of [...always, ...own]) {
    const answer = holds(rule, facts);
    if (answer === undefined && own.includes(rule)) return waiting(rule, unknownIn(rule, facts));
    if (answer) return { rule, kind: rule.do ?? "move", job: rule.job, to: rule.to, because: rule.when.map(showCondition).join("; ") };
  }
  return waiting(undefined, `no rule of ${station.stage} applies yet`);
}

const showFact = (fact: FactState | undefined): string => (fact?.status === "known" ? showLiteral(fact.value) : (fact?.status ?? "unknown"));

/** What the journal keeps of a decision. The keys are sorted, so the same facts give the same text in whatever order they came. */
export function recordOf(station: Station, facts: Facts, decision: Decision): string {
  const read = factsOf(station).sort().map((name) => `${name}=${showFact(facts[name])}`);
  return [`subject=${station.subject}`, `stage=${station.stage}`, `rule=${decision.rule?.id ?? "none"}`, `action=${showAction(decision)}`, ...read].join("\n");
}

/** A short print of a text (FNV-1a), to see at a glance whether two records are the same. Not the format the engine stores. */
export function fingerprint(text: string): string {
  let hash = 0x811c9dc5;
  for (const character of new TextEncoder().encode(text)) hash = Math.imul(hash ^ character, 0x01000193);
  return (hash >>> 0).toString(16).padStart(8, "0");
}

/** A fact bound to a commit says nothing about the next one: after a new commit it is absent until somebody looks again. */
export const afterNewCommit = (facts: Facts): Facts =>
  Object.fromEntries(Object.entries(facts).map(([name, fact]) => [name, definitionOf(name as FactName).bound === "commit" ? { status: "absent" } : fact]));
