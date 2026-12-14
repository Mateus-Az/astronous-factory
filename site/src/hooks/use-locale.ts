import { createContext, useContext } from "react";
import type { LanguageCode } from "@/content/locales/index.ts";
import type { Locale } from "@/content/locales/types.ts";
import type { PageId } from "@/content/pages.ts";

export type Reading = { code: LanguageCode; locale: Locale; page: PageId };

export const LocaleContext = createContext<Reading | undefined>(undefined);

export function useReading(): Reading {
  const reading = useContext(LocaleContext);
  if (!reading) throw new Error("LocaleContext is empty; render the page through App");
  return reading;
}

export const useLocale = (): Locale => useReading().locale;
