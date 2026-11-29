package hub

import (
	"context"
	"net/http"
	"sync"

	"github.com/nwverse/persona/server/internal/i18n"
)

const userLocaleSetting = "user_locale"

// userLangState serializes seeds and explicit writes. The hello read loop only takes pendingMu, which is
// never held across a Store call.
type userLangState struct {
	mu        sync.Mutex
	loaded    bool
	pendingMu sync.Mutex
	pending   i18n.Lang // the first valid report awaiting a seed attempt
	flushing  bool
	changed   chan struct{}
}

func (h *Hub) loadUserLang(ctx context.Context) error {
	h.langs.mu.Lock()
	defer h.langs.mu.Unlock()
	return h.loadUserLangLocked(ctx)
}

func (h *Hub) loadUserLangLocked(ctx context.Context) error {
	if h.langs.loaded {
		return nil
	}
	if h.store != nil {
		var locale i18n.Lang
		found, err := h.store.Setting(ctx, userLocaleSetting, &locale)
		if err != nil {
			return err // retry without treating a failed read as an unset language
		}
		if found {
			// An older build may not recognize a saved language. Its presence still prevents a passive seed.
			h.userLocale.Store(locale)
		}
	}
	h.langs.loaded = true
	return nil
}

// userLang is the account language for assistant replies and output generated without a request. A fresh hub
// starts in its installation language or zh-Hans until the account language is saved.
func (h *Hub) userLang() i18n.Lang {
	if l, ok := h.userLocale.Load().(i18n.Lang); ok && i18n.Valid(l) {
		return l
	}
	if h.cfg != nil && i18n.Valid(h.cfg.InitialLocale) {
		return h.cfg.InitialLocale
	}
	return i18n.Default
}

// noteUserLang queues a possible first-time seed from a full-role client. After a language is saved, a hello
// only changes the connection's locale. That value is already available before any Store work (#6889).
func (h *Hub) noteUserLang(locale i18n.Lang) {
	if !i18n.Valid(locale) || h.userLocale.Load() != nil {
		return
	}
	if h.store == nil {
		_ = h.saveUserLang(context.Background(), locale, true)
		return
	}
	h.startHelloWriters()
	g := &h.langs
	g.pendingMu.Lock()
	if g.pending == "" {
		g.pending = locale
	}
	g.pendingMu.Unlock()
	wakeHelloWriter(h.helloWrites.langsWake)
}

// saveUserLang publishes only after the Store accepts the write. A seed is allowed only while the setting
// is absent, including when it was absent at startup and an explicit write just saved it.
func (h *Hub) saveUserLang(ctx context.Context, locale i18n.Lang, seed bool) error {
	h.langs.mu.Lock()
	defer h.langs.mu.Unlock()
	if err := h.loadUserLangLocked(ctx); err != nil {
		return err
	}
	if current := h.userLocale.Load(); current == locale || (seed && current != nil) {
		return nil
	}
	if h.store != nil {
		if err := h.store.PutSetting(ctx, userLocaleSetting, locale); err != nil {
			h.langs.loaded = false // recheck the saved value before retrying an unconfirmed write
			return err
		}
	}
	h.userLocale.Store(locale)
	h.logf("user language: %s", locale)
	h.assistantUpdated()
	return nil
}

// requestLang is the language of a request's response: its Accept-Language, else the user's.
func (h *Hub) requestLang(r *http.Request) i18n.Lang {
	if l := i18n.From(r.Context()); l != "" {
		return l
	}
	return i18n.FromRequest(r).Or(h.userLang())
}

// lang is the language of what goes to this connection: what it said in client_hello, else its upgrade request's
// Accept-Language, else the user's.
func (c *client) lang() i18n.Lang {
	c.mu.Lock()
	l := i18n.Lang(c.meta.Locale)
	c.mu.Unlock()
	if i18n.Valid(l) {
		return l
	}
	if i18n.Valid(c.acceptLang) {
		return c.acceptLang
	}
	if c.hub != nil {
		return c.hub.userLang()
	}
	return i18n.Default
}

// contextLang is the language of what ctx is doing for people: its request's (i18n.With), else the user's.
func (h *Hub) contextLang(ctx context.Context) i18n.Lang {
	if l := i18n.From(ctx); i18n.Valid(l) {
		return l
	}
	if h == nil {
		return i18n.Default
	}
	return h.userLang()
}
