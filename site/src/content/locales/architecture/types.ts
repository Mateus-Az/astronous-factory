/** Every text of the architecture page, kept apart from the home page so each one can be translated and loaded on its own. */
import type { ActionKind } from "../../../architecture/flow.ts";
import type { PartId, PhaseId } from "../../blueprint.ts";
import type { ChapterId } from "../../chapters.ts";
import type { DecisionId, TrustLayer } from "../../decisions.ts";
import type { RecoveryId } from "../../recoveries.ts";
import type { LifeStepId } from "../../request-life.ts";

type Titled = { title: string; text: string };

export type ArchitectureText = {
  skip: string;
  /** What a screen reader calls the trail of links back to the home page. */
  breadcrumb: string;
  title: readonly string[];
  lead: string;
  chapters: string;
  chapter: Record<ChapterId, { name: string; title: readonly string[]; lead: string }>;

  blueprint: {
    /** The whole drawing in words, for who cannot see it. */
    description: string;
    partsTitle: string;
    inCode: string;
    onePerFactory: string;
    onePerMachine: string;
    facts: string;
    actions: string;
    workerCalls: string;
    /** Shown under the drawing while nothing moves. */
    still: string;
    parts: Record<PartId, { name: string; does: string; never: string }>;
    /** One sentence per phase of the trip a request makes over the drawing. */
    journey: Record<PhaseId, string>;
  };

  decision: {
    stage: string;
    subjects: Record<"request" | "batch", string>;
    facts: string;
    factsHint: string;
    rules: string;
    rulesHint: string;
    /** How to read the marks on a condition. */
    rulesKey: string;
    always: string;
    states: Record<"won" | "waits" | "skipped" | "unread", string>;
    action: string;
    because: string;
    kinds: Record<ActionKind, string>;
    record: string;
    recordHint: string;
    newCommit: string;
    newCommitHint: string;
    shuffle: string;
    shuffled: string;
    reset: string;
    needsJavaScript: string;
  };

  life: {
    /** Written on the frame around the stages of a batch. */
    batchFrame: string;
    steps: Record<LifeStepId, Titled>;
  };

  /** Four steps per fault, in the order of `content/recoveries.ts`. */
  faults: Record<RecoveryId, { name: string; steps: readonly [string, string, string, string] }>;

  scale: {
    agents: string;
    machines: string;
    example: (agentsPerMachine: string) => string;
    leases: string;
    perAgent: string;
    limits: string;
    /** The numbers come from the code, already written in the reader's digits. */
    mechanisms: (limits: Record<"subjects" | "woken" | "group", string>) => readonly Titled[];
    notMeasured: string;
    measurements: string;
    needsJavaScript: string;
  };

  trust: {
    can: string;
    never: string;
    layers: Record<TrustLayer, { name: string; can: string; never: string }>;
  };

  choices: {
    chosen: string;
    refused: string;
    why: string;
    items: Record<DecisionId, { chosen: string; refused: string; why: string }>;
  };

  docs: {
    decisions: string;
    scale: string;
    flow: string;
    notBuilt: string;
    limits: readonly string[];
  };
};
