package callerattest_test

import (
	"slices"
	"testing"

	"github.com/nwverse/persona/server/internal/callerattest"
	"github.com/nwverse/persona/server/internal/domainkit/defect"
)

// raises fails the test unless do raises the defect want ("<op>: <cause>").
func raises(t *testing.T, want string, do func()) {
	t.Helper()
	defer func() {
		t.Helper()
		r := recover()
		if d, ok := r.(defect.Defect); !ok || d.Error() != want {
			t.Errorf("raised %v, want the defect %q", r, want)
		}
	}()
	do()
}

func TestTheZeroAttestationIsADefect(t *testing.T) {
	var zero callerattest.Attestation
	raises(t, "callerattest.Attestation.Accept: the zero Attestation", func() { zero.Accept(nil) })
	raises(t, "callerattest.Attestation.NamesSession: the zero Attestation", func() { zero.NamesSession() })
}

// attestationNames is the test's own visitor: it keeps the name of each attestation it is told.
type attestationNames struct{ names []string }

func (r *attestationNames) VisitAssistantProc()  { r.names = append(r.names, "assistant_proc") }
func (r *attestationNames) VisitRuntimeTree()    { r.names = append(r.names, "runtime_tree") }
func (r *attestationNames) VisitClaudePID()      { r.names = append(r.names, "claude_pid") }
func (r *attestationNames) VisitPaneVerified()   { r.names = append(r.names, "pane_verified") }
func (r *attestationNames) VisitCodexThreadEnv() { r.names = append(r.names, "codex_thread_env") }
func (r *attestationNames) VisitA2AToken()       { r.names = append(r.names, "a2a_token") }
func (r *attestationNames) VisitSharedMCP()      { r.names = append(r.names, "shared_mcp") }
func (r *attestationNames) VisitNone()           { r.names = append(r.names, "none") }

var every = []callerattest.Attestation{callerattest.AttestationAssistantProc(), callerattest.AttestationRuntimeTree(),
	callerattest.AttestationClaudePID(), callerattest.AttestationPaneVerified(), callerattest.AttestationCodexThreadEnv(),
	callerattest.AttestationA2AToken(), callerattest.AttestationSharedMCP(), callerattest.AttestationNone()}

func TestAttestationAcceptTellsEachAttestation(t *testing.T) {
	var got attestationNames
	for _, x := range every {
		x.Accept(&got)
	}
	want := []string{"assistant_proc", "runtime_tree", "claude_pid", "pane_verified", "codex_thread_env", "a2a_token",
		"shared_mcp", "none"}
	if !slices.Equal(got.names, want) {
		t.Errorf("Accept told %q, want %q", got.names, want)
	}
}

// A shared MCP server is several sessions', and none is no one's: neither vouches for a session; every other does.
func TestOnlyAnAttestedCallerNamesASession(t *testing.T) {
	var got []bool
	for _, x := range every {
		got = append(got, x.NamesSession())
	}
	if want := []bool{true, true, true, true, true, true, false, false}; !slices.Equal(got, want) {
		t.Errorf("NamesSession = %v, want %v", got, want)
	}
}
