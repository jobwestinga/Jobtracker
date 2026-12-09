// One held deletion at a time, as on the desktop's one-step undo. The item
// disappears at once; the write is sent only after the toast's time runs out,
// when another delete replaces it, or when the app is hidden. Undo before
// then means nothing was ever sent, so no restore operation is needed.
export const UNDO_MS = 6000;

export function createUndo({ delay = UNDO_MS, doc = globalThis.document, win = globalThis, announce = () => {} } = {}) {
  let held = null;
  let node = null;
  let listening = false;
  // Listeners start with the first deletion, so creating the instance has no
  // side effects (features are also built in DOM-free tests).
  function listen() {
    if (listening) return;
    listening = true;
    doc.addEventListener("visibilitychange", () => { if (doc.hidden) flush(); });
    win.addEventListener("pagehide", flush);
  }

  function toast() {
    if (node?.isConnected) return node;
    node = doc.createElement("div");
    node.id = "undo-toast";
    node.className = "undo-toast hidden";
    node.setAttribute("role", "status");
    const text = doc.createElement("span");
    text.className = "undo-text";
    const button = doc.createElement("button");
    button.type = "button";
    button.className = "undo-btn";
    button.textContent = "Undo";
    button.onclick = () => undo();
    node.append(text, button);
    doc.body.append(node);
    return node;
  }
  function show(label) {
    const box = toast();
    box.querySelector(".undo-text").textContent = label;
    box.classList.remove("hidden");
  }
  function hide() { node?.classList.add("hidden"); }

  function finish(entry) {
    if (held !== entry) return;
    held = null;
    win.clearTimeout(entry.timer);
    hide();
    try { entry.commit(); } catch { /* the write path reports its own failures */ }
  }

  /** Hide an item now and send its deletion later unless Undo is pressed. */
  function hold({ label, apply, revert, commit }) {
    listen();
    if (held) finish(held);
    const entry = { revert, commit };
    try { apply(); } catch { /* a display guess never blocks the deletion */ }
    held = entry;
    entry.timer = win.setTimeout(() => finish(entry), delay);
    show(label);
    announce(`${label}. Undo is available for ${Math.round(delay / 1000)} seconds.`);
  }

  function undo() {
    const entry = held;
    if (!entry) return false;
    held = null;
    win.clearTimeout(entry.timer);
    hide();
    try { entry.revert(); } catch { /* the item reappears on the next refresh */ }
    announce("Restored");
    return true;
  }

  /** Send a held deletion now (app hidden, page leaving). */
  function flush() { if (held) finish(held); }

  return { hold, undo, flush, pending: () => Boolean(held) };
}

let shared = null;
/** The app-wide instance, so one Undo serves every tab. */
export function sharedUndo() {
  return shared ||= createUndo({ announce: (message) => {
    const node = document.getElementById("announcements");
    if (node) node.textContent = message;
  } });
}
