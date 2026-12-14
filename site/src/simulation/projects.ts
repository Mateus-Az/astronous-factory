/** Example project configurations. The simulation and the file shown on the page both come from this object. */
import type { Stage } from "./stages.ts";

export type Limits = { returns: number; attempts: number };

export type Project = {
  name: string;
  flow: readonly Stage[];
  machine: string;
  evidence: readonly string[];
  limits: Limits;
};

// LIMIT: the final astronous.yaml format is not settled; replace this object when it is.
export const PROJECTS = {
  website: {
    name: "web-shop",
    flow: ["build", "gate", "batch", "tests", "evidence", "approval"],
    machine: "standard",
    evidence: ["phone-screen", "desktop-screen"],
    limits: { returns: 2, attempts: 8 },
  },
  library: {
    name: "date-library",
    flow: ["build", "gate", "review", "batch", "tests", "approval"],
    machine: "standard",
    evidence: [],
    limits: { returns: 2, attempts: 8 },
  },
  game: {
    name: "puzzle-game",
    flow: ["build", "gate", "review", "batch", "tests", "evidence", "approval"],
    machine: "gpu",
    evidence: ["default-scene", "all-options-on"],
    limits: { returns: 2, attempts: 8 },
  },
} as const satisfies Record<string, Project>;

export type ProjectId = keyof typeof PROJECTS;
export const PROJECT_IDS = Object.keys(PROJECTS) as ProjectId[];
export const projectOf = (id: ProjectId): Project => PROJECTS[id];

/** The full path of a request: the configured flow between the two fixed ends. */
export const pathOf = (project: Project): Stage[] => ["queue", ...project.flow, "main"];

export type YamlLine = { key: string; value: string; note?: string };
export type YamlNotes = { flow: string; approval: string };

/** The configuration file, line by line. Keys and values are code; only the comments come from the reader's language. */
export function toYaml(project: Project, notes: YamlNotes): YamlLine[] {
  const evidence = project.evidence.length
    ? [{ key: "evidence:", value: "" }, ...project.evidence.map((value) => ({ key: "  -", value }))]
    : [{ key: "evidence:", value: "[]" }];
  return [
    { key: "project:", value: project.name },
    { key: "flow:", value: "", note: notes.flow },
    ...project.flow.map((stage) => ({ key: "  -", value: stage, note: stage === "approval" ? notes.approval : undefined })),
    { key: "machine:", value: project.machine },
    ...evidence,
    { key: "limits:", value: "" },
    { key: "  returns:", value: String(project.limits.returns) },
    { key: "  attempts:", value: String(project.limits.attempts) },
  ];
}
