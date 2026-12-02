package extmgr

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nwverse/persona/sdk/go/wire"
	"github.com/nwverse/persona/server/internal/extension"
	"github.com/nwverse/persona/server/internal/identity"
	"github.com/nwverse/persona/server/internal/proto"
)

// sessionBadgesForTest is the test extension's ui.session_badges: a badge for each session it is asked about (its
// state), one too long and one for a session it was not asked about; the sessions it was asked about go to
// EXAMPLE_UI_ASKED.
func sessionBadgesForTest(params json.RawMessage) (any, error) {
	var p extension.SessionBadgesParams
	if err := json.Unmarshal(params, &p); err != nil {
		return nil, err
	}
	if path := os.Getenv("EXAMPLE_UI_ASKED"); path != "" {
		f, err := os.OpenFile(path, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o600)
		if err == nil {
			for _, s := range p.Sessions {
				_, _ = fmt.Fprintln(f, s.MachineID+"/"+s.SessionID)
			}
			_ = f.Close()
		}
	}
	badges := []map[string]any{{"machine_id": "box1", "session_id": "not-asked", "text": "x"}}
	for _, s := range p.Sessions {
		text := "ok:" + s.State
		if s.SessionID == "long" {
			text = strings.Repeat("长", extension.SessionBadgeTextMost+1)
		}
		badges = append(badges, map[string]any{"machine_id": s.MachineID, "session_id": s.SessionID, "text": text, "tone": "positive",
			"tooltip": p.Locale + " " + s.Title})
	}
	return map[string]any{"badges": badges}, nil
}

// sessionsPackage is the test extension with a session_section and a session_badge.
func sessionsPackage(t *testing.T, asked string) string {
	dir := t.TempDir()
	self, _ := os.Executable()
	_ = os.MkdirAll(filepath.Join(dir, "bin"), 0o755)
	_ = os.WriteFile(filepath.Join(dir, "bin", "ui"), []byte(fmt.Sprintf("#!/bin/sh\nEXAMPLE_UI_ID=example-sessions EXAMPLE_UI_ASKED=%q PERSONA_TEST_PLUGIN=ui exec %q \"$@\"\n", asked, self)), 0o755)
	manifest := fmt.Sprintf(`{"manifest_version": 1, "id": "example-sessions", "name": "Example Sessions", "version": "1.0.0",
		"engines": {"plugin_protocol": 1}, "runtime": {"command": {%q: "bin/ui"}}, "activation_events": ["on_startup"],
		"contributes": {"ui": [{"id": "sess", "title": "评审", "placement": "session_section"},
		                       {"id": "tag", "title": "CI", "placement": "session_badge"},
		                       {"id": "nav", "title": "用量", "placement": "nav_page"}]}}`, runtime.GOOS+"-"+runtime.GOARCH)
	_ = os.WriteFile(filepath.Join(dir, extension.ManifestFile), []byte(manifest), 0o644)
	return dir
}

// testSessions are box1's sessions as the apps get them (the assistant's decorated rows, Options.SessionsAsShown):
// three shown, and one of each kind hidden from extensions.
func testSessions() []proto.Session {
	hidden := proto.Session{SessionID: "folder-hidden", Title: "hidden folder", Cwd: "/work/hidden", State: proto.StateIdle}
	hidden.SetHiddenByDirectory(true)
	deleted := proto.Session{SessionID: "gone", Title: "Deleted chat", Cwd: "/work/gone", State: proto.StateIdle}
	deleted.SetDeleted(true)
	return []proto.Session{
		{SessionID: "s1", Title: "Fix the build", Agent: "codex", Cwd: "/work/app", State: proto.StateWorking},
		{SessionID: "s2", Title: "Write docs", Cwd: "/work/docs"},
		{SessionID: "long", Title: "Long badge", Cwd: "/work/long", State: proto.StateIdle},
		{SessionID: "assistant", Title: "Chat", Cwd: "/home/me/.persona/assistant", Assistant: true, State: proto.StateIdle},
		{SessionID: "guest", Title: "A guest's question", Cwd: "/home/me/.persona/state/guest-meeting/g1", Assistant: true, State: proto.StateIdle},
		{SessionID: "health", Title: "Health", Cwd: "/home/me/.persona/health", Space: "health", State: proto.StateIdle},
		{SessionID: "space-dir", Title: "Space by its folder", Cwd: "/home/me/.persona/tracks/travel/notes", State: proto.StateIdle},
		hidden,
		deleted,
	}
}

