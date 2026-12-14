// The only way to the server: the session key, refusals as errors, and the loop that notices changes.

const KEY = "astronous-panel-key";
const LONG_WAIT_S = 20;

export class Refusal extends Error {
  constructor(status, { code = "refused", message = "The panel did not answer as expected", fix = "" } = {}) {
    super(message);
    Object.assign(this, { status, code, fix });
  }
}

async function send(path, options = {}) {
  let response;
  try {
    response = await fetch(path, { ...options, headers: { "X-Panel-Key": localStorage.getItem(KEY) ?? "", ...options.headers } });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new Refusal(0, { code: "offline", message: "The panel is not running", fix: "Start it again; this page reconnects by itself" });
  }
  if (response.ok) return response;
  const body = await response.json().catch(() => ({}));
  if (response.status === 401 && body.error?.code === "no_session") dispatchEvent(new Event("panel:locked"));
  throw new Refusal(response.status, body.error);
}

const withQuery = (path, query) => `${path}?${new URLSearchParams(Object.entries(query).filter(([, value]) => value !== "" && value != null))}`;

export const read = async (path, query = {}, signal) => (await send(withQuery(path, query), { signal })).json();
export const readFile = async (sha256) => (await send(withQuery("/api/evidence", { sha256 }))).blob();
export const post = async (path, body) =>
  (await send(path, { method: "POST", body: JSON.stringify(body), headers: { "Content-Type": "application/json" } })).json();

export async function enter(token) {
  localStorage.setItem(KEY, (await post("/api/enter", { token })).key);
}

export async function leave() {
  await post("/api/leave", {}).catch(() => {});
  localStorage.removeItem(KEY);
}

// Calls `onChange` for every new picture, also after the panel or the coordinator was restarted.
export async function follow(onChange, onTrouble, signal) {
  let seen = "", failures = 0;
  while (!signal.aborted) {
    try {
      const live = await read("/api/live", { seen, wait_s: failures || !seen ? 0 : LONG_WAIT_S }, signal);
      const isNew = live.revision !== seen;
      [seen, failures] = [live.revision, 0];
      onChange(live, isNew);
    } catch (error) {
      if (signal.aborted || error.status === 401) return;
      failures += 1;
      onTrouble(error);
      await new Promise((resume) => setTimeout(resume, Math.min(15000, 500 * 2 ** failures)));
    }
  }
}
