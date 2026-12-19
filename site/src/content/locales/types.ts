/** Every text of the page. A language is one file that fills this type, so a missing key fails `npm run check`. */
import type { ModuleGroup, ModuleName } from "../modules.ts";
import type { MediaName } from "../media.ts";
import type { PageId } from "../pages.ts";
import type { SectionId } from "../sections.ts";
import type { StartStep } from "../start.ts";
import type { StatusKey } from "../status.ts";
import type { FaultId } from "../../simulation/faults.ts";
import type { ProjectId } from "../../simulation/projects.ts";
import type { FactName, FactWord, RuleId } from "../../simulation/rules.ts";
import type { Actor, Stage } from "../../simulation/stages.ts";

export type Titled = { title: string; text: string };

/** What the page itself writes in the journal. `subject` is already in this language. */
export type PageRule = { fact: (subject: string) => string; action: string };

export type Locale = {
  /** How sentences end and join, so the code never glues text with Latin punctuation. */
  punctuation: { fullStop: string; space: string; colon: string; comma: string };
  /** For `Intl`, with the digits the page uses everywhere. */
  numbers: string;

  /** `name` is the short name in links; `sentence` is what the share image draws. */
  meta: Record<PageId, { name: string; title: string; description: string; sentence: string }>;
  /** The page a wrong address shows. */
  notFound: { title: string; text: string; home: string };
  sections: Record<SectionId, string>;
  stages: Record<Stage, { name: string; summary: string }>;
  actors: Record<Actor, string>;
  rules: Record<RuleId, string>;
  pageRules: Record<"P1" | "P2" | "P4" | "P5", PageRule> & { P3: { fact: (fault: string, isOn: boolean) => string; action: string } };
  facts: Record<FactName, string>;
  words: Record<FactWord, string>;
  faults: Record<FaultId, string>;
  projects: Record<ProjectId, { label: string; reason: string }>;
  moduleGroups: Record<ModuleGroup, string>;
  modules: Record<ModuleName, string>;
  status: Record<StatusKey, Titled>;
  images: Record<MediaName, string>;

  common: {
    skipToSimulation: string;
    sectionsLabel: string;
    languageLabel: string;
    sendRequest: string;
    viewOnGitHub: string;
    openSource: string;
    license: string;
    backToTop: string;
    pauseMotion: string;
    playMotion: string;
    beingMeasured: string;
  };
  hero: { eyebrow: string; title: string; lead: string };
  principle: { stages: string; modules: string; designTarget: string; loadTest: string };
  flow: { title: readonly string[]; paragraphs: readonly string[]; ruler: string; showRules: string; panelRules: string };
  engine: { title: readonly string[]; lead: string };
  simulation: {
    label: string;
    factory: string;
    badge: string;
    waiting: string;
    pause: string;
    sendAnother: string;
    resume: string;
    nextStep: string;
    reset: string;
    needsJavaScript: string;
    arrived: string;
    ruleApplies: (rule: string) => string;
    goesTo: (stage: string) => string;
    stays: string;
    gaveUp: string;
    breakSomething: string;
    faultHint: string;
    noticedAt: (fault: string, stages: string) => string;
    keepBroken: string;
    path: string;
    detours: string;
    progress: Record<"pending" | "running" | "done" | "waiting", string>;
    known: string;
    stageRules: string;
    firstMatch: string;
    appliesNow: string;
    checkpoint: string;
    checkpointWaiting: string;
    checkpointIdle: string;
    approve: string;
    reject: string;
    sendBack: string;
    wholeTable: (rules: number) => string;
  };
  journal: { title: string; sample: string; visit: string; page: string };
  project: { title: readonly string[]; lead: string; kind: string; example: string; reference: string; flow: string; alwaysPerson: string };
  modulesSection: { title: readonly string[]; scaleTitle: readonly string[]; scaleLead: string; distribution: readonly Titled[] };
  statusSection: { title: readonly string[]; lead: string; updated: string; working: string; underConstruction: string };
  idea: { title: readonly string[]; lead: string; does: string; never: string; roles: Record<Actor, { title: string; does: string; never: string }> };
  start: { title: readonly string[]; lead: string; steps: Record<StartStep, Titled>; note: string };
  /** Names of the repository's own documents, for links. */
  docs: Record<"title" | "gettingStarted" | "architecture" | "configuration" | "modules" | "contributing", string>;
  footer: { title: string; text: string };
};
