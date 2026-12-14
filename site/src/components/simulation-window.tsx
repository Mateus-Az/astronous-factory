/** The interactive simulation. Draws what the engine decided; holds no rule of its own. */
import { useLocale } from "@/hooks/use-locale.ts";
import { useRef, type RefObject } from "react";
import { Journal } from "@/components/journal.tsx";
import { ProjectPicker } from "@/components/project-picker.tsx";
import { RuleList } from "@/components/rule-list.tsx";
import { StageIcon, type StageProgress } from "@/components/stage-icon.tsx";
import { Badge } from "@/components/ui/badge.tsx";
import { Button } from "@/components/ui/button.tsx";
import { Toggle } from "@/components/ui/toggle.tsx";
import type { Factory } from "@/hooks/use-factory.ts";
import { describeConditions, describeMove, describeValue, toSentences } from "@/content/describe.ts";
import type { Locale } from "@/content/locales/types.ts";
import { cn } from "@/lib/utils";
import { decide, factsOf, targetOf, type Simulation } from "@/simulation/engine.ts";
import { FAULTS, faultsOf, faultStages } from "@/simulation/faults.ts";
import { pathOf, projectOf } from "@/simulation/projects.ts";
import { RULES, rulesOf, type FactName, type FactValue } from "@/simulation/rules.ts";
import { ACTORS, STAGES, type Stage } from "@/simulation/stages.ts";

const noAction = () => undefined;

function TitleBar({ factory }: { factory: Factory }) {
  const { simulation } = useLocale();
  return (
    <div className="flex h-12 items-center justify-between gap-3 border-b border-line bg-wash/40 px-4 sm:px-6">
      <p className="truncate text-[0.8125rem] font-medium">
        {simulation.factory} <span aria-hidden className="px-1 text-mute">/</span> <span className="text-mute">{projectOf(factory.session.simulation.project).name}</span>
      </p>
      <Badge variant="code">{simulation.badge}</Badge>
    </div>
  );
}

/** One primary button whose label follows the state of the run. */
function primaryControl({ session, waitsForPerson, isFinished, dispatch, send }: Factory, { simulation, common }: Locale) {
  if (waitsForPerson) return { label: simulation.waiting, isDisabled: true, onClick: noAction };
  if (session.running) return { label: simulation.pause, isDisabled: false, onClick: () => dispatch({ type: "pause" }) };
  if (isFinished) return { label: simulation.sendAnother, isDisabled: false, onClick: send };
  const isNew = session.simulation.stage === "queue" && session.simulation.request.returns === 0;
  return { label: isNew ? common.sendRequest : simulation.resume, isDisabled: false, onClick: send };
}

function Controls({ factory, primaryButton }: { factory: Factory; primaryButton: RefObject<HTMLButtonElement | null> }) {
  const text = useLocale();
  const { dispatch, waitsForPerson, isFinished } = factory;
  const { label, isDisabled, onClick } = primaryControl(factory, text);
  const cannotStep = waitsForPerson || isFinished;
  return (
    <div className="flex flex-wrap items-center gap-2">
      {/* aria-disabled instead of disabled: the keyboard focus must survive the change of state. */}
      <Button ref={primaryButton} aria-disabled={isDisabled} onClick={onClick}>{label}</Button>
      <Button variant="secondary" aria-disabled={cannotStep} onClick={cannotStep ? noAction : () => dispatch({ type: "step" })}>{text.simulation.nextStep}</Button>
      <Button variant="secondary" onClick={() => dispatch({ type: "reset" })}>{text.simulation.reset}</Button>
    </div>
  );
}

function describeNext(text: Locale, simulation: Simulation): string {
  const rule = decide(simulation);
  if (!rule) return text.simulation.arrived;
  const project = projectOf(simulation.project);
  const situation = text.stages[simulation.stage].name + text.punctuation.colon + describeConditions(text, rule, project);
  const move = describeMove(text, simulation.stage, targetOf(rule, project));
  return toSentences(text, [situation, text.simulation.ruleApplies(rule.id), text.rules[rule.id], move]);
}

