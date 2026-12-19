/** The whole tree of one page in one language. The server draws it and the browser hydrates the very same one. */
import { StrictMode, type ReactNode } from "react";
import { ARCHITECTURE_TEXTS } from "@/content/locales/architecture/index.ts";
import { languageOf, type LanguageCode } from "@/content/locales/index.ts";
import type { PageId } from "@/content/pages.ts";
import { Site } from "@/site.tsx";

/** Each page is a file of its own, so a reader downloads only the page that was asked for. */
const CONTENT: Record<PageId, (code: LanguageCode) => Promise<ReactNode>> = {
  home: async () => {
    const { Home } = await import("@/pages/home.tsx");
    return <Home />;
  },
  architecture: async (code) => {
    const [{ Architecture }, text] = await Promise.all([import("@/pages/architecture.tsx"), ARCHITECTURE_TEXTS[code]()]);
    return <Architecture text={text} />;
  },
};

export async function treeOf(code: string, page: PageId): Promise<ReactNode> {
  const language = languageOf(code);
  const [locale, content] = await Promise.all([language.load(), CONTENT[page](language.code)]);
  return <StrictMode><Site reading={{ code: language.code, locale, page }}>{content}</Site></StrictMode>;
}
