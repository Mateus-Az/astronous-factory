/** The texts of the architecture page in each language of the site. */
import type { LanguageCode } from "../index.ts";
import type { ArchitectureText } from "./types.ts";

export const ARCHITECTURE_TEXTS: Record<LanguageCode, () => Promise<ArchitectureText>> = {
  "pt-BR": async () => (await import("./pt-br.ts")).ptBr,
  en: async () => (await import("./en.ts")).en,
  es: async () => (await import("./es.ts")).es,
  "zh-CN": async () => (await import("./zh.ts")).zhCn,
  hi: async () => (await import("./hi.ts")).hi,
  ar: async () => (await import("./ar.ts")).ar,
};
