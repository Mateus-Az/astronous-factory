import { createContext, useContext, type MouseEvent, type ReactNode } from "react";
import { MACHINES, PARTS, type MachineId, type PartId, type WireId } from "@/content/blueprint.ts";
import { useArchitectureText } from "@/hooks/use-architecture-text.ts";
import { cn } from "@/lib/utils";

type Point = readonly [x: number, y: number];
type Anchor = readonly [x: number, y: number, anchor: "start" | "middle"];
type InnerWire = "flow-engine" | "facts-engine" | "engine-ledger" | `work-${MachineId}`;

/**
 * Where everything sits on one sheet. The wide sheet reads from left to right; the tall one, for narrow screens, from top to bottom;
 * the compact one folds the person above the coordinator, so the drawing can stand beside a text or stay small above it.
 */
type Sheet = {
  size: Point;
  /** Degrees to turn the slit of the command line, so it stays across the line that passes through it. */
  slitTurn: 0 | 90;
  person: Point;
  cli: Point;
  coordinator: Point;
  machines: Record<MachineId, Point>;
  rail: Point;
  labels: Record<"person" | "cli" | "address" | "calls", Anchor>;
  /** Arrowheads where the lines of the workers reach the coordinator: the worker is always the one that calls. */
  ports: string;
  wires: Record<Exclude<WireId, InnerWire>, string>;
};

export const WIDE: Sheet = {
  size: [1000, 544],
  slitTurn: 0,
  person: [64, 230],
  cli: [168, 230],
  coordinator: [250, 90],
  machines: { a: [680, 50], b: [680, 185], c: [680, 320] },
  rail: [680, 456],
  labels: { person: [64, 281, "middle"], cli: [168, 301, "middle"], address: [220, 222, "middle"], calls: [621, 222, "middle"] },
  ports: "M560 170l7-3.5v7zM560 230l7-3.5v7zM560 290l7-3.5v7z",
  wires: {
    "person-cli": "M90 230H168",
    "cli-coordinator": "M168 230H286",
    "coordinator-worker-a": "M560 170H610Q620 170 620 160V105Q620 95 630 95H705",
    "coordinator-worker-b": "M560 230H705",
    "coordinator-worker-c": "M560 290H610Q620 290 620 300V355Q620 365 630 365H705",
    "machine-git-a": "M930 95H948Q958 95 958 105V458Q958 468 948 468H930",
    "machine-git-b": "M930 230H958V458Q958 468 948 468H930",
    "machine-git-c": "M930 365H958V458Q958 468 948 468H930",
    "git-main": "M930 468H726",
  },
};

export const TALL: Sheet = {
  size: [340, 884],
  slitTurn: 90,
  person: [51, 40],
  cli: [51, 96],
  coordinator: [15, 150],
  machines: { a: [60, 500], b: [60, 606], c: [60, 712] },
  rail: [60, 826],
  labels: { person: [88, 45, "start"], cli: [110, 100, "start"], address: [60, 130, "start"], calls: [46, 454, "start"] },
  ports: "M37 440l-3.5 7h7z",
  wires: {
    "person-cli": "M51 66V96",
    "cli-coordinator": "M51 96V290",
    "coordinator-worker-a": "M37 440V535Q37 545 47 545H85",
    "coordinator-worker-b": "M37 440V641Q37 651 47 651H85",
    "coordinator-worker-c": "M37 440V747Q37 757 47 757H85",
    "machine-git-a": "M310 545H317Q325 545 325 553V830Q325 838 317 838H310",
    "machine-git-b": "M310 651H325V830Q325 838 317 838H310",
    "machine-git-c": "M310 757H325V830Q325 838 317 838H310",
    "git-main": "M310 838H106",
  },
};

