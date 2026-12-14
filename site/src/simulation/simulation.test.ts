/** Proves the rule table has no dead end, no unused rule and a single way into main. */
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import test from "node:test";
import { MODULE_GROUPS, PENDING_MODULES } from "../content/modules.ts";
import { decide, factsOf, newSimulation, step, targetOf, type Simulation } from "./engine.ts";
import { FAULTS, faultsOf, type FaultId } from "./faults.ts";
import { advanceFleet, newFleet } from "./fleet.ts";
import { pathOf, PROJECT_IDS, projectOf, toYaml, type ProjectId } from "./projects.ts";
import { RULES, rulesOf } from "./rules.ts";
import { newSession, reduceSession, sampleJournal, type Event, type Session } from "./session.ts";
import { ACTORS, type Stage } from "./stages.ts";

const stagesOf = (id: ProjectId): Stage[] => [...pathOf(projectOf(id)), "returned", "person"];
const waits = ({ simulation }: Session) => Boolean(decide(simulation)?.waitsForPerson);
const play = (session: Session, ...events: Event[]) => events.reduce(reduceSession, session);
const withFaults = (id: ProjectId, faults: FaultId[], faultsPersist = false): Session =>
  ({ ...newSession(id), simulation: { ...newSimulation(id), faults, faultsPersist } });

/** Step until a person is needed or the request is in main. */
function runUntilPerson(session: Session): Session {
  for (let i = 0; i < 200 && session.simulation.stage !== "main" && !waits(session); i++) session = play(session, { type: "step" });
  return session;
}

/** Run as a person who approves every batch. */
function runApproving(session: Session): Session {
  session = runUntilPerson(session);
  for (let i = 0; i < 20 && session.simulation.stage === "approval"; i++) session = runUntilPerson(play(session, { type: "answer", answer: "approved" }));
  return session;
}

function* everySituation(): Generator<Simulation> {
  const answers = ["none", "approved", "rejected", "sent back"] as const;
  for (const project of PROJECT_IDS) for (const stage of stagesOf(project)) for (let mask = 0; mask < 2 ** FAULTS.length; mask++) {
    const faults = FAULTS.filter((_, index) => (mask >> index) & 1).map(({ id }) => id);
    for (const count of [0, 1, 2, 7, 8]) for (const repeated of [false, true]) for (const answer of answers) {
      const request = { accounts: count, crashes: count, returns: count, repeated, answer };
      yield { ...newSimulation(project), stage, faults, request };
    }
  }
}

const isValidAnswer = ({ stage, request: { answer } }: Simulation) =>
  answer === "none" || (stage === "person") === (answer === "sent back");

test("every stage has a rule with a valid target in every situation, and no rule is unused", () => {
  const used = new Set<string>();
  for (const simulation of everySituation()) {
    if (simulation.stage === "main" || !isValidAnswer(simulation)) continue;
    const rule = decide(simulation);
    assert.ok(rule, `${simulation.project}/${simulation.stage} has no rule for ${JSON.stringify(factsOf(simulation))}`);
    assert.ok(stagesOf(simulation.project).includes(targetOf(rule, projectOf(simulation.project))), `${rule.id} leaves the flow`);
    used.add(rule.id);
  }
  assert.deepEqual(RULES.filter(({ id }) => !used.has(id)), []);
  assert.equal(new Set(RULES.map(({ id }) => id)).size, RULES.length);
  assert.deepEqual(rulesOf("main"), []);
});

test("with no fault, each project walks exactly its own flow", () => {
  for (const id of PROJECT_IDS) {
    const expected = pathOf(projectOf(id)).filter((stage) => stage !== "main");
    assert.deepEqual(sampleJournal(id).map((entry) => entry.kind === "request" && entry.stage), expected);
  }
  assert.equal(new Set(PROJECT_IDS.map((id) => projectOf(id).flow.join())).size, PROJECT_IDS.length);
});

test("each fault fires once, changes the path and the request still reaches main", () => {
  for (const id of PROJECT_IDS) for (const fault of faultsOf(projectOf(id))) {
    let session = runApproving(withFaults(id, [fault.id]));
    assert.deepEqual(session.simulation.faults, [], `${fault.id} was not used`);
    if (session.simulation.stage === "person") session = runApproving(play(session, { type: "answer", answer: "sent back" }));
    assert.equal(session.simulation.stage, "main", `${id}/${fault.id}`);
    assert.ok(session.journal.length > sampleJournal(id).length, `${id}/${fault.id} changed nothing`);
  }
});

