import { useEffect, useRef, useState, type RefObject } from "react";
import { JOURNEY } from "@/content/blueprint.ts";

/** Units of the drawing the light covers in a second, and how long it rests when a phase ends. */
const SPEED = 240;
const SHORTEST_LEG_MS = 320;
const REST_MS = 900;
/** From this width on the wide sheet is the one on screen: the same breakpoint the blueprint uses. */
const WIDE_SCREEN = "(min-width: 80rem)";

type Leg = { phase: number; path: SVGPathElement; length: number; forward: boolean; starts: number; ends: number };

/** Lays the legs of every phase end to end on one clock, with a rest after each phase. */
function scheduleOf(drawing: SVGSVGElement): { legs: Leg[]; total: number } {
  let clock = 0;
  const legs = JOURNEY.flatMap(({ legs: steps }, phase) => {
    const scheduled = steps.flatMap(([wire, direction]): Leg[] => {
      const path = drawing.querySelector<SVGPathElement>(`[data-wire="${wire}"]`);
      if (!path) return [];
      const length = path.getTotalLength();
      const starts = clock;
      clock += Math.max(SHORTEST_LEG_MS, (length / SPEED) * 1000);
      return [{ phase, path, length, forward: direction === 1, starts, ends: clock }];
    });
    clock += REST_MS;
    return scheduled;
  });
  return { legs, total: clock };
}

/**
 * Runs a light along the lines of the drawing that is on screen, one phase of a request after another, and returns the phase that is
 * on. While `isOn` is false the light is hidden and the clock stands still, so the trip goes on from where it stopped.
 */
export function useJourney(root: RefObject<HTMLElement | null>, isOn: boolean): number | undefined {
  const [phase, setPhase] = useState<number>();
  const elapsed = useRef(0);

  useEffect(() => {
    if (!isOn) return;
    const screen = matchMedia(WIDE_SCREEN);
    let frame = 0;
    let stop = () => {};

    const start = () => {
      const drawing = [...(root.current?.querySelectorAll<SVGSVGElement>("svg[data-drawing]") ?? [])].find((svg) => svg.getClientRects().length > 0);
      const pulse = drawing?.querySelector<SVGGElement>("[data-pulse]");
      if (!drawing || !pulse) return;
      const { legs, total } = scheduleOf(drawing);
      let last = performance.now();
      const tick = (now: number) => {
        elapsed.current = (elapsed.current + now - last) % total;
        last = now;
        // Past the end of a leg the light rests there: the phase is over and its sentence stays to be read.
        const leg = legs.findLast(({ starts }) => starts <= elapsed.current) ?? legs[0];
        const progress = Math.min(1, (elapsed.current - leg.starts) / (leg.ends - leg.starts));
        const { x, y } = leg.path.getPointAtLength(leg.length * (leg.forward ? progress : 1 - progress));
        pulse.setAttribute("transform", `translate(${x} ${y})`);
        pulse.setAttribute("opacity", "1");
        pulse.dataset.tone = JOURNEY[leg.phase].tone;
        setPhase(leg.phase);
        frame = requestAnimationFrame(tick);
      };
      frame = requestAnimationFrame(tick);
      stop = () => {
        cancelAnimationFrame(frame);
        pulse.setAttribute("opacity", "0");
      };
    };
    const restart = () => {
      stop();
      start();
    };

    start();
    screen.addEventListener("change", restart);
    return () => {
      screen.removeEventListener("change", restart);
      stop();
      setPhase(undefined);
    };
  }, [root, isOn]);

  return phase;
}
