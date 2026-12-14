// Builds elements. Text from agents only ever becomes a text node, never markup.

export function h(tag, properties = {}, ...children) {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(properties)) {
    if (value === undefined || value === null || value === false) continue;
    if (name.startsWith("on")) element.addEventListener(name.slice(2), value);
    else if (name === "style") for (const [key, part] of Object.entries(value)) element.style.setProperty(key, part);
    else element.setAttribute(name, value === true ? "" : String(value));
  }
  element.append(...children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false).map(asNode));
  return element;
}

function asNode(child) {
  return child instanceof Node ? child : document.createTextNode(String(child));
}

// Replaces the content and puts the focus back on the element that stands for the same thing.
export function show(container, ...children) {
  const key = container.contains(document.activeElement) ? document.activeElement.dataset.key : null;
  container.replaceChildren(...children.flat(Infinity).filter(Boolean));
  if (key) container.querySelector(`[data-key="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
}

export const code = (text, title) => h("code", { title, dir: "auto" }, text ?? "-");

export const section = (title, note, ...content) =>
  h("section", { class: "block" }, h("div", { class: "block-head" }, h("h2", {}, title), note && h("p", {}, note)), content);

export const empty = (...text) => h("p", { class: "empty" }, ...text);

export function table(heads, rows) {
  return h("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": heads[0].label ?? heads[0] }, h("table", {},
    h("thead", {}, h("tr", {}, heads.map((head) => h("th", { scope: "col", class: head.number && "number" }, head.label ?? head)))),
    h("tbody", {}, rows.map((cells) => h("tr", {}, cells.map((cell, place) => h(place ? "td" : "th", { scope: place ? null : "row", class: heads[place].number && "number" }, cell ?? "-")))))));
}

export function meter(used, limit) {
  const share = limit > 0 ? Math.min(1, Math.max(0, used / limit)) : 0;
  return h("span", { class: `meter${share >= 1 ? " is-full" : ""}`, "aria-hidden": "true" }, h("i", { style: { "--share": share } }));
}
