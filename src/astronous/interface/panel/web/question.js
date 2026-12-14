// One question to a person. It keeps the commit it was shown with, so an answer can never be about another one.

import { post, readFile } from "./api.js";
import { code, h } from "./dom.js";
import * as format from "./format.js";

const isCommit = (basis) => /^[0-9a-f]{40,64}$/.test(basis ?? "");

export function questionCard(question, person, onAnswered) {
  const note = h("textarea", { rows: 2, maxlength: 4000, "aria-label": "Note" , placeholder: "Add a note; a rejected change goes back to its builder with it" });
  const message = h("p", { class: "message", role: "status" });
  const buttons = h("div", { class: "answers" });
  const card = h("article", { class: "question", "data-question": question.id },
    h("header", {}, h("h3", {}, format.sentence(question.purpose || "Question")), h("p", {}, "asked ", format.at(question.asked_at))),
    h("p", { class: "question-text", dir: "auto" }, question.text),
    isCommit(question.basis) && h("dl", { class: "facts" }, h("dt", {}, "Exact commit"), h("dd", {}, code(question.basis)), h("dt", {}, "Subject"), h("dd", {}, code(question.subject))),
    evidenceList(question.evidence ?? []),
    question.options?.length ? note : null, buttons, message);

  const say = (text, kind = "") => { message.textContent = text; message.className = `message ${kind}`; };
  const setBusy = (isBusy) => buttons.querySelectorAll("button, input").forEach((item) => { item.disabled = isBusy; });

  async function send(answer) {
    setBusy(true);
    say("Sending");
    try {
      await post("/api/answer", { question: question.id, answer, basis: question.basis ?? "", note: note.value });
      card.classList.add("is-answered");
      say(`Recorded: ${person} answered ${format.name(answer)}.`);
      onAnswered();
    } catch (error) {
      explain(error);
    }
  }

  function explain(error) {
    if (error.status === 409) {
      markChanged(card, onAnswered, `Not recorded: ${error.message}. Nothing was approved; the current question appears here when it is ready.`);
      return;
    }
    setBusy(false);
    const isOpen = error.status === 0 || error.status === 502;
    say(isOpen ? "No reply came, so it is not known whether the answer arrived. Sending it again is safe." : [error.message, error.fix].filter(Boolean).join(". "), "is-refused");
  }

  buttons.append(...(question.options?.length ? question.options.map((option, place) => optionButton(option, place === 0, question.basis, send)) : [freeAnswer(send)]));
  return card;
}

// The explanation stays until the person closes it, even when the next question is already there.
export function markChanged(card, onClose, text) {
  card.classList.add("is-changed");
  card.querySelectorAll("button, textarea, input").forEach((item) => { item.disabled = true; });
  const message = card.querySelector(".message");
  message.textContent = text;
  message.className = "message is-refused";
  card.append(h("button", { type: "button", class: "dismiss", onclick: () => { card.remove(); onClose(); } }, "Close"));
}

// An answer cannot be taken back, so the first press only arms the button and names the commit.
function optionButton(option, isFirst, basis, send) {
  const label = format.sentence(option), about = isCommit(basis) ? ` ${basis.slice(0, 8)}` : "";
  const button = h("button", { type: "button", class: isFirst ? "primary" : "" }, label);
  let timer = 0;
  const disarm = () => { clearTimeout(timer); timer = 0; button.textContent = label; button.classList.remove("is-armed"); };
  button.addEventListener("click", () => {
    if (timer) { disarm(); send(option); return; }
    button.textContent = `Confirm: ${format.name(option)}${about}`;
    button.classList.add("is-armed");
    timer = setTimeout(disarm, 6000);
  });
  return button;
}

function freeAnswer(send) {
  const input = h("input", { type: "text", "aria-label": "Your answer", required: true, maxlength: 1000 });
  return h("form", { class: "free", onsubmit: (event) => { event.preventDefault(); if (input.value.trim()) send(input.value.trim()); } }, input, h("button", { type: "submit", class: "primary" }, "Send answer"));
}

export function evidenceList(items) {
  if (!items.length) return h("p", { class: "muted" }, "No evidence is attached to this question.");
  return h("ul", { class: "evidence", "aria-label": "Evidence" }, items.map((item) => {
    const holder = h("div", { class: "evidence-view" });
    const open = h("button", { type: "button", class: "evidence-open", onclick: () => toggle(item, holder, open), "aria-expanded": "false" }, h("span", { dir: "auto" }, item.name), h("small", {}, [item.variant, format.bytes(item.size)].filter(Boolean).join(", ")), code(String(item.sha256 ?? "").slice(0, 12), item.sha256));
    if (/\.(png|jpe?g|webp|gif)$/i.test(item.name ?? "")) whenSeen(holder, () => load(item, holder));
    return h("li", {}, holder, open);
  }));
}

function whenSeen(element, action) {
  const observer = new IntersectionObserver((entries) => {
    if (!entries.some((entry) => entry.isIntersecting)) return;
    observer.disconnect();
    action();
  });
  observer.observe(element);
}

// The first look is small; pressing the name gives the file the whole width.
async function toggle(item, holder, button) {
  const isWide = holder.parentElement.classList.toggle("is-wide");
  button.setAttribute("aria-expanded", String(isWide));
  await load(item, holder);
}

async function load(item, holder) {
  if (holder.dataset.loaded) return;
  holder.dataset.loaded = "yes";
  try {
    const file = await readFile(item.sha256);
    if (file.type.startsWith("image/")) {
      const address = URL.createObjectURL(file);
      const release = () => URL.revokeObjectURL(address);
      holder.replaceChildren(h("img", { src: address, alt: `${item.name} ${item.variant ?? ""}`, onload: release, onerror: release }));
    } else if (file.type.startsWith("text/")) {
      holder.replaceChildren(h("pre", { tabindex: "0" }, (await file.slice(0, 20000).text())));
    } else holder.replaceChildren(h("p", { class: "muted" }, "This file has no preview."));
  } catch (error) {
    delete holder.dataset.loaded;
    holder.replaceChildren(h("p", { class: "muted" }, error.status === 404 ? "The coordinator does not serve this file. Its hash is below." : error.message));
  }
}
