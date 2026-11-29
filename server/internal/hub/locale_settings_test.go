package hub

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/assistant"
	"github.com/nwverse/persona/server/internal/db"
	"github.com/nwverse/persona/server/internal/i18n"
)

const localePath = "/api/v1/hub/locale"

func TestAccountLanguageDoesNotFollowClientHello(t *testing.T) {
	h, node := conversationsHub(t)
	a := assistantOf(t, h)
	mux := h.routes()
	ctx := t.Context()
	managerLanguage := func(want i18n.Lang) {
		t.Helper()
		eventually(t, 5*time.Second, "manager receives the account language", func() bool {
			hello, err := a.bh.Hello(ctx)
			return err == nil && hello.Locale == string(want)
		})
	}
	// Starting a conversation uses the manager's actual renderer and sends the instructions the node uses for
	// both entry files. This checks the effect of the setting on the next conversation without a running model.
	instructions := func() string {
		t.Helper()
		if _, err := a.svc.Start(ctx, assistant.StartParams{Text: "Fixture message", Untitled: true}); err != nil {
			t.Fatal(err)
		}
		node.mu.Lock()
		defer node.mu.Unlock()
		return node.instructions
	}
	assertSaved := func(want i18n.Lang) {
		t.Helper()
		var saved i18n.Lang
		if found, err := h.store.Setting(ctx, userLocaleSetting, &saved); err != nil || !found || saved != want {
			t.Fatalf("stored locale = %q, found = %t, error = %v, want %q", saved, found, err, want)
		}
		if got := h.userLang(); got != want {
			t.Fatalf("effective locale = %q, want %q", got, want)
		}
	}
	paired := helloFrom(h, "dev_phone", `{"locale":"en"}`)
	browser := helloFrom(h, "", `{"device_id":"web-test","locale":"en"}`)
	assertSaved(i18n.En)
	managerLanguage(i18n.En)
	before := instructions()
	if !strings.Contains(before, "用English回答") {
		t.Fatal("generated instructions should ask for English")
	}

	for _, c := range []*client{browser, paired} {
		h.onClientHello(c, []byte(`{"device_id":"web-test","locale":"ja"}`))
		if got := c.lang(); got != i18n.Ja {
			t.Fatalf("connection locale = %q, want ja", got)
		}
		h.waitHelloWrites()
		assertSaved(i18n.En)
		if got := instructions(); got != before {
			t.Fatal("a client hello changed the generated assistant instructions")
		}
	}

	if code, body := call(t, mux, http.MethodPut, localePath, h.cfg.Token, `{"locale":"ja"}`); code != http.StatusOK || body["locale"] != "ja" {
		t.Fatalf("PUT locale: %d %v", code, body)
	}
	assertSaved(i18n.Ja)
	managerLanguage(i18n.Ja)
	if got := instructions(); !strings.Contains(got, "用日本語回答") || strings.Contains(got, "用English回答") {
		t.Fatal("generated instructions should now ask for Japanese")
	}
}

func TestUserLocaleAPI(t *testing.T) {
	h := newTestHub(t)
	h.cfg.InitialLocale = i18n.En
	store := newMeshStore()
	h.store = store
	for tok, role := range map[string]string{"jd_owner": roleFull, "jd_watch": roleAnswer} {
		err := store.CreateDeviceToken(t.Context(), db.DeviceToken{ID: tok, Role: role}, hashToken(tok))
		if err != nil {
			t.Fatal(err)
		}
	}
	mux := h.routes()
	for _, method := range []string{http.MethodGet, http.MethodPut} {
		if code, _ := call(t, mux, method, localePath, "", `{"locale":"ja"}`); code != http.StatusUnauthorized {
			t.Fatalf("anonymous %s = %d, want 401", method, code)
		}
		if code, _ := call(t, mux, method, localePath, "jd_watch", `{"locale":"ja"}`); code != http.StatusForbidden {
			t.Fatalf("watch %s = %d, want 403", method, code)
		}
	}
	if code, body := call(t, mux, http.MethodGet, localePath, "jd_owner", ""); code != http.StatusOK || body["locale"] != "en" {
		t.Fatalf("GET before a choice: %d %v", code, body)
	}
	for _, body := range []string{`{}`, `{"locale":null}`, `{"locale":12}`, `{"locale":"EN"}`, `{"locale":"en-US"}`, `{"locale":"fr"}`} {
		if code, out := call(t, mux, http.MethodPut, localePath, "jd_owner", body); code != http.StatusBadRequest {
			t.Errorf("PUT %s: %d %v, want 400", body, code, out)
		}
	}
	var saved i18n.Lang
	if found, err := store.Setting(t.Context(), userLocaleSetting, &saved); found || err != nil {
		t.Fatalf("GET or rejected PUT saved a choice: %q %v", saved, err)
	}
	if code, body := call(t, mux, http.MethodPut, localePath, "jd_owner", `{"locale":"en"}`); code != http.StatusOK || body["locale"] != "en" {
		t.Fatalf("explicit choice of the fallback language: %d %v", code, body)
	}
	helloFrom(h, "dev_phone", `{"locale":"ja"}`)
	if code, body := call(t, mux, http.MethodGet, localePath, "jd_owner", ""); code != http.StatusOK || body["locale"] != "en" {
		t.Fatalf("GET after explicit choice and first hello: %d %v", code, body)
	}
	if found, err := store.Setting(t.Context(), userLocaleSetting, &saved); err != nil || !found || saved != i18n.En {
		t.Fatalf("explicit choice was not persisted: %q, found = %t, error = %v", saved, found, err)
	}

	req := httptest.NewRequest(http.MethodPut, localePath, strings.NewReader(`{"locale":"ja-JP"}`))
	req.RemoteAddr = "127.0.0.1:12345"
	req.Header.Set("Authorization", "Bearer jd_owner")
	req.Header.Set("Accept-Language", "ja")
	rec := httptest.NewRecorder()
	mux.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest || !strings.Contains(rec.Body.String(), i18n.T(i18n.Ja, "hub-locale.invalid_locale")) {
		t.Fatalf("invalid locale error did not use the request language: %d %s", rec.Code, rec.Body.String())
	}
}

func TestUserLocaleAPIFailedSaveKeepsPreviousLanguage(t *testing.T) {
	h := newTestHub(t)
	store := newHelloStore()
	store.release()
	store.vals[userLocaleSetting] = []byte(`"en"`)
	store.failUserPut.Store(true)
	h.store = store
	mux := h.routes()
	put := func() (int, map[string]any) {
		return call(t, mux, http.MethodPut, localePath, h.cfg.Token, `{"locale":"ja"}`)
	}
	if code, body := put(); code != http.StatusServiceUnavailable {
		t.Fatalf("failed save: %d %v", code, body)
	}
	var saved i18n.Lang
	store.savedSetting(t, userLocaleSetting, &saved)
	if saved != i18n.En || h.userLang() != i18n.En || h.assistant.updating.Load() {
		t.Fatal("a failed save changed the account language or notified the assistant")
	}
	for range 2 {
		if code, body := put(); code != http.StatusOK || body["locale"] != "ja" {
			t.Fatalf("retry: %d %v", code, body)
		}
	}
	store.savedSetting(t, userLocaleSetting, &saved)
	if h.userLang() != i18n.Ja || saved != i18n.Ja || store.putCount(userLocaleSetting) != 1 {
		t.Fatalf("retry and repeat: effective %q, saved %q, %d saves", h.userLang(), saved, store.putCount(userLocaleSetting))
	}
}
