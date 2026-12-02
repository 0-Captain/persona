import { describe, expect, it } from "vitest";
import { groupConversationsByPinnedTags, pinnedConversationTags, tagGroupFoldKey } from "./conversation-tag-groups";
import type { Session } from "./types";

const chat = (session_id: string, tags?: string[]): Session => ({
  machine_id: "hub",
  session_id,
  title: session_id,
  cwd: "/persona",
  status: "idle",
  state: "idle",
  assistant: true,
  tags,
});

describe("conversation tag grouping", () => {
  it("returns no groups when pinned tags are unset (null/undefined) or empty", () => {
    const list = [chat("a", ["trip"]), chat("b")];
    for (const chosen of [undefined, null, []]) {
      expect(pinnedConversationTags(chosen)).toEqual([]);
      const res = groupConversationsByPinnedTags(list, chosen);
      expect(res.groups).toEqual([]);
      expect(res.ungrouped.map((c) => c.session_id)).toEqual(["a", "b"]);
    }
  });

  it("assigns multi-tag conversations to only the first matching pinned tag and preserves input order", () => {
    const list = [
      chat("c1", ["trip", "planning"]),
      chat("c2", ["trip"]),
      chat("c3", ["planning"]),
      chat("c4", ["other"]),
      chat("c5"),
    ];
    const res = groupConversationsByPinnedTags(list, ["planning", "trip", "empty-tag"]);
    expect(res.groups.map((g) => [g.tag, g.items.map((c) => c.session_id)])).toEqual([
      ["planning", ["c1", "c3"]],
      ["trip", ["c2"]],
      ["empty-tag", []],
    ]);
    expect(res.ungrouped.map((c) => c.session_id)).toEqual(["c4", "c5"]);
  });

  it("normalizes duplicates/whitespace and produces collision-free fold keys for Unicode and punctuation", () => {
    const list = [chat("u1", ["travel/2026"]), chat("u2", ["计划"])];
    const res = groupConversationsByPinnedTags(list, ["  travel/2026 ", "计划", "travel/2026", "   "]);
    expect(res.groups.map((g) => [g.tag, g.items.map((c) => c.session_id)])).toEqual([
      ["travel/2026", ["u1"]],
      ["计划", ["u2"]],
    ]);
    expect(tagGroupFoldKey("travel/2026")).not.toBe(tagGroupFoldKey("travel:2026"));
    expect(tagGroupFoldKey("计划")).toBe(`tag-group:${encodeURIComponent("计划")}`);
  });
});
