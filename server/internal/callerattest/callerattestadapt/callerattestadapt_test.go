package callerattestadapt_test

import (
	"encoding/json"
	"testing"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/callerattest"
	"github.com/nwverse/persona/server/internal/callerattest/callerattestadapt"
)

var names = map[string]callerattest.Attestation{
	"assistant_proc":   callerattest.AttestationAssistantProc(),
	"runtime_tree":     callerattest.AttestationRuntimeTree(),
	"claude_pid":       callerattest.AttestationClaudePID(),
	"pane_verified":    callerattest.AttestationPaneVerified(),
	"codex_thread_env": callerattest.AttestationCodexThreadEnv(),
	"a2a_token":        callerattest.AttestationA2AToken(),
	"shared_mcp":       callerattest.AttestationSharedMCP(),
	"none":             callerattest.AttestationNone(),
}

// Every attestation round-trips through its wire name, and the name is its log text.
func TestEveryAttestationRoundTripsThroughItsWireName(t *testing.T) {
	for name, a := range names {
		if got := callerattestadapt.FromWire(name); got != a {
			t.Errorf("FromWire(%q) is another attestation", name)
		}
		if got := callerattestadapt.Log(a); got != name {
			t.Errorf("Log = %q, want %q", got, name)
		}
	}
}

// An older node sends no attestation; a newer one may send a name this manager does not know: both read as none.
func TestAnUnknownOrMissingNameIsNone(t *testing.T) {
	for _, raw := range []string{"", "Assistant_Proc", "claude", "trusted", " none"} {
		if got := callerattestadapt.FromWire(raw); got != callerattest.AttestationNone() {
			t.Errorf("FromWire(%q) = %s, want none", raw, callerattestadapt.Log(got))
		}
	}
}

// The caller goes on the wire with its session only when its attestation vouches for one.
func TestCallerCarriesASessionOnlyWhenAttested(t *testing.T) {
	cases := []struct {
		session string
		a       callerattest.Attestation
		want    string
	}{
		{"s1", callerattest.AttestationClaudePID(), `{"caller_session_id":"s1","caller_attestation":"claude_pid"}`},
		{"s1", callerattest.AttestationAssistantProc(), `{"caller_session_id":"s1","caller_attestation":"assistant_proc"}`},
		{"s1", callerattest.AttestationSharedMCP(), `{"caller_attestation":"shared_mcp"}`},
		{"s1", callerattest.AttestationNone(), `{"caller_attestation":"none"}`},
		{"", callerattest.AttestationPaneVerified(), `{"caller_attestation":"none"}`},
	}
	for _, c := range cases {
		b, err := json.Marshal(callerattestadapt.Caller(c.session, c.a))
		if err != nil || string(b) != c.want {
			t.Errorf("Caller(%q, %s) = %s (%v), want %s", c.session, callerattestadapt.Log(c.a), b, err, c.want)
		}
	}
}

// The wire round trip: what a node encodes, a manager decodes to the same attestation and session; an older node's
// query, with neither field, decodes to none with no session.
func TestToolCallerWireRoundTrip(t *testing.T) {
	caller := callerattestadapt.Caller("s1", callerattest.AttestationCodexThreadEnv())
	q := assistantwire.MCPToolsQuery{SessionID: "s1", ToolCaller: caller}
	b, err := json.Marshal(q)
	if err != nil {
		t.Fatal(err)
	}
	var back assistantwire.MCPToolsQuery
	if err := json.Unmarshal(b, &back); err != nil {
		t.Fatal(err)
	}
	if got := callerattestadapt.FromWire(back.CallerAttestation); got != callerattest.AttestationCodexThreadEnv() {
		t.Errorf("decoded %s, want codex_thread_env", callerattestadapt.Log(got))
	}
	if got := callerattestadapt.Session(back.ToolCaller); got != "s1" {
		t.Errorf("Session = %q, want s1", got)
	}
	var old assistantwire.MCPToolsQuery
	if err := json.Unmarshal([]byte(`{"session_id":"s1","assistant":false,"guest":false}`), &old); err != nil {
		t.Fatal(err)
	}
	if got := callerattestadapt.FromWire(old.CallerAttestation); got != callerattest.AttestationNone() {
		t.Errorf("an older node's query decoded %s, want none", callerattestadapt.Log(got))
	}
	if got := callerattestadapt.Session(old.ToolCaller); got != "" {
		t.Errorf("an older node's query has session %q, want none", got)
	}
	forged := assistantwire.ToolCaller{CallerSessionID: "s2", CallerAttestation: "shared_mcp"}
	if got := callerattestadapt.Session(forged); got != "" {
		t.Errorf("a shared_mcp caller vouches for %q, want no session", got)
	}
}
