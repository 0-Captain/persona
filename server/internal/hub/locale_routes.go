package hub

import (
	"context"
	"net/http"

	"github.com/nwverse/persona/server/internal/i18n"
)

type hubLocale struct {
	Locale i18n.Lang `json:"locale"`
}

func (h *Hub) localeRoutes(api *http.ServeMux) {
	api.HandleFunc("GET /api/v1/hub/locale", h.accountLocale)
	api.HandleFunc("PUT /api/v1/hub/locale", h.accountLocale)
}

func (h *Hub) accountLocale(w http.ResponseWriter, r *http.Request) {
	if principalOf(r.Context()).Role != roleFull {
		writeErr(w, http.StatusForbidden, i18n.Err("http-status.forbidden"))
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), helloStoreTimeout)
	defer cancel()
	if r.Method != http.MethodPut {
		if err := h.loadUserLang(ctx); err != nil {
			h.logf("load %s: %v", userLocaleSetting, err)
			writeErr(w, http.StatusServiceUnavailable, i18n.Err("http-status.unavailable"))
			return
		}
		writeJSON(w, hubLocale{Locale: h.userLang()})
		return
	}
	var body hubLocale
	if err := decodeJSONBody(w, r, &body, 4<<10); err != nil {
		writeBodyErr(w, err, i18n.Err("http-status.bad_request"))
		return
	}
	if !i18n.Valid(body.Locale) {
		writeErrCode(w, http.StatusBadRequest, "invalid_locale", i18n.Err("hub-locale.invalid_locale"))
		return
	}
	if h.store == nil {
		writeErr(w, http.StatusServiceUnavailable, i18n.Err("http-status.unavailable"))
		return
	}
	if err := h.saveUserLang(ctx, body.Locale, false); err != nil {
		h.logf("save %s: %v", userLocaleSetting, err)
		writeErr(w, http.StatusServiceUnavailable, i18n.Err("http-status.unavailable"))
		return
	}
	writeJSON(w, body)
}
