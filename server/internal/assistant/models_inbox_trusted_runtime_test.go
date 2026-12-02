package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"sync"
	"testing"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/devices"
	"github.com/nwverse/persona/server/internal/devicewire"
	"github.com/nwverse/persona/server/internal/i18n"
	"github.com/nwverse/persona/server/internal/nodeproto"
	"github.com/nwverse/persona/server/internal/proto"
	"github.com/nwverse/persona/server/internal/rpc"
)

const trustedRuntimeSource = "example-runtime"

// trustedRuntimeLauncher is a third-party runtime's assistant launcher as a node lists it; flagged: the node says the
// owner trusts it (proto.Launcher.InboxTrusted).
func trustedRuntimeLauncher(flagged bool) proto.Launcher {
	return proto.Launcher{Name: "example", Source: trustedRuntimeSource, Agent: "example", DisplayName: "Example", Assistant: true, InboxTrusted: flagged}
}

func setInboxTrusted(f *fakeHub, ids ...string) {
	f.mu.Lock()
	f.hello.Models.InboxTrustedRuntimes = ids
	f.mu.Unlock()
}

// The rule itself: the node's flag and the manager's list must both name the runtime, it is an assistant launcher and
// never the built-in companion; only inbox.agent takes it, never meeting.room or a model.run purpose.
func TestInboxTrustedRuntimeLauncherRule(t *testing.T) {
	trusted := []string{trustedRuntimeSource}
	for _, tc := range []struct {
		name    string
		l       proto.Launcher
		trusted []string
		want    bool
	}{
		{"node flag and manager list", trustedRuntimeLauncher(true), trusted, true},
		{"default: no manager list", trustedRuntimeLauncher(true), nil, false},
		{"no node flag (older node, missing caps, remote or daemon)", trustedRuntimeLauncher(false), trusted, false},
		{"another runtime in the list", trustedRuntimeLauncher(true), []string{"another-runtime"}, false},
		{"not the assistant launcher", func() proto.Launcher { l := trustedRuntimeLauncher(true); l.Assistant = false; return l }(), trusted, false},
		{"built-in companion", func() proto.Launcher { l := trustedRuntimeLauncher(true); l.BuiltinCompanion = true; return l }(), trusted, false},
		{"a machine source", func() proto.Launcher { l := trustedRuntimeLauncher(true); l.Source = "zshrc"; return l }(), []string{"zshrc"}, false},
	} {
		if got := inboxTrustedRuntimeLauncher(tc.l, tc.trusted); got != tc.want {
			t.Errorf("%s: inboxTrustedRuntimeLauncher = %v, want %v", tc.name, got, tc.want)
		}
		if got := inboxLauncherCompatible(tc.l, tc.l.Agent, tc.trusted); got != tc.want {
			t.Errorf("%s: inboxLauncherCompatible = %v, want %v", tc.name, got, tc.want)
		}
	}

	s, _, _ := modelService(t)
	ctx := context.Background()
	purpose := func(id string) ModelPurpose {
		t.Helper()
		p, err := s.modelPurposeDef(ctx, id)
		if err != nil {
			t.Fatal(err)
		}
		p.MachineID = "server"
		return p
	}
	l := ConfiguredLauncher{Launcher: trustedRuntimeLauncher(true)}
	if s.modelLauncherCompatible(purpose(purposeAgent), l, nil, nil) {
		t.Fatal("inbox.agent took a third-party runtime with nothing trusted")
	}
	if !s.modelLauncherCompatible(purpose(purposeAgent), l, nil, trusted) {
		t.Fatal("inbox.agent refused a runtime the node and the manager both trust")
	}
	for _, id := range []string{purposeMeetingRoom, "kb", "inbox.triage"} {
		if s.modelLauncherCompatible(purpose(id), l, nil, trusted) {
			t.Fatalf("%s took an owner-trusted Inbox runtime", id)
		}
	}
	// Auto is never saved for a runtime's Inbox conversation: the node clamps it.
	if !s.runtimeInboxAutoRefused(ctx, purpose(purposeAgent), "example", &ModelProvider{ID: "launcher.example", Source: trustedRuntimeSource}, "auto") ||
		s.runtimeInboxAutoRefused(ctx, purpose(purposeAgent), "example", &ModelProvider{ID: "launcher.example", Source: trustedRuntimeSource}, proto.ModeDefault) ||
		s.runtimeInboxAutoRefused(ctx, purpose("assistant"), "example", &ModelProvider{ID: "launcher.example", Source: trustedRuntimeSource}, "auto") {
		t.Fatal("runtimeInboxAutoRefused")
	}
}

