import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

/** The merger must know the custom sizes of the theme, or it takes them for colours and drops them next to one. */
const merge = extendTailwindMerge({ extend: { classGroups: { "font-size": [{ text: ["display", "title"] }] } } });

export const cn = (...inputs: ClassValue[]): string => merge(clsx(inputs));