// nodeRows are testSessions as box1's node lists them (devices.FindSession): none of the marks that hide a session
// (the node clears Assistant; Space, a folder's Hide, deletion and State are the assistant's).
func nodeRows() []proto.Session {
	var out []proto.Session
	for _, s := range testSessions() {
		out = append(out, proto.Session{SessionID: s.SessionID, Title: s.Title, Agent: s.Agent, Cwd: s.Cwd})
	}
	return out
}

// showSessions gives h the assistant's rows of computer machine (Options.SessionsAsShown), and counts its reads.
func showSessions(h *Manager, machine string, rows []proto.Session) *atomic.Int32 {
	var reads atomic.Int32
	h.opts.SessionsAsShown = func(_ context.Context, m string, ids []string) []proto.Session {
		reads.Add(1)
		var out []proto.Session
		for _, s := range rows {
			if m == machine && slices.Contains(ids, s.SessionID) {
				out = append(out, s)
			}
		}
		return out
	}
	return &reads
}

// Who an extension may be told of: an Agent session, never an assistant or guest conversation, a space's (by its
// space or its folder), one in a folder set to Hide or a deleted one.
func TestSessionShownToExtensions(t *testing.T) {
	if !identity.InSpace(testSessions()[6].Cwd) || testSessions()[6].Space != "" {
		t.Fatal("the folder test needs a space's folder and no space of its own")
	}
	for _, s := range testSessions() {
		want := s.SessionID == "s1" || s.SessionID == "s2" || s.SessionID == "long"
		if got := sessionShownToExtensions(&s); got != want {
			t.Fatalf("%s: shown %v, want %v", s.SessionID, got, want)
		}
	}
	if u := uiSessionOf("box1", &testSessions()[1]); u.Agent != "claude" || u.State != proto.StateUnknown || u.MachineID != "box1" {
		t.Fatalf("a row saying no agent or state: %+v", u)
	}
}

