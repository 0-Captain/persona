package assistant

import (
	"context"
	"encoding/json"
	"net/http"
	"slices"
	"strings"
	"testing"

	"github.com/nwverse/persona/server/internal/proto"
)

// poolUsesService is a model service with channel gw (launchers gw-claude and gw-codex) on computer m1, and pools
// on it: bg and bg2 (API), review (Claude Code), coding (Codex) and bypass (Claude Code in bypass mode).
func poolUsesService(t *testing.T) (*Service, http.Handler) {
	t.Helper()
	s, f, _ := modelService(t)
	mux := http.Handler(s)
	f.devices = []Device{{ID: "m1", Name: "box-1", Online: true, Home: "/home/u1"}}
	if err := s.store().PutSetting(context.Background(), launchersZshrcKey, map[string][]proto.Launcher{
		"m1": {{Name: "claude", Agent: "claude"}, {Name: "codex", Agent: "codex"}},
	}); err != nil {
		t.Fatal(err)
	}
	if code, raw := launcherCall(t, mux, "PUT", "/api/v1/execution/channels/gw", testChannel); code != 200 {
		t.Fatalf("seed channel: %d %s", code, raw)
	}
	for id, body := range map[string]string{
		"bg":     `{"kind":"api","spec":{"channel":"gw","model":"m1","effort":"low"}}`,
		"bg2":    `{"kind":"api","spec":{"channel":"gw","model":"m1","effort":"high"}}`,
		"review": `{"kind":"node","spec":{"runtime":"claude","channel":"gw","model":"m1"}}`,
		"coding": `{"kind":"node","spec":{"runtime":"codex","channel":"gw","model":"m1"}}`,
		"bypass": `{"kind":"node","spec":{"runtime":"claude","channel":"gw","model":"m1"},"permission_mode":"bypassPermissions"}`,
	} {
		if code, raw := launcherCall(t, mux, "PUT", "/api/v1/execution/pools/"+id, body); code != 200 {
			t.Fatalf("seed pool %s: %d %s", id, code, raw)
		}
	}
	return s, mux
}

func pickPoolFor(t *testing.T, s *Service, id, pool string) (int, string) {
	t.Helper()
	p := purposeOf(t, s, id)
	body, _ := json.Marshal(map[string]any{"revision": p.Revision, "pool": pool})
	if pool == "" {
		body, _ = json.Marshal(map[string]any{"revision": p.Revision, "pool": nil})
	}
	r := modelRequest(s, "PATCH", id, string(body))
	return r.Code, r.Body.String()
}

func resolved(t *testing.T, s *Service, id string) ModelBinding {
	t.Helper()
	b, err := s.resolveModel(context.Background(), id)
	if err != nil {
		t.Fatalf("resolve %s: %v", id, err)
	}
	return b
}

// With nothing set every use runs as before pools: a use under a category follows it, in every group, and a record
// an older hub left at a use's old key stays inert.
func TestPoolUsesDefaultsFollowTheCategory(t *testing.T) {
	s, _ := poolUsesService(t)
	ctx := context.Background()
	for _, id := range []string{"kb", "inbox.triage"} {
		if err := s.store().PutSetting(ctx, modelRecordKey(id), modelRecord{Revision: 1, Binding: ModelBinding{Provider: "launcher.gw-claude", Model: "m1"}}); err != nil {
			t.Fatal(err)
		}
	}
	for use, category := range map[string]string{"kb.compress": "kb", "assistant.title": "kb", "inbox.judge": "inbox.triage", purposeInfoTag: "inbox.triage", "schedule": "assistant"} {
		if !poolOnlyUse(use) {
			t.Errorf("%s is not a pool-only use", use)
		}
		// What a hub from before left under model_config.<use> is not read.
		if err := s.store().PutSetting(ctx, modelKey(use), modelRecord{Revision: 3, Binding: ModelBinding{Provider: "launcher.gw-codex", Model: "stale"}}); err != nil {
			t.Fatal(err)
		}
		got, want := resolved(t, s, use), resolved(t, s, category)
		got.Effort, want.Effort = "", "" // triage's effort default is the category's alone
		if got != want {
			t.Errorf("%s = %+v, want its category %s's %+v", use, got, category, want)
		}
		if p := purposeOf(t, s, use); len(p.Fields) != 1 || p.Fields[0] != "pool" || p.Revision != 0 {
			t.Errorf("%s: fields %v revision %d, want only a pool to pick, on a record of its own", use, p.Fields, p.Revision)
		}
	}
	for _, use := range []string{"inbox.agent", purposeSupervise, purposeMeetingRoom, purposeMeetingMinutes} {
		if poolOnlyUse(use) {
			t.Errorf("%s was set apart before pools: it keeps its provider fields", use)
		}
	}
}

