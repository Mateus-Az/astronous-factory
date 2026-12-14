import { useMemo, useRef, useState, type MouseEvent } from "react";
import { BlueprintDrawing, DrawingContext, numberOf, TALL, WIDE } from "@/components/architecture/blueprint-drawing.tsx";
import { useJourney } from "@/components/architecture/use-journey.ts";
import { JOURNEY, PART_ACTORS, PART_SOURCES, PARTS, reachOf, WIRES, wiresOf, type PartId, type WireId } from "@/content/blueprint.ts";
import { useArchitectureText } from "@/hooks/use-architecture-text.ts";
import { useLocale } from "@/hooks/use-locale.ts";
import { useMotion } from "@/hooks/use-motion.ts";
import { useOnScreen } from "@/hooks/use-on-screen.ts";
import { cn } from "@/lib/utils";
import type { Actor } from "@/simulation/stages.ts";

const DESCRIPTION_ID = "blueprint-description";
const ACTORS = ["code", "agent", "person"] as const satisfies readonly Actor[];
const ACTOR_INK: Record<Actor, string> = { code: "bg-cyan", agent: "bg-fg", person: "bg-orange" };

type Light = { mode: "focus" | "journey"; parts: ReadonlySet<PartId>; wires: ReadonlySet<WireId> };

/** What is lit: the chosen part with all it touches, or else the lines the request is running now. */
function lightOf(part: PartId | undefined, phase: number | undefined): Light | undefined {
  if (part) return { mode: "focus", parts: new Set(reachOf(part)), wires: new Set(wiresOf(part)) };
  if (phase === undefined) return undefined;
  const wires = JOURNEY[phase].legs.map(([wire]) => wire);
  return { mode: "journey", parts: new Set(wires.flatMap((wire) => WIRES[wire])), wires: new Set(wires) };
}

function Legend() {
  const { actors } = useLocale();
  return (
    <ul className="mt-5 flex flex-wrap gap-x-5 gap-y-2 md:mt-0 md:flex-col xl:absolute xl:top-8 xl:left-8">
      {ACTORS.map((actor) => (
        <li key={actor} className="label-caps flex items-center gap-2.5 text-mute"><span aria-hidden className={cn("h-px w-6", ACTOR_INK[actor])} />{actors[actor]}</li>
      ))}
    </ul>
  );
}

/** What a part does and never does. `source` adds where it lives in the code, for the list that has no other place to say it. */
function PartFacts({ part, source = false, className }: { part: PartId; source?: boolean; className?: string }) {
  const { blueprint } = useArchitectureText();
  const { idea } = useLocale();
  const { does, never } = blueprint.parts[part];
  return (
    <dl className={cn("grid gap-x-8 gap-y-3 text-[0.875rem] leading-snug sm:grid-cols-2", className)}>
      <div><dt className="label-caps text-mute">{idea.does}</dt><dd className="mt-1.5 text-fg">{does}</dd></div>
      <div><dt className="label-caps text-mute">{idea.never}</dt><dd className="mt-1.5 text-fg-soft">{never}</dd></div>
      {source && <div className="sm:col-span-2"><dt className="sr-only">{blueprint.inCode}</dt><dd className="font-mono text-xs text-machine">{PART_SOURCES[part]}</dd></div>}
    </dl>
  );
}

/** The part under the pointer, with what it does and never does. */
function PartReadout({ part }: { part: PartId }) {
  const { blueprint } = useArchitectureText();
  return (
    <>
      <p className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="font-mono text-xs text-mute">{numberOf(part)}</span>
        <span className="font-display text-2xl tracking-[-0.02em]">{blueprint.parts[part].name}</span>
        <span className="font-mono text-xs text-machine xl:ms-auto"><span className="sr-only">{blueprint.inCode} </span>{PART_SOURCES[part]}</span>
      </p>
      <PartFacts part={part} className="mt-4" />
    </>
  );
}

/** Where the request is on its trip: one numbered sentence for each phase. */
function JourneyReadout({ phase }: { phase: number }) {
  const { blueprint } = useArchitectureText();
  return (
    <>
      <p className="font-mono text-xs text-mute">{String(phase + 1).padStart(2, "0")} / {String(JOURNEY.length).padStart(2, "0")}</p>
      <p className="mt-2 max-w-[34ch] font-display text-xl leading-snug tracking-[-0.01em] md:text-2xl">{blueprint.journey[JOURNEY[phase].id]}</p>
    </>
  );
}

type PartsListProps = { pinned: PartId | undefined; onPin: (update: (current: PartId | undefined) => PartId | undefined) => void; onEnter: (part: PartId | undefined) => void };

