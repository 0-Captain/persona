package node

import (
	"encoding/json"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/nodeclient"
	"github.com/nwverse/persona/server/internal/proto"
)

// stubCallerProcs makes the processes the attestation reads the test's own: envs by pid, command lines by pid, and a
// Claude Code directory of the test's (claude: its sessions/ files).
func stubCallerProcs(t *testing.T, n *Node, envs map[int]map[string]string, argv map[int][]string) (claude string) {
	t.Helper()
	origEnv, origArgv := paneEnvOfPID, procArgvOf
	t.Cleanup(func() { paneEnvOfPID, procArgvOf = origEnv, origArgv })
	paneEnvOfPID = func(pid int) map[string]string { return envs[pid] }
	procArgvOf = func(pid int) []string { return argv[pid] }
	claude = filepath.Join(t.TempDir(), "claude")
	if err := os.MkdirAll(filepath.Join(claude, "sessions"), 0o700); err != nil {
		t.Fatal(err)
	}
	n.sessionScope = &nodeSessionScope{claude: claude}
	return claude
}

// writeClaudeSession writes a Claude Code sessions/<pid>.json for session, with the process start procStart (as Claude
// Code writes it on this system) and startedAt in Unix milliseconds.
func writeAttestedClaudeSession(t *testing.T, dir string, pid int, session, procStart string, startedAt int64) {
	t.Helper()
	body := fmt.Sprintf(`{"pid":%d,"sessionId":%q,"kind":"interactive","procStart":%q,"startedAt":%d}`, pid, session, procStart, startedAt)
	if err := os.WriteFile(filepath.Join(dir, "sessions", strconv.Itoa(pid)+".json"), []byte(body), 0o600); err != nil {
		t.Fatal(err)
	}
}

// selfProcStart is this test process's start as Claude Code would write it in its sessions file here, and when it
// started in Unix seconds.
func selfProcStart(t *testing.T) (string, int64) {
	t.Helper()
	mark := procStartMark(os.Getpid())
	switch {
	case strings.HasPrefix(mark, "linux:"):
		return strings.TrimPrefix(mark, "linux:"), 0
	case strings.HasPrefix(mark, "darwin:"):
		secs, _, _ := strings.Cut(strings.TrimPrefix(mark, "darwin:"), ".")
		at, err := strconv.ParseInt(secs, 10, 64)
		if err != nil {
			t.Fatal(err)
		}
		return time.Unix(at, 0).In(time.Local).Format(time.ANSIC), at
	}
	t.Skip("no process start mark here")
	return "", 0
}

func callerWire(t *testing.T, c toolCaller) string {
	t.Helper()
	w := c.wire()
	return w.CallerAttestation + "/" + w.CallerSessionID.String()
}

