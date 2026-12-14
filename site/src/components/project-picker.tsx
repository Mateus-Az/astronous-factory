import { Toggle } from "@/components/ui/toggle.tsx";
import type { Factory } from "@/hooks/use-factory.ts";
import { useLocale } from "@/hooks/use-locale.ts";
import { PROJECT_IDS } from "@/simulation/projects.ts";

export function ProjectPicker({ factory: { session, dispatch } }: { factory: Factory }) {
  const { project, projects } = useLocale();
  return (
    <div role="group" aria-label={project.kind} className="flex flex-wrap gap-2">
      {PROJECT_IDS.map((id) => (
        <Toggle key={id} pressed={session.simulation.project === id} onPressedChange={() => dispatch({ type: "select-project", project: id })}>
          {projects[id].label}
        </Toggle>
      ))}
    </div>
  );
}
