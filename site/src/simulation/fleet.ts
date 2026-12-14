/** Several simulated requests moving at once, each one through the same rule table. Deterministic: no clock, no randomness. */
import { decide, newSimulation, step, type Simulation } from "./engine.ts";
import { faultsOf } from "./faults.ts";
import { projectOf } from "./projects.ts";
import type { FactWord } from "./rules.ts";

const PROJECT = "game";
const FAULTS = faultsOf(projectOf(PROJECT));
/** Steps a simulated person takes to answer, so the wait is visible. */
const ANSWER_DELAY = 1;

export type FleetMember = { readonly id: number; readonly round: number; readonly simulation: Simulation };

/** Every other request meets one fault, a different one each time. */
function newMember(id: number, round: number): FleetMember {
  const meetsFault = (id + round) % 2 === 1;
  const fault = FAULTS[(id * 3 + Math.floor(round / 2)) % FAULTS.length].id;
  return { id, round, simulation: { ...newSimulation(PROJECT), faults: meetsFault ? [fault] : [] } };
}

function advanceMember(member: FleetMember): FleetMember {
  const { simulation } = member;
  if (simulation.stage === "main") return newMember(member.id, member.round + 1);
  const isAnswered = decide(simulation)?.waitsForPerson && simulation.stalled >= ANSWER_DELAY;
  const answer: FactWord = simulation.stage === "approval" ? "approved" : "sent back";
  const request = isAnswered ? { ...simulation.request, answer } : simulation.request;
  return { ...member, simulation: step({ ...simulation, request }).simulation };
}

/** A fleet already spread over the flow, so the first picture shows a factory at work. */
export const newFleet = (size: number): FleetMember[] =>
  Array.from({ length: size }, (_, id) => Array.from({ length: id }).reduce<FleetMember>(advanceMember, newMember(id, 0)));

/** Advance one member per tick, in turns. */
export const advanceFleet = (fleet: readonly FleetMember[], tick: number): FleetMember[] =>
  fleet.map((member, index) => (index === tick % fleet.length ? advanceMember(member) : member));
