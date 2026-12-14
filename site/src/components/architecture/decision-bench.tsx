import { useReducer } from "react";
import { Button } from "@/components/ui/button.tsx";
import {
  afterNewCommit, decide, evaluate, factsOf, fingerprint, holds, known, recordOf, rulesOf, showAction, showCondition, showLiteral,
  type Decision, type FactState, type Facts,
} from "@/architecture/decide.ts";
import { definitionOf, type ActionKind, type FactName, type Rule } from "@/architecture/flow.ts";
import { STATION_IDS, STATIONS, type StationId } from "@/architecture/stations.ts";
import { useArchitectureText } from "@/hooks/use-architecture-text.ts";
import { useLocale } from "@/hooks/use-locale.ts";
import { cn } from "@/lib/utils";

const FIRST_STATION: StationId = "gate";
const STATUSES: readonly FactState[] = [{ status: "absent" }, { status: "unknown" }];
/** Who acts after each kind of action: a person, an agent or the code again. */
const ACTION_INK: Partial<Record<ActionKind, string>> = { ask_person: "text-person", start_agent: "text-fg" };
/** One step per row, so the table is seen being read from the top. Literal, for the stylesheet to find them. */
const READ_DELAYS = [
  "[animation-delay:0ms]", "[animation-delay:70ms]", "[animation-delay:140ms]", "[animation-delay:210ms]", "[animation-delay:280ms]",
  "[animation-delay:350ms]", "[animation-delay:420ms]", "[animation-delay:490ms]", "[animation-delay:560ms]",
];
const OPTION = "flex h-6 cursor-pointer items-center rounded-full border px-2 font-mono text-[0.6875rem] text-fg-soft transition-colors duration-150 peer-checked:border-fg peer-checked:bg-fg peer-checked:text-bg peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-fg hover:text-fg";

type Bench = {
  station: StationId;
  facts: Facts;
  /** The order the facts arrive in. The decision must not depend on it. */
  order: readonly FactName[];
  isShuffled: boolean;
  /** Counts the changes, so the table is read again after each one. */
  changes: number;
};
type Event = { type: "station"; station: StationId } | { type: "fact"; name: FactName; state: FactState } | { type: "commit" | "shuffle" | "reset" };

const newBench = (station: StationId): Bench => ({ station, facts: STATIONS[station].facts, order: factsOf(STATIONS[station]), isShuffled: false, changes: 0 });

/** Another order, the same for the same seed: the bench has no randomness of its own. */
function shuffle<Item>(items: readonly Item[], seed: number): Item[] {
  const result = [...items];
  let state = seed + 1;
  for (let index = result.length - 1; index > 0; index--) {
    state = (state * 1103515245 + 12345) % 2147483648;
    const other = state % (index + 1);
    [result[index], result[other]] = [result[other], result[index]];
  }
  return result.every((item, index) => item === items[index]) ? [...result.slice(1), result[0]] : result;
}

function reduce(bench: Bench, event: Event): Bench {
  const changed = { ...bench, isShuffled: false, changes: bench.changes + 1 };
  switch (event.type) {
    case "station": return newBench(event.station);
    case "reset": return { ...newBench(bench.station), changes: bench.changes + 1 };
    case "fact": return { ...changed, facts: { ...bench.facts, [event.name]: event.state } };
    case "commit": return { ...changed, facts: afterNewCommit(bench.facts) };
    case "shuffle": return { ...changed, order: shuffle(bench.order, bench.changes), isShuffled: true };
  }
}

const showState = (state: FactState): string => (state.status === "known" ? showLiteral(state.value) : state.status);
const isSame = (one: FactState | undefined, other: FactState): boolean => JSON.stringify(one) === JSON.stringify(other);

