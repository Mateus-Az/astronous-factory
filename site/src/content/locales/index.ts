/** The languages of the site. The first one is served at `/`; every other one at `/<path>/`. Each text file loads on its own. */
import type { PageId } from "../pages.ts";
import type { Locale } from "./types.ts";

type Language = { code: string; path: string; name: string; direction: "ltr" | "rtl"; slugs: Record<PageId, string>; load: () => Promise<Locale> };

export const LANGUAGES = [
  { code: "pt-BR", path: "", name: "Português", direction: "ltr", slugs: { home: "", architecture: "arquitetura" }, load: async () => (await import("./pt-br.ts")).ptBr },
  { code: "en", path: "en", name: "English", direction: "ltr", slugs: { home: "", architecture: "architecture" }, load: async () => (await import("./en.ts")).en },
  { code: "es", path: "es", name: "Español", direction: "ltr", slugs: { home: "", architecture: "arquitectura" }, load: async () => (await import("./es.ts")).es },
  { code: "zh-CN", path: "zh", name: "简体中文", direction: "ltr", slugs: { home: "", architecture: "architecture" }, load: async () => (await import("./zh.ts")).zh },
  { code: "hi", path: "hi", name: "हिन्दी", direction: "ltr", slugs: { home: "", architecture: "architecture" }, load: async () => (await import("./hi.ts")).hi },
  { code: "ar", path: "ar", name: "العربية", direction: "rtl", slugs: { home: "", architecture: "architecture" }, load: async () => (await import("./ar.ts")).ar },
] as const satisfies readonly Language[];

export type LanguageCode = (typeof LANGUAGES)[number]["code"];

export const languageOf = (code: string): (typeof LANGUAGES)[number] => LANGUAGES.find((language) => language.code === code) ?? LANGUAGES[0];
