import { useState } from "react";
import { PendingMark } from "@/components/pending-mark.tsx";
import { FileLink } from "@/components/repository-links.tsx";
import { SCALE } from "@/content/decisions.ts";
import { useArchitectureText } from "@/hooks/use-architecture-text.ts";
import { useLocale } from "@/hooks/use-locale.ts";

/** The field holds the whole target: one column per machine, one dot per agent. */
const CELL = 12;
const COLUMNS = SCALE.target / SCALE.agentsPerMachine;
const ROWS = SCALE.agentsPerMachine;
const MARKS = 10;
const WIDTH = COLUMNS * CELL;
const HEIGHT = MARKS + ROWS * CELL;

/** Agents as dots, a column for each machine, and one mark above every machine that reports: its single lease. */
function Field({ agents, machines }: { agents: number; machines: number }) {
  const full = Math.floor(agents / ROWS);
  return (
    <svg aria-hidden viewBox={`0 0 ${WIDTH} ${HEIGHT}`} className="mt-8 h-auto w-full">
      <defs>
        <pattern id="scale-place" width={CELL} height={CELL} patternUnits="userSpaceOnUse"><circle cx="6" cy="6" r="1.6" className="fill-fg/15" /></pattern>
        <pattern id="scale-agent" width={CELL} height={CELL} patternUnits="userSpaceOnUse"><circle cx="6" cy="6" r="2.4" className="fill-fg" /></pattern>
        <pattern id="scale-lease" width={CELL} height={MARKS} patternUnits="userSpaceOnUse"><rect x="2" y="2" width="8" height="3" rx="1.5" className="fill-cyan" /></pattern>
      </defs>
      <rect y={MARKS} width={WIDTH} height={ROWS * CELL} fill="url(#scale-place)" />
      <rect y={MARKS} width={full * CELL} height={ROWS * CELL} fill="url(#scale-agent)" />
      <rect x={full * CELL} y={MARKS} width={CELL} height={(agents % ROWS) * CELL} fill="url(#scale-agent)" />
      <rect width={machines * CELL} height={MARKS} fill="url(#scale-lease)" />
    </svg>
  );
}

/**
 * The design target as something to move: more agents add dots, but only a new machine adds a lease to renew. The numbers beside it
 * are limits written in the code, and the page says they are not results.
 */
export function ScaleField() {
  const { scale } = useArchitectureText();
  const { numbers } = useLocale();
  const [agents, setAgents] = useState<number>(SCALE.target);
  const format = new Intl.NumberFormat(numbers).format;
  const machines = Math.ceil(agents / SCALE.agentsPerMachine);
  const mechanisms = scale.mechanisms({ subjects: format(SCALE.subjectsPerCycle), woken: format(SCALE.wokenByFreePlace), group: format(SCALE.commitsPerGroup) });
  return (
    <div className="grid gap-x-16 gap-y-12 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
      <div className="card self-start rounded-3xl p-6 md:p-8">
        <div className="flex flex-wrap items-end justify-between gap-x-8 gap-y-3">
          <p className="flex items-baseline gap-3"><output htmlFor="scale-agents" className="font-display text-6xl tracking-[-0.04em] tabular-nums md:text-7xl">{format(agents)}</output><span className="text-fg-soft">{scale.agents}</span></p>
          <p className="flex items-baseline gap-2 text-fg-soft"><span className="font-display text-3xl tracking-[-0.03em] text-machine tabular-nums">{format(machines)}</span>{scale.machines}</p>
        </div>
        <input id="scale-agents" type="range" min="1" max={SCALE.target} value={agents} onChange={(event) => setAgents(Number(event.target.value))} aria-label={scale.agents} className="mt-6 w-full accent-fg" />
        <noscript><p className="mt-2 text-sm text-fg-soft">{scale.needsJavaScript}</p></noscript>
        <Field agents={agents} machines={machines} />
        <p className="mt-3 font-mono text-[0.6875rem] text-mute">{scale.example(format(SCALE.agentsPerMachine))}</p>
        <dl className="mt-6 grid gap-x-8 gap-y-4 border-t border-line pt-6 sm:grid-cols-2">
          <div className="flex flex-col-reverse gap-1"><dt className="text-[0.9375rem] leading-snug text-fg-soft">{scale.leases}</dt><dd className="font-display text-4xl tracking-[-0.03em] text-machine tabular-nums">{format(machines)}</dd></div>
          <div className="flex flex-col-reverse gap-1"><dt className="text-[0.9375rem] leading-snug text-mute">{scale.perAgent}</dt><dd className="font-display text-4xl tracking-[-0.03em] text-mute tabular-nums line-through decoration-line-strong decoration-1">{format(agents)}</dd></div>
        </dl>
      </div>
      <div>
        <ol className="border-t border-line-strong">
          {mechanisms.map(({ title, text }) => (
            <li key={title} data-rise className="border-b border-line py-6">
              <h3 className="font-display text-xl tracking-[-0.02em] md:text-2xl">{title}</h3>
              <p className="mt-2 text-[1.0625rem] leading-relaxed text-fg-soft">{text}</p>
            </li>
          ))}
        </ol>
        <p className="mt-5 text-[0.8125rem] text-mute">{scale.limits}</p>
        <p className="mt-8 flex items-baseline gap-3 font-display text-xl leading-snug tracking-[-0.01em]"><PendingMark className="translate-y-[-0.1em]" />{scale.notMeasured}</p>
        <p className="mt-4 text-[0.9375rem] text-fg-soft"><FileLink file="scale">{scale.measurements}</FileLink></p>
      </div>
    </div>
  );
}