// Through the model configuration: by default the launcher is refused for inbox.agent and an Inbox start never reaches
// the node; once manager.json trusts its runtime (and the node flags it), inbox.agent accepts it, the start carries the
// manager's list (inbox_trusted_runtimes) and auto is refused. A hub.json entry cannot claim the flag, and GET
// /api/v1/machines/{mid}/launchers shows it only while this manager trusts the runtime.
func TestInboxTrustedRuntimeModelConfig(t *testing.T) {
	s, f, _ := modelService(t)
	ctx := context.Background()
	lang := s.requestCtxLang(ctx)
	f.mu.Lock()
	f.devices = []Device{{ID: "server", Name: "server", Online: true, Reachable: true, ClaudeVersion: "2.1.0"}}
	f.hello.Assistant.Machines = []string{"server"}
	f.zshrc = map[string][]proto.Launcher{"server": {
		{Name: "claude", Source: "zshrc", Agent: "claude"},
		trustedRuntimeLauncher(true),
	}}
	f.mu.Unlock()
	refresh := func() {
		s.invalidateLauncherListCache("server")
		s.zshrcLaunchers(ctx, true)
	}
	refresh()
	inboxAllowed := func() bool {
		t.Helper()
		picker, err := s.pickerLaunchers(ctx, "server")
		if err != nil {
			t.Fatal(err)
		}
		allowed, err := s.purposeProviders(ctx, "server", purposeAgent, picker)
		if err != nil {
			t.Fatal(err)
		}
		return allowed["example"]
	}
	listedTrusted := func() bool {
		t.Helper()
		launchers, err := s.machineLaunchers(ctx, "server")
		if err != nil {
			t.Fatal(err)
		}
		for _, l := range launchers {
			if l.Name == "example" {
				return l.InboxTrusted
			}
		}
		t.Fatal("the runtime's launcher is not listed")
		return false
	}
	wantErr := i18n.T(lang, "assistant-models.err_inbox_agent_launcher")

	// Default: nothing trusted.
	if inboxAllowed() || listedTrusted() || s.inboxModelCheckAgentAllowed(ctx, "server", "example", "example") {
		t.Fatal("a third-party runtime was offered for inbox.agent with nothing trusted")
	}
	if w := modelRequest(s, http.MethodPatch, purposeAgent, `{"revision":0,"provider":"launcher.example"}`); w.Code != http.StatusBadRequest || errorOf(t, w.Body.Bytes()) != wantErr {
		t.Fatalf("default PATCH = %d %s, want 400 %q", w.Code, w.Body.String(), wantErr)
	}
	setModel(t, s, purposeAgent, ModelBinding{Provider: "launcher.example"})
	before := len(f.sends)
	_, err := s.startOn(ctx, "server", StartParams{Text: "handle inbox", Purpose: purposeAgent, Origin: OriginInbox}, false)
	var re *rpc.Error
	if !errors.Is(err, errInboxLauncherIncompatible) || !errors.As(err, &re) || re.Code != proto.CodeLauncherIncompatible {
		t.Fatalf("default Inbox start = %v, want launcher_incompatible", err)
	}
	if len(f.sends) != before {
		t.Fatal("a refused Inbox start reached the node")
	}
	setModel(t, s, purposeAgent, ModelBinding{})

	// The manager trusts it, the node does not flag it: still refused.
	setInboxTrusted(f, trustedRuntimeSource)
	f.mu.Lock()
	f.zshrc["server"][1] = trustedRuntimeLauncher(false)
	f.mu.Unlock()
	refresh()
	if inboxAllowed() {
		t.Fatal("accepted without the node's inbox_trusted")
	}

	// The node flags it and the manager's list names another runtime: refused.
	f.mu.Lock()
	f.zshrc["server"][1] = trustedRuntimeLauncher(true)
	f.mu.Unlock()
	setInboxTrusted(f, "another-runtime")
	refresh()
	if inboxAllowed() || listedTrusted() {
		t.Fatal("accepted for a runtime the manager's list does not name")
	}

	// Both: accepted, never as the built-in companion.
	setInboxTrusted(f, trustedRuntimeSource)
	refresh()
	if !inboxAllowed() || !listedTrusted() || !s.inboxModelCheckAgentAllowed(ctx, "server", "example", "example") {
		t.Fatal("refused a runtime the node and the manager both trust")
	}
	for _, v := range s.launcherViews(ctx) {
		if v.Name == "example" && v.builtinCompanion {
			t.Fatal("the trusted runtime was treated as the built-in companion")
		}
	}
	rev := modelRecordOf(t, s, purposeAgent).Revision
	w := modelRequest(s, http.MethodPatch, purposeAgent, `{"revision":`+jsonInt(rev)+`,"provider":"launcher.example"}`)
	if w.Code != http.StatusOK {
		t.Fatalf("trusted PATCH = %d %s, want 200", w.Code, w.Body.String())
	}
	rev = modelRecordOf(t, s, purposeAgent).Revision
	if w := modelRequest(s, http.MethodPatch, purposeAgent, `{"revision":`+jsonInt(rev)+`,"permission_mode":"auto"}`); w.Code != http.StatusBadRequest {
		t.Fatalf("auto on a runtime's Inbox = %d %s, want 400", w.Code, w.Body.String())
	}
	before = len(f.sends)
	_, _ = s.startOn(ctx, "server", StartParams{Text: "handle inbox", Purpose: purposeAgent, Origin: OriginInbox}, false)
	f.mu.Lock()
	sends := slices.Clone(f.sends[before:])
	f.mu.Unlock()
	i := slices.IndexFunc(sends, func(p map[string]any) bool { return p["launcher"] == "example" })
	if i < 0 {
		t.Fatalf("trusted Inbox start sent no assistant.send on the runtime: %+v", sends)
	}
	if got, _ := json.Marshal(sends[i]["inbox_trusted_runtimes"]); string(got) != `["example-runtime"]` {
		t.Fatalf("the start carried inbox_trusted_runtimes %s, want the manager's list", got)
	}

	// A hub.json-only entry cannot claim what only a node says.
	got := sessionLaunchers(nil, []ConfiguredLauncher{{Launcher: proto.Launcher{Name: "wrapped", Source: trustedRuntimeSource, Assistant: true, InboxTrusted: true}}})
	if len(got) != 1 || got[0].InboxTrusted {
		t.Fatalf("hub.json entry kept inbox_trusted: %+v", got)
	}
}