// Each source of an attestation, in the order the node asks them, gives its caller: the assistant's own processes, a
// connected runtime's tree, an A2A token, a Codex thread's environment, a live Claude Code process with its sessions
// file, an engine pane; a Codex app-server's shared MCP server is no one session's, and a process nothing places is
// none.
func TestAttestCallerSources(t *testing.T) {
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		t.Skip("the attestation reads processes only where the node knows its socket's peer")
	}
	launchKeyHome(t)
	if _, err := ensureLaunchKey(nodeclient.LaunchKeyPath()); err != nil {
		t.Fatal(err)
	}
	n, _ := runtimeNode(t)
	const thread = "01a22c63-1111-7111-8111-111111111111"
	self := os.Getpid()
	envs := map[int]map[string]string{
		1100: {"PERSONA_SESSION_ID": "rt-agent"}, // a process of the runtime's Agent
		400:  {"CODEX_THREAD_ID": thread},        // a Codex thread's shell
		210:  {herdrPaneEnv: "w9:p9"},            // the shared daemon, started from a pane long ago
		212:  {"CODEX_THREAD_ID": thread},        // a command one of the daemon's threads runs
		340:  {herdrPaneEnv: "w1:p1"},            // a Codex TUI in a pane
		9000: {"PERSONA_SESSION_ID": "anything"}, // a process run by hand, naming a session
		9100: {herdrPaneEnv: "w9:p9"},            // a stale pane, below no Codex
		9200: {herdrPaneEnv: "w1:p1"},            // a pane variable set by hand, in no pane the node knows
		9300: {"CODEX_THREAD_ID": thread},        // a thread set by hand, below no Codex
		8100: {"CODEX_THREAD_ID": thread},        // the same under a live claude
	}
	argv := map[int][]string{
		399:  {"codex"},
		210:  {"codex", "app-server", "daemon"},
		340:  {"codex"},
		self: {"/usr/local/bin/claude", "--resume"},
	}
	n.mu.Lock()
	n.procs["asst-1"] = &assistantProc{id: "asst-1", cmd: &exec.Cmd{Process: &os.Process{Pid: 100}}}
	n.panes = map[string]string{"w1:p1": "pane-agent", "w9:p9": "stale-agent"}
	// The panes' processes as the node found them (an engine's foreground pid): the Codex TUI's, and the daemon's.
	n.codexPanePIDs = map[string]codexPanePID{"w1:p1": {pid: 340}, "w9:p9": {pid: 210}}
	n.mu.Unlock()
	n.codices = newCodexRegistry()
	n.codices.threads[thread] = codexSource{home: "/profiles/codex", thread: thread}

	rt, err := helloAt(t, n.runtimeSock, withInstance(dshHello(), "provider"))
	if err != nil {
		t.Fatal(err)
	}
	publishRuntimeSessions(t, n, rt, "rt-agent", "rt-token")
	setRuntimeConnPID(t, n, "dsh", 1000)
	var ticket struct{ Token string }
	if err := rt.peer.Call(t.Context(), "runtime.a2a_mcp", map[string]string{"session_id": "rt-token"}, &ticket); err != nil || ticket.Token == "" {
		t.Fatalf("ticket: %v", err)
	}
	// Last: a node scoped to its own directories lists no runtime's sessions.
	claude := stubCallerProcs(t, n, envs, argv)
	start, _ := selfProcStart(t)
	writeAttestedClaudeSession(t, claude, self, "claude-sess", start, 0)

	parents := map[int]int{
		101:  100,  // the assistant's MCP server
		1101: 1100, // the runtime's Agent's MCP server
		1100: 1000,
		401:  400,
		400:  399,
		211:  210, // the shared daemon's MCP server
		213:  212, // personad tool in a daemon thread's shell
		212:  210,
		8001: self, // an MCP server under a live claude
		341:  340,
		9001: 9000,
		9101: 9100,
		9201: 9200,
		9301: 9300,
		8101: 8100,
		8100: self,
	}
	parent := func(pid int) (int, error) {
		if p, ok := parents[pid]; ok {
			return p, nil
		}
		return 1, nil
	}
	mcpCall := func(r sockRequest) sockRequest { r.Kind = "mcp.call"; r.Name = "kb_search"; return r }
	cases := []struct {
		name string
		pid  int
		req  sockRequest
		mcp  bool
		want string
	}{
		{"assistant process", 101, mcpCall(sockRequest{SessionID: "other", Assistant: true}), true, "assistant_proc/asst-1"},
		{"runtime tree", 1101, mcpCall(sockRequest{}), true, "runtime_tree/rt-agent"},
		{"a2a token", 9001, mcpCall(sockRequest{SessionID: "rt-token", A2AToken: ticket.Token}), true, "a2a_token/rt-token"},
		{"a forged token", 9001, mcpCall(sockRequest{SessionID: "rt-agent", A2AToken: ticket.Token}), true, "none/"},
		{"codex thread env", 401, mcpCall(sockRequest{}), true, "codex_thread_env/" + thread},
		{"shared codex mcp", 211, mcpCall(sockRequest{Pane: "w9:p9", SessionID: "stale-agent"}), true, "shared_mcp/"},
		{"a command in a shared daemon's thread", 213, sockRequest{Kind: "cli.call", Name: "a2a_get"}, false, "codex_thread_env/" + thread},
		{"claude pid", 8001, mcpCall(sockRequest{}), true, "claude_pid/claude-sess"},
		{"pane verified", 341, mcpCall(sockRequest{}), true, "pane_verified/pane-agent"},
		{"a session named by hand", 9001, mcpCall(sockRequest{SessionID: "rt-agent"}), true, "none/"},
		{"a pane named by hand", 9101, mcpCall(sockRequest{Pane: "w1:p1"}), true, "none/"},
		{"a pane variable set by hand", 9201, mcpCall(sockRequest{}), true, "none/"},
		{"a thread set by hand", 9301, mcpCall(sockRequest{}), true, "none/"},
		{"a thread set by hand under a live claude", 8101, mcpCall(sockRequest{}), true, "claude_pid/claude-sess"},
	}
	for _, c := range cases {
		got, _ := n.attestCaller(c.pid, parent, c.req, c.mcp)
		if s := callerWire(t, got); s != c.want {
			t.Errorf("%s: %s, want %s", c.name, s, c.want)
		}
	}

	// Without the shared-daemon check, its MCP server would be the stale pane's Agent: the check comes first.
	if got, _ := n.attestCaller(211, parent, sockRequest{Kind: "cli.call"}, false); callerWire(t, got) != "pane_verified/stale-agent" {
		t.Errorf("a command line under the daemon with no thread: %s", callerWire(t, got))
	}

	// Where the system does not tell the socket's peer, only the token attests.
	if got := n.toolCallerOf(nil, mcpCall(sockRequest{SessionID: "rt-token", A2AToken: ticket.Token})); got.CallerAttestation != "a2a_token" || got.CallerSessionID != "rt-token" {
		t.Errorf("no peer, with a token: %+v", got)
	}
	if got := n.toolCallerOf(nil, mcpCall(sockRequest{SessionID: "rt-agent", Pane: "w1:p1"})); got != (assistantwire.ToolCaller{CallerAttestation: "none"}) {
		t.Errorf("no peer: %+v, want none", got)
	}
}

