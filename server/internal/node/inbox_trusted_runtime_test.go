package node

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"sync"
	"testing"

	"github.com/nwverse/persona/server/internal/compat"
	"github.com/nwverse/persona/server/internal/proto"
	"github.com/nwverse/persona/server/internal/rpc"
)

const (
	exampleRuntimeID       = "example-runtime"
	exampleRuntimeLauncher = "example"
)

// exampleRuntimeHello is a third-party local runtime declaring what an owner-trusted Inbox runtime needs. A nil value in
// caps takes that cap out.
func exampleRuntimeHello(caps map[string]any) map[string]any {
	c := map[string]any{
		"start":                 true,
		"send":                  true,
		"interrupt":             true,
		"close":                 true,
		"modes":                 true,
		"assistant":             true,
		"assistant_environment": true,
		"inbox_policy":          true,
	}
	for k, v := range caps {
		if v == nil {
			delete(c, k)
		} else {
			c[k] = v
		}
	}
	return map[string]any{
		"runtime":  exampleRuntimeID,
		"name":     "Example",
		"agent":    "example",
		"launcher": exampleRuntimeLauncher,
		"instance": "example-instance",
		"caps":     c,
	}
}

// dialExampleRuntime connects exampleRuntimeHello(caps) and gives its connection the test runner's PID: dialRuntime
// dials from the test process itself, which serveConn zeroes as part of the node's own lineage.
func dialExampleRuntime(t *testing.T, n *Node, caps map[string]any) (*fakeRuntime, *runtimeConn) {
	t.Helper()
	fr := dialRuntime(t, n, exampleRuntimeHello(caps))
	var conn *runtimeConn
	waitFor(t, "example runtime registered", func() bool {
		conn = n.runtimeOf(exampleRuntimeLauncher)
		if conn == nil {
			return false
		}
		conn.mu.Lock()
		defer conn.mu.Unlock()
		return conn.ready
	})
	conn.mu.Lock()
	conn.pid = os.Getpid()
	conn.mu.Unlock()
	return fr, conn
}

// trustOnNode hands the node the owner's list as the manager does (node.configure inbox_trusted_runtimes).
func trustOnNode(t *testing.T, n *Node, ids ...string) {
	t.Helper()
	if ids == nil {
		ids = []string{}
	}
	if _, err := request(t, n, "node.configure", map[string]any{"inbox_trusted_runtimes": ids}); err != nil {
		t.Fatal(err)
	}
}

// managerTrusts is ctx as an Inbox send of a manager whose manager.json trusts ids (inbox_trusted_runtimes on the call).
func managerTrusts(ids ...string) context.Context {
	return withInboxTrustedCall(context.Background(), ids)
}

func exampleLauncher(t *testing.T, n *Node) proto.Launcher {
	t.Helper()
	for _, l := range n.runtimes.launchers() {
		if l.Name == exampleRuntimeLauncher {
			return l
		}
	}
	t.Fatalf("no %s launcher in %+v", exampleRuntimeLauncher, n.runtimes.launchers())
	return proto.Launcher{}
}

func requireInboxRefusal(t *testing.T, err error) {
	t.Helper()
	var re *rpc.Error
	if !errors.As(err, &re) || re.Code != proto.CodeLauncherIncompatible {
		t.Fatalf("inbox refusal = %v, want CodeLauncherIncompatible", err)
	}
	var data map[string]any
	if err := json.Unmarshal(re.Data, &data); err != nil {
		t.Fatalf("refusal data %s: %v", re.Data, err)
	}
	if data["delivered"] != deliveredNone || data["retryable"] != false || data["reason"] != "inbox_launcher_unsupported" {
		t.Fatalf("unexpected inbox refusal data: %+v", data)
	}
}

func inboxCwd(t *testing.T, n *Node) string {
	t.Helper()
	cwd := filepath.Join(n.home, ".persona", "assistant")
	if err := os.MkdirAll(cwd, 0o700); err != nil {
		t.Fatal(err)
	}
	return cwd
}

func inboxExecution() modelExecution {
	return modelExecution{Origin: originInbox, OriginKnown: true, InboxPermissionMode: proto.ModeDefault}
}

