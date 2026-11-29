package hub

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"testing/synctest"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/i18n"
	"github.com/nwverse/persona/server/internal/prompts"
	"github.com/nwverse/persona/server/internal/proto"
)

// The first full client's client_hello.locale becomes the user's language, and each one's its connection's; an
// answer-only one (the watch) only its connection's; an invalid or missing one changes nothing.
func TestClientHelloLocale(t *testing.T) {
	h := newTestHub(t)
	full := &client{out: make(chan []byte, 16), role: roleFull, hub: h}
	if h.userLang() != i18n.ZhHans || full.lang() != i18n.ZhHans {
		t.Fatal("nothing said yet should be zh-Hans")
	}
	watch := &client{out: make(chan []byte, 16), role: roleAnswer, hub: h}
	h.onClientHello(watch, []byte(`{"locale":"ja"}`))
	h.onClientHello(full, []byte(`{"locale":"fr"}`))
	if watch.lang() != i18n.Ja || h.userLocale.Load() != nil {
		t.Fatal("a watch or unsupported locale must not seed the account language")
	}
	h.onClientHello(full, []byte(`{"locale":"en"}`))
	if full.lang() != i18n.En || h.userLang() != i18n.En {
		t.Fatalf("full client: conn %s, user %s", full.lang(), h.userLang())
	}
	h.onClientHello(full, []byte(`{"platform":"web"}`))
	if full.lang() != i18n.En {
		t.Fatal("a hello without locale must keep the connection's")
	}
	if watch.lang() != i18n.Ja || h.userLang() != i18n.En {
		t.Fatalf("watch: conn %s, user %s", watch.lang(), h.userLang())
	}
	quiet := &client{out: make(chan []byte, 16), role: roleFull, hub: h, acceptLang: i18n.Ja}
	if quiet.lang() != i18n.Ja {
		t.Fatal("the upgrade request's Accept-Language is the connection's until a hello says one")
	}
}

// helloFrom is a new full-role connection of device (a device credential, "" for the main token) saying hello.
func helloFrom(h *Hub, device, hello string) *client {
	c := &client{out: make(chan []byte, 16), role: roleFull, hub: h, device: device}
	h.onClientHello(c, []byte(hello))
	h.waitHelloWrites() // these helpers assert the saved/global language, not the connection's immediate c.lang
	return c
}

// A paired device can change its connection language without even scheduling a manager update.
func TestSavedUserLangIgnoresClientHello(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		h := newTestHub(t)
		store := newHelloStore()
		store.release()
		store.vals[userLocaleSetting] = []byte(`"en"`)
		h.store = store
		c := helloFrom(h, "dev_phone", `{"locale":"en"}`)
		h.onClientHello(c, []byte(`{"locale":"ja"}`))
		h.waitHelloWrites()
		if c.lang() != i18n.Ja || h.userLang() != i18n.En || store.putAttempts(userLocaleSetting) != 0 {
			t.Fatalf("after hello: connection %s, account %s, %d save attempts", c.lang(), h.userLang(), store.putAttempts(userLocaleSetting))
		}
		if h.assistantOf(assistantwire.AssistantID).updating.Load() {
			t.Fatal("a connection locale report scheduled an account locale update for the assistant")
		}
	})
}

func TestUserLangKeptAcrossRestarts(t *testing.T) {
	const legacyDeviceLocales = "hub.device_locales"
	const legacyHistory = `{"dev_phone":{"locale":"zh-Hans","at":"2026-01-02T03:04:05Z"}}`
	ctx := t.Context()
	store := newHelloStore()
	store.release()
	store.vals[legacyDeviceLocales] = []byte(legacyHistory)
	h := newTestHub(t)
	h.store = store
	helloFrom(h, "dev_phone", `{"locale":"zh-Hans"}`)
	var saved i18n.Lang
	store.savedSetting(t, userLocaleSetting, &saved)
	if saved != i18n.ZhHans || store.putCount(userLocaleSetting) != 1 {
		t.Fatalf("the first language is saved even when it is the default: %q", saved)
	}

	again := newTestHub(t)
	again.store = store
	if err := again.loadUserLang(ctx); err != nil {
		t.Fatal(err)
	}
	c := helloFrom(again, "dev_phone", `{"locale":"ja"}`)
	helloFrom(again, "dev_mac", `{"locale":"en"}`)
	store.savedSetting(t, userLocaleSetting, &saved)
	if c.lang() != i18n.Ja || again.userLang() != i18n.ZhHans || saved != i18n.ZhHans || store.putCount(userLocaleSetting) != 1 {
		t.Fatalf("after restart: connection %s, account %s, persisted %s", c.lang(), again.userLang(), saved)
	}
	if got := string(store.vals[legacyDeviceLocales]); got != legacyHistory || store.putAttempts(legacyDeviceLocales) != 0 {
		t.Fatalf("the old device history was changed: %s", got)
	}
}

