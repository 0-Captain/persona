package node

import (
	"crypto/hmac"
	"net"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/callerattest"
	"github.com/nwverse/persona/server/internal/callerattest/callerattestadapt"
)

// The caller a node attaches to every MCP and command-line tool call it forwards (#20717, part of #19440): the session
// that made it, when the node can tell, and how the node knows (callerattest.Attestation), sent as caller_session_id
// and caller_attestation on mcp.tools and mcp.call (assistantwire.ToolCaller; nodeproto.CallerAttestation). It is
// recorded only: the session each call goes to the hub with, whether it counts as the assistant's, which tools it is
// shown and which it may call are decided as before (mcpSession, mcpCaller, a2aCaller, cliCall), and nothing reads
// the caller for a decision yet.
//
// The order is the existing checks' (attestCaller): the assistant's own processes, then a connected runtime's tree,
// then a runtime session's A2A token, then a Codex thread's per-command environment, then a live Claude Code process
// with its sessions file, then an engine pane. Where those checks take a process's own word, the attestation asks a
// little more, since any process of the user's can set its environment or write a sessions file for its own pid: a
// thread only from below a Codex process, a sessions file only from a process the node knows runs Claude Code, a
// pane only one the node itself tied to a process, never a pane variable alone. A runtime's calls on its own socket
// (runtimehost.go) carry the session it owns (runtimeSocketCaller). An MCP server whose nearest Codex ancestor is an app-server is shared by
// that app-server's threads (shared_mcp): its environment, a stale pane's included, names no one of them, so the
// checks after it are not asked. Where the system does not tell who is at the other end of the socket (errNoPeer,
// Windows) only the token can attest.
//
// Cost: an MCP server asks once per tools list and per call, so its caller is kept per process (its pid and start
// mark, which a reused pid does not share) for callerFresh; a claude_pid caller is checked against its sessions file
// on every use, and one whose file changed (a /clear writes a new session id) is worked out again. A hit costs one
// start-mark read (and one stat for claude_pid); a miss walks the lineage the existing checks walk, with one
// argument read per ancestor up to the nearest Codex process (and from a thread's carrier up to its Codex, and one
// for a matching sessions file's process), and asks no engine (the pane checks read only what the node already
// holds). Only a settled caller is kept: none, and an assistant process not yet renamed to its thread, are worked
// out again on the next call, so a caller the node learns a few seconds later is not missed. caller_attest_test.go's
// benchmarks measure both. A command line runs once, so its caller is worked out per call, uncached.

// toolCaller is the caller of one forwarded call: the session the attestation vouches for ("" for none).
type toolCaller struct {
	session string
	how     callerattest.Attestation
}

// noCaller is a caller the node cannot tell.
func noCaller() toolCaller { return toolCaller{how: callerattest.AttestationNone()} }

// wire is the caller as mcp.tools and mcp.call carry it.
func (t toolCaller) wire() assistantwire.ToolCaller {
	return callerattestadapt.Caller(t.session, t.how)
}

// putToolCaller adds the caller to an mcp.call's params, as assistantwire.ToolCaller names its fields.
func putToolCaller(params map[string]any, w assistantwire.ToolCaller) {
	if w.CallerSessionID != "" {
		params["caller_session_id"] = w.CallerSessionID.String()
	}
	if w.CallerAttestation != "" {
		params["caller_attestation"] = w.CallerAttestation
	}
}

// callerFresh is how long a kept MCP server's caller serves its later calls; callerCacheMost bounds how many are kept.
const (
	callerFresh     = 10 * time.Second
	callerCacheMost = 512
)

// callerCache keeps each MCP server process's caller (toolCallerOf).
type callerCache struct {
	mu     sync.Mutex
	byProc map[callerProc]callerKept
}

// callerProc is one process: its pid and its start mark, which a later process given the same pid does not have.
type callerProc struct {
	pid   int
	start string
}

// callerKept is a kept caller, as the wire carries it (the node holds no core value: they stay where they are made and
// converted), when it was worked out, and for a claude_pid one the sessions file it read and how that file looked then.
type callerKept struct {
	caller assistantwire.ToolCaller
	at     time.Time
	file   string
	stamp  string // fileStamp(file) when it was read
}