/** Every part in words: the same content as the drawing, for who reads it with a keyboard, a screen reader or no scripts. */
function PartsList({ pinned, onPin, onEnter }: PartsListProps) {
  const { blueprint } = useArchitectureText();
  return (
    <div className="mt-10 md:mt-14" onPointerLeave={() => onEnter(undefined)}>
      <h3 className="label-caps text-mute">{blueprint.partsTitle}</h3>
      <ol className="mt-4 gap-x-10 border-t border-line-strong md:columns-2 xl:columns-3">
        {PARTS.map((part) => (
          <li key={part} className="break-inside-avoid border-b border-line">
            <details
              id={`part-${part}`}
              name="blueprint-part"
              open={pinned === part}
              onToggle={(event) => onPin(event.currentTarget.open ? () => part : (current) => (current === part ? undefined : current))}
              onPointerEnter={() => onEnter(part)}
              className="group scroll-mt-28"
            >
              <summary className="flex h-12 list-none items-center gap-3 [&::-webkit-details-marker]:hidden">
                <span className="w-6 font-mono text-xs text-mute">{numberOf(part)}</span>
                <span className="text-[1.0625rem]">{blueprint.parts[part].name}</span>
                <span aria-hidden className={cn("size-1.5 rounded-full", ACTOR_INK[PART_ACTORS[part]])} />
                <svg aria-hidden viewBox="0 0 10 10" className="ms-auto size-2.5 fill-none stroke-current text-mute transition-transform duration-200 group-open:rotate-180"><path d="M2 3.5l3 3 3-3" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
              </summary>
              <PartFacts part={part} source className="ps-9 pb-5" />
            </details>
          </li>
        ))}
      </ol>
    </div>
  );
}

/**
 * The living blueprint: the system on one sheet, wide or tall as the screen asks, a light that runs one request over it, and a part
 * list that says in words what the drawing shows. Hovering or focusing a part lights only what it touches; choosing it keeps it lit.
 * The display of the instrument follows the reader on a narrow screen and sits in the empty corner of the sheet on a wide one. The
 * drawing reads left to right in every language, so its empty corners are on the left whatever the direction of the text.
 */
export function Blueprint() {
  const { blueprint } = useArchitectureText();
  const { isMoving } = useMotion();
  const sheet = useRef<HTMLDivElement>(null);
  const isOnScreen = useOnScreen(sheet);
  const [hovered, setHovered] = useState<PartId>();
  const [pinned, setPinned] = useState<PartId>();
  const part = hovered ?? pinned;
  const phase = useJourney(sheet, isMoving && isOnScreen && !part);
  const light = useMemo(() => lightOf(part, phase), [part, phase]);
  // A chosen part dims the rest of the sheet. The running request only colours its lines: the whole drawing stays readable.
  const drawing = useMemo(() => ({
    parts: light?.mode === "focus" ? light.parts : undefined,
    wires: light?.wires,
    enter: setHovered,
    pick: (event: MouseEvent, id: PartId) => {
      event.preventDefault();
      setPinned((current) => (current === id ? undefined : id));
    },
  }), [light]);

  return (
    <>
      <p id={DESCRIPTION_ID} className="sr-only">{blueprint.description}</p>
      <div ref={sheet} className="card relative rounded-3xl p-5 max-md:-mx-3 max-md:px-3 md:grid md:grid-cols-[minmax(0,24rem)_1fr] md:gap-10 md:p-8 xl:block">
        <div onPointerLeave={() => setHovered(undefined)} onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setHovered(undefined); }}>
          <DrawingContext value={drawing}>
            <BlueprintDrawing sheet={WIDE} mode={light?.mode} describedBy={DESCRIPTION_ID} className="max-xl:hidden" />
            <BlueprintDrawing sheet={TALL} mode={light?.mode} describedBy={DESCRIPTION_ID} className="mx-auto max-w-[24rem] xl:hidden" />
          </DrawingContext>
        </div>
        <div className="max-md:contents md:sticky md:top-28 md:self-start xl:contents">
          <Legend />
          <div className="sticky bottom-3 z-10 mt-5 rounded-2xl bg-panel/90 p-5 shadow-float ring-1 ring-line backdrop-blur-md md:static md:mt-8 md:bg-transparent md:p-0 md:shadow-none md:ring-0 md:backdrop-blur-none xl:absolute xl:bottom-7 xl:left-8 xl:mt-0 xl:w-[58%]">
            {part ? <PartReadout part={part} />
              : phase === undefined ? <p className="max-w-[28ch] font-display text-xl leading-snug text-fg-soft md:text-2xl">{blueprint.still}</p>
              : <JourneyReadout phase={phase} />}
          </div>
        </div>
      </div>
      <PartsList pinned={pinned} onPin={setPinned} onEnter={setHovered} />
    </>
  );
}
