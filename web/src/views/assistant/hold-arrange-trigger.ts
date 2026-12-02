// Press and hold a conversation row to move it (the owner, 2026-12-02; Arrange chats' mode and its menu entry went with
// it). This first-screen part only notices a press on a list's rows (`data-arrange-row` on each, the handler on the
// list); the hold, the drag, the drop and their look load with ./hold-arrange, fetched when a pointer comes over the list.
// A mouse or a pen only: a finger's long press keeps opening the row's menu, whose Move up / Move down do the same.
import type { Session } from "../../lib/types";

type HoldArrange = typeof import("./hold-arrange");
let loaded: HoldArrange | undefined;
const load = () => import("./hold-arrange").then((m) => (loaded = m));

/** A pointer over the list: fetch the drag ahead of the press. */
export function preloadHoldArrange() {
  if (!loaded) void load().catch(() => {});
}

/** The list's pointerdown: arms the hold on the row pressed. `rows` gives the order the list is drawn from. */
export function holdArrangeDown(e: React.PointerEvent<HTMLElement>, rows: () => readonly Session[]) {
  if (e.button !== 0 || (e.pointerType !== "mouse" && e.pointerType !== "pen") || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
  const row = (e.target as Element).closest<HTMLElement>("[data-arrange-row]");
  if (!row || !e.currentTarget.contains(row)) return;
  const list = e.currentTarget, down = e.nativeEvent;
  if (loaded) return loaded.armHold(list, row, down, rows);
  // the drag is still on its way: it arms once it is in, unless the pointer was let go meanwhile
  let released = false;
  const release = (u: PointerEvent) => {
    if (u.pointerId === down.pointerId) released = true;
  };
  window.addEventListener("pointerup", release, true);
  window.addEventListener("pointercancel", release, true);
  void load().then((m) => {
    window.removeEventListener("pointerup", release, true);
    window.removeEventListener("pointercancel", release, true);
    if (!released) m.armHold(list, row, down, rows);
  }, () => {
    window.removeEventListener("pointerup", release, true);
    window.removeEventListener("pointercancel", release, true);
  });
}
