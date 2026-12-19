import type { MouseEvent } from "react";
import { Brand } from "@/components/brand.tsx";
import { GitHubMark } from "@/components/github-mark.tsx";
import { LanguagePicker, MENU_ITEM, MENU_PANEL } from "@/components/language-picker.tsx";
import { Button } from "@/components/ui/button.tsx";
import { languageOf } from "@/content/locales/index.ts";
import { PUBLISHED } from "@/content/pages.ts";
import { SECTIONS, type SectionId } from "@/content/sections.ts";
import { STATUS } from "@/content/status.ts";
import { useElementAtLine } from "@/hooks/use-element-at-line.ts";
import { useReading } from "@/hooks/use-locale.ts";
import { cn } from "@/lib/utils";
import { pathOf } from "@/seo/site.ts";

const LINKED = SECTIONS.filter((id) => id !== "home");
const REPOSITORY_NAME = "GitHub";
const BAR_LINK = "flex h-9 items-center rounded-full px-3.5 text-sm text-fg-soft transition-colors duration-300 hover:text-fg aria-[current]:bg-wash aria-[current]:text-fg";

/** The middle of the header: what is behind it there decides its tone. */
const headerLine = (): number => 40;
const closeMenu = (event: MouseEvent<HTMLElement>) => event.currentTarget.closest("details")?.removeAttribute("open");

type Link = { key: string; href: string; name: string; current?: "true" | "page" };

/** The sections of the home page, then the other pages. From another page a section is an address of the home page. */
function useLinks(active: SectionId | undefined): { home: string; links: Link[] } {
  const { code, locale, page } = useReading();
  const language = languageOf(code);
  const home = page === "home" ? "" : pathOf(language);
  const sections = LINKED.map((id): Link => ({ key: id, href: `${home}#${id}`, name: locale.sections[id], current: id === active ? "true" : undefined }));
  const pages = PUBLISHED.filter((id) => id !== "home").map((id): Link => ({ key: id, href: pathOf(language, id), name: locale.meta[id].name, current: id === page ? "page" : undefined }));
  return { home, links: [...sections, ...pages] };
}

/** The same links in a menu, for screens too narrow to show them in the bar. */
function LinkMenu({ links }: { links: readonly Link[] }) {
  const { common } = useReading().locale;
  return (
    <details name="header-menu" className="relative xl:hidden">
      <summary aria-label={common.sectionsLabel} className="flex size-9 list-none items-center justify-center rounded-full transition-colors duration-200 hover:bg-wash [&::-webkit-details-marker]:hidden">
        <svg aria-hidden viewBox="0 0 16 16" className="size-4 fill-none stroke-current"><path d="M2 5.5h12M2 10.5h12" strokeWidth="1.5" strokeLinecap="round" /></svg>
      </summary>
      <ul className={MENU_PANEL}>
        {links.map(({ key, href, name, current }) => <li key={key}><a href={href} aria-current={current} onClick={closeMenu} className={MENU_ITEM}>{name}</a></li>)}
        <li className="mt-1.5 border-t border-line pt-1.5"><a href={STATUS.repository} className={MENU_ITEM}><GitHubMark className="size-4" />{REPOSITORY_NAME}</a></li>
      </ul>
    </details>
  );
}

/**
 * A floating bar: the mark, the sections, the pages, the repository, the language and the way into the simulation. It takes the
 * tone of what is behind it: light over the film and the photographs, dark over the page.
 */
export function SiteHeader({ active }: { active?: SectionId }) {
  const { common } = useReading().locale;
  const { home, links } = useLinks(active);
  const isOverDark = useElementAtLine("[data-tone]", headerLine)?.getAttribute("data-tone") === "dark";
  return (
    <header className="fixed inset-x-0 top-0 z-40 px-3 pt-3 md:px-6">
      <div className={cn("mx-auto flex h-14 max-w-[1240px] items-center justify-between gap-2 rounded-full bg-panel/75 ps-5 pe-2 text-fg shadow-float ring-1 ring-line backdrop-blur-xl transition-[background-color,color,box-shadow] duration-500", isOverDark && "surface-dark")}>
        <a href={home || "#home"} className="rounded-full"><Brand /></a>
        <nav aria-label={common.sectionsLabel} className="max-xl:hidden">
          <ol className="flex gap-0.5">
            {links.map(({ key, href, name, current }) => <li key={key}><a href={href} aria-current={current} className={BAR_LINK}>{name}</a></li>)}
          </ol>
        </nav>
        <div className="flex items-center gap-0.5">
          <a href={STATUS.repository} className="flex h-9 items-center gap-2 rounded-full px-2.5 text-sm text-fg-soft transition-colors duration-300 hover:text-fg max-sm:hidden"><GitHubMark />{REPOSITORY_NAME}</a>
          <LanguagePicker section={active} />
          <LinkMenu links={links} />
          <Button asChild size="sm" className="ms-1"><a href={`${home}#simulation`}>{common.sendRequest}</a></Button>
        </div>
      </div>
    </header>
  );
}
