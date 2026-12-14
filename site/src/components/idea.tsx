import { SectionHead } from "@/components/section-title.tsx";
import { MODULE_GROUPS, PENDING_MODULES } from "@/content/modules.ts";
import { BEATS } from "@/content/scenes.ts";
import { STATUS } from "@/content/status.ts";
import { useLocale } from "@/hooks/use-locale.ts";
import { cn } from "@/lib/utils";
import type { Actor } from "@/simulation/stages.ts";

const ROLES = ["code", "agent", "person"] as const satisfies readonly Actor[];
const ROLE_COLOR: Record<Actor, string> = { code: "text-machine", agent: "text-fg", person: "text-person" };
const DESIGN_TARGET = 1000;
const MODULES_ON_MAIN = Object.values(MODULE_GROUPS).flat().length - PENDING_MODULES.length;

/** Who does what, as three ruled lines: the title of each is the claim, the two columns are its limits. */
function Roles() {
  const { idea } = useLocale();
  return (
    <ol className="mt-14 border-t border-line-strong md:mt-20">
      {ROLES.map((role) => (
        <li key={role} data-rise className="grid gap-x-10 gap-y-6 border-b border-line py-8 md:py-10 lg:grid-cols-12">
          <h3 className={cn("font-display text-[2rem] leading-[1.05] tracking-[-0.03em] md:text-[2.75rem] lg:col-span-5", ROLE_COLOR[role])}>{idea.roles[role].title}</h3>
          <dl className="grid gap-x-10 gap-y-5 text-[1.0625rem] leading-relaxed sm:grid-cols-2 lg:col-span-7">
            <div><dt className="label-caps text-mute">{idea.does}</dt><dd className="mt-2 text-fg">{idea.roles[role].does}</dd></div>
            <div><dt className="label-caps text-mute">{idea.never}</dt><dd className="mt-2 text-fg-soft">{idea.roles[role].never}</dd></div>
          </dl>
        </li>
      ))}
    </ol>
  );
}

/** Only the numbers the repository can back. A measure with no result yet says so. */
function Measures() {
  const { principle, common, numbers } = useLocale();
  const format = new Intl.NumberFormat(numbers).format;
  const measured = STATUS.simulatedAgentsMeasured;
  const measures = [
    { value: format(BEATS.length), label: principle.stages },
    { value: format(MODULES_ON_MAIN), label: principle.modules },
    { value: format(DESIGN_TARGET), label: principle.designTarget },
    { value: measured === null ? common.beingMeasured : format(measured), label: principle.loadTest },
  ];
  return (
    <dl className="mt-14 grid grid-cols-2 gap-x-10 gap-y-10 md:mt-20 lg:grid-cols-4">
      {measures.map(({ value, label }) => (
        <div key={label} data-rise className="flex flex-col-reverse justify-end gap-3">
          <dt className="max-w-[22ch] text-[0.9375rem] leading-snug text-mute">{label}</dt>
          <dd className={cn("font-display tracking-[-0.04em] text-fg", /\d/.test(value) ? "text-6xl md:text-[5.5rem] md:leading-none" : "text-3xl leading-tight text-fg-soft md:text-4xl")}>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

/** The problem and the idea in plain words: who decides, who executes, who approves. */
export function Idea() {
  const { idea } = useLocale();
  return (
    <div className="section-y container-page">
      <SectionHead lines={idea.title}>{idea.lead}</SectionHead>
      <Roles />
      <Measures />
    </div>
  );
}
