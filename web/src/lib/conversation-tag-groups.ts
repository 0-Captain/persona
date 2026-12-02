// Collapsible pinned tag groups for the web conversation sidebar: reuses assistant.conversation_tag_filters as the
// user-defined list and order of pinned tag groups. Null/undefined keeps the default ungrouped sidebar; an array
// partitions conversations by the first matching pinned tag in pinned order so every conversation renders at most once.
import type { Session } from "./types";

export interface ConversationTagGroup<T> {
  tag: string;
  items: T[];
}

/** Normalized, deduplicated pinned tags in user-configured order; empty when automatic (null/undefined) or unset. */
export function pinnedConversationTags(chosen: readonly string[] | null | undefined): string[] {
  if (!Array.isArray(chosen) || !chosen.length) return [];
  const out: string[] = [];
  for (const raw of chosen) {
    const tag = raw.trim();
    if (tag && !out.includes(tag)) out.push(tag);
  }
  return out;
}

/**
 * Partitions conversations into collapsible pinned tag groups and remaining ungrouped conversations.
 * - Preserves input order (custom conversation_order or recency) inside every group and in ungrouped.
 * - A conversation carrying multiple pinned tags joins only the first matching group in pinned order.
 * - Empty pinned tag groups are preserved so the user can see and manage pinned tags with zero current matches.
 */
export function groupConversationsByPinnedTags<T extends Pick<Session, "session_id" | "tags">>(
  conversations: readonly T[],
  chosen: readonly string[] | null | undefined,
): { groups: ConversationTagGroup<T>[]; ungrouped: T[] } {
  const pinned = pinnedConversationTags(chosen);
  if (!pinned.length) return { groups: [], ungrouped: conversations.slice() };
  const byTag = new Map<string, T[]>(pinned.map((tag) => [tag, []]));
  const ungrouped: T[] = [];
  for (const conversation of conversations) {
    const tags = conversation.tags;
    let matched: string | undefined;
    if (tags?.length) {
      for (const tag of pinned) {
        if (tags.includes(tag)) {
          matched = tag;
          break;
        }
      }
    }
    if (matched !== undefined) byTag.get(matched)!.push(conversation);
    else ungrouped.push(conversation);
  }
  return {
    groups: pinned.map((tag) => ({ tag, items: byTag.get(tag)! })),
    ungrouped,
  };
}

/** Per-browser fold storage key suffix (`fold:<key>`) for a pinned tag group, safe for arbitrary Unicode/punctuation. */
export function tagGroupFoldKey(tag: string): string {
  return `tag-group:${encodeURIComponent(tag)}`;
}