// The badges of one list: each source asked once for the sessions it has no kept answer for, all at once; a slow or
// failing source and a badge the apps do not draw leave nothing; answers are kept until the session reads otherwise,
// the time passes or the extension is forgotten.
func TestSessionBadgesCollect(t *testing.T) {
	sessions := []extension.UISession{
		{MachineID: "m", SessionID: "a", Title: "A", Agent: "claude", Cwd: "/a", State: "working"},
		{MachineID: "m", SessionID: "b", Title: "B", Agent: "codex", Cwd: "/b", State: "idle"},
	}
	var quick, slow, failing atomic.Int32
	var askedMu sync.Mutex
	var asked [][]string
	sources := []sessionBadgeSource{
		{extension: "quick", name: "Quick", contribution: "ci", revision: "1", ask: func(_ context.Context, p extension.SessionBadgesParams) (extension.SessionBadgesResult, error) {
			quick.Add(1)
			var ids []string
			res := extension.SessionBadgesResult{}
			for _, s := range p.Sessions {
				ids = append(ids, s.SessionID)
				if s.SessionID == "a" {
					res.Badges = append(res.Badges, extension.SessionBadgeAnswer{MachineID: s.MachineID, SessionID: s.SessionID, Text: "CI " + s.State, Tone: "caution", Tooltip: p.Locale})
				}
			}
			res.Badges = append(res.Badges,
				extension.SessionBadgeAnswer{MachineID: "m", SessionID: "a", Text: "twice"},
				extension.SessionBadgeAnswer{MachineID: "m", SessionID: "z", Text: "not asked"},
				extension.SessionBadgeAnswer{MachineID: "m", SessionID: "b", Text: strings.Repeat("x", extension.SessionBadgeTextMost+1)})
			askedMu.Lock()
			asked = append(asked, ids)
			askedMu.Unlock()
			return res, nil
		}},
		{extension: "slow", contribution: "late", revision: "1", ask: func(ctx context.Context, p extension.SessionBadgesParams) (extension.SessionBadgesResult, error) {
			slow.Add(1)
			select {
			case <-ctx.Done():
				return extension.SessionBadgesResult{}, ctx.Err()
			case <-time.After(5 * time.Second):
				return extension.SessionBadgesResult{Badges: []extension.SessionBadgeAnswer{{MachineID: "m", SessionID: "a", Text: "late"}}}, nil
			}
		}},
		{extension: "failing", contribution: "broken", revision: "1", ask: func(context.Context, extension.SessionBadgesParams) (extension.SessionBadgesResult, error) {
			failing.Add(1)
			return extension.SessionBadgesResult{}, errors.New("broken")
		}},
	}
	var c sessionBadgeCache
	now := time.Date(2026, 12, 1, 9, 0, 0, 0, time.UTC)
	clock := func() time.Time { return now }
	var logged []string
	var logMu sync.Mutex
	logf := func(f string, a ...any) { logMu.Lock(); logged = append(logged, fmt.Sprintf(f, a...)); logMu.Unlock() }

	start := time.Now()
	got := c.collect(context.Background(), sources, sessions, "ja", clock, logf)
	if took := time.Since(start); took > sessionBadgesTimeout+300*time.Millisecond || took < sessionBadgeCallTimeout-100*time.Millisecond {
		t.Fatalf("the batch waits for the slow source at most its own time: %v", took)
	}
	want := []wire.SessionBadge{{Extension: "quick", ExtensionName: "Quick", Contribution: "ci", MachineID: "m", SessionID: "a", Text: "CI working", Tone: "caution", Tooltip: "ja"}}
	if fmt.Sprint(got) != fmt.Sprint(want) {
		t.Fatalf("only the quick source's valid badge: %+v", got)
	}
	logMu.Lock()
	if !strings.Contains(strings.Join(logged, "\n"), "3 badges the apps cannot draw") || !strings.Contains(strings.Join(logged, "\n"), "broken") {
		t.Fatalf("what was left out is logged: %v", logged)
	}
	logMu.Unlock()

	// the same list again: the quick source's answers are kept (a session it had nothing for too); the slow and the
	// failing one failed, so they are not asked for sessionBadgeBackoff, and the list does not wait for them
	now = now.Add(10 * time.Second)
	start = time.Now()
	if got := c.collect(context.Background(), sources, sessions, "ja", clock, nil); fmt.Sprint(got) != fmt.Sprint(want) {
		t.Fatalf("kept: %+v", got)
	}
	if took := time.Since(start); took > 200*time.Millisecond {
		t.Fatalf("nobody to ask: at once, %v", took)
	}
	if quick.Load() != 1 || slow.Load() != 1 || failing.Load() != 1 {
		t.Fatalf("calls: quick %d slow %d failing %d", quick.Load(), slow.Load(), failing.Load())
	}
	// forgetting an extension (ui.invalidate, a restart) ends its backoff
	c.forget("failing", "")
	if c.collect(context.Background(), sources[2:], sessions, "ja", clock, nil); failing.Load() != 2 {
		t.Fatalf("forgotten, asked again: %d", failing.Load())
	}
	failingSource := sources[2]
	sources = sources[:1] // without the slow and the failing one from here

	// a session that reads otherwise is asked about again, alone
	changed := slices.Clone(sessions)
	changed[0].State = "idle"
	got = c.collect(context.Background(), sources, changed, "ja", clock, nil)
	if len(got) != 1 || got[0].Text != "CI idle" || quick.Load() != 2 || fmt.Sprint(asked[1]) != "[a]" {
		t.Fatalf("a changed session is asked about again: %+v %d %v", got, quick.Load(), asked)
	}
	// another language is another answer
	if c.collect(context.Background(), sources, changed, "en", clock, nil); quick.Load() != 3 {
		t.Fatalf("another language: %d", quick.Load())
	}
	// after sessionBadgeKeep, and after forget, it is asked again
	now = now.Add(sessionBadgeKeep)
	if c.collect(context.Background(), sources, changed, "ja", clock, nil); quick.Load() != 4 {
		t.Fatalf("expired: %d", quick.Load())
	}
	// ui.invalidate of another contribution keeps the answers; of this one (or of everything) drops them
	c.forget("quick", "other")
	if c.collect(context.Background(), sources, changed, "ja", clock, nil); quick.Load() != 4 {
		t.Fatalf("another contribution forgotten: %d", quick.Load())
	}
	c.forget("quick", "ci")
	if c.collect(context.Background(), sources, changed, "ja", clock, nil); quick.Load() != 5 {
		t.Fatalf("forgotten: %d", quick.Load())
	}
	// the backoff ends after sessionBadgeBackoff (the failing source last failed 40 s ago)
	if c.collect(context.Background(), []sessionBadgeSource{failingSource}, sessions, "ja", clock, nil); failing.Load() != 3 {
		t.Fatalf("after the backoff, asked again: %d", failing.Load())
	}
	// a caller that went away is not the extension's failure
	now = now.Add(sessionBadgeBackoff)
	gone, cancelGone := context.WithCancel(context.Background())
	cancelGone()
	c.collect(gone, []sessionBadgeSource{failingSource}, sessions, "ja", clock, nil)
	waitLong(t, "the call ends", func() bool { return failing.Load() == 4 })
	time.Sleep(50 * time.Millisecond) // past its fail
	if c.backingOff(sessionBadgeSourceKey{"failing", "broken", "1"}, now) {
		t.Fatal("a call the caller cut short starts no backoff")
	}

	// an answer on its way when the extension said ui.invalidate is drawn, never kept
	var racing atomic.Int32
	raced := sessionBadgeSource{extension: "racing", contribution: "ci", revision: "1", ask: func(_ context.Context, p extension.SessionBadgesParams) (extension.SessionBadgesResult, error) {
		if racing.Add(1) == 1 {
			c.forget("racing", "") // the invalidate comes while the old answer is on its way
		}
		return extension.SessionBadgesResult{Badges: []extension.SessionBadgeAnswer{{MachineID: "m", SessionID: "a", Text: "old"}}}, nil
	}}
	if got := c.collect(context.Background(), []sessionBadgeSource{raced}, sessions[:1], "ja", clock, nil); len(got) != 1 || got[0].Text != "old" {
		t.Fatalf("drawn: %+v", got)
	}
	if c.collect(context.Background(), []sessionBadgeSource{raced}, sessions[:1], "ja", clock, nil); racing.Load() != 2 {
		t.Fatalf("not kept, asked again: %d", racing.Load())
	}
	if c.collect(context.Background(), []sessionBadgeSource{raced}, sessions[:1], "ja", clock, nil); racing.Load() != 2 {
		t.Fatalf("an answer after it is kept: %d", racing.Load())
	}
	if got := c.collect(context.Background(), nil, sessions, "ja", clock, nil); got == nil || len(got) != 0 {
		t.Fatalf("no sources: an empty list, not null: %#v", got)
	}
}