// procArgvOf is pid's command line (nil when it cannot be read); tests replace it.
var procArgvOf = func(pid int) []string {
	argv, err := updateProcessArgv(pid)
	if err != nil {
		return nil
	}
	return argv
}

// toolCallerOf is the caller of the request req that came on c: worked out by attestCaller, and kept per MCP server
// process (callerCache) for mcp.tools and mcp.call. A call that names its conversation per call (an MCP server shared
// by a desktop runtime's conversations, req.MCPConversationID) and a command line (cli.call) are worked out each time.
func (n *Node) toolCallerOf(c net.Conn, req sockRequest) assistantwire.ToolCaller {
	pid, err := peerPID(c)
	if err != nil {
		// No peer process (errNoPeer on Windows, or a connection that is not a unix socket): only the token can tell.
		if s, ok := n.a2aTokenCaller(req); ok {
			return toolCaller{session: s, how: callerattest.AttestationA2AToken()}.wire()
		}
		return noCaller().wire()
	}
	mcp := req.Kind == "mcp.tools" || req.Kind == "mcp.call"
	if !mcp || req.MCPConversationID != "" {
		caller, _ := n.attestCaller(pid, parentPID, req, mcp)
		return caller.wire()
	}
	key := callerProc{pid: pid, start: procStartMarkOf(pid)}
	if key.start == "" {
		caller, _ := n.attestCaller(pid, parentPID, req, mcp) // nothing tells a reused pid: keep nothing
		return caller.wire()
	}
	now := time.Now()
	n.callers.mu.Lock()
	kept, hit := n.callers.byProc[key]
	n.callers.mu.Unlock()
	if hit && now.Sub(kept.at) < callerFresh {
		if kept.file == "" {
			return kept.caller
		}
		if fileStamp(kept.file) == kept.stamp {
			return kept.caller
		}
	}
	caller, file := n.attestCaller(pid, parentPID, req, mcp)
	kept = callerKept{caller: caller.wire(), at: now}
	if !settled(caller) {
		return kept.caller
	}
	if file != "" {
		kept.file, kept.stamp = file, fileStamp(file)
	}
	n.callers.mu.Lock()
	if n.callers.byProc == nil || len(n.callers.byProc) >= callerCacheMost {
		n.callers.byProc = n.callers.pruned(now)
	}
	n.callers.byProc[key] = kept
	n.callers.mu.Unlock()
	return kept.caller
}

// settled: a caller that stays the process's while it runs, so one worth keeping. Not none, which the node may tell
// once it knows more (a pane mapping, a sessions file a claude writes a few seconds after it starts), and not an
// assistant process registered under its key ("proc-…") before its thread started, whose session the node renames
// then (resolveAssistantKey).
func settled(c toolCaller) bool {
	if c.how == callerattest.AttestationNone() {
		return false
	}
	return !(c.how == callerattest.AttestationAssistantProc() && strings.HasPrefix(c.session, "proc-"))
}

// pruned is the kept callers still fresh at now, or none when that is still the most kept. Callers hold c.mu.
func (c *callerCache) pruned(now time.Time) map[callerProc]callerKept {
	out := make(map[callerProc]callerKept, len(c.byProc))
	for k, v := range c.byProc {
		if now.Sub(v.at) < callerFresh {
			out[k] = v
		}
	}
	if len(out) >= callerCacheMost {
		return map[callerProc]callerKept{}
	}
	return out
}

