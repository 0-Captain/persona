package hub

import (
	"context"
	"encoding/json"
	"net/http"
	"strconv"
	"time"

	"github.com/nwverse/persona/server/internal/agents"
)

// agentsPollFallback re-lists agent sessions in case realtime agent-bridge.updated events are missed (the stream
// is down, or Open Lark predates the event); only sessions whose rank or unread count moved are reported.
const agentsPollFallback = 60 * time.Second

func (h *Hub) initAgents() {
	var kv agents.KV
	if h.store != nil {
		kv = h.store
	}
	var sources []agents.Source
	if h.cfg.Lark.OpenLarkConfigured() {
		sources = append(sources, agents.Bridge{API: h.lark})
	}
	h.agents = agents.NewService(kv, h.agentsChanged, h.logf, sources...)
}

// agentsChanged tells the apps which agent sessions to re-pull, like {"type":"lark"} does for chats.
func (h *Hub) agentsChanged(ids []string) {
	if ids == nil {
		ids = []string{}
	}
	h.broadcast(map[string]any{"type": "agents", "session_ids": ids})
}

func (h *Hub) agentsLoop(ctx context.Context) { h.agents.Poll(ctx, agentsPollFallback) }

func agentsErr(w http.ResponseWriter, err error) { writeErr(w, agents.HTTPStatus(err), err) }

// agentRoutes serve /api/v1/agents/*: every agent Persona can reach (Open Lark's personal agents for now). A session
// id is "<source>:<sessionKey>" and must be percent-encoded in paths (bridge keys contain "/").
func (h *Hub) agentRoutes(api *http.ServeMux) {
	api.HandleFunc("GET /api/v1/agents", func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, map[string]any{"sources": h.agents.Statuses(r.Context())})
	})
	api.HandleFunc("GET /api/v1/agents/sessions", func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		if text := q.Get("q"); text != "" {
			hits, err := h.agents.Search(r.Context(), q.Get("source"), text)
			if err != nil {
				agentsErr(w, err)
				return
			}
			writeJSON(w, map[string]any{"items": hits})
			return
		}
		list, err := h.agents.Sessions(r.Context(), q.Get("source"), q.Get("provider"))
		if err != nil {
			agentsErr(w, err)
			return
		}
		writeJSON(w, map[string]any{"sessions": list})
	})
	api.HandleFunc("GET /api/v1/agents/sessions/{id}", func(w http.ResponseWriter, r *http.Request) {
		s, err := h.agents.Session(r.Context(), r.PathValue("id"))
		if err != nil {
			agentsErr(w, err)
			return
		}
		writeJSON(w, map[string]any{"session": s})
	})
	api.HandleFunc("GET /api/v1/agents/sessions/{id}/avatar", func(w http.ResponseWriter, r *http.Request) {
		a, err := h.agents.Avatar(r.Context(), r.PathValue("id"))
		if err != nil {
			agentsErr(w, err)
			return
		}
		etag := `"` + a.Version + `"`
		w.Header().Set("ETag", etag)
		w.Header().Set("Cache-Control", "private, max-age=86400")
		if r.Header.Get("If-None-Match") == etag {
			w.WriteHeader(http.StatusNotModified)
			return
		}
		w.Header().Set("Content-Type", a.ContentType)
		w.Header().Set("Content-Length", strconv.Itoa(len(a.Data)))
		_, _ = w.Write(a.Data)
	})
	api.HandleFunc("GET /api/v1/agents/sessions/{id}/messages", func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		p, err := h.agents.Messages(r.Context(), r.PathValue("id"), q.Get("cursor"), atoi(q.Get("limit")))
		if err != nil {
			agentsErr(w, err)
			return
		}
		writeJSON(w, p)
	})
	api.HandleFunc("POST /api/v1/agents/sessions/{id}/messages", func(w http.ResponseWriter, r *http.Request) {
		var in struct {
			ClientID string `json:"clientId"`
			Text     string `json:"text"`
			Origin   string `json:"origin"`
		}
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&in); err != nil {
			writeErr(w, http.StatusBadRequest, err)
			return
		}
		if in.Origin == "" {
			in.Origin = "app"
		}
		res, err := h.agents.Send(r.Context(), r.PathValue("id"), in.ClientID, in.Text, in.Origin)
		if err != nil {
			agentsErr(w, err)
			return
		}
		h.logf("agents: send %s clientId=%s len=%d origin=%s duplicate=%v", res.Entry.SessionID, res.Entry.ClientID,
			res.Entry.Length, res.Entry.Origin, res.Duplicate)
		writeJSON(w, res)
	})
	api.HandleFunc("DELETE /api/v1/agents/sessions/{id}/messages/{clientId}", func(w http.ResponseWriter, r *http.Request) {
		if err := h.agents.DeleteMessage(r.Context(), r.PathValue("id"), r.PathValue("clientId")); err != nil {
			agentsErr(w, err)
			return
		}
		writeJSON(w, map[string]any{"ok": true})
	})
	api.HandleFunc("POST /api/v1/agents/sessions/{id}/read", func(w http.ResponseWriter, r *http.Request) {
		if err := h.agents.MarkRead(r.Context(), r.PathValue("id")); err != nil {
			agentsErr(w, err)
			return
		}
		writeJSON(w, map[string]any{"ok": true})
	})
	api.HandleFunc("GET /api/v1/agents/prefs", func(w http.ResponseWriter, r *http.Request) {
		p, err := h.agents.Prefs(r.Context())
		if err != nil {
			agentsErr(w, err)
			return
		}
		writeJSON(w, p)
	})
	api.HandleFunc("PUT /api/v1/agents/prefs", func(w http.ResponseWriter, r *http.Request) {
		var in agents.Prefs
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20)).Decode(&in); err != nil {
			writeErr(w, http.StatusBadRequest, err)
			return
		}
		p, err := h.agents.PutPrefs(r.Context(), in)
		if err != nil {
			agentsErr(w, err)
			return
		}
		// other apps re-pull the prefs
		h.broadcast(map[string]any{"type": "agents.prefs"})
		writeJSON(w, p)
	})
	api.HandleFunc("GET /api/v1/agents/outbox", func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		writeJSON(w, map[string]any{"outbox": h.agents.Outbox(r.Context(), q.Get("session_id"), atoi(q.Get("limit")))})
	})
}
