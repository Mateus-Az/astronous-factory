import { useCallback, useEffect, useReducer } from "react";
import type { SectionId } from "@/content/sections.ts";
import { decide } from "@/simulation/engine.ts";
import { newSession, reduceSession, type Event, type Session } from "@/simulation/session.ts";

const STEP_MS = 1800;

export type Factory = {
  session: Session;
  waitsForPerson: boolean;
  isFinished: boolean;
  dispatch: (event: Event) => void;
  /** Start or resume the request. With reduced motion it moves a single step instead. */
  send: () => void;
};

/** Connects the pure session to the clock, the motion preference and the scroll position. */
export function useFactory(visibleSection: SectionId | undefined): Factory {
  const [session, dispatch] = useReducer(reduceSession, "game", newSession);
  const { simulation, running } = session;
  const waitsForPerson = Boolean(decide(simulation)?.waitsForPerson);
  const isFinished = simulation.stage === "main";

  useEffect(() => {
    if (!running || waitsForPerson || isFinished) return;
    const timer = setTimeout(() => dispatch({ type: "step" }), STEP_MS);
    return () => clearTimeout(timer);
  }, [simulation, running, waitsForPerson, isFinished]);

  useEffect(() => {
    if (visibleSection) dispatch({ type: "section-visible", section: visibleSection });
  }, [visibleSection]);

  const send = useCallback(() => {
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) return dispatch({ type: "run" });
    dispatch({ type: "run" });
    dispatch({ type: "pause" });
    dispatch({ type: "motion-reduced" });
    dispatch({ type: "step" });
  }, []);

  return { session, waitsForPerson, isFinished, dispatch, send };
}
