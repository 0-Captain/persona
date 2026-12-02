package callerattestadapt

import (
	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/callerattest"
	"github.com/nwverse/persona/server/internal/wireids"
)

// FromWire is the attestation a wire name names (assistant_proc, runtime_tree, claude_pid, pane_verified,
// codex_thread_env, a2a_token, shared_mcp or none). Any other text, the empty one an older node sends and another case
// included, is none: never an attestation the node did not make.
func FromWire(raw string) callerattest.Attestation {
	switch raw {
	case "assistant_proc":
		return callerattest.AttestationAssistantProc()
	case "runtime_tree":
		return callerattest.AttestationRuntimeTree()
	case "claude_pid":
		return callerattest.AttestationClaudePID()
	case "pane_verified":
		return callerattest.AttestationPaneVerified()
	case "codex_thread_env":
		return callerattest.AttestationCodexThreadEnv()
	case "a2a_token":
		return callerattest.AttestationA2AToken()
	case "shared_mcp":
		return callerattest.AttestationSharedMCP()
	default:
		return callerattest.AttestationNone()
	}
}

// Caller is the caller a node attaches to a forwarded tool call: session (the one the node found, "" for none) goes
// only with an attestation that names one (callerattest.Attestation.NamesSession), so shared_mcp and none carry no
// session, and an attestation that names one without a session found is sent as none. The zero Attestation is a
// defect.
func Caller(session string, a callerattest.Attestation) assistantwire.ToolCaller {
	if !a.NamesSession() {
		return assistantwire.ToolCaller{CallerAttestation: Log(a)}
	}
	if session == "" {
		return assistantwire.ToolCaller{CallerAttestation: Log(callerattest.AttestationNone())}
	}
	return assistantwire.ToolCaller{CallerSessionID: wireids.SessionID(session), CallerAttestation: Log(a)}
}

// Session is the session a caller's attestation vouches for, "" when it vouches for none (shared_mcp, none, or a name
// the manager does not know, whatever session came with it).
func Session(c assistantwire.ToolCaller) wireids.SessionID {
	if !FromWire(c.CallerAttestation).NamesSession() {
		return ""
	}
	return c.CallerSessionID
}

// Log is a's wire name for a log line, and only for one. The zero Attestation is a defect.
func Log(a callerattest.Attestation) string {
	var w attestationWire
	a.Accept(&w)
	return w.name
}

// attestationWire reads an Attestation as the wire spells it.
type attestationWire struct{ name string }

func (w *attestationWire) VisitAssistantProc()  { w.name = "assistant_proc" }
func (w *attestationWire) VisitRuntimeTree()    { w.name = "runtime_tree" }
func (w *attestationWire) VisitClaudePID()      { w.name = "claude_pid" }
func (w *attestationWire) VisitPaneVerified()   { w.name = "pane_verified" }
func (w *attestationWire) VisitCodexThreadEnv() { w.name = "codex_thread_env" }
func (w *attestationWire) VisitA2AToken()       { w.name = "a2a_token" }
func (w *attestationWire) VisitSharedMCP()      { w.name = "shared_mcp" }
func (w *attestationWire) VisitNone()           { w.name = "none" }
