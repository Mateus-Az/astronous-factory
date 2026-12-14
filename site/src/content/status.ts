/**
 * The only file to edit when the state of the factory changes. Move a key from one list to the other; its text is in the locales.
 * `null` shows on the page as "being measured".
 */

export type StatusKey = "core" | "libraries" | "newParts" | "endToEnd" | "scale";

export const STATUS = {
  updated: "2026-12-13",
  repository: "https://github.com/Mateus-Az/astronous-factory",
  simulatedAgentsMeasured: null as number | null,
  working: ["core", "libraries", "endToEnd"] satisfies StatusKey[],
  underConstruction: ["newParts", "scale"] satisfies StatusKey[],
};

/** The files of the repository the page sends a reader to. */
const REPOSITORY_FILES = {
  gettingStarted: "docs/GETTING_STARTED.md",
  architecture: "docs/ARCHITECTURE.md",
  configuration: "docs/CONFIGURATION.md",
  modules: "docs/MODULES.md",
  contributing: "AGENTS.md",
  license: "LICENSE",
  decisions: "docs/DECISIONS.md",
  scale: "docs/SCALE.md",
  flow: "src/astronous/engine/flows/default.yaml",
} as const;

export type RepositoryFile = keyof typeof REPOSITORY_FILES;

export const filePath = (file: RepositoryFile): string => REPOSITORY_FILES[file];
export const fileUrl = (file: RepositoryFile): string => `${STATUS.repository}/blob/main/${filePath(file)}`;
export const REPOSITORY_PATHS: readonly string[] = Object.values(REPOSITORY_FILES);