export const COMPACT: Sheet = {
  size: [720, 464],
  slitTurn: 90,
  person: [56, 30],
  cli: [56, 78],
  coordinator: [20, 104],
  machines: { a: [440, 95], b: [440, 199], c: [440, 303] },
  rail: [440, 408],
  labels: { person: [92, 35, "start"], cli: [114, 82, "start"], address: [66, 99, "start"], calls: [385, 236, "middle"] },
  ports: "M330 184l7-3.5v7zM330 244l7-3.5v7zM330 304l7-3.5v7z",
  wires: {
    "person-cli": "M56 56V78",
    "cli-coordinator": "M56 78V244",
    "coordinator-worker-a": "M330 184H375Q385 184 385 174V150Q385 140 395 140H465",
    "coordinator-worker-b": "M330 244H465",
    "coordinator-worker-c": "M330 304H375Q385 304 385 314V338Q385 348 395 348H465",
    "machine-git-a": "M690 140H698Q708 140 708 150V410Q708 420 698 420H690",
    "machine-git-b": "M690 244H708V410Q708 420 698 420H690",
    "machine-git-c": "M690 348H708V410Q708 420 698 420H690",
    "git-main": "M690 420H486",
  },
};

/** The lines inside the coordinator and the machines, written from where those stand on the sheet. */
function wiresOf({ wires, coordinator: [x, y], machines }: Sheet): Record<WireId, string> {
  const work = (id: MachineId) => `M${machines[id][0] + 55} ${machines[id][1] + 45}H${machines[id][0] + 149}`;
  return {
    ...wires,
    "flow-engine": `M${x + 155} ${y + 82}V${y + 92}`,
    "facts-engine": `M${x + 36} ${y + 140}H${x + 137}`,
    "engine-ledger": `M${x + 173} ${y + 140}H${x + 228}`,
    "work-a": work("a"),
    "work-b": work("b"),
    "work-c": work("c"),
  };
}

type Drawing = {
  /** What is lit now. With nothing chosen and nothing moving the whole drawing is lit, and both sets are undefined. */
  parts: ReadonlySet<PartId> | undefined;
  wires: ReadonlySet<WireId> | undefined;
  enter: (part: PartId) => void;
  pick: (event: MouseEvent, part: PartId) => void;
};

export const DrawingContext = createContext<Drawing>({ parts: undefined, wires: undefined, enter: () => undefined, pick: () => undefined });

export const numberOf = (part: PartId): string => String(PARTS.indexOf(part) + 1).padStart(2, "0");

const OUTLINE = "fill-bg stroke-fg/70 stroke-[1.25]";
const NAME = "fill-fg text-[13px]";
const NUMBER = "fill-mute font-mono text-[9.5px] tracking-[0.08em]";
const NOTE = "fill-mute font-mono text-[9.5px] tracking-[0.04em]";
const DIMMED = "transition-opacity duration-300 group-data-[mode=focus]/plan:data-[lit=false]:opacity-20";

/** One part of the system. The first drawing of a part is a link to its description; the repeats only light up with it. */
function Part({ id, repeated = false, children }: { id: PartId; repeated?: boolean; children: ReactNode }) {
  const { parts, enter, pick } = useContext(DrawingContext);
  const { blueprint } = useArchitectureText();
  const shared = { "data-lit": parts?.has(id), onPointerEnter: () => enter(id), className: cn("cursor-pointer", DIMMED) };
  if (repeated) return <g {...shared} onClick={(event) => pick(event, id)}>{children}</g>;
  return <a href={`#part-${id}`} aria-label={`${numberOf(id)} ${blueprint.parts[id].name}`} onFocus={() => enter(id)} onClick={(event) => pick(event, id)} {...shared}>{children}</a>;
}

function Name({ part, at: [x, y, anchor] }: { part: PartId; at: Anchor }) {
  const { blueprint } = useArchitectureText();
  return <text x={x} y={y} textAnchor={anchor} className={NAME}><tspan className={NUMBER}>{numberOf(part)} </tspan>{blueprint.parts[part].name}</text>;
}

const Note = ({ at: [x, y, anchor], children }: { at: Anchor; children: string }) => <text x={x} y={y} textAnchor={anchor} className={NOTE}>{children}</text>;

function Wire({ id, d }: { id: WireId; d: string }) {
  const { wires } = useContext(DrawingContext);
  return <path data-wire={id} data-lit={wires?.has(id)} d={d} className={cn("pointer-events-none fill-none stroke-mute stroke-1 data-[lit=true]:stroke-machine data-[lit=true]:stroke-[1.75]", DIMMED)} />;
}

