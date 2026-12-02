package nodeproto

// CallerAttestation: the node attaches the caller it attests to every MCP and command-line tool call it forwards for a
// caller (caller_session_id and caller_attestation on mcp.tools and mcp.call, assistantwire.ToolCaller; #20717): its
// MCP servers', personad tool's, A2A MCP servers' and a connected runtime's own socket calls. The visibility-only
// mcp.tools it makes for its own checks carries none. A node without it sends neither field, which the manager reads
// as none. Nothing decides on the caller yet (#19440).
const CallerAttestation = "caller_attestation_v1"

func init() { Announced = append(Announced, CallerAttestation) }