// With nothing trusted (the default), a third-party runtime declaring every cap is refused for the Inbox exactly as
// before: no call reaches it, its launcher carries no inbox_trusted, and session.attest_origin is refused.
func TestInboxTrustedRuntimeDefaultRefused(t *testing.T) {
	n, hub := runtimeNode(t)
	n.dir = filepath.Join(n.home, ".persona")
	assistantHub(hub)
	fr, conn := dialExampleRuntime(t, n, nil)
	called := false
	fr.answer = func(string, json.RawMessage) (any, error) {
		called = true
		return map[string]any{"ok": true}, nil
	}
	// Neither the node's list nor the manager's names it; then only the manager's does.
	for _, ctx := range []context.Context{context.Background(), managerTrusts(exampleRuntimeID)} {
		_, err := n.assistantSend(ctx, "", inboxCwd(t, n), exampleRuntimeLauncher, "Inbox fixture", nil, proto.ModeDefault, "", inboxExecution())
		requireInboxRefusal(t, err)
	}
	if called {
		t.Fatal("a refused Inbox start reached the runtime")
	}
	if n.runtimeTrustedForInbox(conn) || n.runtimeAcceptsInbox(conn) {
		t.Fatal("an untrusted runtime passed the Inbox gate")
	}
	if l := exampleLauncher(t, n); l.InboxTrusted || l.BuiltinCompanion || l.InboxPolicy {
		t.Fatalf("untrusted launcher = %+v", l)
	}
	var res map[string]any
	err := fr.peer.Call(context.Background(), "session.attest_origin", map[string]any{
		"session_id": "example-session-1", "origin": originInbox, "origin_token": "x", "worker_pid": os.Getpid(),
	}, &res)
	var re *rpc.Error
	if !errors.As(err, &re) || re.Code != proto.CodeLauncherIncompatible {
		t.Fatalf("session.attest_origin from an untrusted runtime = %v, want launcher_incompatible", err)
	}
	if features, _ := fr.helloR["features"].([]any); slices.Contains(features, any("inbox_policy")) {
		t.Fatalf("a third-party runtime was told inbox_policy in its hello: %v", features)
	}
}

// Trusted by both the node's list and the manager's on the call, a local runtime with caps.inbox_policy and
// caps.assistant_environment takes the AI twin: session.start and session.send carry origin, a one-time origin_token
// and the same inbox_policy as the built-in companion, and the runtime attests its worker. Its launcher says
// inbox_trusted, never builtin_companion or inbox_policy, and its hello still does not carry the inbox_policy feature.
func TestInboxTrustedRuntimeAcceptedWhenTrusted(t *testing.T) {
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		t.Skip("no local peer process lookup")
	}
	n, hub := runtimeNode(t)
	n.dir = filepath.Join(n.home, ".persona")
	assistantHub(hub)
	fr, conn := dialExampleRuntime(t, n, nil)
	trustOnNode(t, n, exampleRuntimeID)
	if !n.runtimeTrustedForInbox(conn) || n.runtimeSupportsInbox(conn) || n.isBuiltinAgyRuntime(conn) {
		t.Fatal("a trusted runtime must pass the trusted gate and never count as the built-in companion")
	}
	l := exampleLauncher(t, n)
	if !l.InboxTrusted || !l.Assistant || l.BuiltinCompanion || l.InboxPolicy {
		t.Fatalf("trusted launcher = %+v", l)
	}
	if features, _ := fr.helloR["features"].([]any); slices.Contains(features, any("inbox_policy")) {
		t.Fatalf("a trusted runtime was told inbox_policy in its hello: %v", features)
	}
	cwd := inboxCwd(t, n)

	// The node's list alone is not enough: the manager that sends must name the runtime too.
	_, err := n.assistantSend(context.Background(), "", cwd, exampleRuntimeLauncher, "Inbox fixture", nil, proto.ModeDefault, "", inboxExecution())
	requireInboxRefusal(t, err)

	workerPID := spawnTestWorkerChild(t)
	const sessionID = "example-inbox-1111"
	var mu sync.Mutex
	var startParams, sendParams map[string]any
	fr.answer = func(method string, raw json.RawMessage) (any, error) {
		switch method {
		case "session.start":
			var p map[string]any
			_ = json.Unmarshal(raw, &p)
			mu.Lock()
			startParams = p
			mu.Unlock()
			token, _ := p["origin_token"].(string)
			var att map[string]any
			if err := fr.peer.Call(context.Background(), "session.attest_origin", map[string]any{
				"session_id": sessionID, "origin": originInbox, "origin_token": token, "worker_pid": workerPID,
			}, &att); err != nil {
				return nil, err
			}
			return map[string]any{"session": proto.Session{SessionID: sessionID, Agent: "example", Cwd: cwd, Status: proto.StatusIdle}}, nil
		case "session.send":
			var p map[string]any
			_ = json.Unmarshal(raw, &p)
			mu.Lock()
			sendParams = p
			mu.Unlock()
			return map[string]any{"ok": true}, nil
		default:
			return map[string]any{"ok": true}, nil
		}
	}
	got, err := n.assistantSend(managerTrusts(exampleRuntimeID), "", cwd, exampleRuntimeLauncher, "Investigate the message", nil, proto.ModeDefault, "", inboxExecution())
	if err != nil {
		t.Fatalf("trusted Inbox start: %v", err)
	}
	if got != sessionID {
		t.Fatalf("session id = %q, want %q", got, sessionID)
	}
	want, _ := json.Marshal(n.inboxRuntimePolicy())
	mu.Lock()
	defer mu.Unlock()
	for name, params := range map[string]map[string]any{"session.start": startParams, "session.send": sendParams} {
		if params["origin"] != originInbox {
			t.Fatalf("%s origin = %#v", name, params["origin"])
		}
		if tok, _ := params["origin_token"].(string); len(tok) < 16 {
			t.Fatalf("%s origin_token = %#v", name, params["origin_token"])
		}
		policy, _ := json.Marshal(params["inbox_policy"])
		if string(policy) != string(want) {
			t.Fatalf("%s inbox_policy = %s, want the built-in companion's %s", name, policy, want)
		}
	}
	if startParams["origin_token"] == sendParams["origin_token"] {
		t.Fatal("session.send reused session.start's origin_token")
	}
	if st, ok := n.state.get(sessionID); !ok || st.Origin != originInbox || !st.OriginKnown {
		t.Fatalf("attested state = %+v (known %v)", st, ok)
	}
}

