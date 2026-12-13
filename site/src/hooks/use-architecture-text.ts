import { createContext, useContext } from "react";
import type { ArchitectureText } from "@/content/locales/architecture/types.ts";

export const ArchitectureTextContext = createContext<ArchitectureText | undefined>(undefined);

export function useArchitectureText(): ArchitectureText {
  const text = useContext(ArchitectureTextContext);
  if (!text) throw new Error("ArchitectureTextContext is empty; render the chapter inside the architecture page");
  return text;
}