// An Inbox send carries this manager's list, never a caller's; an ordinary one carries none.
func TestPutInboxPermissionModeCarriesTheManagersTrust(t *testing.T) {
	s, f, _ := modelService(t)
	ctx := context.Background()
	params := map[string]any{"launcher": "claude", "inbox_trusted_runtimes": []string{"spoofed"}}
	if err := s.putInboxPermissionMode(ctx, "server", "", params, OriginInbox, true); err != nil {
		t.Fatal(err)
	}
	if _, ok := params["inbox_trusted_runtimes"]; ok {
		t.Fatalf("a caller's list survived with nothing trusted: %+v", params)
	}
	setInboxTrusted(f, trustedRuntimeSource)
	params = map[string]any{"launcher": "claude", "inbox_trusted_runtimes": []string{"spoofed"}}
	if err := s.putInboxPermissionMode(ctx, "server", "", params, OriginInbox, true); err != nil {
		t.Fatal(err)
	}
	if got, _ := params["inbox_trusted_runtimes"].([]string); !slices.Equal(got, []string{trustedRuntimeSource}) {
		t.Fatalf("Inbox send carried %v, want the manager's list", params["inbox_trusted_runtimes"])
	}
	params = map[string]any{"launcher": "claude", "inbox_trusted_runtimes": []string{"spoofed"}}
	if err := s.putInboxPermissionMode(ctx, "server", "", params, "", true); err != nil {
		t.Fatal(err)
	}
	if _, ok := params["inbox_trusted_runtimes"]; ok {
		t.Fatalf("an ordinary send carried a list: %+v", params)
	}
}

