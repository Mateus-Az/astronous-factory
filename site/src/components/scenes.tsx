/**
 * "How it works" as scenes: one photograph fills the screen for each part of the path. Without the motion director the scenes
 * follow each other down the page; with it the screen stays, and each photograph opens from the line of light of the one before.
 */
import { useEffect, useRef, useState, type PointerEvent, type RefObject } from "react";
import { Photo } from "@/components/photo.tsx";
import { Badge } from "@/components/ui/badge.tsx";
import { BEATS, SCENES, type Scene } from "@/content/scenes.ts";
import { useLocale } from "@/hooks/use-locale.ts";
import { cn } from "@/lib/utils";
import { BEAT_EVENT } from "@/motion/beat-event.ts";
import { rulesOf } from "@/simulation/rules.ts";
import { ACTORS, type Actor, type Stage } from "@/simulation/stages.ts";

const READING_LINE = 0.7;
const twoDigits = (value: number): string => String(value).padStart(2, "0");

/** The rules of a stage, closed until asked for. */
function StageRules({ stage, isOpen, onToggle }: { stage: Stage; isOpen: boolean; onToggle: (isOpen: boolean) => void }) {
  const { rules, flow } = useLocale();
  return (
    <details open={isOpen} onToggle={(event) => onToggle(event.currentTarget.open)}>
      <summary className="flex h-8 list-none items-center gap-2 rounded-full bg-bg/45 px-3.5 text-[0.8125rem] ring-1 ring-line-strong backdrop-blur-md transition-colors duration-200 ring-inset hover:bg-bg/70 [&::-webkit-details-marker]:hidden">
        {flow.showRules}
        <svg aria-hidden viewBox="0 0 10 10" className="size-2.5 fill-none stroke-current"><path d="M2 6.5l3-3 3 3" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
      </summary>
      <ul aria-label={flow.panelRules} className="absolute start-0 bottom-full z-10 grid w-full gap-2 rounded-2xl bg-bg/80 p-5 font-mono text-[0.8125rem] leading-5 text-fg-soft ring-1 ring-line-strong backdrop-blur-xl">
        {rulesOf(stage).map(({ id }) => <li key={id} className="grid grid-cols-[2.25rem_1fr]"><span className="text-machine">{id}</span>{rules[id]}</li>)}
      </ul>
    </details>
  );
}

/**
 * One stage, written small on the dark corner of its photograph: number, name, one sentence and who decides. The rules open
 * with a touch on their button, or while the mouse is over the line that holds it.
 */
function Beat({ stage }: { stage: Stage }) {
  const { stages, actors } = useLocale();
  const [showsRules, setShowsRules] = useState(false);
  const actor = ACTORS[stage];
  const followMouse = (isOver: boolean) => (event: PointerEvent) => { if (event.pointerType === "mouse") setShowsRules(isOver); };
  return (
    <div id={`stage-${stage}`} data-beat={stage} className="w-full max-w-[34rem] scroll-mt-28 group-data-pinned/scenes:col-start-1 group-data-pinned/scenes:row-start-1 group-data-pinned/scenes:self-end">
      <p aria-hidden className="font-mono text-xs tracking-wider tabular-nums">{twoDigits(BEATS.indexOf(stage) + 1)} <span className="text-mute">/ {twoDigits(BEATS.length)}</span></p>
      <h3 className="mt-3 font-display text-5xl tracking-[-0.04em] md:text-7xl">{stages[stage].name}</h3>
      <p className="mt-4 max-w-[42ch] text-base leading-relaxed text-fg-soft md:text-lg">{stages[stage].summary}</p>
      <div onPointerEnter={followMouse(true)} onPointerLeave={followMouse(false)} className="relative mt-3 flex flex-wrap items-center gap-2.5 pt-3">
        <Badge variant={actor} className="h-8 bg-bg/45 px-3.5 text-[0.8125rem] backdrop-blur-md">{actors[actor]}</Badge>
        {rulesOf(stage).length > 0 && <StageRules stage={stage} isOpen={showsRules} onToggle={setShowsRules} />}
      </div>
    </div>
  );
}

function SceneItem({ scene }: { scene: Scene }) {
  const isAtEnd = scene.side === "end";
  return (
    <li data-scene={scene.media} className="relative isolate flex min-h-[88svh] flex-col justify-end overflow-hidden rounded-[1.75rem] group-data-pinned/scenes:absolute group-data-pinned/scenes:inset-0 group-data-pinned/scenes:min-h-0 group-data-pinned/scenes:rounded-none">
      <div data-scene-photo className="absolute inset-0 -z-20">
        <Photo name={scene.media} sizes="100vw" className={cn("aspect-auto size-full md:object-center", scene.focus)} />
      </div>
      <div aria-hidden className={cn("absolute inset-0 -z-10 hidden group-data-pinned/scenes:block", isAtEnd ? "scrim-right rtl:scrim-left" : "scrim-left rtl:scrim-right")} />
      <div className={cn("scrim-below flex flex-col gap-12 px-6 pt-44 pb-24 md:px-12 md:pb-28 group-data-pinned/scenes:grid group-data-pinned/scenes:bg-none", isAtEnd && "items-end group-data-pinned/scenes:justify-items-end")}>
        {scene.stages.map((stage) => <Beat key={stage} stage={stage} />)}
      </div>
    </li>
  );
}

