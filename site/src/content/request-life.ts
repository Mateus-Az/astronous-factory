/**
 * The life of a request and of the batch that carries it, as the stage graph of the packaged flow: where each stage is drawn, which
 * rule takes a subject from one to the next, and the steps the page walks through. The texts are in the locales.
 */

type Point = readonly [x: number, y: number];

/** Stage names as the flow file writes them, with the centre of each on the sheet. */
export const LIFE_NODES = {
  queue: [70, 70], build: [190, 70], gate: [310, 70], review: [430, 70], batch: [550, 70],
  rework: [250, 150], escalated: [410, 150], cancelled: [540, 150],
  assemble: [70, 310], tests: [190, 310], evidence: [310, 310], approval: [430, 310], merge: [550, 310],
  isolate: [190, 390], closed: [310, 390], main: [550, 390],
} as const satisfies Record<string, Point>;

export type LifeNode = keyof typeof LIFE_NODES;

/** The stages that wait for a person, and the ones where a subject ends. */
export const PERSON_NODES: readonly LifeNode[] = ["approval", "escalated"];
export const ENDED_NODES: readonly LifeNode[] = ["main", "cancelled", "closed"];

/** A line of the graph, named after the rule that moves a subject along it, and where its name is written. */
export const LIFE_EDGES = {
  submit: { d: "M70 24V55", label: undefined },
  R6: { d: "M116 70H144", label: [130, 62] },
  R7: { d: "M236 70H264", label: [250, 62] },
  R15: { d: "M356 70H384", label: [370, 62] },
  R20: { d: "M476 70H504", label: [490, 62] },
  R13: { d: "M310 85V150H296", label: [325, 124] },
  R21: { d: "M204 150H70V85", label: [130, 142] },
  R19: { d: "M430 85V135", label: [445, 114] },
  R24: { d: "M456 150H494", label: [475, 142] },
  W1: { d: "M596 70H614V214H70V295", label: [600, 150] },
  B4: { d: "M116 310H144", label: [130, 302] },
  B7: { d: "M236 310H264", label: [250, 302] },
  B10: { d: "M356 310H384", label: [370, 302] },
  B16: { d: "M476 310H504", label: [490, 302] },
  B2: { d: "M550 325V375", label: [565, 354] },
  B8: { d: "M190 325V375", label: [205, 354] },
  B13: { d: "M236 390H264", label: [250, 382] },
  /** The culprits of a broken batch go back to rework; the rule that names them is B13. */
  returned: { d: "M356 390H370V186H250V165", label: undefined },
} as const satisfies Record<string, { d: string; label: Point | undefined }>;

export type LifeEdge = keyof typeof LIFE_EDGES;

type Step = { id: string; stages: readonly LifeNode[]; rules: readonly LifeEdge[]; also?: { edges: readonly LifeEdge[]; nodes: readonly LifeNode[] } };

/** The straight path first, then the three ways out of it. `rules[n]` takes the subject from `stages[n]` to `stages[n + 1]`. */
export const LIFE_STEPS = [
  { id: "submit", stages: ["queue"], rules: [], also: { edges: ["submit"], nodes: [] } },
  { id: "R6", stages: ["queue", "build"], rules: ["R6"] },
  { id: "R7", stages: ["build", "gate"], rules: ["R7"] },
  { id: "R15", stages: ["gate", "review"], rules: ["R15"] },
  { id: "R20", stages: ["review", "batch"], rules: ["R20"] },
  { id: "W1", stages: ["batch", "assemble"], rules: ["W1"] },
  { id: "B4", stages: ["assemble", "tests", "evidence", "approval"], rules: ["B4", "B7", "B10"] },
  { id: "B16", stages: ["approval", "merge"], rules: ["B16"] },
  { id: "B2", stages: ["merge", "main"], rules: ["B2"] },
  { id: "R13", stages: ["gate", "rework", "queue"], rules: ["R13", "R21"] },
  { id: "B8", stages: ["tests", "isolate", "closed"], rules: ["B8", "B13"], also: { edges: ["returned"], nodes: ["rework"] } },
  { id: "R19", stages: ["review", "escalated", "cancelled"], rules: ["R19", "R24"] },
] as const satisfies readonly Step[];

export type LifeStepId = (typeof LIFE_STEPS)[number]["id"];

export const litBy = (step: Step): { nodes: ReadonlySet<LifeNode>; edges: ReadonlySet<LifeEdge> } =>
  ({ nodes: new Set([...step.stages, ...(step.also?.nodes ?? [])]), edges: new Set([...step.rules, ...(step.also?.edges ?? [])]) });