// A sessions file whose process start is not the live process's was left by a claude that exited: the pid now belongs
// to another process, which it does not attest.
func TestAttestCallerDoesNotTrustAReusedClaudePID(t *testing.T) {
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		t.Skip("no process start marks here")
	}
	n, _ := testNode(t)
	self := os.Getpid()
	claude := stubCallerProcs(t, n, nil, map[int][]string{self: {"claude"}})
	parent := func(pid int) (int, error) {
		if pid == 8001 {
			return self, nil
		}
		return 1, nil
	}
	req := sockRequest{Kind: "mcp.call", Name: "kb_search"}
	start, at := selfProcStart(t)
	stale := "Mon Jan  1 00:00:00 2001"
	if runtime.GOOS == "linux" {
		stale = "1"
	}
	writeAttestedClaudeSession(t, claude, self, "gone-sess", stale, 978307200000)
	if got, _ := n.attestCaller(8001, parent, req, true); callerWire(t, got) != "none/" {
		t.Errorf("a reused pid: %s, want none", callerWire(t, got))
	}
	writeAttestedClaudeSession(t, claude, self, "live-sess", start, 0)
	if got, _ := n.attestCaller(8001, parent, req, true); callerWire(t, got) != "claude_pid/live-sess" {
		t.Errorf("the live claude: %s", callerWire(t, got))
	}
	if runtime.GOOS == "darwin" { // a Claude Code that writes no procStart: its startedAt, just after the start
		writeAttestedClaudeSession(t, claude, self, "started-sess", "", at*1000+1500)
		if got, _ := n.attestCaller(8001, parent, req, true); callerWire(t, got) != "claude_pid/started-sess" {
			t.Errorf("startedAt just after the start: %s", callerWire(t, got))
		}
		writeAttestedClaudeSession(t, claude, self, "started-sess", "", (at-3600)*1000)
		if got, _ := n.attestCaller(8001, parent, req, true); callerWire(t, got) != "none/" {
			t.Errorf("startedAt before the process: %s, want none", callerWire(t, got))
		}
	}
}

// A sessions file names a session only for a process the node knows runs Claude Code: its command line, or the pid a
// pane's engine reported as that pane's claude (a wrapper under another name). Any process can write sessions/<pid>.json
// for its own pid, with its own start, before it runs personad tool.
func TestAttestCallerTrustsASessionsFileOnlyFromClaude(t *testing.T) {
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		t.Skip("no process start marks here")
	}
	n, _ := testNode(t)
	self := os.Getpid()
	argv := map[int][]string{self: {"/bin/sh", "-c", "personad tool kb_search"}}
	claude := stubCallerProcs(t, n, nil, argv)
	parent := func(pid int) (int, error) {
		if pid == 8001 {
			return self, nil
		}
		return 1, nil
	}
	req := sockRequest{Kind: "mcp.call", Name: "kb_search"}
	start, _ := selfProcStart(t)
	writeAttestedClaudeSession(t, claude, self, "someone-elses", start, 0)
	if got, _ := n.attestCaller(8001, parent, req, true); callerWire(t, got) != "none/" {
		t.Errorf("a shell's own sessions file: %s, want none", callerWire(t, got))
	}
	n.mu.Lock()
	if n.panePIDs == nil {
		n.panePIDs = map[string]panePID{}
	}
	n.panePIDs["w1:p1"] = panePID{pid: self, checked: time.Now()}
	n.mu.Unlock()
	if got, _ := n.attestCaller(8001, parent, req, true); callerWire(t, got) != "claude_pid/someone-elses" {
		t.Errorf("a pane's claude under a wrapper's name: %s", callerWire(t, got))
	}
	n.mu.Lock()
	delete(n.panePIDs, "w1:p1")
	n.mu.Unlock()
	argv[self] = []string{"node", "/opt/lib/node_modules/@anthropic-ai/claude-code/cli.js"}
	if got, _ := n.attestCaller(8001, parent, req, true); callerWire(t, got) != "claude_pid/someone-elses" {
		t.Errorf("Claude Code under node: %s", callerWire(t, got))
	}
}