function FactControl({ station, name, state, onChange }: { station: StationId; name: FactName; state: FactState | undefined; onChange: (state: FactState) => void }) {
  const { values, bound } = definitionOf(name);
  const options = [...values.map(known), ...STATUSES];
  const label = `fact-${name}`;
  return (
    <div role="radiogroup" aria-labelledby={label} className="border-b border-line py-3.5 last:border-b-0">
      <p id={label} className="flex items-baseline justify-between gap-3 font-mono text-[0.8125rem]">
        {name}
        {bound && <span className="text-[0.6875rem] text-mute">bound: {bound}</span>}
      </p>
      <div className="mt-2.5 flex flex-wrap gap-1.5">
        {options.map((option) => (
          <label key={showState(option)}>
            <input type="radio" name={`${station}-${name}`} checked={isSame(state, option)} onChange={() => onChange(option)} className="peer sr-only" />
            <span className={cn(OPTION, option.status === "known" ? "border-line-strong" : "border-dashed border-line-strong")}>{showState(option)}</span>
          </label>
        ))}
      </div>
    </div>
  );
}

type RowState = "won" | "waits" | "skipped" | "unread" | "false";

/** What happened to each rule, in the order they were tried: everything after the one that decided was never read. */
function rowStates(rules: readonly Rule[], facts: Facts, decision: Decision): RowState[] {
  const decided = decision.rule ? rules.indexOf(decision.rule) : rules.length;
  return rules.map((rule, index) => {
    if (index > decided) return "unread";
    if (index === decided) return decision.kind === "wait" ? "waits" : "won";
    return holds(rule, facts) === undefined ? "skipped" : "false";
  });
}

const effectOf = ({ do: kind, job, to }: Rule): string => [kind, job, ...(to ? ["→", to] : [])].filter(Boolean).join(" ");

function RuleRow({ rule, facts, state, isAlways, delay }: { rule: Rule; facts: Facts; state: RowState; isAlways: boolean; delay: string }) {
  const { always, states } = useArchitectureText().decision;
  const isRead = state !== "unread";
  return (
    <li
      data-state={state}
      className={cn(
        "grid grid-cols-[2.75rem_minmax(0,1fr)] items-baseline gap-x-3 gap-y-1 px-4 py-3 font-mono text-[0.8125rem] md:grid-cols-[2.75rem_minmax(0,1fr)_auto_4.5rem] md:px-6",
        "data-[state=unread]:opacity-40 data-[state=waits]:bg-wash data-[state=waits]:shadow-[inset_2px_0_0_var(--color-mute)] data-[state=won]:bg-cyan/10 data-[state=won]:shadow-[inset_2px_0_0_var(--color-cyan)]",
        isRead && "animate-read",
        isRead && delay,
      )}
    >
      <span className="text-mute">{rule.id}</span>
      <span className="flex flex-wrap gap-x-2 gap-y-1">
        {isAlways && <span className="rounded-full border border-line-strong px-1.5 text-[0.6875rem] leading-5 text-mute">{always}</span>}
        {rule.when.map((condition) => {
          const answer = isRead ? evaluate(condition, facts) : true;
          return <code key={showCondition(condition)} dir="ltr" className={cn(answer === false && "text-mute line-through decoration-line-strong", answer === undefined && "text-mute underline decoration-dotted underline-offset-4")}>{showCondition(condition)}</code>;
        })}
      </span>
      <span dir="ltr" className="text-machine max-md:col-start-2">{effectOf(rule)}</span>
      <span className="label-caps text-end text-fg max-md:hidden">{state === "false" ? "" : states[state]}</span>
    </li>
  );
}

function Outcome({ decision, record, isShuffled }: { decision: Decision; record: string; isShuffled: boolean }) {
  const text = useArchitectureText().decision;
  return (
    <div aria-live="polite" className="p-5 md:p-6">
      <p className="label-caps text-mute">{text.action}</p>
      <p className={cn("mt-3 font-mono text-xl leading-snug", ACTION_INK[decision.kind] ?? "text-machine")}><bdi dir="ltr">{showAction(decision).replace("->", "→")}</bdi></p>
      <p className="mt-3 text-[0.9375rem] leading-relaxed text-fg-soft">{text.kinds[decision.kind]}</p>
      <p className="label-caps mt-6 text-mute">{text.because}</p>
      <p className="mt-2 font-mono text-[0.8125rem] leading-relaxed"><bdi dir="ltr">{decision.rule ? `${decision.rule.id}: ` : ""}{decision.because}</bdi></p>
      <div className="mt-6 border-t border-line pt-5">
        <p className="label-caps flex justify-between gap-3 text-mute"><span>{text.record}</span><span className="text-machine">{fingerprint(record)}</span></p>
        <pre dir="ltr" className="mt-3 font-mono text-xs leading-relaxed whitespace-pre-wrap text-fg-soft">{record}</pre>
        <p className={cn("mt-4 text-[0.8125rem] leading-relaxed", isShuffled ? "text-machine" : "text-mute")}>{isShuffled ? text.shuffled : text.recordHint}</p>
      </div>
    </div>
  );
}

