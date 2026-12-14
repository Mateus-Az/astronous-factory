// The first screen: what waits for a person, what is stuck and why, what runs.

import { read } from "./api.js";
import { code, empty, h, section, show } from "./dom.js";
import * as format from "./format.js";
import { markChanged, questionCard } from "./question.js";

export function createNow(container, app) {
  const head = h("div", { class: "now-head" }), questions = h("div", { class: "questions" }), rest = h("div", { class: "now-rest" });
  container.replaceChildren(head, h("div", { class: "now-body" }, questions, rest));
  const cards = new Map();

  return refresh;

  async function refresh() {
    const now = await read("/api/now");
    show(head, headline(now), track(now, app));
    syncQuestions(now);
    show(rest, stuckBlock(now), obstacleBlock(now), runningBlock(now), movesBlock(now));
  }

  // A card that is being answered is never redrawn under the person's hands.
  function syncQuestions(now) {
    const current = new Set(now.questions.map(identify));
    for (const [key, card] of cards) {
      if (current.has(key)) continue;
      if (card.classList.contains("is-changed")) {
        if (!card.isConnected) cards.delete(key);
      } else if (card.classList.contains("is-answered")) {
        cards.delete(key);
      } else if (card.contains(document.activeElement) || card.querySelector("textarea")?.value) {
        markChanged(card, refresh, "This question is closed: the work changed or someone answered it. Nothing was sent.");
      } else cards.delete(key);
    }
    for (const question of now.questions) {
      if (!cards.has(identify(question))) cards.set(identify(question), questionCard(question, app.person(), refresh));
    }
    const wanted = [h("h2", {}, "Waits for you"), ...cards.values(), !cards.size && empty("Nothing waits for a person. The factory continues by itself."),
      now.questions_total > now.questions.length && h("p", { class: "muted" }, `${format.number(now.questions_total - now.questions.length)} more after these.`)].filter(Boolean);
    const shown = [...questions.children].slice(1);
    if (!shown.length || shown.length !== wanted.length - 1 || wanted.slice(1).some((item, place) => item !== shown[place])) {
      if (questions.contains(document.activeElement)) appendMissing(wanted);
      else questions.replaceChildren(...wanted);
    }
  }

  function appendMissing(wanted) {
    for (const item of wanted.slice(1)) if (item.matches("article") && !item.isConnected) questions.append(item);
  }
}

const identify = (question) => `${question.id}\n${question.basis}`;

function headline(now) {
  const waiting = now.questions_total, agents = now.agents ?? {};
  const text = waiting ? `${format.number(waiting)} ${waiting === 1 ? "decision waits" : "decisions wait"} for you` : "Nothing waits for you";
  return h("div", { class: "headline" }, h("h1", { class: waiting ? "is-person" : "" }, text),
    h("p", {}, `${format.number(now.running_total)} moving, ${format.number(now.stuck_total)} stuck, ${format.number(agents.used)} of ${format.number(agents.limit)} agents at work`));
}

function track(now, app) {
  const stages = app.stages();
  const extra = Object.keys(now.stages).filter((stage) => !stages.includes(stage)).sort();
  return h("ol", { class: "track", "aria-label": "Requests in each stage" }, [...stages, ...extra].map((stage) => {
    const count = now.stages[stage] ?? 0;
    return h("li", { class: `${count ? "" : "is-empty"}${count && app.isForPerson(stage) ? " is-person" : ""}${extra.includes(stage) ? " is-extra" : ""}` },
      h("a", { href: `#/requests?stage=${encodeURIComponent(stage)}`, "data-key": `stage-${stage}` }, h("b", {}, format.number(count)), h("span", {}, format.name(stage))));
  }));
}

function row(item, now) {
  return h("li", {}, h("a", { class: "work", href: `#/requests?id=${encodeURIComponent(item.id)}`, "data-key": `work-${item.id}` },
    h("span", { class: "work-title", dir: "auto" }, item.title || item.id), h("span", { class: "work-time" }, format.duration(now.now - item.since)),
    h("span", { class: "work-why", dir: "auto" }, code(item.id), ` ${format.name(item.stage)}: `, item.why_kind === "entered" ? `since ${item.why || "it was accepted"}` : item.why || "no reason recorded")));
}

const list = (items, now) => h("ul", { class: "works" }, items.map((item) => row(item, now)));

const stuckBlock = (now) => now.stuck_total > 0 && section("Stuck", `${format.number(now.stuck_total)} longest first`, list(now.stuck.slice(0, 12), now));

const runningBlock = (now) => section("Moving", format.number(now.running_total), now.running.length ? list(now.running.slice(0, 12), now) : empty("No request is past the queue."));

const obstacleBlock = (now) => now.obstacles.length > 0 && section("Cannot take work", format.number(now.obstacles.length),
  h("ul", { class: "works" }, now.obstacles.slice(0, 12).map((item) => h("li", { class: "work" }, h("span", { class: "work-title" }, code(item.id)), h("span", { class: "work-time" }, item.until ? `back in ${format.until(item.until)}` : item.state),
    h("span", { class: "work-why", dir: "auto" }, `${item.kind}: ${item.reason || item.state}`)))));

const movesBlock = (now) => now.moves.length > 0 && section("Last moves", null,
  h("ul", { class: "moves" }, now.moves.slice(0, 8).map((event) => h("li", {}, h("time", {}, format.at(event.at)), code(String(event.subject).replace(/^request\//, "")), h("span", {}, "to ", format.name(String(event.action).slice(5)))))));

