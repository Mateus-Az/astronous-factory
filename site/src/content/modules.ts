/** The modules of `docs/MODULES.md`, grouped by the question each group answers. The texts are in the locales. */

export const MODULE_GROUPS = {
  next: ["engine", "state", "coordinator", "decomposer", "merge_train", "host", "signals", "cli"],
  knowledge: ["roles", "context_pack", "lessons", "rulebook", "messaging", "loop_guard", "output_digest"],
  place: ["worker", "workspaces", "adapters", "machines", "model_policy", "usage", "onboarding", "cleanup"],
  correctness: ["precheck", "collision", "mutation", "findings", "evaluation", "visual_check"],
  safety: ["guard", "sandbox", "secrets_gate", "metrics", "panel", "notices"],
} as const;

/** Listed in `docs/MODULES.md` but not on `main` yet. A test compares this list with the repository. */
export const PENDING_MODULES: readonly string[] = [];

export type ModuleGroup = keyof typeof MODULE_GROUPS;
export type ModuleName = (typeof MODULE_GROUPS)[ModuleGroup][number];
