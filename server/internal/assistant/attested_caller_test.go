package assistant

import (
	"context"
	"testing"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/callerattest"
)

// The manager records the caller a node attests as it is; an older node's call (no fields) and a name it does not know
// read as none, with no session, and so does a session that came with an attestation that vouches for none.
func TestAttestedCallerRecordsWhatTheNodeAttests(t *testing.T) {
	if _, ok := attestedCallerOf(context.Background()); ok {
		t.Fatal("a context no node call made has a caller")
	}
	cases := []struct {
		name    string
		in      assistantwire.ToolCaller
		session string
		how     callerattest.Attestation
	}{
		{"claude pid", assistantwire.ToolCaller{CallerSessionID: "s1", CallerAttestation: "claude_pid"}, "s1", callerattest.AttestationClaudePID()},
		{"assistant", assistantwire.ToolCaller{CallerSessionID: "a1", CallerAttestation: "assistant_proc"}, "a1", callerattest.AttestationAssistantProc()},
		{"older node", assistantwire.ToolCaller{}, "", callerattest.AttestationNone()},
		{"unknown name", assistantwire.ToolCaller{CallerSessionID: "s1", CallerAttestation: "root"}, "", callerattest.AttestationNone()},
		{"shared mcp", assistantwire.ToolCaller{CallerSessionID: "s1", CallerAttestation: "shared_mcp"}, "", callerattest.AttestationSharedMCP()},
	}
	for _, c := range cases {
		got, ok := attestedCallerOf(withAttestedCaller(context.Background(), "mcp.call", "mac", c.in))
		if !ok {
			t.Fatalf("%s: no caller recorded", c.name)
		}
		if got.machine != "mac" || got.session != c.session || got.how != c.how {
			t.Errorf("%s: recorded %q/%q and another attestation, want mac/%q", c.name, got.machine, got.session, c.session)
		}
	}
}
