// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { currentLanguage, languagePreference, t } from "../../i18n";
import { api, ApiError } from "../../lib/api";
import { AssistantLanguageRow, LanguageRow } from "./LanguageRow";

vi.mock("../../lib/api", async (original) => ({
  ...(await original<typeof import("../../lib/api")>()),
  api: vi.fn(),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const request = vi.mocked(api);
let host: HTMLDivElement;
let root: Root;

beforeEach(() => {
  request.mockReset();
  localStorage.clear();
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  localStorage.clear();
});

const select = (row: string) => host.querySelector<HTMLSelectElement>(`[data-settings-row="${row}"] select`)!;

function choose(row: string, value: string) {
  return act(async () => {
    const control = select(row);
    control.value = value;
    control.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

it("reads and saves the assistant language independently of this browser's language", async () => {
  localStorage.setItem("persona.language", "ja");
  request.mockResolvedValueOnce({ locale: "en" });
  await act(async () => root.render(<><LanguageRow /><AssistantLanguageRow /></>));
  expect(request).toHaveBeenCalledExactlyOnceWith("/hub/locale", { signal: expect.any(AbortSignal) });
  expect(select("language").value).toBe("ja");
  expect(select("assistant-language").value).toBe("en");
  expect([...select("assistant-language").options].map((item) => item.value).sort()).toEqual(["en", "ja", "zh-Hans"]);

  const uiLocale = currentLanguage();
  await choose("language", uiLocale);
  expect(languagePreference()).toBe(uiLocale);
  expect(request).toHaveBeenCalledTimes(1);
  expect(select("assistant-language").value).toBe("en");

  let finishSave!: (value: { locale: string }) => void;
  request.mockReturnValueOnce(new Promise((resolve) => { finishSave = resolve; }));
  await choose("assistant-language", "ja");
  expect(request).toHaveBeenLastCalledWith("/hub/locale", { method: "PUT", json: { locale: "ja" } });
  expect(select("assistant-language").value).toBe("ja");
  expect(select("assistant-language").disabled).toBe(true);
  await act(async () => finishSave({ locale: "ja" }));
  expect(select("assistant-language").disabled).toBe(false);
  expect(select("assistant-language").value).toBe("ja");
  expect(languagePreference()).toBe(uiLocale);
});

it("restores the last confirmed choice after a failed save and accepts a retry", async () => {
  request.mockResolvedValueOnce({ locale: "en" }).mockRejectedValueOnce(new Error("Offline"));
  await act(async () => root.render(<AssistantLanguageRow />));
  await choose("assistant-language", "ja");
  expect(select("assistant-language").value).toBe("en");
  expect(select("assistant-language").disabled).toBe(false);
  expect(host.querySelector('[role="alert"]')?.textContent).toBe(t("language.assistant_save_failed"));

  request.mockResolvedValueOnce({ locale: "ja" });
  await choose("assistant-language", "ja");
  expect(select("assistant-language").value).toBe("ja");
  expect(host.querySelector('[role="alert"]')).toBeNull();
});

it("offers a retriable error when the language cannot be loaded", async () => {
  request.mockRejectedValueOnce(new Error("Offline")).mockResolvedValueOnce({ locale: "ja" });
  await act(async () => root.render(<AssistantLanguageRow />));
  expect(select("assistant-language")).toBeNull();
  expect(host.querySelector('[role="alert"]')?.textContent).toBe(t("language.assistant_load_failed"));
  await act(async () => host.querySelector("button")!.click());
  expect(select("assistant-language").value).toBe("ja");
});

it("keeps the interface choice available on an older hub", async () => {
  request.mockRejectedValueOnce(new ApiError(404, "Not Found", {}));
  await act(async () => root.render(<><LanguageRow /><AssistantLanguageRow /></>));
  expect(select("assistant-language")).toBeNull();
  expect(select("language")).toBeTruthy();
});