// A runtime the owner trusts but that lacks caps.inbox_policy or caps.assistant_environment, or declares
// caps.remote_agent, is refused like any other third-party runtime, and its launcher is not flagged.
func TestInboxTrustedRuntimeNeedsItsCaps(t *testing.T) {
	for name, caps := range map[string]map[string]any{
		"no inbox_policy":          {"inbox_policy": nil},
		"no assistant_environment": {"assistant_environment": nil},
		"remote agent":             {"remote_agent": true},
	} {
		t.Run(name, func(t *testing.T) {
			n, hub := runtimeNode(t)
			n.dir = filepath.Join(n.home, ".persona")
			assistantHub(hub)
			fr, conn := dialExampleRuntime(t, n, caps)
			trustOnNode(t, n, exampleRuntimeID)
			called := false
			fr.answer = func(string, json.RawMessage) (any, error) {
				called = true
				return map[string]any{"ok": true}, nil
			}
			_, err := n.assistantSend(managerTrusts(exampleRuntimeID), "", inboxCwd(t, n), exampleRuntimeLauncher, "Inbox fixture", nil, proto.ModeDefault, "", inboxExecution())
			requireInboxRefusal(t, err)
			if called {
				t.Fatal("the refused start reached the runtime")
			}
			if n.runtimeAcceptsInbox(conn) {
				t.Fatal("session.modes / session.attest_origin gate accepted it")
			}
			if l := exampleLauncher(t, n); l.InboxTrusted {
				t.Fatalf("launcher flagged inbox_trusted: %+v", l)
			}
		})
	}
}

// Guest conversations stay on their own gate: a trusted runtime is still refused.
func TestInboxTrustedRuntimeGuestStillRefused(t *testing.T) {
	n, hub := runtimeNode(t)
	n.dir = filepath.Join(n.home, ".persona")
	assistantHub(hub)
	fr, _ := dialExampleRuntime(t, n, nil)
	trustOnNode(t, n, exampleRuntimeID)
	called := false
	fr.answer = func(string, json.RawMessage) (any, error) {
		called = true
		return map[string]any{"ok": true}, nil
	}
	ctx := withGuest(managerTrusts(exampleRuntimeID), []string{"lark_agent_reply"})
	_, err := n.assistantSend(ctx, "", t.TempDir(), exampleRuntimeLauncher, "hi", nil, "", "")
	if !errors.Is(err, errGuestAgent) {
		t.Fatalf("guest on a trusted runtime = %v, want errGuestAgent", err)
	}
	if called {
		t.Fatal("the guest start reached the runtime")
	}
}