function FaultControls({ factory }: { factory: Factory }) {
  const { session: { simulation }, dispatch } = factory;
  const text = useLocale();
  const project = projectOf(simulation.project);
  const active = FAULTS.filter(({ id }) => simulation.faults.includes(id));
  const hint = active.map((fault) => text.simulation.noticedAt(text.faults[fault.id], faultStages(fault, project).map((stage) => text.stages[stage].name).join(text.punctuation.comma)));
  return (
    <fieldset>
      <legend className="pb-2.5 text-sm font-medium">{text.simulation.breakSomething}</legend>
      <div className="flex flex-wrap gap-2">
        {faultsOf(project).map(({ id }) => (
          <Toggle key={id} variant="fault" pressed={simulation.faults.includes(id)} onPressedChange={() => dispatch({ type: "toggle-fault", fault: id })}>{text.faults[id]}</Toggle>
        ))}
        <Toggle pressed={simulation.faultsPersist} onPressedChange={() => dispatch({ type: "toggle-persistence" })}>{text.simulation.keepBroken}</Toggle>
      </div>
      <p className="min-h-5 pt-2.5 text-[0.8125rem] leading-5 text-mute">{hint.length > 0 ? toSentences(text, hint) : text.simulation.faultHint}</p>
    </fieldset>
  );
}

function progressOf(stage: Stage, simulation: Simulation): StageProgress {
  const path = pathOf(projectOf(simulation.project));
  const current = path.indexOf(simulation.stage);
  if (stage === simulation.stage) {
    if (stage === "main") return "done";
    return ACTORS[stage] === "person" ? "waiting" : "running";
  }
  return path.includes(stage) && path.indexOf(stage) < current ? "done" : "pending";
}

function StageRow({ stage, simulation }: { stage: Stage; simulation: Simulation }) {
  const progress = progressOf(stage, simulation);
  const isCurrent = stage === simulation.stage;
  const text = useLocale();
  const { name } = text.stages[stage];
  const actor = ACTORS[stage];
  return (
    <li aria-current={isCurrent ? "step" : undefined} className={cn("flex h-10 items-center gap-3 rounded-[9px] px-2.5 transition-colors duration-300", isCurrent && "bg-wash ring-1 ring-line-strong ring-inset")}>
      <StageIcon progress={progress} />
      <span className={cn("text-sm", progress === "pending" ? "text-mute" : "text-fg")}>{name}</span>
      <Badge variant={actor} className="ms-auto">{text.actors[actor]}</Badge>
    </li>
  );
}

function StageColumn({ simulation }: { simulation: Simulation }) {
  const text = useLocale().simulation;
  return (
    <div>
      <h3 className="px-2.5 pb-2 text-sm font-medium">{text.path}</h3>
      <ol>{pathOf(projectOf(simulation.project)).map((stage) => <StageRow key={stage} stage={stage} simulation={simulation} />)}</ol>
      <ul aria-label={text.detours} className="mt-2 border-t border-line pt-2">
        <StageRow stage="returned" simulation={simulation} />
        <StageRow stage="person" simulation={simulation} />
      </ul>
    </div>
  );
}

function DecisionColumn({ simulation }: { simulation: Simulation }) {
  const text = useLocale();
  const facts = Object.entries(factsOf(simulation)) as [FactName, FactValue][];
  return (
    <div className="min-h-100">
      <h3 className="pb-2 text-sm font-medium">{text.simulation.known}</h3>
      <dl className="flex flex-wrap gap-2 pb-6">
        {facts.map(([name, value]) => (
          <div key={name} className="flex gap-2 rounded-md border border-line bg-wash/50 px-2.5 py-1.5 text-xs">
            <dt className="text-mute">{text.facts[name]}</dt>
            <dd className="text-fg">{describeValue(text, value)}</dd>
          </div>
        ))}
      </dl>
      <h3 className="pb-1 text-sm font-medium">{text.simulation.stageRules}</h3>
      <p className="pb-3 text-[0.8125rem] text-mute">{text.simulation.firstMatch}</p>
      <RuleList rules={rulesOf(simulation.stage)} project={projectOf(simulation.project)} activeRule={decide(simulation)} />
    </div>
  );
}