// A build that does not recognize a saved language still leaves it alone for a newer build.
func TestUserLangPreservesAnUnknownSavedLanguage(t *testing.T) {
	h := newTestHub(t)
	store := newHelloStore()
	store.release()
	store.vals[userLocaleSetting] = []byte(`"ko"`)
	h.store = store
	c := helloFrom(h, "dev_phone", `{"locale":"ja"}`)
	if c.lang() != i18n.Ja || h.userLang() != i18n.Default || store.putAttempts(userLocaleSetting) != 0 {
		t.Fatalf("unknown stored locale: connection %s, account %s, %d save attempts", c.lang(), h.userLang(), store.putAttempts(userLocaleSetting))
	}
}

// Each device's push reads in its language; one without falls back to the user's.
func TestPushLanguagePerDevice(t *testing.T) {
	p := &Pusher{userLang: func() i18n.Lang { return i18n.Ja }}
	if p.langOf(Device{Locale: "en"}) != i18n.En || p.langOf(Device{}) != i18n.Ja {
		t.Fatal("langOf")
	}
	ix := proto.Interaction{Kind: proto.IxPermission, Agent: "codex"}
	title := func(l i18n.Lang) any {
		return interactionPayloadIn(l, ix, "box")["aps"].(map[string]any)["alert"].(map[string]any)["title"]
	}
	if title(i18n.ZhHans) != "Codex 需要你授权" || title(i18n.En) != "Codex needs your permission" {
		t.Fatalf("titles %v / %v", title(i18n.ZhHans), title(i18n.En))
	}
	if interactionPayload(ix, "box")["aps"].(map[string]any)["alert"].(map[string]any)["title"] != "Codex 需要你授权" {
		t.Fatal("the default payload must stay Chinese")
	}
	done := donePayloadIn(i18n.En, "m", "box", "s", "title", "")
	if done["aps"].(map[string]any)["alert"].(map[string]any)["body"] != "Done" {
		t.Fatal("done body")
	}
	if done["aps"].(map[string]any)["category"] != "SESSION_DONE" {
		t.Fatal("a done push carries the category iOS replies from")
	}
}

// An i18n.Message error reads in the request's language; other errors are as they were.
func TestErrorInRequestLanguage(t *testing.T) {
	h := newTestHub(t)
	handler := logRequests(h, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/plain" {
			writeErr(w, http.StatusBadRequest, errors.New("device_id is required"))
			return
		}
		writeErr(w, http.StatusConflict, i18n.Err("push.done_body"))
	}))
	call := func(path, lang string) string {
		r := httptest.NewRequest("GET", path, nil)
		if lang != "" {
			r.Header.Set("Accept-Language", lang)
		}
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, r)
		return w.Body.String()
	}
	if got := call("/x", "ja"); !strings.Contains(got, "完了しました") {
		t.Fatalf("ja: %s", got)
	}
	if got := call("/x", "en-US,en;q=0.9"); !strings.Contains(got, `"Done"`) {
		t.Fatalf("browser header: %s", got)
	}
	if got := call("/x", ""); !strings.Contains(got, "已完成") {
		t.Fatalf("no header is the user's language: %s", got)
	}
	if got := call("/plain", "ja"); !strings.Contains(got, "device_id is required") {
		t.Fatalf("plain error: %s", got)
	}
}

