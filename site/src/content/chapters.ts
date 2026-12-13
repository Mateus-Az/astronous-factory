/** The chapters of the architecture page, in page order. Their names and texts are in the locales. */
export const CHAPTERS = ["blueprint", "decision", "life", "faults", "scale", "trust", "choices", "docs"] as const;

export type ChapterId = (typeof CHAPTERS)[number];
