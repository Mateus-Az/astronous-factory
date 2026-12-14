import { STATUS } from "./status.ts";

/** The quick start of the repository's README, one command per step. The texts are in the locales. */
export const START_STEPS = [
  { id: "clone", command: `git clone ${STATUS.repository}.git` },
  { id: "install", command: "python3 -m pip install -e ." },
  { id: "init", command: "astronous init" },
  { id: "validate", command: "astronous validate" },
  { id: "simulate", command: "astronous simulate my-project" },
] as const;

export type StartStep = (typeof START_STEPS)[number]["id"];