// An injected message's line reads in the user's language; the message the model reads stays as it is.
func TestInjectedLineLanguage(t *testing.T) {
	in := &proto.Injected{Kind: proto.InjectedTaskNotice, State: "done", Title: "写周报", Line: "任务「写周报」做完了"}
	if injectedLine(i18n.ZhHans, in) != in.Line {
		t.Fatal("zh-Hans must stay what ParseInjected wrote")
	}
	if got := injectedLine(i18n.En, in); got != "Task “写周报” is done" {
		t.Fatalf("en: %q", got)
	}
	lost := &proto.Injected{Kind: proto.InjectedSystem, State: "lost_tasks", Line: "node 重启过，3 个后台任务停了"}
	if got := injectedLine(i18n.Ja, lost); got != "ノードが再起動し、3件のバックグラウンドタスクが停止しました" {
		t.Fatalf("ja: %q", got)
	}
	one := &proto.Injected{Kind: proto.InjectedSystem, State: "lost_tasks", Line: "node 重启过，1 个后台任务停了"}
	if got := injectedLine(i18n.En, one); got != "The node restarted and 1 background task stopped" {
		t.Fatalf("en one: %q", got)
	}
	// A usage limit's continuation on a backup launcher (assistant/limit_fallback.go, #14435).
	backup := prompts.ParseInjected(prompts.RenderLimitFallbackContinue("English"))
	if backup == nil || injectedLine(i18n.ZhHans, backup) != "用量额度用完了，Persona 换了个启动器让它接着做" {
		t.Fatalf("zh-Hans backup line: %+v", backup)
	}
	if got := injectedLine(i18n.En, backup); got != "Usage limit reached: Persona moved it to another launcher to go on" {
		t.Fatalf("en backup line: %q", got)
	}
	if got := injectedLine(i18n.Ja, backup); got != "利用上限に達したため、Personaが別のランチャーに移して続けさせました" {
		t.Fatalf("ja backup line: %q", got)
	}
}

// A hub set up by the installer starts in the language the installer ran in (hub.json initial_locale, #5519) until a
// device says one; the first device's language is still taken, a saved language still wins, and a hub with none
// recorded (or one it does not know) keeps zh-Hans.
func TestUserLangStartsInTheInstallLanguage(t *testing.T) {
	ctx := context.Background()
	store := &settingsStore{vals: map[string][]byte{}}
	h := newTestHub(t)
	h.cfg.InitialLocale = i18n.En
	h.store = store
	if err := h.loadUserLang(ctx); err != nil {
		t.Fatal(err)
	}
	quiet := &client{out: make(chan []byte, 16), role: roleFull, hub: h}
	if h.userLang() != i18n.En || quiet.lang() != i18n.En || h.contextLang(ctx) != i18n.En {
		t.Fatalf("before any device: user %s, conn %s", h.userLang(), quiet.lang())
	}
	if store.puts != 0 {
		t.Fatalf("the install language is not saved as the user's: %d writes", store.puts)
	}
	helloFrom(h, "dev_phone", `{"locale":"ja"}`)
	if h.userLang() != i18n.Ja || string(store.vals[userLocaleSetting]) != `"ja"` {
		t.Fatalf("the first device's language is the user's: %s / %s", h.userLang(), store.vals[userLocaleSetting])
	}
	helloFrom(h, "dev_mac", `{"locale":"en"}`)
	if h.userLang() != i18n.Ja {
		t.Fatalf("another device connecting must not change it: %s", h.userLang())
	}

	saved := newTestHub(t)
	saved.cfg.InitialLocale = i18n.En
	saved.store = &settingsStore{vals: map[string][]byte{userLocaleSetting: []byte(`"zh-Hans"`)}}
	if err := saved.loadUserLang(ctx); err != nil {
		t.Fatal(err)
	}
	if saved.userLang() != i18n.ZhHans {
		t.Fatalf("a saved language wins over the install language: %s", saved.userLang())
	}

	for _, l := range []i18n.Lang{"", "fr"} {
		none := newTestHub(t)
		none.cfg.InitialLocale = l
		if err := none.loadUserLang(ctx); err != nil {
			t.Fatal(err)
		}
		if none.userLang() != i18n.ZhHans {
			t.Fatalf("initial_locale %q: %s", l, none.userLang())
		}
	}
}
