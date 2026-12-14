import { useEffect, useMemo, useRef, useState } from "react";
import { BlueprintDrawing, COMPACT, DrawingContext, numberOf } from "@/components/architecture/blueprint-drawing.tsx";
import { RECOVERIES, RECOVERY_IDS, type RecoveryId } from "@/content/recoveries.ts";
import { useArchitectureText } from "@/hooks/use-architecture-text.ts";
import { useMotion } from "@/hooks/use-motion.ts";
import { useOnScreen } from "@/hooks/use-on-screen.ts";
import { cn } from "@/lib/utils";

/** How long each step of a recovery stays on the sheet while they play on their own. */
const STEP_MS = 4200;
/** Below this width the drawing stays in place and the steps scroll under it. The same width as `md` in the stylesheet. */
const NARROW = "(max-width: 47.99rem)";
/** There, a step is being read once its top is above this line of the screen. */
const readingLine = (): number => innerHeight * 0.6;

/** The steps of the checked fault are the ones shown. The stylesheet decides, so choosing a fault works with no script. */
const SHOWN: Record<RecoveryId, string> = {
  machine: "group-has-[[value=machine]:checked]/faults:block",
  quota: "group-has-[[value=quota]:checked]/faults:block",
  test: "group-has-[[value=test]:checked]/faults:block",
  restart: "group-has-[[value=restart]:checked]/faults:block",
};

const still = (): undefined => undefined;

/**
 * What the code does when something breaks: the reader picks a fault, and its steps play over the blueprint beside their text. The
 * drawing only shows what the text says, so it takes no focus and no pointer, and every step of every fault is in the HTML.
 */
export function Recovery() {
  const { blueprint, chapter, faults } = useArchitectureText();
  const { isMoving } = useMotion();
  const sheet = useRef<HTMLDivElement>(null);
  const shownSteps = useRef<HTMLOListElement>(null);
  const isOnScreen = useOnScreen(sheet);
  const [fault, setFault] = useState<RecoveryId>(RECOVERY_IDS[0]);
  const [step, setStep] = useState(0);
  /** The reader chose a step: it stays until another fault is opened. */
  const [isHeld, setIsHeld] = useState(false);
  const steps = RECOVERIES[fault];
  const { parts, wires } = steps[step];

  useEffect(() => {
    if (!isMoving || !isOnScreen || isHeld) return;
    const timer = setInterval(() => setStep((current) => (current + 1) % steps.length), STEP_MS);
    return () => clearInterval(timer);
  }, [isMoving, isOnScreen, isHeld, steps]);

  useEffect(() => {
    const narrow = matchMedia(NARROW);
    let frame = 0;
    const follow = () => {
      frame = 0;
      if (!narrow.matches || !shownSteps.current) return;
      const reading = [...shownSteps.current.children].findLastIndex((item) => item.getBoundingClientRect().top <= readingLine());
      if (reading < 0) return;
      setStep(reading);
      setIsHeld(true);
    };
    const schedule = () => { frame ||= requestAnimationFrame(follow); };
    addEventListener("scroll", schedule, { passive: true });
    return () => {
      cancelAnimationFrame(frame);
      removeEventListener("scroll", schedule);
    };
  }, []);

  const drawing = useMemo(() => ({ parts: new Set(parts), wires: new Set(wires), enter: still, pick: still }), [parts, wires]);
  const open = (id: RecoveryId) => {
    setFault(id);
    setStep(0);
    setIsHeld(false);
  };
  const hold = (index: number) => {
    setStep(index);
    setIsHeld(true);
  };

  return (
    <div className="group/faults card rounded-3xl p-3 max-md:-mx-3 md:p-6">
      <div role="radiogroup" aria-label={chapter.faults.name} className="grid grid-cols-2 gap-2 md:flex md:flex-wrap">
        {RECOVERY_IDS.map((id) => (
          <label key={id} className="cursor-pointer">
            <input type="radio" name="fault" value={id} checked={id === fault} onChange={() => open(id)} className="peer sr-only" />
            <span className="flex h-full items-center rounded-2xl border border-line-strong px-3.5 py-2.5 text-sm leading-snug transition-colors duration-200 peer-checked:border-fg peer-checked:bg-fg peer-checked:text-bg peer-focus-visible:outline-2 peer-focus-visible:outline-offset-3 peer-focus-visible:outline-fg md:rounded-full md:px-5 md:text-[0.9375rem]">{faults[id].name}</span>
          </label>
        ))}
      </div>
      <div className="mt-4 grid gap-x-8 gap-y-4 md:mt-6 xl:grid-cols-[minmax(0,1fr)_26rem] xl:items-center">
        <div className="max-md:sticky max-md:top-[4.25rem] max-md:z-10 max-md:-mx-3 max-md:border-b max-md:border-line max-md:bg-panel max-md:px-3 max-md:py-2">
          <div ref={sheet} inert>
            <DrawingContext value={drawing}>
              <BlueprintDrawing sheet={COMPACT} mode="focus" className="mx-auto max-w-[46rem] max-md:[&_text]:hidden md:max-h-[calc(100svh-22rem)] xl:max-h-[calc(100svh-14rem)] [&_[data-lit=false]]:opacity-40!" />
            </DrawingContext>
          </div>
          <p className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1 text-xs text-fg-soft md:hidden">
            {parts.map((part) => <span key={part}><span className="font-mono text-mute">{numberOf(part)}</span> {blueprint.parts[part].name}</span>)}
          </p>
        </div>
        {RECOVERY_IDS.map((id) => (
          <ol key={id} ref={id === fault ? shownSteps : undefined} className={cn("hidden gap-x-8 max-md:pb-14 md:max-xl:columns-2", SHOWN[id])}>
            {faults[id].steps.map((text, index) => (
              <li key={text} className="break-inside-avoid">
                <button type="button" aria-current={id === fault && index === step ? "step" : undefined} onClick={() => hold(index)} className="flex w-full gap-3.5 rounded-xl px-3 py-2.5 text-start text-[0.9375rem] leading-normal text-fg-soft transition-colors duration-200 hover:bg-wash aria-[current]:bg-wash aria-[current]:text-fg">
                  <span className="pt-0.5 font-mono text-xs text-mute">{String(index + 1).padStart(2, "0")}</span>
                  {text}
                </button>
              </li>
            ))}
          </ol>
        ))}
      </div>
    </div>
  );
}
