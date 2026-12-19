/** The sections of the home page, in page order. Their names are in the locales. */
export const SECTIONS = ["home", "idea", "engine", "flow", "modules", "status", "start"] as const;

export type SectionId = (typeof SECTIONS)[number];
