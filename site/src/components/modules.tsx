import { Photo } from "@/components/photo.tsx";
import { FileLink } from "@/components/repository-links.tsx";
import { SectionHead, SectionTitle } from "@/components/section-title.tsx";
import { Badge } from "@/components/ui/badge.tsx";
import { MODULE_GROUPS, PENDING_MODULES, type ModuleGroup } from "@/content/modules.ts";
import { useLocale } from "@/hooks/use-locale.ts";

function ModuleTable() {
  const { moduleGroups, modules, statusSection } = useLocale();
  return (
    <div className="mt-12 border-t border-line-strong md:mt-16">
      {(Object.keys(MODULE_GROUPS) as ModuleGroup[]).map((group) => (
        <section key={group} data-rise className="grid gap-x-10 gap-y-7 border-b border-line py-9 md:py-11 lg:grid-cols-12">
          <h3 className="font-display text-2xl tracking-[-0.02em] md:text-[1.75rem] lg:col-span-3">{moduleGroups[group]}</h3>
          <dl className="grid gap-x-10 gap-y-7 sm:grid-cols-2 lg:col-span-9 xl:grid-cols-3">
            {MODULE_GROUPS[group].map((name) => (
              <div key={name}>
                <dt className="flex flex-wrap items-center gap-2.5 font-mono text-[0.8125rem] text-machine">
                  {name}
                  {PENDING_MODULES.includes(name) && <Badge className="font-display">{statusSection.underConstruction}</Badge>}
                </dt>
                <dd className="mt-1.5 text-[0.9375rem] leading-relaxed text-fg-soft">{modules[name]}</dd>
              </div>
            ))}
          </dl>
        </section>
      ))}
    </div>
  );
}

function Scale() {
  const { modulesSection } = useLocale();
  return (
    <div className="mt-24 md:mt-36">
      <SectionHead lines={modulesSection.scaleTitle}>{modulesSection.scaleLead}</SectionHead>
      <div className="surface-dark mt-10 overflow-hidden rounded-[1.75rem] md:mt-14"><Photo name="scale" sizes="(min-width: 87.5rem) 1260px, 92vw" /></div>
      <ol className="mt-10 grid gap-x-10 gap-y-9 sm:grid-cols-2 xl:grid-cols-4">
        {modulesSection.distribution.map(({ title, text }) => (
          <li key={title} data-rise className="border-t border-line-strong pt-5">
            <h3 className="font-display text-xl tracking-[-0.01em]">{title}</h3>
            <p className="mt-2.5 text-[0.9375rem] leading-relaxed text-fg-soft">{text}</p>
          </li>
        ))}
      </ol>
    </div>
  );
}

export function Modules() {
  const { modulesSection, docs } = useLocale();
  return (
    <div className="section-y container-page">
      <div className="flex flex-wrap items-end justify-between gap-x-10 gap-y-5">
        <SectionTitle lines={modulesSection.title} />
        <FileLink file="modules" className="pb-2 text-sm text-fg-soft">{docs.modules}</FileLink>
      </div>
      <ModuleTable />
      <Scale />
    </div>
  );
}
