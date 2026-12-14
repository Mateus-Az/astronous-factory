import { Fragment } from "react";
import { ENDED_NODES, LIFE_EDGES, LIFE_NODES, LIFE_STEPS, litBy, PERSON_NODES, type LifeEdge, type LifeNode } from "@/content/request-life.ts";
import { useArchitectureText } from "@/hooks/use-architecture-text.ts";
import { useElementAtLine } from "@/hooks/use-element-at-line.ts";
import { useMotion } from "@/hooks/use-motion.ts";
import { cn } from "@/lib/utils";

const STEP = "data-life-step";
/** A step is the one being read while its top is above this line of the screen. */
const readingLine = (): number => innerHeight * 0.6;

const NODE_INK = (node: LifeNode): string =>
  node === "main" ? "fill-fg stroke-fg" : PERSON_NODES.includes(node) ? "fill-orange/10 stroke-person" : "fill-panel stroke-fg/55";
const DIMMED = "transition-opacity duration-300 group-data-[tracking]/graph:data-[lit=false]:opacity-25";

type Lit = ReturnType<typeof litBy> | undefined;

function Edge({ id, lit, isMoving }: { id: LifeEdge; lit: Lit; isMoving: boolean }) {
  const { d, label } = LIFE_EDGES[id];
  const isLit = lit?.edges.has(id);
  return (
    <g data-lit={isLit} className={DIMMED}>
      <path d={d} strokeDasharray={id === "returned" ? "3 4" : undefined} className={cn("fill-none stroke-mute", isLit && "stroke-machine stroke-[1.75]")} />
      {label && <text x={label[0]} y={label[1]} textAnchor="middle" className={cn("font-mono text-[10px]", isLit ? "fill-machine" : "fill-mute")}>{id}</text>}
      {isLit && isMoving && <circle r="3.5" className="fill-cyan"><animateMotion dur="1.8s" repeatCount="indefinite" path={d} /></circle>}
    </g>
  );
}

function Node({ id, lit }: { id: LifeNode; lit: Lit }) {
  const [x, y] = LIFE_NODES[id];
  return (
    <g data-lit={lit?.nodes.has(id)} className={DIMMED}>
      <rect x={x - 46} y={y - 15} width="92" height="30" rx="15" strokeDasharray={ENDED_NODES.includes(id) && id !== "main" ? "3 3" : undefined} className={cn("stroke-[1.25]", NODE_INK(id))} />
      <text x={x} y={y + 4} textAnchor="middle" className={cn("font-mono text-[11px]", id === "main" ? "fill-panel" : "fill-fg")}>{id}</text>
    </g>
  );
}

/** The stage graph of the packaged flow. With a step given, only its stages and rules stay lit, and a light runs its lines. */
function Graph({ lit, className }: { lit: Lit; className?: string }) {
  const { chapter, life } = useArchitectureText();
  const { isMoving } = useMotion();
  return (
    <svg data-tracking={lit ? "" : undefined} viewBox="0 0 640 446" role="img" aria-label={chapter.life.name} direction="ltr" className={cn("group/graph h-auto w-full font-display select-none", className)}>
      <rect x="14" y="236" width="612" height="198" rx="16" strokeDasharray="2 5" className="fill-wash stroke-fg/35" />
      <text x="610" y="258" textAnchor="end" className="fill-mute font-mono text-[10px]">{life.batchFrame}</text>
      <circle cx="70" cy="18" r="6" className="fill-orange" />
      {(Object.keys(LIFE_EDGES) as LifeEdge[]).map((id) => <Edge key={id} id={id} lit={lit} isMoving={isMoving} />)}
      {(Object.keys(LIFE_NODES) as LifeNode[]).map((id) => <Node key={id} id={id} lit={lit} />)}
    </svg>
  );
}

/** The same step as a line of its own: stage, rule, stage. On a narrow screen this is the diagram. */
function Track({ stages, rules }: { stages: readonly LifeNode[]; rules: readonly LifeEdge[] }) {
  return (
    <p className="flex flex-wrap items-center gap-x-2 gap-y-2 font-mono text-xs">
      {stages.map((stage, index) => (
        <Fragment key={stage}>
          {index > 0 && <span className="flex items-center gap-2 text-machine"><span aria-hidden className="h-px w-4 bg-machine" />{rules[index - 1]}<span aria-hidden className="inline-block rtl:-scale-x-100">→</span></span>}
          <span className={cn("flex h-7 items-center rounded-full border px-3", stage === "main" ? "border-fg bg-fg text-bg" : PERSON_NODES.includes(stage) ? "border-person/60 text-person" : "border-line-strong")}>{stage}</span>
        </Fragment>
      ))}
    </p>
  );
}

/**
 * One request from the queue to `main`, and the three ways it can leave the straight path. The graph stays in place on a wide
 * screen while the steps scroll past it; each step that reaches the reading line lights its part of the graph.
 */
export function RequestLife() {
  const { life } = useArchitectureText();
  const reading = useElementAtLine(`[${STEP}]`, readingLine)?.getAttribute(STEP);
  const active = LIFE_STEPS.find(({ id }) => id === reading);
  return (
    <div className="grid gap-x-16 gap-y-10 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
      <div className="max-lg:hidden">
        <div className="card sticky top-28 rounded-3xl p-6"><Graph lit={active && litBy(active)} /></div>
      </div>
      <ol data-tracking={active ? "" : undefined} className="group/steps border-b border-line">
        {LIFE_STEPS.map((step) => (
          <li key={step.id} {...{ [STEP]: step.id }} data-active={step === active} className="border-t border-line py-8 transition-opacity duration-300 lg:min-h-[38vh] lg:py-10 lg:group-data-[tracking]/steps:opacity-35 lg:data-[active=true]:opacity-100!">
            <Track stages={step.stages} rules={step.rules} />
            <h3 className="mt-5 font-display text-2xl tracking-[-0.02em] md:text-[1.75rem]">{life.steps[step.id].title}</h3>
            <p className="mt-3 max-w-[52ch] text-[1.0625rem] leading-relaxed text-fg-soft">{life.steps[step.id].text}</p>
          </li>
        ))}
      </ol>
    </div>
  );
}