// The session slots end to end: listed only by placement; never from the node's own rows; a section drawn for a shown
// session with its fields, 404 for a hidden or unknown one; the badges of a list asked once, hidden sessions never
// sent to the extension, kept until ui.invalidate names them, at most 100 sessions, full devices only.
func TestSessionSlotsRoutes(t *testing.T) {
	h, _ := extensionTestHub(t)
	keepSessions(t, h)
	m := &Machine{cfg: MachineConfig{ID: "box1", Name: "Studio"}}
	h.machines, h.byID["box1"] = append(h.machines, m), m
	listSessions(h, "box1", nodeRows()) // what the devices keep: the slots never read it
	mux := h.routes()
	master := h.cfg.Token
	asked := filepath.Join(t.TempDir(), "asked")
	_, pv := call(t, mux, "POST", "/api/v1/extensions/-/preview", master, `{"source": "dir:`+sessionsPackage(t, asked)+`"}`)
	if shown := fmt.Sprint(pv["permissions"]); !strings.Contains(shown, "Agent 会话页里的一节") || !strings.Contains(shown, "Agent 列表里会话上的短标签") {
		t.Fatalf("the session slots are shown before installing: %v", shown)
	}
	if code, out := call(t, mux, "POST", "/api/v1/extensions/-/install", master, fmt.Sprintf(`{"preview_id": %q, "permissions_digest": %q}`, pv["preview_id"], pv["permissions_digest"])); code != 200 {
		t.Fatalf("install: %d %v", code, out)
	}
	waitLong(t, "the extension up", func() bool {
		hp := h.extensions.get("example-sessions")
		return hp != nil && hp.proc != nil && hp.proc.Ready()
	})

	_, all := call(t, mux, "GET", "/api/v1/extensions/-/ui", master, "")
	if list := fmt.Sprint(all["ui"]); !strings.Contains(list, "id:nav") || strings.Contains(list, "session_") {
		t.Fatalf("without a placement, no session slot (an older app never meets them): %s", list)
	}
	for placement, id := range map[string]string{"session_section": "id:sess", "session_badge": "id:tag"} {
		_, places := call(t, mux, "GET", "/api/v1/extensions/-/ui?placement="+placement, master, "")
		if list := fmt.Sprint(places["ui"]); !strings.Contains(list, id) || strings.Contains(list, "id:nav") {
			t.Fatalf("%s: %s", placement, list)
		}
	}

	// without the assistant's rows, nothing is shown: the node's rows lack the marks that hide a session
	if code, out := call(t, mux, "POST", "/api/v1/extensions/example-sessions/-/ui/sess", master, `{"context": {"machine": "box1", "session": "s1"}}`); code != 404 {
		t.Fatalf("no rows as the apps get them: %d %v", code, out)
	}
	if code, out := call(t, mux, "POST", "/api/v1/extensions/-/session-badges", master, `{"sessions": [{"machine_id": "box1", "session_id": "s1"}, {"machine_id": "box1", "session_id": "assistant"}]}`); code != 200 || fmt.Sprint(out["badges"]) != "[]" {
		t.Fatalf("no rows as the apps get them, no badges: %d %v", code, out)
	}
	if sent, _ := os.ReadFile(asked); len(sent) != 0 {
		t.Fatalf("the extension was told of a node's row: %q", sent)
	}
	reads := showSessions(h, "box1", testSessions())

	code, out := call(t, mux, "POST", "/api/v1/extensions/example-sessions/-/ui/sess", master, `{"context": {"machine": "box1", "session": "s1"}}`)
	if code != 200 || !strings.Contains(fmt.Sprint(out["view"]), "box1|s1|Fix the build|codex|/work/app|working") {
		t.Fatalf("drawn for the session: %d %v", code, out)
	}
	if code, out := call(t, mux, "POST", "/api/v1/extensions/example-sessions/-/ui/sess", master, `{"context": {"machine": "Studio", "session": "s2"}}`); code != 200 ||
		!strings.Contains(fmt.Sprint(out["view"]), "box1|s2|Write docs|claude|/work/docs|unknown") {
		t.Fatalf("the computer by its name, a row saying no agent or state: %d %v", code, out)
	}
	var notFound []string
	for _, ctx := range []string{`{}`, `{"machine": "box1"}`, `{"machine": "box1", "session": "nosuch"}`, `{"machine": "nosuch", "session": "s1"}`,
		`{"machine": "box1", "session": "assistant"}`, `{"machine": "box1", "session": "guest"}`, `{"machine": "box1", "session": "health"}`,
		`{"machine": "box1", "session": "space-dir"}`, `{"machine": "box1", "session": "folder-hidden"}`, `{"machine": "box1", "session": "gone"}`} {
		code, out := call(t, mux, "POST", "/api/v1/extensions/example-sessions/-/ui/sess", master, `{"context": `+ctx+`}`)
		if code != 404 || out["code"] != "not_found" {
			t.Fatalf("%s: 404 not_found as for a session that does not exist: %d %v", ctx, code, out)
		}
		notFound = append(notFound, fmt.Sprint(out["error"]))
	}
	if len(slices.Compact(slices.Clone(notFound[2:]))) != 1 {
		t.Fatalf("a hidden session answers as a missing one: %v", notFound)
	}
	if code, out := call(t, mux, "POST", "/api/v1/extensions/example-sessions/-/ui/tag", master, `{"context": {"machine": "box1", "session": "s1"}}`); code != 400 || out["code"] != "bad_request" {
		t.Fatalf("a session_badge is never drawn: %d %v", code, out)
	}

	refs := `{"sessions": [{"machine_id": "box1", "session_id": "s1"}, {"machine_id": "box1", "session_id": "assistant"},
		{"machine_id": "box1", "session_id": "health"}, {"machine_id": "box1", "session_id": "folder-hidden"},
		{"machine_id": "box1", "session_id": "guest"}, {"machine_id": "box1", "session_id": "space-dir"}, {"machine_id": "box1", "session_id": "gone"},
		{"machine_id": "box1", "session_id": "nosuch"}, {"machine_id": "nosuch", "session_id": "s1"},
		{"machine_id": "box1", "session_id": "long"}, {"machine_id": "box1", "session_id": "s2"}, {"machine_id": "box1", "session_id": "s1"}]}`
	reads.Store(0)
	code, out = call(t, mux, "POST", "/api/v1/extensions/-/session-badges", master, refs)
	if code != 200 || reads.Load() != 1 {
		t.Fatalf("badges, the computer's rows read once: %d %v %d", code, out, reads.Load())
	}
	var badges wire.SessionBadges
	raw, _ := json.Marshal(out)
	_ = json.Unmarshal(raw, &badges)
	var got []string
	for _, b := range badges.Badges {
		got = append(got, strings.Join([]string{b.Extension, b.ExtensionName, b.Contribution, b.MachineID, b.SessionID, b.Text, b.Tone}, "|"))
	}
	if strings.Join(got, "\n") != "example-sessions|Example Sessions|tag|box1|s1|ok:working|positive\nexample-sessions|Example Sessions|tag|box1|s2|ok:unknown|positive" {
		t.Fatalf("the shown sessions' badges, in the request's order: %v", got)
	}
	sent, _ := os.ReadFile(asked)
	if strings.Join(strings.Fields(string(sent)), ",") != "box1/s1,box1/long,box1/s2" {
		t.Fatalf("only the shown sessions are sent, each once: %q", sent)
	}
	// asked again: kept, the extension is not asked
	if code, _ := call(t, mux, "POST", "/api/v1/extensions/-/session-badges", master, refs); code != 200 {
		t.Fatal(code)
	}
	if again, _ := os.ReadFile(asked); string(again) != string(sent) {
		t.Fatalf("a list drawn again asks no one: %q", again)
	}
	// ui.invalidate of another contribution keeps the badges; of the session_badge one, they are asked for again
	rt := h.extensions.runtimeAt("example-sessions")
	rt.proc.Spec().OnEvent("ui.invalidate", json.RawMessage(`{"contribution":"nav"}`))
	if code, _ := call(t, mux, "POST", "/api/v1/extensions/-/session-badges", master, refs); code != 200 {
		t.Fatal(code)
	}
	if again, _ := os.ReadFile(asked); string(again) != string(sent) {
		t.Fatalf("another contribution's invalidate keeps the badges: %q", again)
	}
	rt.proc.Spec().OnEvent("ui.invalidate", json.RawMessage(`{"contribution":"tag"}`))
	if code, _ := call(t, mux, "POST", "/api/v1/extensions/-/session-badges", master, refs); code != 200 {
		t.Fatal(code)
	}
	if again, _ := os.ReadFile(asked); strings.Join(strings.Fields(string(again)), ",") != "box1/s1,box1/long,box1/s2,box1/s1,box1/long,box1/s2" {
		t.Fatalf("the badges' invalidate asks again: %q", again)
	}

	var many []string
	for i := range extension.SessionBadgesMost + 1 {
		many = append(many, fmt.Sprintf(`{"machine_id": "box1", "session_id": "s%d"}`, i))
	}
	if code, out := call(t, mux, "POST", "/api/v1/extensions/-/session-badges", master, `{"sessions": [`+strings.Join(many, ",")+`]}`); code != 400 || out["code"] != "bad_request" {
		t.Fatalf("101 sessions: %d %v", code, out)
	}
	if code, _ := call(t, mux, "POST", "/api/v1/extensions/-/session-badges", master, `{"sessions": [`+strings.Join(many[:extension.SessionBadgesMost], ",")+`]}`); code != 200 {
		t.Fatalf("100 sessions: %d", code)
	}
	if code, out := call(t, mux, "POST", "/api/v1/extensions/-/session-badges", master, `{"sessions": []}`); code != 200 || fmt.Sprint(out["badges"]) != "[]" {
		t.Fatalf("none: %d %v", code, out)
	}
	for _, role := range []string{roleAnswer, "readonly", "scoped", "extension"} {
		if code, _ := call(t, mux, "POST", "/api/v1/extensions/-/session-badges", deviceToken("dev-"+role, role), refs); code != http.StatusForbidden {
			t.Fatalf("a %s device: %d", role, code)
		}
	}
}
