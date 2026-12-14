import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { test } from "node:test";
import { afterNewCommit, decide, evaluate, factsOf, fingerprint, known, recordOf, showAction, showLiteral, type Facts, type Station } from "./decide.ts";
import { definitionOf, FACTS, FLOW, type Condition, type FactName, type Rule } from "./flow.ts";
import { DECISION_SOURCES, SCALE } from "../content/decisions.ts";
import { REPOSITORY_PATHS } from "../content/status.ts";

/** What Git says, or undefined outside the repository. The page follows what is committed, not what is still being edited. */
function git(...command: string[]): string | undefined {
  try {
    return execFileSync("git", command, { cwd: new URL("../../../", import.meta.url), encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
  } catch {
    return undefined;
  }
}

/** The text after `start`, up to the next line that begins like `end`. */
function sectionOf(text: string, start: string, end: RegExp): string {
  const from = text.indexOf(start);
  assert.notEqual(from, -1, `the packaged flow has no "${start.trim()}"`);
  const rest = text.slice(from + start.length);
  const to = rest.search(end);
  return to === -1 ? rest : rest.slice(0, to);
}

const inYaml = ([fact, operator, literal]: Condition): string =>
  `[${[fact, operator === "!=" ? '"!="' : operator, ...(literal === undefined ? [] : [showLiteral(literal)])].join(", ")}]`;

function assertSameRules(section: string, rules: readonly Rule[], where: string) {
  const written = section.split(/(?=id: \w+)/).filter((chunk) => chunk.startsWith("id: "));
  assert.deepEqual(written.map((chunk) => /^id: (\w+)/.exec(chunk)?.[1]), rules.map(({ id }) => id), `rules of ${where}, in order`);
  rules.forEach((rule, index) => {
    const chunk = written[index];
    assert.ok(chunk.includes(`when: [${rule.when.map(inYaml).join(", ")}]`), `${rule.id}: conditions`);
    for (const key of ["to", "do", "job"] as const) assert.equal(new RegExp(`\\b${key}: (\\w+)`).exec(chunk)?.[1], rule[key], `${rule.id}: ${key}`);
    assert.equal(/except: \[([^\]]*)\]/.exec(chunk)?.[1], rule.except?.join(", "), `${rule.id}: except`);
  });
}

test("the rules on the page are the rules of the packaged flow", (context) => {
  const yaml = git("show", "HEAD:src/astronous/engine/flows/default.yaml");
  if (!yaml) return context.skip("needs the Git repository around the site");
  for (const [kind, { always, stages }] of Object.entries(FLOW)) {
    const subject = sectionOf(yaml, `\n${kind}:\n`, /\n\w/);
    assertSameRules(sectionOf(subject, "\n  always:\n", /\n {2}\w/), always, `${kind}, always`);
    for (const [stage, rules] of Object.entries(stages)) {
      const written = sectionOf(sectionOf(subject, `\n    ${stage}:\n`, /\n {4}\w/), "rules:\n", /\n {6}\w/);
      assertSameRules(written, rules, `${kind}, ${stage}`);
    }
  }
  const facts = sectionOf(yaml, "\nfacts:\n", /\n\w/);
  for (const name of Object.keys(FACTS) as FactName[]) {
    const line = new RegExp(`^  ${name.replace(".", "\\.")}: \\{(.*)\\}`, "m").exec(facts)?.[1];
    assert.ok(line, `the packaged flow has no fact ${name}`);
    const { values, bound } = definitionOf(name);
    assert.equal(/bound: (\w+)/.exec(line)?.[1], bound, `${name}: bound`);
    if (line.includes("type: text")) assert.equal(/values: \[([^\]]*)\]/.exec(line)?.[1], values.join(", "), `${name}: values`);
  }
});

const GATE: Station = { subject: "request", stage: "gate" };
const REVIEW: Station = { subject: "request", stage: "review" };
const APPROVAL: Station = { subject: "batch", stage: "approval" };

const reviewed: Facts = {
  "cancel.requested": known(false), "git.merged": known(false), "gate.result": known("passed"),
  "review.missing": known([]), "review.result": known("approve"),
};

