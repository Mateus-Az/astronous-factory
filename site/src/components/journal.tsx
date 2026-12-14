/** The decision journal: facts, rule and action of everything that happened on the page. */
import { useLocale } from "@/hooks/use-locale.ts";
import { describeEntry } from "@/content/describe.ts";
import { cn } from "@/lib/utils";
import type { Tone } from "@/simulation/engine.ts";
import { sampleJournal, type JournalEntry } from "@/simulation/session.ts";

export const SAMPLE_JOURNAL = sampleJournal("game");

const TONE_COLOR: Record<Tone | "page", string> = {
  machine: "text-machine",
  person: "text-person",
  failed: "text-failed",
  passed: "text-passed",
  page: "text-fg-soft",
};

function Entry({ entry }: { entry: JournalEntry }) {
  const { where, facts, action } = describeEntry(useLocale(), entry);
  const { number, rule } = entry;
  const tone = entry.kind === "page" ? "page" : entry.tone;
  return (
    <li className="grid grid-cols-[2.25rem_1fr] py-2">
      <span aria-hidden className="text-mute tabular-nums">{String(number).padStart(3, "0")}</span>
      <div className="min-w-0 break-words">
        <p className="text-mute"><span className="text-fg">{where}</span> {facts}</p>
        <p className="text-fg-soft"><span className={TONE_COLOR[tone]}>{rule}</span> {action}</p>
      </div>
    </li>
  );
}

const Entries = ({ entries }: { entries: readonly JournalEntry[] }) => <ol>{entries.map((entry) => <Entry key={entry.number} entry={entry} />)}</ol>;

export function Journal({ entries, className }: { entries: readonly JournalEntry[]; className?: string }) {
  const { journal } = useLocale();
  return (
    <div className={cn("flex flex-col", className)}>
      <h3 className="px-4 pt-5 pb-2 text-sm font-medium sm:px-6">{journal.title}</h3>
      {/* The reversed column keeps the newest entry in view without a scroll script. */}
      <div role="region" aria-label={journal.title} tabIndex={0} className="flex min-h-0 flex-1 flex-col-reverse overflow-y-auto px-4 pb-5 text-xs leading-[1.6] -outline-offset-2 [scrollbar-color:var(--color-mute)_transparent] [scrollbar-width:thin] sm:px-6">
        <div className="mb-auto">
          <p className="text-mute">{journal.sample}</p>
          <Entries entries={SAMPLE_JOURNAL} />
          {entries.length > 0 && <p className="mt-3 border-t border-line pt-4 text-mute">{journal.visit}</p>}
          <Entries entries={entries} />
        </div>
      </div>
    </div>
  );
}
