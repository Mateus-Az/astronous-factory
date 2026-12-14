import { DocumentLinks, FileLink, GitHubButton } from "@/components/repository-links.tsx";
import { SectionHead } from "@/components/section-title.tsx";
import { START_STEPS } from "@/content/start.ts";
import { useLocale } from "@/hooks/use-locale.ts";

/** How to begin today, with the commands of the repository's README. */
export function Start() {
  const { start, common, docs } = useLocale();
  return (
    <div className="section-y container-page">
      <SectionHead lines={start.title}>{start.lead}</SectionHead>
      <ol className="mt-12 border-t border-line-strong md:mt-16">
        {START_STEPS.map(({ id, command }, index) => (
          <li key={id} data-rise className="grid items-baseline gap-x-10 gap-y-3 border-b border-line py-6 lg:grid-cols-12">
            <span aria-hidden className="font-mono text-sm text-mute tabular-nums lg:col-span-1">{String(index + 1).padStart(2, "0")}</span>
            <div className="lg:col-span-4">
              <h3 className="font-display text-2xl tracking-[-0.02em]">{start.steps[id].title}</h3>
              <p className="mt-1.5 text-[0.9375rem] leading-relaxed text-fg-soft">{start.steps[id].text}</p>
            </div>
            <code dir="ltr" className="block overflow-x-auto rounded-xl bg-panel px-4 py-3 font-mono text-[0.8125rem] whitespace-nowrap ring-1 ring-line lg:col-span-7">{command}</code>
          </li>
        ))}
      </ol>
      <p className="mt-6 max-w-[68ch] text-[0.9375rem] leading-relaxed text-fg-soft">{start.note} <FileLink file="gettingStarted" className="text-fg">{docs.gettingStarted}</FileLink></p>
      <div className="mt-12 flex flex-wrap items-center gap-x-8 gap-y-5">
        <GitHubButton />
        <FileLink file="license" className="text-sm text-fg-soft">{common.license}</FileLink>
        <DocumentLinks className="text-sm text-fg-soft" />
      </div>
    </div>
  );
}