// A use that names a pool runs on its first candidate, read when it runs: an edit of the pool reaches every use that
// names it and every use that follows one.
func TestPoolUsesFollowThePoolsEdits(t *testing.T) {
	s, mux := poolUsesService(t)
	if code, raw := pickPoolFor(t, s, "kb", "bg"); code != 200 {
		t.Fatalf("kb on bg: %d %s", code, raw)
	}
	for _, id := range []string{"kb", "kb.compress", purposeMeetingMinutes} {
		if b := resolved(t, s, id); b.Pool != "bg" || b.Model != "m1" || b.Effort != "low" || !strings.HasPrefix(b.Provider, "launcher.gw-") {
			t.Errorf("%s = %+v, want bg's first candidate", id, b)
		}
	}
	if rec, _ := s.modelRecord(context.Background(), "kb"); rec.Binding != (ModelBinding{Pool: "bg"}) {
		t.Errorf("model_config.kb = %+v, want the pool alone", rec.Binding)
	}
	if code, raw := launcherCall(t, mux, "PUT", "/api/v1/execution/pools/bg", `{"kind":"api","spec":{"channel":"gw","model":"m1","effort":"high"}}`); code != 200 {
		t.Fatalf("edit bg: %d %s", code, raw)
	}
	for _, id := range []string{"kb", "kb.compress"} {
		if b := resolved(t, s, id); b.Effort != "high" {
			t.Errorf("%s = %+v after bg's edit, want its new effort", id, b)
		}
	}
	// A use set apart names its own pool; following the category again is a null pool.
	if code, raw := pickPoolFor(t, s, "kb.compress", "bg2"); code != 200 {
		t.Fatalf("kb.compress on bg2: %d %s", code, raw)
	}
	if b := resolved(t, s, "kb.compress"); b.Pool != "bg2" {
		t.Errorf("kb.compress = %+v, want bg2", b)
	}
	if code, raw := pickPoolFor(t, s, "kb.compress", ""); code != 200 {
		t.Fatalf("kb.compress back to its category: %d %s", code, raw)
	}
	if b := resolved(t, s, "kb.compress"); b.Pool != "bg" {
		t.Errorf("kb.compress = %+v, want kb's bg again", b)
	}
}

// A use that names its own pool keeps it when a default slot changes; the slot still writes the ones that name none.
func TestPoolUsesKeepTheirPoolAcrossSlots(t *testing.T) {
	s, mux := poolUsesService(t)
	if code, raw := pickPoolFor(t, s, "translate", "bg"); code != 200 {
		t.Fatalf("translate on bg: %d %s", code, raw)
	}
	if code, raw := launcherCall(t, mux, "PUT", "/api/v1/execution/pools/slots", `{"background":"bg2"}`); code != 200 {
		t.Fatalf("background slot: %d %s", code, raw)
	}
	if rec, _ := s.modelRecord(context.Background(), "translate"); rec.Binding != (ModelBinding{Pool: "bg"}) {
		t.Errorf("model_config.translate = %+v after the slot changed, want its own bg", rec.Binding)
	}
	if rec, _ := s.modelRecord(context.Background(), "kb"); rec.Binding.Provider == "" || rec.Binding.Effort != "high" {
		t.Errorf("model_config.kb = %+v, want the slot's pool written as before", rec.Binding)
	}
}