test("the first true rule wins, read from top to bottom", () => {
  assert.equal(decide(REVIEW, reviewed).rule?.id, "R20");
  assert.equal(decide(GATE, { ...reviewed, "review.missing": known(["code"]) }).rule?.id, "R15");
  assert.equal(decide(GATE, reviewed).rule?.id, "R14");
  assert.deepEqual(decide(REVIEW, { ...reviewed, "cancel.requested": known(true) }), { rule: FLOW.request.always[0], kind: "move", job: undefined, to: "cancelled", because: "cancel.requested == true" });
});

test("the same facts in another order give the same decision and the same record", () => {
  const shuffled = Object.fromEntries(Object.entries(reviewed).reverse());
  assert.deepEqual(decide(REVIEW, shuffled), decide(REVIEW, reviewed));
  assert.equal(recordOf(REVIEW, shuffled, decide(REVIEW, shuffled)), recordOf(REVIEW, reviewed, decide(REVIEW, reviewed)));
  assert.notEqual(fingerprint(recordOf(REVIEW, reviewed, decide(REVIEW, reviewed))), fingerprint(recordOf(GATE, reviewed, decide(GATE, reviewed))));
});

test("an unknown fact never advances: a rule of the stage waits and names it, an always rule is skipped", () => {
  const waiting = decide(REVIEW, { ...reviewed, "review.result": { status: "unknown" } });
  assert.deepEqual([waiting.rule?.id, waiting.kind, waiting.because], ["R18", "wait", "review.result is unknown"]);
  assert.equal(decide(REVIEW, { ...reviewed, "cancel.requested": { status: "unknown" } }).rule?.id, "R20");
  assert.equal(decide(REVIEW, {}).kind, "wait");
});

test("every comparison with an absent fact is false, != included", () => {
  const absent: Facts = { "review.missing": { status: "absent" } };
  assert.equal(evaluate(["review.missing", "!=", []], absent), false);
  assert.equal(evaluate(["review.missing", "==", []], absent), false);
  assert.equal(evaluate(["review.missing", "absent"], absent), true);
});

test("a new commit voids what was said about the old one", () => {
  assert.equal(decide(REVIEW, afterNewCommit(reviewed)).rule?.id, "R3");
  const approved: Facts = { "members.changed": known(false), "git.merged": known(false), "base.current": known(true), "approval.answer": known("approve") };
  assert.equal(decide(APPROVAL, approved).to, "merge");
  assert.equal(showAction(decide(APPROVAL, afterNewCommit(approved))), "ask_person approve_batch");
  assert.equal(showAction(decide(APPROVAL, approved)), "move -> merge");
  assert.deepEqual(factsOf(APPROVAL), ["git.merged", "after.declared", "members.changed", "base.current", "approval.answer"]);
});

test("every file the page names is in the repository", (context) => {
  const tracked = git("ls-files")?.split("\n");
  if (!tracked) return context.skip("needs the Git repository around the site");
  const sources = Object.values(DECISION_SOURCES).filter((source) => source.includes("/")).map((source) => `src/astronous/${source}`);
  // The chapter on faults says a test restarts the coordinator in the middle of its work: this is that test.
  assert.deepEqual([...REPOSITORY_PATHS, ...sources, "tests/e2e/test_load.py"].filter((path) => !tracked.includes(path)), []);
});

test("the limits beside the scale drawing are the ones the architecture document states", (context) => {
  const document = git("show", "HEAD:docs/ARCHITECTURE.md");
  if (!document) return context.skip("needs the Git repository around the site");
  assert.match(document, new RegExp(`${SCALE.target.toLocaleString("en-US")} parallel agents`));
  assert.match(document, new RegExp(`at most at ${SCALE.subjectsPerCycle} subjects`));
  assert.match(document, new RegExp(`first ${SCALE.wokenByFreePlace} candidates`));
  assert.match(document, new RegExp(`groups of up\\s+to ${SCALE.commitsPerGroup}`));
});