const move = ([x, y]: Point, turn = 0): string => `translate(${x} ${y})${turn ? ` rotate(${turn})` : ""}`;

/** The source of every request and of every approval: the only warm light on the sheet besides the accounts. */
function Person({ sheet }: { sheet: Sheet }) {
  return (
    <Part id="person">
      <g transform={move(sheet.person)}>
        <circle r="26" className="fill-orange/10 stroke-person stroke-[1.25]" />
        <circle r="15" strokeDasharray="2 3" className="fill-none stroke-person/60" />
        <circle r="5" className="fill-orange" />
      </g>
      <Name part="person" at={sheet.labels.person} />
    </Part>
  );
}

/** A slit: everything a person says to the factory passes through this one opening. */
function CommandLine({ sheet }: { sheet: Sheet }) {
  return (
    <Part id="cli">
      <g transform={move(sheet.cli, sheet.slitTurn)}>
        <rect x="-14" y="-48" width="28" height="96" className="fill-transparent" />
        <rect x="-4" y="-46" width="8" height="36" rx="2" className={OUTLINE} />
        <rect x="-4" y="10" width="8" height="36" rx="2" className={OUTLINE} />
      </g>
      <Name part="cli" at={sheet.labels.cli} />
    </Part>
  );
}

/** The housing of the coordinator. Inside it the engine is a lens: facts spread in, one action comes to a point on the journal. */
function Coordinator({ at }: { at: Point }) {
  const { blueprint } = useArchitectureText();
  return (
    <g transform={move(at)}>
      <Part id="coordinator">
        <rect width="310" height="290" rx="18" className={OUTLINE} />
        <Name part="coordinator" at={[18, 271, "start"]} />
        <text x="292" y="271" textAnchor="end" className={NOTE}>{blueprint.onePerFactory}</text>
      </Part>
      <path d="M12 140H298" strokeDasharray="2 5" className="stroke-fg/20" />
      <Part id="flow">
        <rect x="119" y="30" width="72" height="52" rx="4" className="fill-panel stroke-fg/70 stroke-[1.25]" />
        <path d="M129 43h44M129 53h52M129 63h36M129 72h48" className="stroke-fg/35" />
        <Name part="flow" at={[200, 60, "start"]} />
      </Part>
      <Part id="engine">
        <path d="M36 140L145 108H165L228 140M36 140L145 172H165L228 140" className="fill-none stroke-cyan/70" />
        <path d="M155 92Q191 140 155 188Q119 140 155 92Z" className="fill-cyan/12 stroke-machine stroke-[1.5]" />
        <circle cx="36" cy="140" r="2.5" className="fill-machine" />
        <text x="44" y="160" className={NOTE}>{blueprint.facts}</text>
        <text x="184" y="160" className={NOTE}>{blueprint.actions}</text>
        <Name part="engine" at={[155, 214, "middle"]} />
        <text x="155" y="229" textAnchor="middle" className={NOTE}>decide()</text>
      </Part>
      <Part id="ledger">
        {[116, 134, 152].map((y) => <rect key={y} x="228" y={y} width="60" height="12" rx="3" className="fill-panel stroke-fg/70 stroke-[1.25]" />)}
        <Name part="ledger" at={[258, 214, "middle"]} />
        <text x="258" y="229" textAnchor="middle" className={NOTE}>SQLite</text>
      </Part>
    </g>
  );
}

const CALLOUTS = [["worker", 40, -28, 29], ["adapter", 98, -12, 31], ["agent", 160, -28, 33], ["account", 212, -12, 35]] as const;

