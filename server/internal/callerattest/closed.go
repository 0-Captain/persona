package callerattest

import "github.com/nwverse/persona/server/internal/domainkit/defect"

// Attestation is how a node knows which session made a tool call it forwards to its manager (an MCP server's
// mcp.tools or mcp.call, a command line's personad tool), from the surest to none at all:
//   - assistant proc: the caller is, or descends from, a process the node runs for an assistant conversation;
//   - runtime tree: the caller descends from a connected runtime's verified worker, sits in that runtime's tree under
//     the session the runtime gave it, or is the runtime itself calling on its own socket for a session it owns;
//   - a2a token: the caller holds the per-session token the node minted for a runtime's session;
//   - codex thread env: the caller's process environment, below a Codex process, names the Codex thread
//     (CODEX_THREAD_ID) it runs a command for, and the node knows that thread's session;
//   - claude pid: the caller descends from a live process the node knows runs Claude Code (its command line, or a
//     pane's engine), whose sessions file the node read, with the process's start time matching the file's (a reused
//     pid is not that process);
//   - pane verified: the caller descends from a process the node itself tied to an engine pane it maps to a session
//     (a pane variable in an environment alone is not enough);
//   - shared mcp: the caller is an MCP server one Codex app-server shares among its threads, so no one session made the
//     call;
//   - none: the node cannot tell (an older node, a system that does not say who is at the other end of a socket, a
//     program run by hand).
//
// A process environment and a sessions file are the user's own processes' to write: codex thread env and claude pid
// say what the node's bookkeeping reads, not proof against a hostile process of the same user.
//
// The zero Attestation is no attestation; only its constructors make one, and every method raises a defect on it.
type Attestation struct{ attestation uint8 }

// AttestationAssistantProc is a caller in the lineage of a process the node runs for an assistant conversation.
func AttestationAssistantProc() Attestation { return Attestation{attestation: 1} }

// AttestationRuntimeTree is a caller in a connected runtime's process tree, under one of its sessions.
func AttestationRuntimeTree() Attestation { return Attestation{attestation: 2} }

// AttestationClaudePID is a caller descending from a live process the node knows runs Claude Code, with a matching
// sessions file.
func AttestationClaudePID() Attestation { return Attestation{attestation: 3} }

// AttestationPaneVerified is a caller descending from a process the node tied to an engine pane it maps to a session.
func AttestationPaneVerified() Attestation { return Attestation{attestation: 4} }

// AttestationCodexThreadEnv is a caller whose process environment, below a Codex process, names a Codex thread the
// node knows.
func AttestationCodexThreadEnv() Attestation { return Attestation{attestation: 5} }

// AttestationA2AToken is a caller holding a runtime session's per-session token.
func AttestationA2AToken() Attestation { return Attestation{attestation: 6} }

// AttestationSharedMCP is an MCP server one Codex app-server shares among its threads: no single caller.
func AttestationSharedMCP() Attestation { return Attestation{attestation: 7} }

// AttestationNone is a caller the node cannot tell.
func AttestationNone() Attestation { return Attestation{attestation: 8} }

// AttestationVisitor is told which attestation it is.
type AttestationVisitor interface {
	VisitAssistantProc()
	VisitRuntimeTree()
	VisitClaudePID()
	VisitPaneVerified()
	VisitCodexThreadEnv()
	VisitA2AToken()
	VisitSharedMCP()
	VisitNone()
}

// Accept tells v which attestation it is; the zero Attestation is a defect.
func (a Attestation) Accept(v AttestationVisitor) {
	a.known("callerattest.Attestation.Accept")
	switch a.attestation {
	case 1:
		v.VisitAssistantProc()
	case 2:
		v.VisitRuntimeTree()
	case 3:
		v.VisitClaudePID()
	case 4:
		v.VisitPaneVerified()
	case 5:
		v.VisitCodexThreadEnv()
	case 6:
		v.VisitA2AToken()
	case 7:
		v.VisitSharedMCP()
	case 8:
		v.VisitNone()
	default:
		defect.Raise("callerattest.Attestation.Accept", "an Attestation no constructor makes")
	}
}

// NamesSession says whether the attestation vouches for one session: every attestation but shared mcp (the server is
// several sessions') and none (the node cannot tell). A caller's session goes with the attestation only when it does.
// The zero Attestation is a defect.
func (a Attestation) NamesSession() bool {
	a.known("callerattest.Attestation.NamesSession")
	return a != AttestationSharedMCP() && a != AttestationNone()
}

// known raises a defect when a is the zero Attestation, which no method takes; op names the method it was handed to.
func (a Attestation) known(op string) {
	if a == (Attestation{}) {
		defect.Raise(op, "the zero Attestation")
	}
}
