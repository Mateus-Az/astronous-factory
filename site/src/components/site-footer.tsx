import { useMemo } from "react";
import { Brand } from "@/components/brand.tsx";
import { SAMPLE_JOURNAL } from "@/components/journal.tsx";
import { MotionButton } from "@/components/motion-button.tsx";
import { Relief } from "@/components/relief.tsx";
import { DocumentLinks, FileLink, GitHubButton } from "@/components/repository-links.tsx";
import { Badge } from "@/components/ui/badge.tsx";
import { useLocale } from "@/hooks/use-locale.ts";
import type { JournalEntry } from "@/simulation/session.ts";

const PRODUCT_NAME = "Astronous";

/**
 * The page closes in the dark: a request that had no faults and then the decisions of this visit, drawn as a landscape under the
 * name of the product.
 */
export function SiteFooter({ entries }: { entries: readonly JournalEntry[] }) {
  const { footer, common } = useLocale();
  const decisions = useMemo(() => [...SAMPLE_JOURNAL, ...entries], [entries]);
  return (
    <footer data-tone="dark" className="surface-dark relative isolate flex min-h-[92svh] flex-col justify-between gap-24 overflow-hidden bg-bg pt-24 pb-8 md:pt-32">
      <div aria-hidden className="prism-line absolute inset-x-[12%] top-0" />
      <p aria-hidden className="pointer-events-none absolute inset-x-0 bottom-[30%] -z-20 bg-linear-to-b from-fg/16 to-fg/0 bg-clip-text text-center font-display text-[23vw] leading-none tracking-[-0.06em] text-transparent select-none">{PRODUCT_NAME}</p>
      <Relief entries={decisions} className="absolute inset-x-0 bottom-0 -z-10 h-[46%] w-full md:h-[66%] [mask-image:linear-gradient(to_bottom,transparent,black_24%)]" />
      <div aria-hidden className="pointer-events-none absolute inset-x-0 bottom-0 -z-10 h-40 bg-linear-to-t from-bg via-bg/85 to-transparent" />
      <div className="container-page">
        <p data-reveal className="max-w-[14ch] font-display text-display">{footer.title}</p>
        <p className="mt-6 max-w-[40ch] text-base leading-relaxed text-fg-soft md:text-lg">{footer.text}</p>
        <div className="mt-9 flex flex-wrap items-center gap-x-5 gap-y-4">
          <GitHubButton />
          <Badge className="h-8 px-3.5 text-[0.8125rem]">{common.openSource}</Badge>
          <FileLink file="license" className="text-sm text-fg-soft">{common.license}</FileLink>
        </div>
      </div>
      <div className="container-page">
        <div className="flex flex-wrap items-center justify-between gap-x-8 gap-y-4 border-t border-line pt-6 text-sm text-fg-soft">
          <Brand />
          <DocumentLinks />
          <div className="flex items-center">
            <MotionButton />
            <a href="#home" className="px-3 py-2 underline decoration-line-strong underline-offset-4 hover:text-fg">{common.backToTop}</a>
          </div>
        </div>
      </div>
    </footer>
  );
}