// manager.json's inbox.agent.trusted_runtimes: trimmed, canonical and without duplicates; the built-in companion, a
// machine or Persona source, a bad id or too many make the file fail to read. Only the file sets it: a hello's value
// never survives, and a manager.json without it trusts none.
func TestOwnConfigInboxTrustedRuntimes(t *testing.T) {
	file := filepath.Join(t.TempDir(), "manager.json")
	write := func(body string) {
		t.Helper()
		if err := os.WriteFile(file, []byte(body), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	write(`{"inbox":{"agent":{"trusted_runtimes":[" example-runtime ","","example-runtime","another.runtime"]}}}`)
	c, err := readOwnConfig(file)
	if err != nil {
		t.Fatal(err)
	}
	fromHub := Hello{}
	fromHub.Models.InboxTrustedRuntimes = []string{"from-the-hub"}
	if got := c.over(fromHub).Models.InboxTrustedRuntimes; !slices.Equal(got, []string{"example-runtime", "another.runtime"}) {
		t.Fatalf("trusted runtimes = %v", got)
	}
	for _, bad := range []string{`"agy"`, `"zshrc"`, `"persona"`, `"../x"`, `"has space"`} {
		write(`{"inbox":{"agent":{"trusted_runtimes":[` + bad + `]}}}`)
		if _, err := readOwnConfig(file); err == nil {
			t.Fatalf("accepted trusted_runtimes %s", bad)
		}
	}
	many := make([]string, maxInboxTrustedRuntimes+1)
	for i := range many {
		many[i] = `"runtime-` + strings.Repeat("x", i+1) + `"`
	}
	write(`{"inbox":{"agent":{"trusted_runtimes":[` + strings.Join(many, ",") + `]}}}`)
	if _, err := readOwnConfig(file); err == nil {
		t.Fatal("accepted more than the limit")
	}
	for _, body := range []string{`{}`, `{"inbox":{"triage_ai":{"model":"t"}}}`, `{"inbox":{"agent":{"trusted_runtimes":[]}}}`} {
		write(body)
		c, err := readOwnConfig(file)
		if err != nil {
			t.Fatal(err)
		}
		if got := c.over(fromHub).Models.InboxTrustedRuntimes; got != nil {
			t.Fatalf("%s: a hello's trust survived: %v", body, got)
		}
	}

	// A running manager keeps the last list that read.
	write(`{"inbox":{"agent":{"trusted_runtimes":["example-runtime"]}}}`)
	b := NewBusHub(BusOptions{ConfigFile: file, Logf: t.Logf})
	if h := b.setHello(Hello{}); !slices.Equal(h.Models.InboxTrustedRuntimes, []string{"example-runtime"}) {
		t.Fatalf("first hello %v", h.Models.InboxTrustedRuntimes)
	}
	write(`{"inbox":{"agent":{"trusted_runtimes":["agy"]}}}`)
	if h := b.setHello(Hello{}); !slices.Equal(h.Models.InboxTrustedRuntimes, []string{"example-runtime"}) {
		t.Fatalf("after a bad edit %v", h.Models.InboxTrustedRuntimes)
	}
}

// trustDevs are computers whose nodes may or may not announce inbox_trusted_runtimes_v1; node.configure records the
// inbox_trusted_runtimes each was handed.
type trustDevs struct {
	Devices
	machines []devices.Summary
	older    map[string]bool // nodes from before the capability

	mu     sync.Mutex
	handed map[string][][]string
}

func (d *trustDevs) List() []devices.Summary    { return d.machines }
func (d *trustDevs) Has(string) bool            { return true }
func (d *trustDevs) Canonical(id string) string { return id }

func (d *trustDevs) NodeAnnounced(id, capability string) bool {
	return capability == nodeproto.InboxTrustedRuntimes && !d.older[id]
}

func (d *trustDevs) CallNode(_ context.Context, id, method string, params json.RawMessage) (json.RawMessage, error) {
	var p struct {
		Trusted *[]string `json:"inbox_trusted_runtimes"`
	}
	if method != "node.configure" || json.Unmarshal(params, &p) != nil || p.Trusted == nil {
		return nil, errors.New("unexpected " + method)
	}
	d.mu.Lock()
	defer d.mu.Unlock()
	if d.handed == nil {
		d.handed = map[string][][]string{}
	}
	d.handed[id] = append(d.handed[id], *p.Trusted)
	return json.RawMessage(`{}`), nil
}

func (d *trustDevs) got(id string) [][]string {
	d.mu.Lock()
	defer d.mu.Unlock()
	return slices.Clone(d.handed[id])
}

func trustedCallOf(calls []devicewire.NodeCall) ([]string, bool) {
	for _, c := range calls {
		var p struct {
			Trusted *[]string `json:"inbox_trusted_runtimes"`
		}
		if c.Method == "node.configure" && json.Unmarshal(c.Params, &p) == nil && p.Trusted != nil {
			return *p.Trusted, true
		}
	}
	return nil, false
}

// A new connection is handed the list only when it is not empty and its node announces the capability (an older node
// keeps refusing and is never handed it).
func TestInboxTrustedRuntimesOnConnect(t *testing.T) {
	ctx := context.Background()
	st := &agentsDisplayStore{settingsBoardStore: newSettingsBoardStore()}
	s, h := navigationService(t, st)
	h.answerApp(assistantwire.AppSettings, assistantwire.AgentsDisplayGet, func(json.RawMessage) (any, error) { return map[string]any{}, nil })
	s.devs = &trustDevs{
		machines: []devices.Summary{{ID: "m1", Online: true}, {ID: "m2", Online: true}},
		older:    map[string]bool{"m2": true},
	}
	if _, ok := trustedCallOf(s.nodeConnectCalls(ctx, "m1")); ok {
		t.Fatal("an empty list was handed to a new connection")
	}
	h.fakeHub.mu.Lock()
	h.hello.Models.InboxTrustedRuntimes = []string{trustedRuntimeSource}
	h.fakeHub.mu.Unlock()
	if got, ok := trustedCallOf(s.nodeConnectCalls(ctx, "m1")); !ok || !slices.Equal(got, []string{trustedRuntimeSource}) {
		t.Fatalf("new connection got %v %v", got, ok)
	}
	if _, ok := trustedCallOf(s.nodeConnectCalls(ctx, "m2")); ok {
		t.Fatal("an older node was handed the list")
	}
}

// A change of manager.json's list (setHello) goes to every computer online whose node announces the capability, []
// included, and never to an older node or an offline computer; the same list again sends nothing.
func TestInboxTrustedRuntimesSyncOnChange(t *testing.T) {
	file := filepath.Join(t.TempDir(), "manager.json")
	b := NewBusHub(BusOptions{ConfigFile: file, Logf: t.Logf})
	s := New(Options{Hub: b, Logf: testLogf(t)})
	devs := &trustDevs{
		machines: []devices.Summary{{ID: "m1", Online: true}, {ID: "m2", Online: true}, {ID: "m3"}},
		older:    map[string]bool{"m2": true},
	}
	s.devs = devs
	b.mu.Lock()
	b.svc, b.ctx = s, context.Background()
	b.mu.Unlock()
	b.setHello(Hello{})
	if err := os.WriteFile(file, []byte(`{"inbox":{"agent":{"trusted_runtimes":["example-runtime"]}}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	b.setHello(Hello{})
	waitFor(t, "the computer online gets the list", func() bool {
		return reflect.DeepEqual(devs.got("m1"), [][]string{{"example-runtime"}})
	})
	b.setHello(Hello{}) // the same list: nothing more
	if err := os.WriteFile(file, []byte(`{}`), 0o600); err != nil {
		t.Fatal(err)
	}
	b.setHello(Hello{})
	waitFor(t, "the computer online gets the clearing", func() bool {
		return reflect.DeepEqual(devs.got("m1"), [][]string{{"example-runtime"}, {}})
	})
	if devs.got("m2") != nil || devs.got("m3") != nil {
		t.Fatalf("an older node or an offline computer was handed it: %v %v", devs.got("m2"), devs.got("m3"))
	}
}