// Taking the runtime out of the node's list ([] clears it) refuses the next Inbox send, session.modes' gate and
// session.attest_origin, and takes the launcher's inbox_trusted away.
func TestInboxTrustedRuntimeRevoked(t *testing.T) {
	n, hub := runtimeNode(t)
	n.dir = filepath.Join(n.home, ".persona")
	assistantHub(hub)
	fr, conn := dialExampleRuntime(t, n, nil)
	trustOnNode(t, n, exampleRuntimeID)
	if !n.runtimeAcceptsInbox(conn) || !exampleLauncher(t, n).InboxTrusted {
		t.Fatal("not trusted after node.configure")
	}
	trustOnNode(t, n)
	if n.runtimeAcceptsInbox(conn) || exampleLauncher(t, n).InboxTrusted {
		t.Fatal("still trusted after node.configure with []")
	}
	_, err := n.assistantSend(managerTrusts(exampleRuntimeID), "", inboxCwd(t, n), exampleRuntimeLauncher, "Inbox fixture", nil, proto.ModeDefault, "", inboxExecution())
	requireInboxRefusal(t, err)
	var res map[string]any
	err = fr.peer.Call(context.Background(), "session.attest_origin", map[string]any{
		"session_id": "example-session-2", "origin": originInbox, "origin_token": "x", "worker_pid": os.Getpid(),
	}, &res)
	var re *rpc.Error
	if !errors.As(err, &re) || re.Code != proto.CodeLauncherIncompatible {
		t.Fatalf("session.attest_origin after revocation = %v, want launcher_incompatible", err)
	}
}

// node.configure with only inbox_trusted_runtimes is a partial update: the Claude directories stay. A change tells the
// hub launchers.changed once; the same list again tells it nothing.
func TestInboxTrustedRuntimesPartialConfigureKeepsClaudeDirs(t *testing.T) {
	n, hub := runtimeNode(t)
	dir := filepath.Join(t.TempDir(), "claude-a")
	if _, err := request(t, n, "node.configure", map[string]any{"claude_dirs": []string{dir}}); err != nil {
		t.Fatal(err)
	}
	known := func() []string {
		n.cdirs.mu.Lock()
		defer n.cdirs.mu.Unlock()
		return slices.Clone(n.cdirs.known)
	}
	changed := func() int {
		hub.mu.Lock()
		defer hub.mu.Unlock()
		count := 0
		for _, e := range hub.events {
			if e == "launchers.changed" {
				count++
			}
		}
		return count
	}
	before := changed()
	trustOnNode(t, n, exampleRuntimeID)
	if got := known(); !slices.Equal(got, []string{dir}) {
		t.Fatalf("claude dirs after a trust-only configure = %v, want %v", got, []string{dir})
	}
	trustOnNode(t, n, " "+exampleRuntimeID+" ", exampleRuntimeID) // the same set
	trustOnNode(t, n, exampleRuntimeID, "another-runtime")        // a change
	waitFor(t, "launchers.changed", func() bool { return changed() >= before+2 })
	if got := changed() - before; got != 2 {
		t.Fatalf("launchers.changed sent %d times, want 2 (the unchanged list sends none)", got)
	}
	if got := known(); !slices.Equal(got, []string{dir}) {
		t.Fatalf("claude dirs after trust updates = %v", got)
	}
}

func TestNormalizeInboxTrustedRuntimes(t *testing.T) {
	got := normalizeInboxTrustedRuntimes([]string{" b-runtime ", "", "agy", "a.runtime", "b-runtime", "../x", "has space"})
	if want := []string{"a.runtime", "b-runtime"}; !slices.Equal(got, want) {
		t.Fatalf("normalized = %v, want %v", got, want)
	}
	n := &Node{}
	n.setInboxTrustedRuntimes([]string{"agy"})
	if n.inboxTrustedRuntime("agy") {
		t.Fatal("the built-in companion's id was trusted")
	}
}

