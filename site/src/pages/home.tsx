import { Engine } from "@/components/engine.tsx";
import { Flow } from "@/components/flow.tsx";
import { Hero } from "@/components/hero.tsx";
import { Idea } from "@/components/idea.tsx";
import { Modules } from "@/components/modules.tsx";
import { SiteFooter } from "@/components/site-footer.tsx";
import { SiteHeader } from "@/components/site-header.tsx";
import { Start } from "@/components/start.tsx";
import { Status } from "@/components/status.tsx";
import { SECTIONS, type SectionId } from "@/content/sections.ts";
import { useElementAtLine } from "@/hooks/use-element-at-line.ts";
import { useFactory } from "@/hooks/use-factory.ts";
import { useLocale } from "@/hooks/use-locale.ts";

/** A section becomes the one being read when its top passes this line of the screen. */
const readingLine = (): number => innerHeight * 0.4;
const isSection = (id: string | undefined): id is SectionId => SECTIONS.some((section) => section === id);

/**
 * The film stays in place while the light page rises over it with rounded corners: the dark opening ends in a clean cut. On a
 * screen too short to hold the opening, the film scrolls away like any other part.
 */
export function Home() {
  const { sections, common } = useLocale();
  const crossing = useElementAtLine("main section", readingLine)?.id;
  const visibleSection = isSection(crossing) ? crossing : undefined;
  const factory = useFactory(visibleSection);
  return (
    <>
      <a href="#simulation" className="sr-only focus:not-sr-only focus:fixed focus:top-20 focus:left-4 focus:z-50 focus:rounded-full focus:bg-fg focus:px-5 focus:py-3 focus:text-sm focus:text-bg">{common.skipToSimulation}</a>
      <SiteHeader active={visibleSection ?? "home"} />
      <main>
        <div className="tall:h-[200svh]">
          <section id="home" data-tone="dark" aria-label={sections.home} className="surface-dark top-0 tall:sticky"><Hero onSend={factory.send} /></section>
        </div>
        <div data-tone="light" className="relative z-10 -mt-8 rounded-t-[2rem] bg-bg tall:-mt-[100svh]">
          <div aria-hidden className="prism-line absolute inset-x-[12%] top-0" />
          <section id="idea" aria-label={sections.idea}><Idea /></section>
          <section id="engine" aria-label={sections.engine} className="bg-band"><Engine factory={factory} /></section>
          <section id="flow" aria-label={sections.flow}><Flow factory={factory} /></section>
          <section id="modules" aria-label={sections.modules} className="bg-band"><Modules /></section>
          <section id="status" aria-label={sections.status}><Status /></section>
          <section id="start" aria-label={sections.start} className="bg-band"><Start /></section>
        </div>
      </main>
      <SiteFooter entries={factory.session.journal} />
    </>
  );
}
