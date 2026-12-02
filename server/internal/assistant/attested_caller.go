package assistant

import (
	"context"
	"log/slog"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/callerattest"
	"github.com/nwverse/persona/server/internal/callerattest/callerattestadapt"
)

// The caller a node attests for a tool call it forwards (mcp.tools, mcp.call; caller_session_id and
// caller_attestation, assistantwire.ToolCaller; #20717). The manager records it on the call's context and in a debug
// log line, and nothing decides on it yet: the session the call runs for, whether it is the assistant's, and every
// tool list and refusal stay the node's session_id and assistant and the manager's own checks, as before. Policy that
// needs to know who is calling (#19440) reads it from here. An older node sends neither field, which reads as none.

type attestedCallerKey struct{}

// attestedCaller is a forwarded call's attested caller: the machine whose node sent it, the session its attestation
// vouches for ("" when it vouches for none) and the attestation.
type attestedCaller struct {
	machine, session string
	how              callerattest.Attestation
}

// withAttestedCaller records the caller the node attached to a call of method from machine on ctx, and in a debug log.
func withAttestedCaller(ctx context.Context, method, machine string, c assistantwire.ToolCaller) context.Context {
	how := callerattestadapt.FromWire(c.CallerAttestation)
	session := callerattestadapt.Session(c).String()
	slog.Debug("assistant: tool caller", "method", method, "machine", machine, "session", session,
		"attestation", callerattestadapt.Log(how))
	return context.WithValue(ctx, attestedCallerKey{}, attestedCaller{machine: machine, session: session, how: how})
}

// attestedCallerOf is the caller withAttestedCaller recorded on ctx, false for none recorded (a call that did not come
// from a node's MCP server or command line).
func attestedCallerOf(ctx context.Context) (attestedCaller, bool) {
	c, ok := ctx.Value(attestedCallerKey{}).(attestedCaller)
	return c, ok
}
