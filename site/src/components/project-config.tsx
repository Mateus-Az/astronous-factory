import { ProjectPicker } from "@/components/project-picker.tsx";
import { FileLink } from "@/components/repository-links.tsx";
import { SectionHead } from "@/components/section-title.tsx";
import type { Factory } from "@/hooks/use-factory.ts";
import { useLocale } from "@/hooks/use-locale.ts";
import { cn } from "@/lib/utils";
import { pathOf, projectOf, toYaml, type Project } from "@/simulation/projects.ts";
import { ACTORS, type Actor } from "@/simulation/stages.ts";

const ACTOR_DOT: Record<Actor, string> = { code: "bg-cyan", agent: "bg-fg", person: "bg-orange" };

function ConfigFile({ project, note: flowNote }: { project: Project; note: string }) {
  const text = useLocale().project;
  return (
    <figure className="card overflow-hidden rounded-3xl">
      <figcaption className="flex min-h-12 flex-wrap items-center justify-between gap-x-4 border-b border-line px-6 py-2 font-mono text-xs text-mute">
        astronous.yaml <span>{text.example}</span>
      </figcaption>
      <pre dir="ltr" tabIndex={0} className="min-h-112 overflow-x-auto px-6 py-5 font-mono text-[0.8125rem] leading-6 -outline-offset-2">
        <code>
          {toYaml(project, { flow: flowNote, approval: text.alwaysPerson }).map(({ key, value, note }) => (
            <span key={key + value} className="block">
              <span className="text-machine">{key}</span> {value}
              {note && <span className={value === "approval" ? "text-person" : "text-mute"}>{value && " "}# {note}</span>}
            </span>
          ))}
        </code>
      </pre>
    </figure>
  );
}

function ConfiguredFlow({ project }: { project: Project }) {
  const text = useLocale();
  return (
    <ol aria-label={text.project.flow} className="card rounded-3xl px-6 py-4">
      {pathOf(project).map((stage) => {
        const actor = ACTORS[stage];
        return (
          <li key={stage} className="relative flex h-12 items-center gap-5 before:absolute before:top-0 before:h-full before:border-s before:border-line-strong before:[inset-inline-start:4.5px] first:before:top-1/2 first:before:h-1/2 last:before:h-1/2">
            <span aria-hidden className={cn("relative size-2.5 rounded-full", ACTOR_DOT[actor])} />
            {text.stages[stage].name}
            <span className="ms-auto text-xs text-mute">{text.actors[actor]}</span>
          </li>
        );
      })}
    </ol>
  );
}

/** The configuration file and the flow it produces. The picker also changes the simulation. */
export function ProjectConfig({ factory }: { factory: Factory }) {
  const text = useLocale();
  const id = factory.session.simulation.project;
  const project = projectOf(id);
  return (
    <>
      <SectionHead lines={text.project.title}>{text.project.lead}</SectionHead>
      <div className="mt-10 flex flex-wrap items-center justify-between gap-x-8 gap-y-4">
        <ProjectPicker factory={factory} />
        <FileLink file="configuration" className="text-sm text-fg-soft">{text.project.reference}</FileLink>
      </div>
      <div className="mt-6 grid gap-4 md:grid-cols-2">
        <ConfigFile project={project} note={text.projects[id].reason} />
        <ConfiguredFlow project={project} />
      </div>
    </>
  );
}