// A connected runtime's mcp.tools and mcp.call on its own socket carry the session it owns as runtime_tree, and none
// for a session it does not own; what else goes to the hub is as before.
func TestRuntimeSocketCallsCarryTheOwnedSession(t *testing.T) {
	n, hub := runtimeNode(t)
	var mu sync.Mutex
	var relayed []map[string]any
	hub.mu.Lock()
	hub.answer = func(method string, params json.RawMessage) (any, error, bool) {
		var p map[string]any
		_ = json.Unmarshal(params, &p)
		p["method"] = method
		mu.Lock()
		defer mu.Unlock()
		switch method {
		case "mcp.tools":
			relayed = append(relayed, p)
			return map[string]any{"tools": []proto.Tool{}}, nil, true
		case "mcp.call":
			relayed = append(relayed, p)
			return proto.TextResult("ok", false), nil, true
		}
		return nil, nil, false
	}
	hub.mu.Unlock()
	rt, err := helloAt(t, n.runtimeSock, withInstance(dshHello(), "provider"))
	if err != nil {
		t.Fatal(err)
	}
	publishRuntimeSessions(t, n, rt, "rt-agent")
	var tools, res json.RawMessage
	if err := rt.peer.Call(t.Context(), "mcp.tools", map[string]any{"session_id": "rt-agent"}, &tools); err != nil {
		t.Fatal(err)
	}
	for _, session := range []string{"rt-agent", "not-its-own"} {
		if err := rt.peer.Call(t.Context(), "mcp.call", map[string]any{"name": "kb_search", "session_id": session}, &res); err != nil {
			t.Fatal(err)
		}
	}
	mu.Lock()
	defer mu.Unlock()
	want := []string{"mcp.tools rt-agent runtime_tree rt-agent", "mcp.call rt-agent runtime_tree rt-agent", "mcp.call not-its-own none <nil>"}
	if len(relayed) != len(want) {
		t.Fatalf("relayed %v", relayed)
	}
	for i, p := range relayed {
		if got := fmt.Sprint(p["method"], " ", p["session_id"], " ", p["caller_attestation"], " ", p["caller_session_id"]); got != want[i] {
			t.Errorf("%d: %s, want %s", i, got, want[i])
		}
	}
	if relayed[2]["visibility_unattributed"] != true {
		t.Errorf("a session it does not own lost its unattributed mark: %v", relayed[2])
	}
}