function HumanCheckpoint({ factory, onAnswered }: { factory: Factory; onAnswered: () => void }) {
  const { session: { simulation }, waitsForPerson, dispatch } = factory;
  const text = useLocale().simulation;
  const reply = (answer: "approved" | "rejected" | "sent back") => () => { dispatch({ type: "answer", answer }); onAnswered(); };
  return (
    <div className={cn("flex min-h-17 flex-wrap items-center gap-x-6 gap-y-3 border-t px-4 py-3 transition-colors duration-300 sm:px-6", waitsForPerson ? "border-person/40 bg-person/8" : "border-line")}>
      <p className="max-w-[58ch] flex-1 basis-60 text-[0.8125rem] leading-5 text-fg-soft">
        <strong className="font-medium text-person">{text.checkpoint}</strong> {waitsForPerson ? text.checkpointWaiting : text.checkpointIdle}
      </p>
      {waitsForPerson && simulation.stage === "approval" && (
        <div className="flex gap-2">
          <Button size="sm" variant="person" onClick={reply("approved")}>{text.approve}</Button>
          <Button size="sm" variant="secondary" onClick={reply("rejected")}>{text.reject}</Button>
        </div>
      )}
      {waitsForPerson && simulation.stage === "person" && <Button size="sm" variant="person" onClick={reply("sent back")}>{text.sendBack}</Button>}
    </div>
  );
}

function RuleTable({ simulation }: { simulation: Simulation }) {
  const text = useLocale();
  return (
    <details className="border-t border-line">
      <summary className="px-4 py-4 text-sm font-medium -outline-offset-2 hover:bg-wash/50 sm:px-6">{text.simulation.wholeTable(RULES.length)}</summary>
      <div className="grid gap-x-10 gap-y-8 px-4 pt-2 pb-8 sm:px-6 xl:grid-cols-2">
        {STAGES.filter((stage) => stage !== "main").map((stage) => (
          <section key={stage}>
            <h4 className="pb-2 text-sm">{text.stages[stage].name}</h4>
            <RuleList rules={rulesOf(stage)} project={projectOf(simulation.project)} />
          </section>
        ))}
      </div>
    </details>
  );
}

export function SimulationWindow({ factory }: { factory: Factory }) {
  const { session: { simulation, running, journal } } = factory;
  const text = useLocale();
  const primaryButton = useRef<HTMLButtonElement>(null);
  const gaveUp = !running && simulation.stalled >= 3;
  return (
    <section id="simulation" aria-label={text.simulation.label} className="surface-dark overflow-hidden rounded-3xl bg-panel font-mono shadow-instrument ring-1 ring-black/60">
      <TitleBar factory={factory} />
      <noscript><p className="border-b border-line px-4 py-3 text-sm text-fg-soft sm:px-6">{text.simulation.needsJavaScript}</p></noscript>
      <div className="grid gap-5 border-b border-line px-4 py-5 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Controls factory={factory} primaryButton={primaryButton} />
          <ProjectPicker factory={factory} />
        </div>
        <p role="status" className="min-h-24 max-w-[90ch] text-sm leading-6 text-fg-soft sm:min-h-12">
          {describeNext(text, simulation)}
          {gaveUp && ` ${text.simulation.gaveUp}`}
        </p>
        <FaultControls factory={factory} />
      </div>
      <div className="grid xl:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="grid gap-8 px-4 py-5 sm:px-6 md:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
          <StageColumn simulation={simulation} />
          <DecisionColumn simulation={simulation} />
        </div>
        {/* On wide screens the journal takes the height of the columns beside it, not the height of its own text. */}
        <div className="relative border-line max-xl:border-t xl:border-l">
          <Journal entries={journal} className="h-96 xl:absolute xl:inset-0 xl:h-auto" />
        </div>
      </div>
      <HumanCheckpoint factory={factory} onAnswered={() => primaryButton.current?.focus()} />
      <RuleTable simulation={simulation} />
    </section>
  );
}