// attestCaller works out the caller of a request from the process pid (parent gives a process's; mcp says it is an
// MCP server's request, not a command line's), in the order the package comment gives, and, for a claude_pid caller,
// the sessions file it read. It reads what the node's own checks read, never the request's word alone: the session a
// request names counts only with the A2A token minted for it.
func (n *Node) attestCaller(pid int, parent func(int) (int, error), req sockRequest, mcp bool) (toolCaller, string) {
	line := lineage(pid, parent)
	// 1. The assistant's own processes and their descendants.
	if id, ok := assistantIn(line, n.localAssistantRoots()); ok {
		return toolCaller{session: n.canonicalAssistantSession(id), how: callerattest.AttestationAssistantProc()}, ""
	}
	// 2. A connected runtime's tree: a verified assistant worker of one that runs assistant conversations, or one of its
	// Agents' processes under the session the runtime gave it.
	if h := n.runtimes.assistantIn(line); h != nil {
		if id, ok := n.runtimeWorkerInLine(h, line, parent); ok {
			return toolCaller{session: n.canonicalAssistantSession(id), how: callerattest.AttestationRuntimeTree()}, ""
		}
	}
	id, inRuntime := n.runtimeAgentCaller(line, req, "")
	if inRuntime && id != "" {
		return toolCaller{session: id, how: callerattest.AttestationRuntimeTree()}, ""
	}
	// 3. A runtime session's A2A token.
	if s, ok := n.a2aTokenCaller(req); ok {
		return toolCaller{session: s, how: callerattest.AttestationA2AToken()}, ""
	}
	if inRuntime {
		return noCaller(), "" // inside a runtime that does not place it: never a pane or thread outside that runtime
	}
	// An MCP server one Codex app-server shares among its threads names no one of them.
	if mcp && sharedCodexMCP(line) {
		return toolCaller{how: callerattest.AttestationSharedMCP()}, ""
	}
	// 4. A Codex thread's per-command environment, from below a Codex process (codexLaunchedThread).
	if thread := codexLaunchedThread(line); thread != "" {
		id := n.taskCodexCaller(thread)
		if id == "" {
			id = n.liveCodexAgentForThread(thread)
		}
		if id != "" && !n.isAssistantSession(id) {
			return toolCaller{session: id, how: callerattest.AttestationCodexThreadEnv()}, ""
		}
		return noCaller(), "" // a thread the node cannot place: never a stale pane's session
	}
	// 5. A live Claude Code process with its sessions file, the same process that wrote it (claudeStartMatches), nearest
	// first as the node's own checks read it (a claude an Agent runs is its own caller), and one the node knows runs
	// Claude Code (claudeProcessKnown): a file any process can write for its own pid names no session by itself.
	for _, ancestor := range line {
		c, ok := n.liveClaudeForPID(ancestor)
		if !ok || !claudeStartMatches(ancestor, c) || !n.claudeProcessKnown(ancestor) {
			continue
		}
		if n.isAssistantSession(c.SessionID) {
			return noCaller(), ""
		}
		return toolCaller{session: c.SessionID, how: callerattest.AttestationClaudePID()},
			filepath.Join(c.dir, strconv.Itoa(ancestor)+".json")
	}
	// 6. An engine pane the node itself tied to one of the processes (knownPaneSession): a Codex thread's only when the
	// pane runs that thread.
	if id := n.knownPaneSession(line, req.Pane, req.CodexThreadID); id != "" {
		return toolCaller{session: id, how: callerattest.AttestationPaneVerified()}, ""
	}
	return noCaller(), ""
}

// codexLaunchedThread is the CODEX_THREAD_ID of the outermost process in line that carries one (outermostCodexThread:
// a command cannot override its Codex shell's), when a Codex process is above that process: Codex sets it for the
// commands it runs, and a process that set it with no Codex above names a thread of its own choosing, so "" then. It
// reads command lines from the carrier's parent up to the first Codex process, its parent as a rule.
func codexLaunchedThread(line []int) string {
	for i := len(line) - 1; i >= 0; i-- {
		thread := paneEnvOfPID(line[i])["CODEX_THREAD_ID"]
		if thread == "" {
			continue
		}
		for _, pid := range line[i+1:] {
			if argv := procArgvOf(pid); len(argv) > 0 {
				if _, ok := codexProcessArgs(pid, argv, ""); ok {
					return thread
				}
			}
		}
		return ""
	}
	return ""
}

// claudeProcessKnown: the node knows pid runs Claude Code, from its command line (isClaudeCmd) or because a pane's
// engine reported it as that pane's claude (panePIDs), the way a wrapper that starts claude under another name shows.
func (n *Node) claudeProcessKnown(pid int) bool {
	if isClaudeCmd(procArgvOf(pid)) {
		return true
	}
	n.mu.Lock()
	defer n.mu.Unlock()
	for _, c := range n.panePIDs {
		if c.pid == pid {
			return true
		}
	}
	return false
}

