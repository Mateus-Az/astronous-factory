import { LANGUAGES, languageOf } from "@/content/locales/index.ts";
import type { SectionId } from "@/content/sections.ts";
import { useReading } from "@/hooks/use-locale.ts";
import { pathOf } from "@/seo/site.ts";

export const MENU_PANEL = "absolute end-0 top-11 min-w-44 rounded-2xl bg-panel p-1.5 text-fg shadow-float ring-1 ring-line";
export const MENU_ITEM = "flex h-10 items-center gap-2.5 rounded-xl px-3 text-sm text-fg-soft hover:bg-wash hover:text-fg aria-[current]:text-fg";

/** Real links between the pages of each language. Works without JavaScript; with it, the link keeps the section being read. */
export function LanguagePicker({ section }: { section: SectionId | undefined }) {
  const { code, locale, page } = useReading();
  return (
    <details name="header-menu" className="relative">
      <summary aria-label={`${locale.common.languageLabel}: ${languageOf(code).name}`} className="flex h-9 list-none items-center gap-1.5 rounded-full px-2.5 text-xs uppercase transition-colors duration-200 hover:bg-wash [&::-webkit-details-marker]:hidden">
        {code.slice(0, 2)}
        <svg aria-hidden viewBox="0 0 10 10" className="size-2.5 fill-none stroke-current"><path d="M2 3.5l3 3 3-3" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
      </summary>
      <ul className={MENU_PANEL}>
        {LANGUAGES.map((language) => (
          <li key={language.code}>
            <a href={pathOf(language, page) + (section ? `#${section}` : "")} lang={language.code} hrefLang={language.code} aria-current={language.code === code ? "page" : undefined} className={MENU_ITEM}>{language.name}</a>
          </li>
        ))}
      </ul>
    </details>
  );
}