// A pool's candidate says what runs, never how a use runs it: a use keeps its own permission mode, and one with
// none never takes a candidate's bypass mode.
func TestPoolUsesKeepTheirPermissionMode(t *testing.T) {
	s, _ := poolUsesService(t)
	if code, raw := pickPoolFor(t, s, "agent.new", "bypass"); code != 200 {
		t.Fatalf("agent.new on bypass: %d %s", code, raw)
	}
	for _, id := range []string{"agent.new", purposeAgent} {
		if b := resolved(t, s, id); b.PermissionMode != "" || b.Pool != "bypass" {
			t.Errorf("%s = %+v, want the pool's launcher without its bypass mode", id, b)
		}
	}
	p := purposeOf(t, s, purposeAgent)
	if r := modelRequest(s, "PATCH", purposeAgent, `{"revision":`+jsonInt(p.Revision)+`,"pool":"review","permission_mode":"acceptEdits"}`); r.Code != 200 {
		t.Fatalf("AI twin on review in acceptEdits: %d %s", r.Code, r.Body.String())
	}
	if b := resolved(t, s, purposeAgent); b.PermissionMode != "acceptEdits" || b.Pool != "review" {
		t.Errorf("AI twin = %+v, want review in its own acceptEdits", b)
	}
}

// What a use may run on is checked when it picks a pool, when the pool is edited and when it runs.
func TestPoolUsesAreHeldToTheirRules(t *testing.T) {
	s, mux := poolUsesService(t)
	ctx := context.Background()
	for _, c := range []struct{ id, body, why string }{
		{purposeMeetingRoom, `"pool":"coding"`, "the In-meeting conversation runs on Claude Code only"},
		{"kb.compress", `"provider":"launcher.gw-claude"`, "a pool-only use names no provider"},
		{"kb", `"pool":"bg","provider":"launcher.gw-claude"`, "a pool and a provider at once"},
		{"kb", `"pool":"nothing-here"`, "no such pool"},
		{"kb", `"pool":"api-inbox-triage"`, "a pool that is not saved"},
	} {
		p := purposeOf(t, s, c.id)
		if r := modelRequest(s, "PATCH", c.id, `{"revision":`+jsonInt(p.Revision)+`,`+c.body+`}`); r.Code != 400 {
			t.Errorf("%s: %s = %d %s, want 400", c.why, c.body, r.Code, r.Body.String())
		}
	}
	// A pool of other computers cannot serve the main chat, which runs on its own.
	if code, raw := launcherCall(t, mux, "PUT", "/api/v1/execution/pools/elsewhere", `{"kind":"node","member_mode":"explicit","machines":["m1"],"spec":{"runtime":"claude","channel":"gw","model":"m1"}}`); code != 200 {
		t.Fatalf("seed pool elsewhere: %d %s", code, raw)
	}
	if code, raw := pickPoolFor(t, s, "assistant", "elsewhere"); code != 400 {
		t.Errorf("main chat on a pool without its computer = %d %s, want 400", code, raw)
	}

	// An edit that leaves a use naming the pool nothing it may run on is refused, naming the use.
	if code, raw := pickPoolFor(t, s, "agent.new", "review"); code != 200 {
		t.Fatalf("agent.new on review: %d %s", code, raw)
	}
	if code, raw := launcherCall(t, mux, "PUT", "/api/v1/execution/pools/review", `{"kind":"node","launcher":"gone-launcher","spec":{"model":"m1"}}`); code != 400 || !strings.Contains(raw, purposeOf(t, s, "agent.new").Name) {
		t.Errorf("edit review onto a launcher that is gone = %d %s, want 400 naming New Agents", code, raw)
	}

	// When it runs: a record that names a pool the use cannot run on does not run on something else, and Settings
	// shows why instead of failing.
	if err := s.store().PutSetting(ctx, modelRecordKey(purposeMeetingRoom), modelRecord{Revision: 1, Binding: ModelBinding{Pool: "coding"}}); err != nil {
		t.Fatal(err)
	}
	if b, err := s.resolveModel(ctx, purposeMeetingRoom); err == nil {
		t.Errorf("meeting room on Codex resolved to %+v, want an error", b)
	}
	if err := s.store().PutSetting(ctx, modelRecordKey("kb"), modelRecord{Revision: 1, Binding: ModelBinding{Pool: "gone"}}); err != nil {
		t.Fatal(err)
	}
	r := modelRequest(s, "GET", "", "")
	if r.Code != 200 {
		t.Fatalf("GET model-config with a pool that is gone = %d %s", r.Code, r.Body.String())
	}
	if p := purposeOf(t, s, "kb"); !strings.Contains(p.Status, "gone") {
		t.Errorf("kb's status = %q, want the missing pool named", p.Status)
	}
}