// Every requirement of inboxTrustCapsLocked and the owner's list on its own refuses both the gate and the launcher flag.
func TestRuntimeTrustedForInboxGating(t *testing.T) {
	n := &Node{}
	n.setInboxTrustedRuntimes([]string{exampleRuntimeID})
	base := func() *runtimeConn {
		h := &runtimeConn{ready: true, pid: os.Getpid()}
		h.hello.Runtime = exampleRuntimeID
		h.hello.Agent = "example"
		h.hello.Launcher = exampleRuntimeLauncher
		h.hello.Caps.Assistant = true
		h.hello.Caps.InboxPolicy = true
		h.hello.Caps.AssistantEnvironment = true
		return h
	}
	l := runtimeLauncher{Name: exampleRuntimeLauncher, Agent: "example"}
	flagged := func(h *runtimeConn, target runtimeLauncher) proto.Launcher {
		fl := h.formLauncherLocked(target)
		fl.InboxTrusted = h.inboxTrustedLauncherLocked(fl, n.inboxTrustedRuntime)
		return fl
	}
	if h := base(); !n.runtimeTrustedForInbox(h) || !n.runtimeAcceptsInbox(h) {
		t.Fatal("the base runtime is not trusted")
	}
	if got := flagged(base(), l); !got.InboxTrusted || got.BuiltinCompanion || got.InboxPolicy {
		t.Fatalf("base launcher = %+v", got)
	}
	if h := base(); n.runtimeAcceptsInboxCall(context.Background(), h) || !n.runtimeAcceptsInboxCall(managerTrusts(exampleRuntimeID), h) ||
		n.runtimeAcceptsInboxCall(managerTrusts("another-runtime"), h) {
		t.Fatal("an Inbox send must carry the manager's own list naming the runtime")
	}
	if (*Node)(nil).runtimeTrustedForInbox(base()) || n.runtimeTrustedForInbox(nil) || n.runtimeAcceptsInboxCall(managerTrusts(exampleRuntimeID), nil) {
		t.Fatal("nil passed the gate")
	}
	for _, tc := range []struct {
		name   string
		mutate func(*runtimeConn)
		target runtimeLauncher
		gate   bool // what the connection gate still says (only the secondary launcher keeps it)
	}{
		{"missing inbox_policy", func(h *runtimeConn) { h.hello.Caps.InboxPolicy = false }, l, false},
		{"missing assistant", func(h *runtimeConn) { h.hello.Caps.Assistant = false }, l, false},
		{"missing assistant_environment", func(h *runtimeConn) { h.hello.Caps.AssistantEnvironment = false }, l, false},
		{"remote agent", func(h *runtimeConn) { h.hello.Caps.RemoteAgent = true }, l, false},
		{"daemon", func(h *runtimeConn) { h.daemon = "d1" }, l, false},
		{"built-in companion connection", func(h *runtimeConn) { h.builtinAgy = true }, l, false},
		{"agy runtime id", func(h *runtimeConn) { h.hello.Runtime = agyRuntimeID }, l, false},
		{"unknown peer", func(h *runtimeConn) { h.pid = 0 }, l, false},
		{"relay peer", func(h *runtimeConn) { h.relayPeer = true }, l, false},
		{"not in the list", func(h *runtimeConn) { h.hello.Runtime = "another-runtime" }, l, false},
		{"update only", func(h *runtimeConn) { h.updateOnly = true }, l, false},
		{"not ready", func(h *runtimeConn) { h.ready = false }, l, false},
		{"secondary launcher", func(*runtimeConn) {}, runtimeLauncher{Name: "other", Agent: "example"}, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			h := base()
			tc.mutate(h)
			if got := n.runtimeTrustedForInbox(h); got != tc.gate {
				t.Fatalf("runtimeTrustedForInbox = %v, want %v", got, tc.gate)
			}
			if got := flagged(h, tc.target); got.InboxTrusted {
				t.Fatalf("launcher flagged inbox_trusted: %+v", got)
			}
		})
	}
}

// A peer running personad is a relay (the manager's egress proxy for an extension's sandbox), whatever its pid: it is
// told by its executable, including one outside the node's own lineage.
func TestPersonadPeerIsARelay(t *testing.T) {
	self, _ := os.Executable()
	for _, tc := range []struct {
		exe  string
		want bool
	}{
		{"/usr/local/bin/personad", true},
		{"/opt/persona/bin/personad.exe", true},
		{"/opt/persona/bin/" + compat.DaemonBinary, true},
		{self, true},
		{"/usr/local/bin/example-runtime", false},
		{"", false},
	} {
		if got := personadExecutable(tc.exe, self); got != tc.want {
			t.Errorf("personadExecutable(%q) = %v, want %v", tc.exe, got, tc.want)
		}
	}
	if peerRunsPersonad(0) || peerRunsPersonad(-1) {
		t.Fatal("no peer counted as a relay")
	}
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		return
	}
	// A child running this very binary is outside nodeLineage (which holds the node and its ancestors) and still a relay.
	relay := spawnTestWorkerChild(t)
	if slices.Contains(nodeLineage(), relay) {
		t.Fatal("the child is in the node's lineage")
	}
	if !peerRunsPersonad(relay) {
		t.Fatal("a peer running the node's own executable was not told as a relay")
	}
	cmd := exec.Command("/bin/sh", "-c", "read line")
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Skipf("no shell: %v", err)
	}
	t.Cleanup(func() {
		_ = stdin.Close()
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
	})
	if peerRunsPersonad(cmd.Process.Pid) {
		t.Fatal("a shell was told as a relay")
	}
}
