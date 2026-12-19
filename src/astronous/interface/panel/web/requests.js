// Every request and the whole story of one. The list draws only the rows in sight, so ten thousand scroll like ten.

import { read } from "./api.js";
import { code, empty, h, show, table } from "./dom.js";
import * as format from "./format.js";
import { evidenceList, questionCard } from "./question.js";

const ROW = 52, CHUNK = 100, MARGIN = 8;

export function createRequests(container, app) {
  const search = h("input", { type: "search", id: "search", placeholder: "Search title or id", "aria-label": "Search requests", autocomplete: "off" });
  const project = h("select", { "aria-label": "Project" }), stage = h("select", { "aria-label": "Stage" });
  const total = h("p", { class: "muted", role: "status" }), space = h("div", { class: "list-space" });
  const list = h("div", { class: "list", role: "listbox", "aria-label": "Requests", tabindex: "0" }, space);
  const detail = h("aside", { class: "detail", "aria-label": "Request" });
  const split = h("div", { class: "split" }, h("div", { class: "list-side" }, h("div", { class: "filters" }, search, project, stage), total, list), detail);
  container.replaceChildren(h("h1", { class: "screen-title" }, "Requests"), split);

  const state = { count: 0, rows: new Map(), asked: new Set(), version: 0, chosen: -1, id: "", frame: 0 };
  const filters = () => ({ text: search.value.trim(), project: project.value, stage: stage.value });

  let typing = 0;
  search.addEventListener("input", () => { clearTimeout(typing); typing = setTimeout(restart, 150); });
  for (const select of [project, stage]) select.addEventListener("change", restart);
  list.addEventListener("scroll", () => { state.frame ||= requestAnimationFrame(() => { state.frame = 0; draw(); }); });
  list.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && state.rows.has(state.chosen)) open(state.rows.get(state.chosen).id);
    if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); move(event.key === "ArrowDown" ? 1 : -1); }
  });
  new ResizeObserver(draw).observe(list);

  function restart() { list.scrollTop = 0; state.chosen = -1; state.rows.clear(); return reload(); }

  async function reload() {
    state.version += 1;
    state.asked.clear();
    const first = Math.floor(list.scrollTop / ROW / CHUNK), last = Math.floor((list.scrollTop + list.clientHeight) / ROW / CHUNK);
    await Promise.all(Array.from({ length: last - first + 1 }, (_, place) => fetchChunk(first + place)));
  }

  async function fetchChunk(chunk) {
    if (state.asked.has(chunk)) return;
    state.asked.add(chunk);
    const version = state.version;
    let page;
    try { page = await read("/api/requests", { ...filters(), offset: chunk * CHUNK, limit: CHUNK }); }
    catch (error) { if (version === state.version) state.asked.delete(chunk); throw error; }
    if (version !== state.version) return;
    state.count = page.total;
    if (state.rows.size > 20 * CHUNK) state.rows.clear();
    page.items.forEach((item, place) => state.rows.set(page.offset + place, item));
    for (const place of state.rows.keys()) if (place >= page.total) state.rows.delete(place);
    fill(project, "All projects", page.projects.map((name) => [name, name]));
    fill(stage, "All stages", orderStages(page.stages).map((name) => [name, `${format.name(name)} (${format.number(page.stages[name])})`]));
    total.textContent = `${format.number(page.total)} ${page.total === 1 ? "request" : "requests"}, open and longest waiting first`;
    draw();
  }

  const orderStages = (counts) => [...app.stages().filter((name) => name in counts), ...Object.keys(counts).filter((name) => !app.stages().includes(name)).sort()];

  function fill(select, all, options) {
    const value = select.value || select.dataset.wanted || "";
    const known = options.some(([name]) => name === value) || !value ? options : [...options, [value, value]];
    select.replaceChildren(h("option", { value: "" }, all), ...known.map(([name, label]) => h("option", { value: name }, label)));
    select.value = value;
    delete select.dataset.wanted;
  }

  function draw() {
    const first = Math.max(0, Math.floor(list.scrollTop / ROW) - MARGIN), last = Math.min(state.count, Math.ceil((list.scrollTop + list.clientHeight) / ROW) + MARGIN);
    space.style.height = `${Math.max(1, state.count) * ROW}px`;
    const now = Date.now() / 1000, rows = [];
    for (let place = first; place < last; place += 1) {
      const item = state.rows.get(place);
      if (!item) fetchChunk(Math.floor(place / CHUNK)).catch(app.report);
      rows.push(drawRow(item, place, now));
    }
    space.replaceChildren(...(state.count ? rows : [empty("No request matches.")]));
  }

  function drawRow(item, place, now) {
    const row = h("div", { class: "row", role: "option", id: `row-${place}`, "aria-selected": String(Boolean(state.id) && item?.id === state.id), "aria-posinset": place + 1, "aria-setsize": state.count, style: { top: `${place * ROW}px` } });
    if (!item) return row;
    if (place === state.chosen) { row.classList.add("is-chosen"); list.setAttribute("aria-activedescendant", row.id); }
    row.append(h("span", { class: "row-title", dir: "auto" }, item.title || item.id), h("span", { class: `stage${app.isForPerson(item.stage) ? " is-person" : ""}` }, format.name(item.stage)),
      h("span", { class: "row-meta" }, code(item.id), ` ${item.project}`), h("span", { class: "row-time" }, format.duration(now - item.since)));
    row.addEventListener("click", () => { state.chosen = place; open(item.id); });
    return row;
  }

  function move(step) {
    if (!state.count) return;
    state.chosen = Math.min(state.count - 1, Math.max(0, state.chosen + step));
    const top = state.chosen * ROW;
    if (top < list.scrollTop) list.scrollTop = top;
    if (top + ROW > list.scrollTop + list.clientHeight) list.scrollTop = top + ROW - list.clientHeight;
    list.focus();
    draw();
  }

  const open = (id) => { location.hash = `#/requests?${new URLSearchParams({ ...app.query(), id })}`; };
  const close = () => { const { id: _, ...others } = app.query(); location.hash = `#/requests?${new URLSearchParams(others)}`; list.focus(); };

  let drawn = "";
  async function showDetail() {
    const id = state.id;
    split.classList.toggle("has-detail", Boolean(id));
    if (!id) { drawn = ""; detail.replaceChildren(empty("Choose a request to see its path and every decision about it.")); return; }
    const found = await read("/api/request", { id });
    const next = JSON.stringify(found);
    if (id !== state.id || next === drawn) return;
    if (drawn && detail.contains(document.activeElement) && document.activeElement.matches("textarea, .question *")) return;
    if (drawn && detail.dataset.id === id && detail.querySelector(".question.is-changed")) return;
    const top = drawn && detail.dataset.id === id ? detail.scrollTop : 0;
    drawn = next;
    detail.dataset.id = id;
    show(detail, drawDetail(found, app, close));
    detail.scrollTop = top;
  }

  async function refresh() {
    const query = app.query(), id = query.id ?? "";
    const isOther = id !== state.id;
    state.id = id;
    if (query.stage !== undefined && query.stage !== state.stage) { stage.dataset.wanted = query.stage; stage.replaceChildren(h("option", { value: query.stage }, query.stage)); stage.value = query.stage; }
    state.stage = query.stage;
    if (isOther) { drawn = ""; draw(); }
    await Promise.all([reload(), showDetail()]);
  }
  return Object.assign(refresh, { move, close, focusSearch: () => search.focus(), hasDetail: () => Boolean(state.id) });
}