// An MCP server's caller is kept per process and served again; a change of the Claude sessions file it was read from
// (a /clear writes a new session id) makes the node work it out again.
func TestToolCallerKeptPerMCPProcessUntilItsSessionsFileChanges(t *testing.T) {
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		t.Skip("no peer process here")
	}
	n, _ := testNode(t)
	self := os.Getpid()
	claude := stubCallerProcs(t, n, nil, map[int][]string{self: {"claude"}})
	server, _ := dialLocalUnixPair(t) // this test process is the peer
	req := sockRequest{Kind: "mcp.call", Name: "kb_search"}

	// None, and an assistant process still under its key, are not kept: the node may tell more on the next call.
	if got := n.toolCallerOf(server, req); got.CallerAttestation != "none" {
		t.Fatalf("nothing places it yet: %+v", got)
	}
	keyed := &assistantProc{cmd: &exec.Cmd{Process: &os.Process{Pid: self}}, cx: &codexConn{key: "proc-k1"}}
	n.mu.Lock()
	if n.akeys == nil {
		n.akeys = map[string]*assistantProc{}
	}
	n.akeys["proc-k1"] = keyed
	n.mu.Unlock()
	if got := n.toolCallerOf(server, req); got.CallerAttestation != "assistant_proc" || got.CallerSessionID != "proc-k1" {
		t.Fatalf("before its thread: %+v", got)
	}
	n.mu.Lock()
	keyed.id = "thread-1"
	n.mu.Unlock()
	if got := n.toolCallerOf(server, req); got.CallerSessionID != "thread-1" {
		t.Errorf("a kept key outlived its thread's start: %+v", got)
	}
	n.mu.Lock()
	delete(n.akeys, "proc-k1")
	n.mu.Unlock()
	n.callers = callerCache{}

	n.mu.Lock()
	n.procs["s1"] = &assistantProc{id: "s1", cmd: &exec.Cmd{Process: &os.Process{Pid: self}}}
	n.mu.Unlock()
	if got := n.toolCallerOf(server, req); got.CallerAttestation != "assistant_proc" || got.CallerSessionID != "s1" {
		t.Fatalf("first call: %+v", got)
	}
	n.mu.Lock()
	delete(n.procs, "s1")
	n.mu.Unlock()
	if got := n.toolCallerOf(server, req); got.CallerAttestation != "assistant_proc" {
		t.Errorf("a kept caller was worked out again: %+v", got)
	}
	// A command line is worked out each time.
	if got := n.toolCallerOf(server, sockRequest{Kind: "cli.call", Name: "a2a_get"}); got.CallerAttestation != "none" {
		t.Errorf("a command line used a kept caller: %+v", got)
	}

	n.callers = callerCache{}
	start, _ := selfProcStart(t)
	writeAttestedClaudeSession(t, claude, self, "before-clear", start, 0)
	if got := n.toolCallerOf(server, req); got.CallerAttestation != "claude_pid" || got.CallerSessionID != "before-clear" {
		t.Fatalf("claude: %+v", got)
	}
	writeAttestedClaudeSession(t, claude, self, "after-the-clear", start, 0)
	if got := n.toolCallerOf(server, req); got.CallerSessionID != "after-the-clear" {
		t.Errorf("a changed sessions file kept the old caller: %+v", got)
	}
}

// The caller goes to the hub with every forwarded mcp.tools and mcp.call, additive: the session and assistant fields
// the node decides are as before (TestMCPAssistantOnlyFromTheAssistantsProcesses).
func TestMCPRelayCarriesTheAttestedCaller(t *testing.T) {
	if runtime.GOOS != "linux" && runtime.GOOS != "darwin" {
		t.Skip("no peer process here")
	}
	n, hub := runtimeNode(t)
	stubCallerProcs(t, n, nil, nil)
	ask := mcpRelay(t, n, hub)
	n.mu.Lock()
	n.procs["s1"] = &assistantProc{id: "s1", cmd: &exec.Cmd{Process: &os.Process{Pid: os.Getpid()}}}
	n.mu.Unlock()
	for _, req := range []map[string]any{mcpTools(true, "s1"), mcpCall(true, "other")} {
		got := ask(req)
		if got["caller_attestation"] != "assistant_proc" || got["caller_session_id"] != "s1" || got["assistant"] != true || got["session_id"] != "s1" {
			t.Errorf("%v: relayed %v", req["kind"], got)
		}
	}
}

// What the attestation adds to a forwarded call, measured on this machine's own process tree: a kept caller (one
// start-mark read) and one worked out (every check, the real lineage, environments and command lines).
func BenchmarkToolCallerKept(b *testing.B) {
	n, _ := testNode(b)
	dir, err := os.MkdirTemp("", "cab")
	if err != nil {
		b.Fatal(err)
	}
	b.Cleanup(func() { _ = os.RemoveAll(dir) })
	ln, err := net.Listen("unix", filepath.Join(dir, "s"))
	if err != nil {
		b.Fatal(err)
	}
	b.Cleanup(func() { _ = ln.Close() })
	client, err := net.Dial("unix", ln.Addr().String())
	if err != nil {
		b.Fatal(err)
	}
	b.Cleanup(func() { _ = client.Close() })
	server, err := ln.Accept()
	if err != nil {
		b.Fatal(err)
	}
	b.Cleanup(func() { _ = server.Close() })
	req := sockRequest{Kind: "mcp.call", Name: "kb_search"}
	n.toolCallerOf(server, req)
	b.ResetTimer()
	for range b.N {
		n.toolCallerOf(server, req)
	}
}

func BenchmarkToolCallerWorkedOut(b *testing.B) {
	n, _ := testNode(b)
	req := sockRequest{Kind: "mcp.call", Name: "kb_search"}
	self := os.Getpid()
	for range b.N {
		n.attestCaller(self, parentPID, req, true)
	}
}
