/** What a visitor can do, as a pure reducer. The page also acts by rule (P1 to P5) and writes to the same journal. */
import type { SectionId } from "../content/sections.ts";
import { decide, newSimulation, step, type RequestDecision, type Simulation } from "./engine.ts";
import type { FaultId } from "./faults.ts";
import type { ProjectId } from "./projects.ts";

export type PageDecision =
  | { kind: "page"; rule: "P1"; section: SectionId }
  | { kind: "page"; rule: "P2"; project: ProjectId }
  | { kind: "page"; rule: "P3"; fault: FaultId; isOn: boolean }
  | { kind: "page"; rule: "P4" }
  | { kind: "page"; rule: "P5" };

export type JournalEntry = (RequestDecision | PageDecision) & { readonly number: number };
export type Session = { readonly simulation: Simulation; readonly running: boolean; readonly journal: readonly JournalEntry[] };
export type Answer = "approved" | "rejected" | "sent back";

export type Event =
  | { type: "step" }
  | { type: "run" }
  | { type: "pause" }
  | { type: "reset" }
  | { type: "motion-reduced" }
  | { type: "answer"; answer: Answer }
  | { type: "toggle-fault"; fault: FaultId }
  | { type: "toggle-persistence" }
  | { type: "select-project"; project: ProjectId }
  | { type: "section-visible"; section: SectionId };

const JOURNAL_SIZE = 60;
const STALLED_LIMIT = 3;

export const newSession = (project: ProjectId): Session => ({ simulation: newSimulation(project), running: false, journal: [] });

function record(session: Session, decision: RequestDecision | PageDecision): Session {
  const number = (session.journal.at(-1)?.number ?? 0) + 1;
  return { ...session, journal: [...session.journal, { ...decision, number }].slice(-JOURNAL_SIZE) };
}

function advance(session: Session): Session {
  const { simulation, decision } = step(session.simulation);
  if (!decision) return session;
  const running = session.running && simulation.stage !== "main" && simulation.stalled < STALLED_LIMIT;
  return record({ ...session, simulation, running }, decision);
}

/** A finished request makes room for a new one; the chosen faults stay on. */
function readyToMove(session: Session): Session {
  const { simulation } = session;
  if (simulation.stage !== "main") return { ...session, simulation: { ...simulation, stalled: 0 } };
  const { faults, faultsPersist } = simulation;
  return { ...session, simulation: { ...newSimulation(simulation.project), faults, faultsPersist } };
}

function answer(session: Session, value: Answer): Session {
  if (!decide(session.simulation)?.waitsForPerson) return session;
  const request = { ...session.simulation.request, answer: value };
  return advance({ ...session, simulation: { ...session.simulation, request } });
}

function toggleFault(session: Session, id: FaultId): Session {
  const { faults } = session.simulation;
  const isOn = faults.includes(id);
  const simulation = { ...session.simulation, stalled: 0, faults: isOn ? faults.filter((other) => other !== id) : [...faults, id] };
  return record({ ...session, simulation }, { kind: "page", rule: "P3", fault: id, isOn: !isOn });
}

function selectProject(session: Session, project: ProjectId): Session {
  if (project === session.simulation.project) return session;
  return record({ ...session, running: false, simulation: newSimulation(project) }, { kind: "page", rule: "P2", project });
}

export function reduceSession(session: Session, event: Event): Session {
  const { simulation } = session;
  switch (event.type) {
    case "step": return advance(session);
    case "run": return { ...readyToMove(session), running: true };
    case "pause": return { ...session, running: false };
    case "reset": return record({ ...session, running: false, simulation: newSimulation(simulation.project) }, { kind: "page", rule: "P4" });
    case "motion-reduced": return record(session, { kind: "page", rule: "P5" });
    case "answer": return answer(session, event.answer);
    case "toggle-fault": return toggleFault(session, event.fault);
    case "toggle-persistence": return { ...session, simulation: { ...simulation, stalled: 0, faultsPersist: !simulation.faultsPersist } };
    case "select-project": return selectProject(session, event.project);
    case "section-visible": return record(session, { kind: "page", rule: "P1", section: event.section });
  }
}

/** The journal of a request with no fault. The page shows it before any click, and when there is no JavaScript. */
export function sampleJournal(project: ProjectId): readonly JournalEntry[] {
  let session = newSession(project);
  for (let steps = 0; steps < JOURNAL_SIZE; steps++) {
    if (session.simulation.stage === "main") return session.journal;
    const waits = decide(session.simulation)?.waitsForPerson;
    session = reduceSession(session, waits ? { type: "answer", answer: "approved" } : { type: "step" });
  }
  throw new Error(`A request with no faults never reaches main in "${project}"; check the rules of "${session.simulation.stage}"`);
}
