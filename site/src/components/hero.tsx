import { LoopVideo } from "@/components/loop-video.tsx";
import { MotionButton } from "@/components/motion-button.tsx";
import { GitHubButton } from "@/components/repository-links.tsx";
import { Button } from "@/components/ui/button.tsx";
import { useLocale } from "@/hooks/use-locale.ts";

/**
 * The film keeps its line of light at exactly half its height and its left side empty. The two rows share that middle line, so the
 * line always runs between the title and the paragraph, whatever film is in `src/media/`.
 */
export function Hero({ onSend }: { onSend: () => void }) {
  const { hero, common } = useLocale();
  return (
    <div className="relative isolate grid min-h-[max(100svh,40rem)] grid-rows-[1fr_1fr] overflow-hidden bg-bg px-5 md:px-[6vw]">
      <div className="absolute inset-0 -z-10">
        <LoopVideo name="hero" sizes="(min-width: 48rem) 100vw, 220vw" isFirstScreen frameClassName="size-full" className="aspect-auto size-full object-[34%_50%] md:object-center rtl:-scale-x-100" />
        <div className="absolute inset-0 bg-linear-to-b from-bg/55 via-bg/35 to-bg/85 md:hidden" />
        <div className="absolute inset-0 bg-linear-to-r from-bg/85 via-bg/25 via-45% to-transparent max-md:hidden rtl:bg-linear-to-l" />
      </div>
      <div className="animate-rise self-end pt-28 pb-7 md:max-w-[38vw] md:pb-9">
        <p className="inline-flex h-8 items-center gap-2.5 rounded-full bg-panel/55 px-3.5 text-[0.8125rem] text-fg-soft ring-1 ring-line backdrop-blur-md">
          <span aria-hidden className="size-1.5 rounded-full bg-cyan" />{hero.eyebrow}
        </p>
        <h1 className="mt-5 font-display text-display text-fg">{hero.title}</h1>
      </div>
      <div className="animate-rise pt-7 pb-24 [animation-delay:160ms] md:max-w-[36vw] md:pt-9">
        <p className="max-w-[46ch] text-base leading-relaxed text-fg-soft md:text-lg">{hero.lead}</p>
        <div className="mt-8 flex flex-wrap items-center gap-3">
          <Button asChild size="lg"><a href="#simulation" onClick={onSend}>{common.sendRequest}</a></Button>
          <GitHubButton variant="secondary" />
          <MotionButton className="text-fg-soft" />
        </div>
      </div>
    </div>
  );
}
