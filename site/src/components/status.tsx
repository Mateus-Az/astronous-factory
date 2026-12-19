import { PendingMark } from "@/components/pending-mark.tsx";
import { SectionHead } from "@/components/section-title.tsx";
import { STATUS, type StatusKey } from "@/content/status.ts";
import { useLocale } from "@/hooks/use-locale.ts";

type StatusListProps = { title: string; items: readonly StatusKey[]; isWorking: boolean };

function StatusList({ title, items, isWorking }: StatusListProps) {
  const { status } = useLocale();
  return (
    <section>
      <h3 className="flex items-center gap-3 border-b border-line-strong pb-4 font-display text-2xl tracking-[-0.02em]">
        {isWorking ? <span aria-hidden className="size-2 rounded-full bg-passed" /> : <PendingMark className="text-mute" />}
        {title}
      </h3>
      <dl>
        {items.map((key) => (
          <div key={key} data-rise className="border-b border-line py-5">
            <dt className="text-[1.0625rem] font-medium">{status[key].title}</dt>
            <dd className="mt-1.5 max-w-[52ch] text-[0.9375rem] leading-relaxed text-fg-soft">{status[key].text}</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

/** What works today and what does not, from `content/status.ts`. */
export function Status() {
  const { statusSection } = useLocale();
  return (
    <div className="section-y container-page">
      <SectionHead lines={statusSection.title}>
        <p>{statusSection.lead} {statusSection.updated} <time dateTime={STATUS.updated}>{STATUS.updated}</time>.</p>
      </SectionHead>
      <div className="mt-12 grid gap-x-16 gap-y-12 md:mt-16 md:grid-cols-2">
        <StatusList title={statusSection.working} items={STATUS.working} isWorking />
        <StatusList title={statusSection.underConstruction} items={STATUS.underConstruction} isWorking={false} />
      </div>
    </div>
  );
}
