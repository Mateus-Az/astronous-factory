import type { ReactNode } from "react";
import { Blueprint } from "@/components/architecture/blueprint.tsx";
import { Choices, Documents } from "@/components/architecture/choices.tsx";
import { DecisionBench } from "@/components/architecture/decision-bench.tsx";
import { Recovery } from "@/components/architecture/recovery.tsx";
import { RequestLife } from "@/components/architecture/request-life.tsx";
import { ScaleField } from "@/components/architecture/scale-field.tsx";
import { TrustLayers } from "@/components/architecture/trust-layers.tsx";
import { SectionHead } from "@/components/section-title.tsx";
import { SiteFooter } from "@/components/site-footer.tsx";
import { SiteHeader } from "@/components/site-header.tsx";
import { CHAPTERS, type ChapterId } from "@/content/chapters.ts";
import type { ArchitectureText } from "@/content/locales/architecture/types.ts";
import { languageOf } from "@/content/locales/index.ts";
import { ArchitectureTextContext, useArchitectureText } from "@/hooks/use-architecture-text.ts";
import { useReading } from "@/hooks/use-locale.ts";
import { cn } from "@/lib/utils";
import { pathOf } from "@/seo/site.ts";
import type { JournalEntry } from "@/simulation/session.ts";

/** This page has no simulation of its own, so the footer draws only its sample request. */
const NO_DECISIONS: readonly JournalEntry[] = [];

const numberOf = (chapter: ChapterId): string => String(CHAPTERS.indexOf(chapter) + 1).padStart(2, "0");

/** A lens bringing three rays to one point, drawn as on a workshop sheet: the picture of what the engine does with facts. */
function LensStudy() {
  return (
    <svg aria-hidden viewBox="0 0 520 420" className="pointer-events-none absolute end-[5vw] top-32 w-[36vw] max-w-[540px] fill-none max-lg:hidden">
      <path d="M0 210H520" strokeDasharray="2 6" className="stroke-fg/25" />
      <path d="M200 40Q270 210 200 380Q130 210 200 40Z" className="fill-cyan/8 stroke-fg/45" />
      <path d="M0 210H520" className="stroke-fg/35" />
      <path d="M0 110H177H223L430 210L520 253.5" className="stroke-cyan" />
      <path d="M0 310H177H223L430 210L520 166.5" className="stroke-orange" />
      <path d="M424 210h12M430 204v12" className="stroke-fg/60" />
      <path d="M200 398H430M200 393v10M430 393v10" className="stroke-fg/35" />
      <text x="315" y="414" textAnchor="middle" className="fill-mute font-mono text-[11px]">f</text>
      <path d="M200 22v10M166 30h68" className="stroke-fg/35" />
    </svg>
  );
}

function ChapterIndex() {
  const { chapters, chapter } = useArchitectureText();
  return (
    <nav aria-label={chapters} className="mt-14 md:mt-20">
      <ol className="grid gap-x-10 border-t border-line-strong sm:grid-cols-2 lg:grid-cols-4">
        {CHAPTERS.map((id) => (
          <li key={id}>
            <a href={`#${id}`} className="group flex items-baseline gap-4 border-b border-line py-5 transition-colors duration-200 hover:border-fg">
              <span className="font-mono text-xs text-mute">{numberOf(id)}</span>
              <span className="text-lg">{chapter[id].name}</span>
              <span aria-hidden className="ms-auto text-mute transition-transform duration-200 group-hover:translate-y-0.5">↓</span>
            </a>
          </li>
        ))}
      </ol>
    </nav>
  );
}

/** The top of the page: where the reader is, what the page is, and its chapters. */
function Opening() {
  const { breadcrumb, title, lead } = useArchitectureText();
  const { code, locale } = useReading();
  const { home, architecture } = locale.meta;
  return (
    <section id="home" aria-label={architecture.name} className="container-page relative pt-32 pb-10 md:pt-44 md:pb-14">
      <LensStudy />
      <nav aria-label={breadcrumb} className="animate-rise">
        <ol className="label-caps flex items-center gap-2.5 text-mute">
          <li><a href={pathOf(languageOf(code))} className="underline-offset-4 hover:text-fg hover:underline">{home.name}</a></li>
          <li aria-hidden>/</li>
          <li aria-current="page" className="text-fg">{architecture.name}</li>
        </ol>
      </nav>
      <h1 className="mt-8 animate-rise font-display text-[clamp(2.75rem,7vw,7rem)] leading-[0.96] tracking-[-0.045em] [animation-delay:80ms]">
        {title.map((line) => <span key={line} className="block">{line} </span>)}
      </h1>
      <p className="lead-text mt-8 animate-rise [animation-delay:160ms] md:mt-10">{lead}</p>
      <ChapterIndex />
    </section>
  );
}

function Chapter({ id, band = false, children }: { id: ChapterId; band?: boolean; children: ReactNode }) {
  const { name, title, lead } = useArchitectureText().chapter[id];
  return (
    <section id={id} aria-label={name} className={cn(band && "bg-band")}>
      <div className="section-y container-page">
        <p className="label-caps mb-6 flex items-center gap-3 text-mute"><span className="text-fg">{numberOf(id)}</span><span aria-hidden className="h-px w-10 bg-line-strong" />{name}</p>
        <SectionHead lines={title}>{lead}</SectionHead>
        <div className="mt-12 md:mt-16">{children}</div>
      </div>
    </section>
  );
}

/** The architecture of the factory as one drawing the reader travels, chapter by chapter. */
export function Architecture({ text }: { text: ArchitectureText }) {
  return (
    <ArchitectureTextContext value={text}>
      <a href="#blueprint" className="sr-only focus:not-sr-only focus:fixed focus:top-20 focus:left-4 focus:z-50 focus:rounded-full focus:bg-fg focus:px-5 focus:py-3 focus:text-sm focus:text-bg">{text.skip}</a>
      <SiteHeader />
      <main data-tone="light">
        <Opening />
        <Chapter id="blueprint"><Blueprint /></Chapter>
        <Chapter id="decision" band><DecisionBench /></Chapter>
        <Chapter id="life"><RequestLife /></Chapter>
        <Chapter id="faults" band><Recovery /></Chapter>
        <Chapter id="scale"><ScaleField /></Chapter>
        <Chapter id="trust" band><TrustLayers /></Chapter>
        <Chapter id="choices"><Choices /></Chapter>
        <Chapter id="docs" band><Documents /></Chapter>
      </main>
      <SiteFooter entries={NO_DECISIONS} />
    </ArchitectureTextContext>
  );
}