// A pool a use names is not deleted or rolled away; once no use names it, it is.
func TestPoolUsesProtectTheirPool(t *testing.T) {
	s, mux := poolUsesService(t)
	if code, raw := pickPoolFor(t, s, "inbox.judge", "bg2"); code != 200 {
		t.Fatalf("inbox.judge on bg2: %d %s", code, raw)
	}
	code, raw := launcherCall(t, mux, "DELETE", "/api/v1/execution/pools/bg2", "")
	if code != 409 || !strings.Contains(raw, `"code":"pool_in_use"`) || !strings.Contains(raw, purposeOf(t, s, "inbox.judge").Name) {
		t.Errorf("DELETE a pool in use = %d %s, want 409 naming the use", code, raw)
	}
	// A rollback point from before bg2 was saved.
	code, raw = launcherCall(t, mux, "GET", "/api/v1/execution/pools", "")
	var catalog proto.ExecutionPoolCatalogView
	if code != 200 || json.Unmarshal([]byte(raw), &catalog) != nil {
		t.Fatalf("GET pools = %d %s", code, raw)
	}
	before := int64(-1)
	for _, p := range catalog.Rollbacks {
		if !slices.Contains(p.IDs, "bg2") {
			before = p.Revision
			break
		}
	}
	if before < 0 {
		t.Fatalf("no rollback point without bg2: %+v", catalog.Rollbacks)
	}
	code, raw = launcherCall(t, mux, "POST", "/api/v1/execution/pools/rollback", `{"revision":`+jsonInt(before)+`}`)
	if code != 409 || !strings.Contains(raw, `"code":"pool_in_use"`) {
		t.Errorf("rolling bg2 away = %d %s, want 409", code, raw)
	}
	if b := resolved(t, s, "inbox.judge"); b.Pool != "bg2" {
		t.Errorf("inbox.judge = %+v, want bg2 still", b)
	}
	if code, raw := pickPoolFor(t, s, "inbox.judge", ""); code != 200 {
		t.Fatalf("inbox.judge back to Sorting: %d %s", code, raw)
	}
	if code, raw := launcherCall(t, mux, "DELETE", "/api/v1/execution/pools/bg2", ""); code != 200 {
		t.Errorf("DELETE a pool no use names = %d %s", code, raw)
	}
}

// An older app that edits the model or effort it is shown turns the pool's pick into the use's own.
func TestPoolUsesOlderAppEdit(t *testing.T) {
	s, _ := poolUsesService(t)
	if code, raw := pickPoolFor(t, s, "kb", "bg"); code != 200 {
		t.Fatalf("kb on bg: %d %s", code, raw)
	}
	before := resolved(t, s, "kb")
	p := purposeOf(t, s, "kb")
	if r := modelRequest(s, "PATCH", "kb", `{"revision":`+jsonInt(p.Revision)+`,"effort":"high"}`); r.Code != 200 {
		t.Fatalf("an older app's effort: %d %s", r.Code, r.Body.String())
	}
	rec, _ := s.modelRecord(context.Background(), "kb")
	if want := (ModelBinding{Provider: before.Provider, Model: before.Model, Effort: "high"}); rec.Binding != want {
		t.Errorf("model_config.kb = %+v, want %+v", rec.Binding, want)
	}
}

// A use on a pool with nothing it may run on is its status, not a failure: deleting or hiding a provider still
// lists the uses on it (review: providerModelUses answered 500).
func TestPoolUsesUnfitPoolDoesNotFailProviderUses(t *testing.T) {
	s, _ := poolUsesService(t)
	ctx := context.Background()
	// The in-meeting conversation on a Codex pool (no route accepts it; a store from elsewhere might hold it).
	if err := s.store().PutSetting(ctx, modelRecordKey(purposeMeetingRoom), modelRecord{Revision: 1, Binding: ModelBinding{Pool: "coding"}}); err != nil {
		t.Fatal(err)
	}
	if _, err := s.resolveModel(ctx, purposeMeetingRoom); !poolUnusable(err) {
		t.Fatalf("meeting.room on coding: %v, want its pool unusable", err)
	}
	uses, err := s.providerModelUses(ctx, "launcher.gw-codex")
	if err != nil {
		t.Fatalf("provider uses: %v", err)
	}
	if slices.Contains(uses, purposeName(s.requestCtxLang(ctx), purposeMeetingRoom)) {
		t.Errorf("meeting.room runs on nothing, yet listed: %v", uses)
	}
}