/** The line of light that crosses the screen and opens into the next photograph. Still and hidden until the director moves it. */
function SlitLight() {
  return (
    <div aria-hidden className="pointer-events-none absolute inset-0 z-10 hidden group-data-pinned/scenes:block">
      <div data-slit-line className="absolute inset-x-0 top-1/2 h-px origin-left scale-x-0 bg-white shadow-[0_0_26px_3px_rgb(255_255_255/0.75)] rtl:origin-right" />
      <div data-slit-edge="top" className="absolute inset-x-0 top-1/2 h-0.5 bg-cyan opacity-0 shadow-[0_-8px_34px_3px_rgb(111_220_240/0.7)]" />
      <div data-slit-edge="bottom" className="absolute inset-x-0 top-1/2 h-0.5 bg-orange opacity-0 shadow-[0_8px_34px_3px_rgb(255_162_77/0.7)]" />
    </div>
  );
}

const CURRENT_TICK: Record<Actor, string> = {
  code: "group-aria-[current]/tick:bg-cyan",
  agent: "group-aria-[current]/tick:bg-fg",
  person: "group-aria-[current]/tick:bg-orange",
};

/** A thin ruler with every stage: where the reader is, and a way to jump. */
function Ruler({ current }: { current: Stage | undefined }) {
  const { stages, flow } = useLocale();
  return (
    <nav data-ruler aria-label={flow.ruler} className="sticky bottom-3 z-20 mx-auto mt-3 w-[min(100%-1.5rem,58rem)] rounded-full bg-bg/70 px-2 ring-1 ring-line backdrop-blur-xl md:bottom-5 group-data-pinned/scenes:absolute group-data-pinned/scenes:inset-x-0 group-data-pinned/scenes:mt-0">
      <ol className="flex">
        {BEATS.map((stage) => (
          <li key={stage} className="min-w-0 flex-1">
            <a href={`#stage-${stage}`} aria-current={stage === current ? "step" : undefined} className="group/tick flex h-11 flex-col items-center justify-center gap-1.5 rounded-full text-[0.6875rem] text-mute -outline-offset-4 transition-colors duration-300 hover:text-fg aria-[current]:text-fg">
              <span className="max-w-full truncate px-1 max-md:sr-only">{stages[stage].name}</span>
              <span aria-hidden className={cn("h-1 w-1 rounded-full bg-mute transition-all duration-300 group-aria-[current]/tick:w-6", CURRENT_TICK[ACTORS[stage]])} />
            </a>
          </li>
        ))}
      </ol>
    </nav>
  );
}

const isBeat = (id: string | undefined): id is Stage => BEATS.some((stage) => stage === id);

/** The stage being read: the last one whose text passed the reading line, or the one the motion director names. */
function useCurrentBeat(container: RefObject<HTMLElement | null>): Stage | undefined {
  const [current, setCurrent] = useState<Stage>();

  useEffect(() => {
    const scenes = container.current;
    if (!scenes) return;
    const beats = [...scenes.querySelectorAll<HTMLElement>("[data-beat]")];
    let frame = 0;
    const read = () => {
      frame = 0;
      if (scenes.hasAttribute("data-pinned")) return;
      const id = beats.findLast((beat) => beat.getBoundingClientRect().top <= innerHeight * READING_LINE)?.dataset.beat;
      setCurrent(isBeat(id) ? id : undefined);
    };
    const schedule = () => { frame ||= requestAnimationFrame(read); };
    const follow = (event: Event) => { if (event instanceof CustomEvent && isBeat(event.detail)) setCurrent(event.detail); };
    read();
    addEventListener("scroll", schedule, { passive: true });
    addEventListener("resize", schedule);
    scenes.addEventListener(BEAT_EVENT, follow);
    return () => {
      cancelAnimationFrame(frame);
      removeEventListener("scroll", schedule);
      removeEventListener("resize", schedule);
      scenes.removeEventListener(BEAT_EVENT, follow);
    };
  }, [container]);

  return current;
}

export function Scenes() {
  const container = useRef<HTMLDivElement>(null);
  const current = useCurrentBeat(container);
  return (
    <div ref={container} data-scenes data-tone="dark" className="surface-dark group/scenes p-3 data-pinned:h-svh md:p-5">
      <div className="relative group-data-pinned/scenes:h-full group-data-pinned/scenes:overflow-hidden group-data-pinned/scenes:rounded-[1.75rem]">
        <ol className="grid gap-3 md:gap-5 group-data-pinned/scenes:block">
          {SCENES.map((scene) => <SceneItem key={scene.media} scene={scene} />)}
        </ol>
        <SlitLight />
        <Ruler current={current} />
      </div>
    </div>
  );
}
