import { useEffect, useRef, useState } from "react";
import { currentLanguage, t } from "../i18n";
import { ApiError, credentialOwner, errorText } from "./api";
import { shownManager, useLinkManager } from "./manager-choice";

export interface ReplyTranslation {
  text?: string;
  shown: boolean;
  pending: boolean;
  error?: string;
  /** The hub's words while its translation model is busy and the reply is asked for once more (busyRetryMs). */
  notice?: string;
  label: string;
  toggle: () => void;
}

/** A paged reply's stable identity and the loader that returns its complete, not merely visible, words. */
export interface ReplyTranslationSource {
  key: string;
  load: () => Promise<string>;
}

/** The longest Retry-After of a busy translation model the button waits out on its own before asking once more. */
const BUSY_RETRY_MOST = 60;

/** How long to wait before asking once more when the hub said its translation model is busy for a moment (429
 * model_busy with Retry-After, #20110); none for any other failure, or a wait too long to keep the button spinning. */
function busyRetryMs(error: unknown): number | undefined {
  if (!(error instanceof ApiError) || error.code !== "model_busy" || error.retryAfter === undefined) return undefined;
  return error.retryAfter <= BUSY_RETRY_MOST ? error.retryAfter * 1000 : undefined;
}

export function useReplyTranslation(text: string, source?: ReplyTranslationSource): ReplyTranslation {
  const manager = useLinkManager() ?? shownManager();
  const target = currentLanguage();
  const owner = typeof window === "undefined" ? "" : credentialOwner();
  const key = JSON.stringify([owner, manager, target, source ? [source.key] : text]);
  const current = useRef(key);
  current.current = key;
  const mounted = useRef(false);
  const retry = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      clearTimeout(retry.current);
    };
  }, []);
  const [state, setState] = useState<{ key: string; text?: string; shown?: boolean; pending?: boolean; error?: string; notice?: string }>();
  const value = state?.key === key ? state : undefined;
  return {
    ...value,
    shown: Boolean(value?.shown),
    pending: Boolean(value?.pending),
    label: t(value?.pending ? "chat-messageactions.translating" : value?.shown ? "chat-messageactions.show_original" : "chat-messageactions.translate"),
    toggle: () => {
      if (value?.pending) return;
      if (value?.text) {
        setState({ ...value, shown: !value.shown });
        return;
      }
      setState({ key, pending: true });
      const active = () => mounted.current && current.current === key && credentialOwner() === owner;
      const ask = () => import("./translate")
        .then(({ translateSelection }) => translateSelection(source?.load ?? text, target, manager, active))
        .then((text) => {
          if (text !== undefined && active()) setState({ key, text, shown: true });
        });
      const failed = (error: unknown) => {
        if (active()) setState({ key, error: errorText(error) });
      };
      void ask().catch((error: unknown) => {
        const wait = busyRetryMs(error);
        if (wait === undefined || !active()) return failed(error);
        // The model is busy for a moment: its words, then once more when the hub said to; a second failure is shown.
        setState({ key, pending: true, notice: errorText(error) });
        retry.current = setTimeout(() => {
          if (active()) void ask().catch(failed);
        }, wait);
      });
    },
  };
}