/** One machine: its worker, the adapter and what the adapter starts. The first machine carries the names of all of them. */
function Machine({ id, at }: { id: MachineId; at: Point }) {
  const { blueprint } = useArchitectureText();
  const isFirst = id === MACHINES[0];
  const runsCommands = id === MACHINES[2];
  return (
    <g transform={move(at)}>
      <Part id="worker" repeated>
        <rect width="250" height="90" rx="14" className={cn(OUTLINE, "stroke-fg/45")} />
        <text x="14" y="80" className={NOTE}>machine-{id}</text>
        {isFirst && <text x="236" y="80" textAnchor="end" className={NOTE}>{blueprint.onePerMachine}</text>}
      </Part>
      {!runsCommands && <Part id="account" repeated><path d="M171 45H203" className="stroke-mute" /></Part>}
      <Part id="worker" repeated={!isFirst}>
        <circle cx="40" cy="45" r="15" className="fill-cyan/12 stroke-machine stroke-[1.5]" />
        <circle cx="40" cy="45" r="3" className="fill-machine" />
      </Part>
      <Part id="adapter" repeated={!isFirst}>
        <path d="M84 58L98 32L112 58Z" className="fill-panel stroke-fg/70 stroke-[1.25]" />
      </Part>
      <Part id="agent" repeated={!isFirst}>
        {runsCommands
          ? <><rect x="149" y="34" width="22" height="22" rx="4" className="fill-panel stroke-fg/70 stroke-[1.25]" /><path d="M155 41l4 4-4 4M162 50h4" className="fill-none stroke-fg/70 stroke-[1.25]" /></>
          : <circle cx="160" cy="45" r="11" className="fill-fg" />}
      </Part>
      {!runsCommands && (
        <Part id="account" repeated={!isFirst}>
          <circle cx="212" cy="45" r="9" className="fill-orange/10 stroke-person stroke-[1.25]" />
          <circle cx="212" cy="45" r="2.5" className="fill-orange" />
        </Part>
      )}
      {isFirst && CALLOUTS.map(([part, x, y, to]) => (
        <Part key={part} id={part} repeated>
          <path d={`M${x} ${y + 6}V${to}`} className="stroke-fg/30" />
          <Name part={part} at={[x, y, "middle"]} />
        </Part>
      ))}
    </g>
  );
}

/** The repository as a rail: every branch arrives at one end, and `main` is the plate at the other. */
function Repository({ at }: { at: Point }) {
  return (
    <Part id="git">
      <g transform={move(at)}>
        <rect width="250" height="24" rx="12" className={OUTLINE} />
        {[84, 118, 152, 186, 220].map((x) => <circle key={x} cx={x} cy="12" r="2" className="fill-mute" />)}
        <rect width="46" height="24" rx="12" className="fill-fg" />
        <text x="23" y="15.5" textAnchor="middle" className="fill-panel font-mono text-[9.5px]">main</text>
        <Name part="git" at={[0, 46, "start"]} />
      </g>
    </Part>
  );
}

/** The light that runs the lines. It stays hidden until `useJourney` moves it. */
function Pulse() {
  return (
    <g data-pulse opacity="0" className="pointer-events-none data-[tone=agent]:text-fg data-[tone=code]:text-cyan data-[tone=person]:text-orange">
      <circle r="11" className="fill-current opacity-20" />
      <circle r="3.5" className="fill-current" />
    </g>
  );
}

/** The whole system on one sheet. Every part is a link to its description, so the drawing works with a keyboard and without scripts. */
export function BlueprintDrawing({ sheet, mode, describedBy, className }: { sheet: Sheet; mode: "focus" | "journey" | undefined; describedBy?: string; className?: string }) {
  const { blueprint, chapter } = useArchitectureText();
  const wires = wiresOf(sheet);
  return (
    <svg data-drawing data-mode={mode} viewBox={`0 0 ${sheet.size.join(" ")}`} role="group" aria-label={chapter.blueprint.name} aria-describedby={describedBy} direction="ltr" className={cn("group/plan h-auto w-full font-display select-none", className)}>
      <Person sheet={sheet} />
      <CommandLine sheet={sheet} />
      <Coordinator at={sheet.coordinator} />
      {MACHINES.map((id) => <Machine key={id} id={id} at={sheet.machines[id]} />)}
      <Repository at={sheet.rail} />
      {(Object.keys(wires) as WireId[]).map((id) => <Wire key={id} id={id} d={wires[id]} />)}
      <Part id="cli" repeated><Note at={sheet.labels.address}>127.0.0.1</Note></Part>
      <Part id="worker" repeated>
        <Note at={sheet.labels.calls}>{blueprint.workerCalls}</Note>
        <path d={sheet.ports} className="fill-mute" />
      </Part>
      <Pulse />
    </svg>
  );
}