/**
 * One decision of the engine, open on the bench: the facts on the left, the rules of the stage in the middle, the action and its
 * record on the right. Every control only changes a fact; the same pure function decides again.
 */
export function DecisionBench() {
  const text = useArchitectureText().decision;
  const { stages } = useLocale();
  const [bench, dispatch] = useReducer(reduce, FIRST_STATION, newBench);
  const station = STATIONS[bench.station];
  const facts: Facts = Object.fromEntries(bench.order.map((name) => [name, bench.facts[name]]));
  const decision = decide(station, facts);
  const { always, own } = rulesOf(station);
  const rules = [...always, ...own];
  const states = rowStates(rules, facts, decision);
  const hasCommitFacts = bench.order.some((name) => definitionOf(name).bound === "commit");

  return (
    <div className="card overflow-hidden rounded-3xl">
      <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-4 border-b border-line p-4 md:px-6">
        <div role="radiogroup" aria-label={text.stage} className="flex flex-wrap gap-1.5">
          {STATION_IDS.map((id) => (
            <label key={id}>
              <input type="radio" name="station" checked={id === bench.station} onChange={() => dispatch({ type: "station", station: id })} className="peer sr-only" />
              <span className={cn(OPTION, "h-9 border-transparent px-4 font-display text-sm")}>{stages[STATIONS[id].stage].name}</span>
            </label>
          ))}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="secondary" aria-disabled={!hasCommitFacts} title={text.newCommitHint} onClick={() => hasCommitFacts && dispatch({ type: "commit" })}>{text.newCommit}</Button>
          <Button size="sm" variant="secondary" onClick={() => dispatch({ type: "shuffle" })}>{text.shuffle}</Button>
          <Button size="sm" variant="secondary" onClick={() => dispatch({ type: "reset" })}>{text.reset}</Button>
        </div>
      </div>
      <noscript><p className="border-b border-line px-4 py-3 text-sm text-fg-soft md:px-6">{text.needsJavaScript}</p></noscript>
      <div className="grid divide-line max-lg:divide-y lg:grid-cols-[21rem_minmax(0,1fr)_19rem] lg:divide-x">
        <div className="p-5 md:p-6">
          <p className="label-caps text-mute">{text.facts}</p>
          <p className="mt-2 font-mono text-[0.6875rem] leading-relaxed text-mute">{text.factsHint}</p>
          <div className="mt-3">
            {bench.order.map((name) => (
              <FactControl key={name} station={bench.station} name={name} state={bench.facts[name]} onChange={(state) => dispatch({ type: "fact", name, state })} />
            ))}
          </div>
        </div>
        <div className="py-5 md:py-6">
          <p className="label-caps flex flex-wrap justify-between gap-x-4 px-4 text-mute md:px-6"><span>{text.rules}</span><span>{stages[station.stage].name} · {text.subjects[station.subject]}</span></p>
          <p className="mt-2 px-4 text-[0.8125rem] text-mute md:px-6">{text.rulesHint}</p>
          <ol key={bench.changes} className="mt-4 divide-y divide-line border-y border-line">
            {rules.map((rule, index) => (
              <RuleRow key={rule.id} rule={rule} facts={facts} state={states[index]} isAlways={always.includes(rule)} delay={READ_DELAYS[index] ?? READ_DELAYS[READ_DELAYS.length - 1]} />
            ))}
          </ol>
          <p className="mt-4 px-4 text-[0.8125rem] text-mute md:px-6">{text.rulesKey}</p>
        </div>
        <Outcome decision={decision} record={recordOf(station, facts, decision)} isShuffled={bench.isShuffled} />
      </div>
    </div>
  );
}
