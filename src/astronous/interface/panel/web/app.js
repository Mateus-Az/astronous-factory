// Puts the screens together: login, address, navigation, keyboard, theme and the live connection.

import { enter, follow, leave, read } from "./api.js";
import { h } from "./dom.js";
import { createNow } from "./now.js";
import { createCapacity, createCost, createQuality } from "./reports.js";
import { createRequests } from "./requests.js";

const SCREENS = [["now", "Now", createNow], ["requests", "Requests", createRequests], ["capacity", "Capacity", createCapacity], ["quality", "Quality", createQuality], ["cost", "Cost", createCost]];
const screen = document.getElementById("screen"), nav = document.getElementById("nav"), linkState = document.getElementById("link-state");
let live = { person: "", stages: [], person_stages: [], waiting: 0 }, current = null, connection = null, isRefreshing = false, isOwed = false;

const app = {
  person: () => live.person,
  stages: () => live.stages,
  isForPerson: (stage) => live.person_stages.includes(stage),
  refresh: () => refresh(),
  query: () => Object.fromEntries(new URLSearchParams(location.hash.split("?")[1] ?? "")),
  report: (error) => { if (error.status !== 401 && error.name !== "AbortError") setState(error.message, "is-lost"); },
};

function setState(text, kind = "") {
  if (linkState.textContent !== text) linkState.textContent = text;
  linkState.className = `link-state ${kind}`;
}

function drawNav() {
  nav.replaceChildren(...SCREENS.map(([name, label], place) => h("a", { href: `#/${name}`, "aria-current": current?.name === name && "page", "aria-keyshortcuts": place + 1 }, label,
    name === "now" && live.waiting > 0 && h("span", { class: "badge", "aria-label": `${live.waiting} waiting for you` }, live.waiting))));
  document.title = `${live.waiting ? `(${live.waiting}) ` : ""}${current?.label ?? "Panel"} | Astronous`;
}

function route() {
  const wanted = location.hash.slice(2).split("?")[0];
  const [name, label, create] = SCREENS.find(([item]) => item === wanted) ?? SCREENS[0];
  if (current?.name !== name) {
    const container = h("div", { class: `screen screen-${name}` });
    screen.replaceChildren(container);
    current = { name, label, refresh: create(container, app) };
    screen.scrollTop = 0;
  }
  drawNav();
  refresh();
}

// One refresh at a time; changes that arrive meanwhile are read once, together, right after it.
async function refresh() {
  if (isRefreshing) { isOwed = true; return; }
  isRefreshing = true;
  try { await current.refresh(); } catch (error) { app.report(error); }
  isRefreshing = false;
  if (isOwed) { isOwed = false; refresh(); }
}

function onLive(next, isNew) {
  live = next;
  setState(next.problem || "Live", next.problem ? "is-lost" : "is-live");
  if (!isNew) return;
  if (current) { drawNav(); refresh(); } else route();
}

function start() {
  connection?.abort();
  connection = new AbortController();
  document.body.classList.remove("is-locked");
  follow(onLive, app.report, connection.signal);
}

function lock(title = "Open a login link", text = "This page opens with a link that works once. Run this command on the computer of the factory and open what it prints.") {
  connection?.abort();
  current = null;
  document.body.classList.add("is-locked");
  document.title = "Astronous";
  screen.replaceChildren(h("div", { class: "locked" }, h("h1", {}, title), h("p", {}, text), h("pre", {}, "python -m astronous.interface.panel link")));
}

async function begin() {
  const token = location.hash.match(/^#enter=([\w-]+)$/)?.[1];
  if (!token) { start(); return; }
  history.replaceState(null, "", "/");
  try {
    await enter(token);
  } catch (error) {
    // A link that was opened twice must not close a page that is already logged in.
    const isInside = await read("/api/live").then(() => true, () => false);
    if (!isInside) { lock("This link does not open the panel", `${error.message}. Run this command for a new one.`); return; }
  }
  start();
}

const theme = document.getElementById("theme");
function setTheme(name) {
  document.documentElement.dataset.theme = name;
  theme.textContent = name === "dark" ? "Light theme" : "Dark theme";
}
setTheme(localStorage.getItem("astronous-panel-theme") ?? (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark"));
theme.addEventListener("click", () => {
  const name = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  localStorage.setItem("astronous-panel-theme", name);
  setTheme(name);
});

document.getElementById("leave").addEventListener("click", async () => { await leave(); lock("Logged out"); });
addEventListener("panel:locked", () => lock());
addEventListener("hashchange", () => { if (location.hash.startsWith("#enter=")) begin(); else if (current) route(); });

const keys = document.getElementById("keys");
const onRequests = (action) => { if (current?.name !== "requests") { location.hash = "#/requests"; setTimeout(() => current.refresh[action]?.(), 60); } else current.refresh[action](); };
addEventListener("keydown", (event) => {
  if (!current || event.ctrlKey || event.metaKey || event.altKey || keys.open) return;
  if (event.key === "Escape" && current.refresh.hasDetail?.()) { current.refresh.close(); return; }
  if (event.target.matches("input, textarea, select")) return;
  if (/^[1-5]$/.test(event.key)) location.hash = `#/${SCREENS[event.key - 1][0]}`;
  else if (event.key === "/") { event.preventDefault(); onRequests("focusSearch"); }
  else if (event.key === "?") keys.showModal();
  else if (event.key === "j" || event.key === "k") moveRow(event.key === "j" ? 1 : -1);
});

function moveRow(step) {
  if (current.refresh.move) { current.refresh.move(step); return; }
  const rows = [...screen.querySelectorAll("a.work, .question button:not(:disabled)")];
  if (rows.length) rows[Math.min(rows.length - 1, Math.max(0, rows.indexOf(document.activeElement) + step))].focus();
}

begin();
