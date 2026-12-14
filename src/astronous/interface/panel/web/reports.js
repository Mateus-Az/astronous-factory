// Capacity, quality and cost. A report the coordinator does not offer is named as missing, never shown as zero.

import { read } from "./api.js";
import { code, empty, h, meter, section, show, table } from "./dom.js";
import * as format from "./format.js";

const REPORT_EVERY_MS = 30000;
const numeric = (label) => ({ label, number: true });
const missing = (what) => empty(`This coordinator does not report ${what} yet.`);
const title = (text, note) => h("div", { class: "headline" }, h("h1", {}, text), note && h("p", {}, note));

export function createCapacity(container) {
  return async () => {
    const found = await read("/api/capacity"), quota = new Map();
    for (const item of found.quota?.accounts ?? []) quota.set(item.account, [...(quota.get(item.account) ?? []), item]);
    const pools = found.pools.filter((pool) => pool.name !== "factory").sort((one, other) => share(other) - share(one) || one.name.localeCompare(other.name));
    show(container, title("Capacity", `${format.number(found.agents.used)} of ${format.number(found.agents.limit)} agents at work`),
      h("div", { class: "columns" },
        section("Machines", null, found.machines.length ? table(["Machine", "State", "Why", "Free now"], found.machines.map((item) => [code(item.id), item.state, item.reason || "takes work", Object.entries(item.free ?? {}).map(([name, value]) => `${name} ${format.amount(name, value)}`).join(", ") || "-"])) : empty("No machine is configured.")),
        section("Accounts", found.quota ? null : "No forecast: this coordinator reports only the used share", found.accounts.length ? table(["Account", "State", numeric("Used"), "Forecast"], found.accounts.map((item) => [code(item.id), item.reason ? `${item.state}: ${item.reason}` : item.state, item.used_percent == null ? "not read" : `${Math.round(item.used_percent)}%`, forecast(item, quota.get(item.id))])) : empty("No account is configured."))),
      section("Limits", "fullest first", h("ul", { class: "pools" }, pools.slice(0, 200).map((pool) => h("li", {}, code(pool.name), meter(pool.used, pool.limit), h("span", { class: "number" }, `${format.amount(pool.name, pool.used)} of ${format.amount(pool.name, pool.limit)}`), h("small", {}, pool.reason || ""))))));
  };
}

const share = (pool) => (pool.limit > 0 ? pool.used / pool.limit : pool.used ? 1 : 0);

function forecast(account, windows) {
  if (account.paused_until) return `back in ${format.until(account.paused_until)}`;
  if (!windows?.length) return "-";
  return windows.map((item) => h("span", { class: "line" }, `${item.window}: `, item.ceiling_at ? `full in ${format.until(item.ceiling_at)}` : format.name(item.status), item.resets_at ? `, renews in ${format.until(item.resets_at)}` : ""));
}

// These reports read history, so they are asked for at most twice a minute however fast the factory moves.
function slowly(path, draw) {
  let last = 0;
  return async () => {
    if (Date.now() - last < REPORT_EVERY_MS) return;
    last = Date.now();
    try { draw(await read(path)); } catch (error) { last = 0; throw error; }
  };
}

export function createQuality(container) {
  return slowly("/api/quality", ({ report, activity }) => show(container, title("Quality", `checks in the last ${format.number(activity.decisions)} decisions, since ${format.at(activity.since)}`),
    section("Checks", null, activity.checks.length ? table(["Check", numeric("Passed"), numeric("Sent back"), numeric("Passed share"), ""], activity.checks.map((item) => [format.sentence(item.id), format.number(item.passed), format.number(item.failed), format.percent(item.passed, item.passed + item.failed), meter(item.passed, item.passed + item.failed + 1e-9)])) : empty("No check ended in this window.")),
    h("div", { class: "columns" },
      section("Reviewers", "how often a finding was confirmed", report?.reviewers?.length ? table(["Reviewer", numeric("Verdicts"), numeric("Findings"), numeric("Confirmed")], report.reviewers.map((item) => [item.id, format.number(item.verdicts), format.number(item.findings), format.percent(item.confirmed, item.findings)])) : missing("reviewers")),
      section("Mutation", "broken lines the tests noticed", report?.mutation?.length ? table(["Project", numeric("Broken"), numeric("Noticed"), "Last run"], report.mutation.map((item) => [item.project, format.number(item.total), format.percent(item.noticed, item.total), format.at(item.at)])) : missing("mutation runs"))),
    section("Evaluation", "fixed cases with a known answer", report?.evaluation?.length ? table(["Suite", "Configuration", numeric("Passed"), numeric("Cases"), "Last run"], report.evaluation.map((item) => [item.suite, code(item.configuration), format.percent(item.passed, item.total), format.number(item.total), format.at(item.at)])) : missing("evaluations"))));
}

export function createCost(container) {
  return slowly("/api/cost", ({ report, activity }) => show(container, costReport(report),
    section("Agents started", `in the last ${format.number(activity.decisions)} decisions`, activity.started.length ? table(["Role", numeric("Started")], activity.started.map((item) => [format.sentence(item.id.replace(":", ", ")), format.number(item.count)])) : empty("No agent started in this window."))));
}

function costReport(report) {
  if (report?.source === "database") return tokenReport(report);
  return [
    title("Cost", report ? `${format.money(report.total, report.currency)} since ${format.at(report.since)}${report.is_partial ? ", some usage has no price" : ""}` : "no price is known yet"),
    report ? h("div", { class: "columns" }, ["projects", "accounts", "models"].map((group) => section(format.sentence(group), null, report[group]?.length ? table([format.sentence(group).slice(0, -1), numeric("Cost"), numeric("Tokens"), ""], report[group].map((item) => [code(item.id), format.money(item.cost, report.currency), format.short(item.tokens), meter(item.cost, report.total)])) : missing(group)))) : missing("cost"),
  ];
}

const tokens = (value) => (value == null ? "no reading" : format.short(value));

// Without a usage summary no price is known, so this shows tokens only.
function tokenReport(report) {
  const lost = report.without_delivery, requests = report.requests;
  return [
    title("Cost", `${tokens(report.tokens)}${report.tokens == null ? "" : " tokens"} since ${format.at(report.since)}, no price is known; ${format.number(report.jobs_without_reading)} of ${format.number(report.jobs)} agent jobs have no reading`),
    h("div", { class: "columns" }, ["providers", "accounts", "models", "roles"].map((group) => section(format.sentence(group), null, table([format.sentence(group).slice(0, -1), numeric("Tokens"), numeric("From cache"), ""], report[group].map((item) => [code(item.id), tokens(item.tokens), tokens(item.cache_read), meter(item.tokens ?? 0, report.tokens)]))))),
    section("Without a delivery", "failed jobs and cancelled requests", h("p", {}, lost.share == null ? "no reading" : `${tokens(lost.tokens)} tokens, ${format.percent(lost.tokens, report.tokens)} of all; ${format.number(lost.failed_jobs)} failed jobs, ${format.number(lost.cancelled_requests)} cancelled requests`)),
    section("Rounds per request", requests.count ? `${requests.mean_rounds} on average over ${format.number(requests.count)}` : null, requests.items.length ? table(["Request", numeric("Rounds"), numeric("Tokens")], requests.items.map((item) => [code(item.id), format.number(item.rounds), tokens(item.tokens)])) : empty("No request had an agent yet.")),
  ];
}
