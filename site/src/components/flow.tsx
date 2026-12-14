import { ProjectConfig } from "@/components/project-config.tsx";
import { Scenes } from "@/components/scenes.tsx";
import { SectionHead } from "@/components/section-title.tsx";
import { languageOf } from "@/content/locales/index.ts";
import { PUBLISHED } from "@/content/pages.ts";
import type { Factory } from "@/hooks/use-factory.ts";
import { useReading } from "@/hooks/use-locale.ts";
import { pathOf } from "@/seo/site.ts";

/** How a request travels: the stages one by one, as scenes, then the file that says which stages a project has. It also leads to the architecture page. */
export function Flow({ factory }: { factory: Factory }) {
  const { code, locale: { flow, meta } } = useReading();
  return (
    <>
      <div className="container-page pt-18 pb-10 md:pt-30 md:pb-14">
        <SectionHead lines={flow.title}>
          {flow.paragraphs.map((paragraph) => <p key={paragraph}>{paragraph}</p>)}
          {PUBLISHED.includes("architecture") && <p><a href={pathOf(languageOf(code), "architecture")} className="text-fg underline decoration-line-strong underline-offset-4 transition-colors duration-200 hover:decoration-current">{meta.architecture.sentence} <span aria-hidden>→</span></a></p>}
        </SectionHead>
      </div>
      <Scenes />
      <div data-tone="light" className="section-y container-page"><ProjectConfig factory={factory} /></div>
    </>
  );
}
