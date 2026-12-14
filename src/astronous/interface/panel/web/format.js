// Numbers, times and names as people read them. Every function accepts what may be missing.

const whole = new Intl.NumberFormat("en");
const compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const moment = new Intl.DateTimeFormat("en-GB", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });

const isNumber = (value) => typeof value === "number" && Number.isFinite(value);
export const number = (value) => (isNumber(value) ? whole.format(value) : "-");
export const short = (value) => (isNumber(value) ? compact.format(value) : "-");
export const percent = (part, total) => (isNumber(part) && total > 0 ? `${Math.round((100 * part) / total)}%` : "-");

export const amount = (resource, value) => (/(^|\/)(memory|disk|storage)$/.test(resource) && isNumber(value) ? `${compact.format(value / 1e9)} GB` : short(value));

export function money(value, currency = "USD") {
  if (!isNumber(value)) return "-";
  try {
    return new Intl.NumberFormat("en", { style: "currency", currency }).format(value);
  } catch {
    return `${value.toFixed(2)} ${currency}`;
  }
}

export function duration(seconds) {
  if (!isNumber(seconds)) return "-";
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  if (total < 3600) return `${Math.floor(total / 60)}m`;
  if (total < 86400) return `${Math.floor(total / 3600)}h ${String(Math.floor((total % 3600) / 60)).padStart(2, "0")}m`;
  return `${Math.floor(total / 86400)}d ${Math.floor((total % 86400) / 3600)}h`;
}

export const at = (seconds) => (isNumber(seconds) && seconds > 0 ? moment.format(new Date(seconds * 1000)) : "-");
export const until = (seconds) => duration(seconds - Date.now() / 1000);
export const name = (text) => String(text ?? "").replaceAll("_", " ");
export const sentence = (text) => { const found = name(text); return found.charAt(0).toUpperCase() + found.slice(1); };
export const bytes = (value) => (isNumber(value) ? `${compact.format(value)}B` : "");
