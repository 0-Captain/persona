import { useEffect, useState } from "react";
import { LANG_NAMES, LANGS, languagePreference, setLanguagePreference, systemLanguage, t, type Lang, type LangPreference } from "../../i18n";
import { api, ApiError } from "../../lib/api";
import { Button } from "../../ui/atoms";
import { Row, SettingsHint } from "./SettingsParts";

const controlClass = "h-8 min-w-[140px] rounded-control bg-field px-2.5 text-[12.5px] text-ink shadow-inset-field outline-none focus:shadow-[inset_0_0_0_1px_var(--accent)] disabled:opacity-60 max-sm:w-full";
const languageOptions = LANGS.map((l) => <option key={l} value={l} lang={l}>{LANG_NAMES[l]}</option>);

export function LanguageRow() {
  const [pref, setPref] = useState<LangPreference>(languagePreference);
  const choose = (p: LangPreference) => {
    setPref(p);
    setLanguagePreference(p);
  };
  return (
    <Row label={t("language.label")} hint={t("language.hint")} wrapHint stackOnNarrow anchor="language">
      {/* on a phone under its sentence, the width of the row */}
      <select value={pref} onChange={(e) => choose(e.target.value)} className={controlClass} aria-label={t("language.label")}>
        <option value="system">{t("language.system_detail", { language: LANG_NAMES[systemLanguage()] })}</option>
        {languageOptions}
      </select>
    </Row>
  );
}

const assistantLanguagePath = "/hub/locale";
type AssistantLanguage =
  | { status: "loading" | "unsupported" | "load-failed" }
  | { status: "ready"; locale: Lang; saveFailed?: boolean }
  | { status: "saving"; locale: Lang };

export function AssistantLanguageRow() {
  const [state, setState] = useState<AssistantLanguage>({ status: "loading" });
  const loading = state.status === "loading";
  useEffect(() => {
    if (!loading) return;
    const controller = new AbortController();
    void api<{ locale: Lang }>(assistantLanguagePath, { signal: controller.signal })
      .then(({ locale }) => {
        if (controller.signal.aborted) return;
        setState(LANGS.includes(locale) ? { status: "ready", locale } : { status: "load-failed" });
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setState({ status: err instanceof ApiError && err.status === 404 ? "unsupported" : "load-failed" });
      });
    return () => controller.abort();
  }, [loading]);

  const choose = async (locale: Lang) => {
    if (state.status !== "ready" || locale === state.locale) return;
    setState({ status: "saving", locale });
    try {
      const saved = await api<{ locale: Lang }>(assistantLanguagePath, { method: "PUT", json: { locale } });
      if (!LANGS.includes(saved.locale)) throw new Error("Invalid assistant language");
      setState({ status: "ready", locale: saved.locale });
    } catch {
      setState({ status: "ready", locale: state.locale, saveFailed: true });
    }
  };

  if (state.status === "unsupported") return null;
  return (
    <>
      <Row label={t("language.assistant_label")} hint={t("language.assistant_hint")} wrapHint stackOnNarrow anchor="assistant-language">
        {loading && <span role="status">{t("common.loading")}</span>}
        {state.status === "load-failed" && (
          <Button tone="secondary" icon="retry" onClick={() => setState({ status: "loading" })}>{t("settings.retry")}</Button>
        )}
        {(state.status === "ready" || state.status === "saving") && (
          <select value={state.locale} onChange={(e) => void choose(e.target.value)} className={controlClass}
            disabled={state.status === "saving"} aria-busy={state.status === "saving"} aria-label={t("language.assistant_label")}>
            {languageOptions}
          </select>
        )}
        {state.status === "saving" && <span role="status" className="sr-only">{t("settings-configuration.saving")}</span>}
      </Row>
      {state.status === "load-failed" && <SettingsHint alert>{t("language.assistant_load_failed")}</SettingsHint>}
      {state.status === "ready" && state.saveFailed && <SettingsHint alert>{t("language.assistant_save_failed")}</SettingsHint>}
    </>
  );
}
