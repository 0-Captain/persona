package assistantwire

import "github.com/nwverse/persona/server/internal/wireids"

// ToolCaller is who made a tool call a node forwards to its manager (mcp.tools and mcp.call from its MCP servers, a
// command line's personad tool, an A2A MCP server or a connected runtime's own socket), as the node attests it (#20717): the session, when the attestation vouches for one,
// and how the node knows (CallerAttestation: assistant_proc, runtime_tree, claude_pid, pane_verified,
// codex_thread_env, a2a_token, shared_mcp or none; internal/callerattest). Both are additive and omitted when empty:
// an older node sends neither, and the manager reads that, or any name it does not know, as none. A node that sends
// them announces nodeproto.CallerAttestation. The manager only records the caller; nothing decides on it yet (#19440).
type ToolCaller struct {
	CallerSessionID   wireids.SessionID `json:"caller_session_id,omitempty"`
	CallerAttestation string            `json:"caller_attestation,omitempty"`
}