function drawDetail(found, app, close) {
  const history = found.history ?? [], decisions = found.decisions ?? [];
  return [
    h("header", { class: "detail-head" }, h("button", { type: "button", class: "quiet", onclick: close, "data-key": "close" }, "Close"), h("h2", { dir: "auto" }, found.title || found.id),
      h("dl", { class: "facts" }, pair("Request", code(found.id)), pair("Project", found.project), pair("Stage", h("span", { class: `stage${app.isForPerson(found.stage) ? " is-person" : ""}` }, format.name(found.stage))), pair("Commit", code(found.commit || "none yet")), found.batch && pair("Batch", code(found.batch)), pair("Round", format.number(found.round)))),
    ...(found.questions ?? []).map((question) => questionCard(question, app.person(), app.refresh)),
    found.plan?.text && block("Asked for", h("p", { class: "prose", dir: "auto" }, found.plan.text), found.plan.done_when && h("p", { class: "prose", dir: "auto" }, h("b", {}, "Done when "), found.plan.done_when)),
    block("Path", path(found, history)),
    block(`Decisions (${format.number(found.decisions_total)})`, decisions.length ? h("ol", { class: "decisions" }, decisions.map(decision)) : empty("No decision is recorded yet.")),
    found.decisions_total > decisions.length && h("p", { class: "muted" }, `The newest ${decisions.length} are shown. "astronous why" prints all.`),
    found.jobs?.length > 0 && block("Work", table(["Job", "Machine", "Account", "Result", { label: "Time", number: true }], found.jobs.map((job) => [job.slot, code(job.machine), code(job.account || "-"), [job.status, job.cause !== "ok" && job.cause, job.reason].filter(Boolean).join(", "), format.duration((job.ended_at || Date.now() / 1000) - (job.started_at || job.created_at))]))),
    found.evidence?.length > 0 && block("Evidence", evidenceList(found.evidence)),
  ].filter(Boolean);
}

const pair = (term, value) => [h("dt", {}, term), h("dd", {}, value ?? "-")];
const block = (title, ...content) => h("section", { class: "detail-block" }, h("h3", {}, title), ...content);

function path(found, history) {
  const steps = history.map((move, place) => ({ ...move, stayed: move.at - (history[place - 1]?.at ?? move.at) }));
  return h("ol", { class: "path" }, steps.map((step, place) => h("li", {}, h("b", {}, format.name(step.source)), h("span", { class: "path-time" }, place ? format.duration(step.stayed) : ""), h("span", { class: "path-why", dir: "auto" }, `to ${format.name(step.to)}: ${step.reason}`))),
    h("li", { class: "is-current" }, h("b", {}, format.name(found.stage)), h("span", { class: "path-time" }, format.duration(Date.now() / 1000 - found.since)), h("span", { class: "path-why" }, "now")));
}

function decision(item) {
  return h("li", {}, h("time", {}, format.at(item.at)), h("div", {}, h("p", {}, h("b", {}, format.name(item.action)), item.rule && [" by rule ", code(item.rule)]), h("p", { class: "decision-why", dir: "auto" }, item.reason),
    item.facts?.length > 0 && h("p", { class: "decision-facts" }, item.facts.map((fact) => code(String(fact).replace(/^(request|batch)\/[^/]+\//, ""), fact))), item.outcome && h("p", { class: "muted", dir: "auto" }, item.outcome)));
}
