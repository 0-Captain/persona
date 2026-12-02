// Loaded on intent when customizing pinned tag groups in the sidebar; keeps the first-screen bundle light.
// Reuses assistant.conversation_tag_filters so sidebar tag groups and All chats tag filters share one hub preference.
import { useMemo, useState } from "react";
import { t } from "../../i18n";
import { errorText } from "../../lib/api";
import { TAG_FILTERS_MAX } from "../../lib/conversation-tag-filters";
import { saveConversationTagFilters } from "../../lib/conversation-tag-filters-save";
import type { Session } from "../../lib/types";
import { Button, cx, IconButton, toast } from "../../ui/atoms";
import { Icon } from "../../ui/icons";
import { inUseTags, normalizeTags, TAG_MAX_LENGTH } from "./conversations";
import { inputClass } from "./parts";

export function SidebarTagGroupsEditor({ pinned, chats, customized, onClose }: {
  pinned: readonly string[];
  chats: readonly Session[];
  customized: boolean;
  onClose: () => void;
}) {
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const suggestions = useMemo(
    () => inUseTags([...chats]).filter((tag) => !pinned.includes(tag)),
    [chats, pinned],
  );

  const save = async (next: string[] | null): Promise<boolean> => {
    setBusy(true);
    setError("");
    try {
      await saveConversationTagFilters(next);
      return true;
    } catch (e) {
      toast(t("conversation-tag-filters.save_failed", { error: errorText(e) }), "error");
      return false;
    } finally {
      setBusy(false);
    }
  };

  const addTag = async (raw: string) => {
    const tag = raw.trim();
    if (!tag || busy) return;
    if (Array.from(tag).length > TAG_MAX_LENGTH) {
      setError(t("conversation-tag-filters.too_long", { max: TAG_MAX_LENGTH }));
      return;
    }
    if (pinned.includes(tag)) {
      setDraft("");
      setError("");
      return;
    }
    if (pinned.length >= TAG_FILTERS_MAX) {
      setError(t("conversation-tag-filters.count_limit", { max: TAG_FILTERS_MAX }));
      return;
    }
    if (await save(normalizeTags([...pinned, tag]))) {
      if (raw === draft) setDraft("");
    }
  };

  const moveTag = (index: number, by: -1 | 1) => {
    const target = index + by;
    if (busy || target < 0 || target >= pinned.length) return;
    const next = pinned.slice();
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    void save(next);
  };

  return (
    <div data-sidebar-tag-groups-editor className="mb-1.5 rounded-control bg-field/70 p-2">
      <div className="mb-1.5 flex items-center justify-between gap-1">
        <span className="truncate text-submeta font-semibold text-ink-2">{t("conversation-tag-filters.sidebar_title")}</span>
        <div className="flex shrink-0 items-center gap-1">
          {customized && (
            <Button size="sm" tone="quiet" disabled={busy} onClick={() => void save(null)}>
              {t("conversation-tag-filters.reset")}
            </Button>
          )}
          <Button size="sm" tone="primary" disabled={busy} onClick={onClose}>
            {t("conversation-tag-filters.done")}
          </Button>
        </div>
      </div>

      {pinned.length > 0 ? (
        <ul className="mb-1.5 flex flex-col gap-1">
          {pinned.map((tag, index) => (
            <li key={tag} className="flex items-center gap-1 rounded-[6px] bg-surface px-2 py-1 text-label text-ink shadow-hairline">
              <Icon name="tag" size={10} stroke={2.2} className="shrink-0 text-ink-3" />
              <span className="min-w-0 flex-1 truncate">{tag}</span>
              {pinned.length > 1 && (
                <>
                  <IconButton
                    icon="chevron"
                    size={20}
                    iconSize={10}
                    label={t("conversation-tag-filters.move_up", { tag })}
                    disabled={busy || index === 0}
                    onClick={() => moveTag(index, -1)}
                    className="rotate-180"
                  />
                  <IconButton
                    icon="chevron"
                    size={20}
                    iconSize={10}
                    label={t("conversation-tag-filters.move_down", { tag })}
                    disabled={busy || index === pinned.length - 1}
                    onClick={() => moveTag(index, 1)}
                  />
                </>
              )}
              <IconButton
                icon="x"
                size={20}
                iconSize={11}
                label={t("conversation-tag-filters.remove", { tag })}
                disabled={busy}
                onClick={() => void save(pinned.filter((x) => x !== tag))}
              />
            </li>
          ))}
        </ul>
      ) : (
        <p className="mb-1.5 text-submeta text-ink-3">{t("conversation-tag-filters.empty")}</p>
      )}

      {suggestions.length > 0 && (
        <div className="mb-1.5">
          <p className="mb-1 text-submeta text-ink-3">{t("conversation-tag-filters.sidebar_available")}</p>
          <div className="flex flex-wrap gap-1">
            {suggestions.map((tag) => (
              <button
                key={tag}
                type="button"
                disabled={busy}
                aria-label={t("conversation-tag-filters.pin_tag", { tag })}
                onClick={() => void addTag(tag)}
                className="inline-flex h-6 max-w-full items-center gap-1 rounded-full bg-surface px-2 text-submeta text-ink-2 shadow-hairline transition-colors hover:bg-hover hover:text-ink disabled:opacity-50"
              >
                <Icon name="plus" size={9} stroke={2.2} className="shrink-0" />
                <span className="truncate">{tag}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      <form
        className="flex items-center gap-1"
        onSubmit={(event) => {
          event.preventDefault();
          void addTag(draft);
        }}
      >
        <input
          value={draft}
          disabled={busy}
          onChange={(event) => {
            setDraft(event.target.value);
            setError("");
          }}
          placeholder={t("conversation-tag-filters.placeholder")}
          aria-label={t("conversation-tag-filters.placeholder")}
          className={cx(inputClass, "h-7 min-w-0 flex-1 px-2 text-label")}
        />
        <Button type="submit" size="sm" tone="quiet" icon="plus" disabled={busy || !draft.trim()}>
          {t("conversation-tag-filters.add")}
        </Button>
      </form>

      {error ? (
        <p role="alert" className="mt-1 text-submeta text-red">{error}</p>
      ) : (
        <p className="mt-1 text-submeta text-ink-3">{t("conversation-tag-filters.sidebar_hint")}</p>
      )}
    </div>
  );
}

export default SidebarTagGroupsEditor;