test("a fault that persists ends with a person instead of an endless loop", () => {
  const lastRule = { gate: "X2", reviewer: "X2", conflict: "X2", test: "X2", agent: "B3", image: "E2" } as const;
  for (const [fault, rule] of Object.entries(lastRule)) {
    const session = runUntilPerson(withFaults("game", [fault as FaultId], true));
    assert.equal(session.simulation.stage, "person", fault);
    assert.equal(session.journal.at(-1)?.rule, rule);
  }
});

test("a machine that is down fails no request, and the automatic run stops", () => {
  let session = play(withFaults("game", ["machine"], true), { type: "run" });
  for (let i = 0; i < 10 && session.running; i++) session = play(session, { type: "step" });
  assert.equal(session.running, false);
  assert.equal(session.simulation.stage, "gate");
  assert.equal(session.simulation.request.returns, 0);
});

test("only an approval leads to main, and never on tests of an old main", () => {
  assert.deepEqual(RULES.filter(({ to }) => to === "main").map(({ id, when }) => [id, when.answer]), [["A4", "approved"]]);
  for (const id of PROJECT_IDS) {
    assert.equal(projectOf(id).flow.at(-1), "approval");
    const waiting = runUntilPerson(newSession(id));
    assert.equal(waiting.simulation.stage, "approval");
    assert.equal(step(waiting.simulation).simulation.stage, "approval");
    const moved = { ...waiting.simulation, faults: ["main" as const], request: { ...waiting.simulation.request, answer: "approved" as const } };
    assert.equal(step(moved).simulation.stage, "batch");
  }
  assert.equal(play(newSession("game"), { type: "answer", answer: "approved" }).simulation.stage, "queue");
});

test("a flaky test blames nobody; a constant failure returns the request", () => {
  const rulesWith = (fault: FaultId) => runApproving(withFaults("game", [fault])).journal.map(({ rule }) => rule).join();
  assert.match(rulesWith("flaky"), /T2,T4,E3/);
  assert.match(rulesWith("test"), /T2,T3,X1,Q2/);
});

test("the same events always give the same session", () => {
  const events: Event[] = [{ type: "toggle-fault", fault: "quota" }, { type: "run" }, { type: "step" }, { type: "step" }, { type: "select-project", project: "library" }, { type: "step" }];
  assert.deepEqual(play(newSession("game"), ...events), play(newSession("game"), ...events));
});

test("the page writes to the same journal, which stays bounded", () => {
  const session = play(newSession("game"), ...Array.from({ length: 100 }, (): Event => ({ type: "section-visible", section: "engine" })));
  assert.equal(session.journal.length, 60);
  assert.equal(session.journal.at(-1)?.number, 100);
});

test("the yaml shown on the page is the flow that runs", () => {
  for (const id of PROJECT_IDS) assert.deepEqual(toYaml(projectOf(id), { flow: "", approval: "" }).map(({ value }) => value).filter((value) => value in ACTORS), projectOf(id).flow);
});

test("the module list matches docs/MODULES.md", () => {
  const documented = [...readFileSync(new URL("../../../docs/MODULES.md", import.meta.url), "utf8").matchAll(/^\| `(\w+)`/gm)].map(([, name]) => name);
  const shown: string[] = Object.values(MODULE_GROUPS).flat();
  assert.deepEqual([...shown].sort(), documented.sort());
});

test("a module is marked as under construction exactly while it is not on main", (context) => {
  const repository = new URL("../../../", import.meta.url);
  let tracked: string[];
  try {
    tracked = execFileSync("git", ["ls-files", "src/astronous"], { cwd: repository, encoding: "utf8" }).split("\n");
  } catch {
    return context.skip("needs the Git repository around the site");
  }
  const documented = [...readFileSync(new URL("docs/MODULES.md", repository), "utf8").matchAll(/^\| `(\w+)` \| `(\w+)`/gm)];
  const isOnMain = (name: string, home: string) => tracked.some((path) => path.startsWith(`src/astronous/${home}/${name === home ? "" : `${name}/`}`));
  const missing = documented.filter(([, name, home]) => !isOnMain(name, home)).map(([, name]) => name);
  assert.deepEqual(missing.sort(), [...PENDING_MODULES].sort());
});

test("every request of the fleet keeps moving and reaches main by the same rules", () => {
  let fleet = newFleet(7);
  const visited = new Set<Stage>();
  for (let tick = 0; tick < 7 * 120; tick++) {
    fleet = advanceFleet(fleet, tick);
    for (const { simulation } of fleet) visited.add(simulation.stage);
  }
  for (const { id, round } of fleet) assert.ok(round >= 3, `request ${id} finished only ${round} rounds`);
  assert.equal(visited.size, Object.keys(ACTORS).length);
});
