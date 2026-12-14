/** Turns the data of a decision into sentences of one language. Decides nothing. */
import type { Locale } from "@/content/locales/types.ts";
import { limitOf } from "@/simulation/engine.ts";
import { projectOf, type Project } from "@/simulation/projects.ts";
import { conditionsOf, RULES, type FactValue, type Rule } from "@/simulation/rules.ts";
import type { JournalEntry, PageDecision } from "@/simulation/session.ts";
import type { Stage } from "@/simulation/stages.ts";

export const toSentences = ({ punctuation: { fullStop, space } }: Locale, parts: string[]): string => parts.map((part) => part + fullStop).join(space);

export const describeValue = (locale: Locale, value: FactValue): string => (typeof value === "number" ? String(value) : locale.words[value]);

export const describeConditions = (locale: Locale, rule: Rule, { limits }: Project): string =>
  conditionsOf(rule)
    .map(([name, condition]) => typeof condition === "object"
      ? `${locale.facts[name]} ${condition[0]} ${limitOf(condition[1], limits)}`
      : locale.facts[name] + locale.punctuation.colon + describeValue(locale, condition))
    .join(locale.punctuation.comma);

export const describeMove = ({ simulation, stages }: Locale, from: Stage, to: Stage): string => (from === to ? simulation.stays : simulation.goesTo(stages[to].name));

type Description = { where: string; facts: string; action: string };

function describePage(locale: Locale, decision: PageDecision): Description {
  const { pageRules, sections, projects, faults, journal } = locale;
  const where = journal.page;
  switch (decision.rule) {
    case "P1": return { where, facts: pageRules.P1.fact(sections[decision.section]), action: toSentences(locale, [pageRules.P1.action]) };
    case "P2": return { where, facts: pageRules.P2.fact(projects[decision.project].label), action: toSentences(locale, [pageRules.P2.action]) };
    case "P3": return { where, facts: pageRules.P3.fact(faults[decision.fault], decision.isOn), action: toSentences(locale, [pageRules.P3.action]) };
    default: return { where, facts: pageRules[decision.rule].fact(""), action: toSentences(locale, [pageRules[decision.rule].action]) };
  }
}

export function describeEntry(locale: Locale, entry: JournalEntry): Description {
  if (entry.kind === "page") return describePage(locale, entry);
  const rule = RULES.find(({ id }) => id === entry.rule);
  return {
    where: locale.stages[entry.stage].name,
    facts: rule ? describeConditions(locale, rule, projectOf(entry.project)) : "",
    action: toSentences(locale, [locale.rules[entry.rule], describeMove(locale, entry.stage, entry.to)]),
  };
}
