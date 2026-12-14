import { PendingMark } from "@/components/pending-mark.tsx";
import { FileLink, GitHubButton } from "@/components/repository-links.tsx";
import { DECISION_IDS, DECISION_SOURCES } from "@/content/decisions.ts";
import { filePath, fileUrl, type RepositoryFile } from "@/content/status.ts";
import { useArchitectureText } from "@/hooks/use-architecture-text.ts";
import { useLocale } from "@/hooks/use-locale.ts";

const HEAD = "label-caps text-mute";

/** Every design decision on one ruled line: what was chosen, what was refused, and why. */
export function Choices() {
  const { chosen, refused, why, items } = useArchitectureText().choices;
  return (
    <div>
      <p aria-hidden className="grid grid-cols-12 gap-x-10 pb-3 max-lg:hidden"><span className={`${HEAD} col-span-5 ps-10`}>{chosen}</span><span className={`${HEAD} col-span-3`}>{refused}</span><span className={`${HEAD} col-span-4`}>{why}</span></p>
      <ol className="border-t border-line-strong">
        {DECISION_IDS.map((id, index) => (
          <li key={id} data-rise className="grid gap-x-10 gap-y-4 border-b border-line py-6 lg:grid-cols-12 lg:py-7">
            <div className="flex gap-4 lg:col-span-5">
              <span className="w-6 shrink-0 pt-1.5 font-mono text-xs text-mute">{String(index + 1).padStart(2, "0")}</span>
              <div>
                <h3 className="font-display text-xl leading-snug tracking-[-0.02em] md:text-2xl">{items[id].chosen}</h3>
                <p className="mt-2 font-mono text-xs text-machine">{DECISION_SOURCES[id]}</p>
              </div>
            </div>
            <p className="text-[1.0625rem] leading-relaxed text-mute max-lg:ps-10 lg:col-span-3"><span className={`${HEAD} mb-1.5 block lg:hidden`}>{refused}</span>{items[id].refused}</p>
            <p className="text-[1.0625rem] leading-relaxed text-fg-soft max-lg:ps-10 lg:col-span-4"><span className={`${HEAD} mb-1.5 block lg:hidden`}>{why}</span>{items[id].why}</p>
          </li>
        ))}
      </ol>
    </div>
  );
}

const DOCUMENTS = ["architecture", "decisions", "configuration", "modules", "scale", "flow", "gettingStarted", "contributing"] as const satisfies readonly RepositoryFile[];

/** Where to read the rest, and what the documents themselves say is not built yet. */
export function Documents() {
  const text = useArchitectureText().docs;
  const { docs, common } = useLocale();
  const names: Record<(typeof DOCUMENTS)[number], string> = { ...docs, decisions: text.decisions, scale: text.scale, flow: text.flow };
  return (
    <div className="grid gap-x-16 gap-y-12 lg:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)]">
      <ul className="border-t border-line-strong">
        {DOCUMENTS.map((file) => (
          <li key={file} className="border-b border-line">
            <a href={fileUrl(file)} className="group flex items-baseline gap-4 py-5">
              <span className="flex flex-wrap items-baseline gap-x-6 gap-y-1">
                <span className="font-display text-xl tracking-[-0.02em] md:text-2xl">{names[file]}</span>
                <span className="font-mono text-xs break-all text-mute">{filePath(file)}</span>
              </span>
              <span aria-hidden className="ms-auto text-mute transition-transform duration-200 group-hover:-translate-y-0.5 group-hover:translate-x-0.5 group-hover:text-fg">↗</span>
            </a>
          </li>
        ))}
      </ul>
      <div>
        <h3 className="label-caps flex items-center gap-2.5 text-mute"><PendingMark />{text.notBuilt}</h3>
        <ul className="mt-4 border-t border-line">
          {text.limits.map((limit) => <li key={limit} className="border-b border-line py-4 text-[1.0625rem] leading-relaxed text-fg-soft">{limit}</li>)}
        </ul>
        <div className="mt-8 flex flex-wrap items-center gap-x-6 gap-y-4">
          <GitHubButton />
          <FileLink file="license" className="text-sm text-fg-soft">{common.license}</FileLink>
        </div>
      </div>
    </div>
  );
}