// knownPaneSession is the session of a pane the node itself tied to one of line's processes (panesForKnownPID: a pid
// a pane's engine reported, or that the node's own scan found running there), never an assistant conversation; with
// reqPane only that pane, and with a Codex thread only a pane that runs it. A pane variable in a process's
// environment (panesOfPID), which the node's checks also read, is not enough here: any process can set one.
func (n *Node) knownPaneSession(line []int, reqPane, thread string) string {
	for _, ancestor := range line {
		panes := n.panesForKnownPID(ancestor)
		if reqPane != "" {
			if !slices.Contains(panes, reqPane) {
				continue
			}
			panes = []string{reqPane}
		}
		for _, pane := range panes {
			if thread != "" {
				if id := n.codexPaneSession(pane, thread, ""); id != "" {
					return id
				}
				continue
			}
			if id := n.paneCaller(pane); id != "" && !n.isAssistantSession(id) {
				return id
			}
		}
	}
	return ""
}

// runtimeSocketCaller is the caller of an mcp.tools or mcp.call a connected runtime makes on its own socket
// (runtimehost.go; a daemon's A2A calls come this way too): the session it names when the runtime owns it
// (runtime_tree, as for a process in its tree), none otherwise.
func runtimeSocketCaller(session string, owned bool) assistantwire.ToolCaller {
	if session != "" && owned {
		return toolCaller{session: session, how: callerattest.AttestationRuntimeTree()}.wire()
	}
	return noCaller().wire()
}

// a2aTokenCaller is the session a request's A2A token was minted for (a2aMCPDigest), when the runtime it names is
// connected, not a daemon, and owns that session: the checks scopedA2AMCP makes before it calls for that session.
func (n *Node) a2aTokenCaller(req sockRequest) (string, bool) {
	if req.A2AToken == "" || n.runtimes == nil {
		return "", false
	}
	runtimeID, token, ok := strings.Cut(req.A2AToken, ":")
	if !ok || !runtimeIDRe.MatchString(runtimeID) || !runtimeIDRe.MatchString(req.SessionID) {
		return "", false
	}
	expected, err := a2aMCPDigest(runtimeID, req.SessionID)
	if err != nil || !hmac.Equal([]byte(expected), []byte(token)) {
		return "", false
	}
	n.runtimes.mu.Lock()
	h := n.runtimes.byRuntime(runtimeID)
	n.runtimes.mu.Unlock()
	if h == nil || h.isDaemon() {
		return "", false
	}
	if owner, _, _ := n.runtimes.belongs(req.SessionID); owner != h {
		return "", false
	}
	return req.SessionID, true
}

// sharedCodexMCP: the nearest Codex process above line's first process (an MCP server) is an app-server, which runs
// several threads and starts its MCP servers for all of them (the 0.163 daemon, the Codex App's bundled one, one an
// Agent was started on). A Codex TUI that runs one thread, or no Codex at all, is not.
func sharedCodexMCP(line []int) bool {
	for i, pid := range line {
		if i == 0 {
			continue
		}
		argv := procArgvOf(pid)
		if len(argv) == 0 {
			continue
		}
		if p, ok := codexProcessArgs(pid, argv, ""); ok {
			return p.endpoint != ""
		}
	}
	return false
}

// claudeStartMatches: pid's process is the claude that wrote c, its sessions/<pid>.json: the start Claude Code wrote
// (procStart) is the process's own (procStartMarkOf). On Linux and Windows the file's start is the system's own mark
// (claudeFileStart); on macOS Claude Code writes the start as ps prints it (lstart, local time, to the second), or,
// from one that does not, startedAt says when it began, which comes after the process started and not long after. A
// file whose start does not match is one a claude that exited left behind for a pid the system gave to another
// process, and attests nothing.
func claudeStartMatches(pid int, c claudeProc) bool {
	mark := procStartMarkOf(pid)
	if mark == "" {
		return false
	}
	if want := claudeFileStart(c.ProcStart); want != "" {
		return mark == want
	}
	secs, ok := strings.CutPrefix(mark, "darwin:")
	if !ok {
		return false
	}
	secs, _, _ = strings.Cut(secs, ".")
	started, err := strconv.ParseInt(secs, 10, 64)
	if err != nil {
		return false
	}
	if t, err := time.ParseInLocation(time.ANSIC, c.ProcStart, time.Local); err == nil && t.Unix() == started {
		return true
	}
	at := c.StartedAt / 1000
	return c.StartedAt > 0 && at >= started && at-started <= claudeStartedWithin
}

// claudeStartedWithin is how long after its process started a claude's startedAt may be, in seconds.
const claudeStartedWithin = 120
