import { useLocale } from "@/hooks/use-locale.ts";
import { cn } from "@/lib/utils";
import { describeConditions, describeMove, toSentences } from "@/content/describe.ts";
import { targetOf, toneOf, type Tone } from "@/simulation/engine.ts";
import type { Project } from "@/simulation/projects.ts";
import type { Rule } from "@/simulation/rules.ts";

const ACTIVE_STYLE: Record<Tone, string> = {
  machine: "border-machine/45 bg-machine/8",
  person: "border-person/45 bg-person/8",
  failed: "border-failed/45 bg-failed/8",
  passed: "border-passed/45 bg-passed/8",
};

type RuleListProps = { rules: readonly Rule[]; project: Project; activeRule?: Rule };

/** Rules in the order the engine reads them. The active one is marked with text, not only with color. */
export function RuleList({ rules, project, activeRule }: RuleListProps) {
  const text = useLocale();
  return (
    <ol className="@container flex flex-col gap-1.5">
      {rules.map((rule) => {
        const isActive = rule === activeRule;
        return (
          <li
            key={rule.id}
            aria-current={isActive ? "true" : undefined}
            className={cn("grid grid-cols-[2rem_1fr] gap-x-2 rounded-[10px] border px-3 py-2.5 text-[0.8125rem] leading-5 transition-colors duration-300 @lg:grid-cols-[2rem_5fr_7fr]", isActive ? ACTIVE_STYLE[toneOf(rule)] : "border-transparent bg-wash/40")}
          >
            <span className="text-xs leading-5 text-fg">{rule.id}</span>
            <span className="text-xs leading-5 text-mute">{describeConditions(text, rule, project)}</span>
            <span className="col-start-2 text-fg-soft @lg:col-start-3">
              {toSentences(text, [text.rules[rule.id]])} <span className="text-mute">{describeMove(text, rule.stage, targetOf(rule, project))}</span>
              {isActive && <strong className="ml-2 font-medium text-fg">{text.simulation.appliesNow}</strong>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}
