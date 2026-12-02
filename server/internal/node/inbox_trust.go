package node

// Owner-trusted runtimes for the Inbox's AI twin (docs/integrations/runtimes.md "Inbox AI twin on an owner-trusted
// runtime"). By default origin:inbox conversations run only on the Claude, Codex or TRAE command lines or the verified
// built-in companion (runtimeSupportsInbox). The owner can name third-party runtime ids in manager.json
// inbox.agent.trusted_runtimes; the manager hands that list to this node with node.configure inbox_trusted_runtimes
// (setInboxTrustedRuntimes) and repeats it on every assistant.send / session.send of an Inbox conversation
// (withInboxTrustedCall). A runtime then takes the conversation only when both name it and it meets
// inboxTrustCapsLocked. A new Node, which is every new hub connection, starts with an empty set and refuses until the
// manager hands the list over again.

import (
	"context"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"github.com/nwverse/persona/server/internal/compat"
	"github.com/nwverse/persona/server/internal/proto"
)

// maxInboxTrustedRuntimes bounds the owner's list, as the manager does when it reads manager.json.
const maxInboxTrustedRuntimes = 32

// normalizeInboxTrustedRuntimes trims ids, keeps the ones shaped like a runtime id, drops the built-in companion's id,
// and returns them sorted without duplicates (at most maxInboxTrustedRuntimes); nil when none is left.
func normalizeInboxTrustedRuntimes(ids []string) []string {
	var out []string
	for _, id := range ids {
		id = strings.TrimSpace(id)
		if id == "" || id == agyRuntimeID || !runtimeIDRe.MatchString(id) || slices.Contains(out, id) {
			continue
		}
		out = append(out, id)
	}
	slices.Sort(out)
	if len(out) > maxInboxTrustedRuntimes {
		out = out[:maxInboxTrustedRuntimes]
	}
	return out
}

// setInboxTrustedRuntimes replaces the runtime ids this node trusts with origin:inbox (node.configure
// inbox_trusted_runtimes; [] clears them). When the set changes the hub hears launchers.changed, so the manager reads
// the launchers' inbox_trusted flags again.
func (n *Node) setInboxTrustedRuntimes(ids []string) {
	next := normalizeInboxTrustedRuntimes(ids)
	var prev []string
	if cur := n.inboxTrusted.Swap(&next); cur != nil {
		prev = *cur
	}
	if slices.Equal(prev, next) {
		return
	}
	if n.peer != nil {
		_ = n.peer.Notify("launchers.changed", map[string]any{})
	}
}

// inboxTrustedRuntime reports whether the owner's list on this node names runtime id.
func (n *Node) inboxTrustedRuntime(id string) bool {
	if n == nil || id == "" {
		return false
	}
	cur := n.inboxTrusted.Load()
	return cur != nil && slices.Contains(*cur, id)
}

// runtimeTrustedForInbox reports whether h is a third-party runtime this node trusts with origin:inbox: named by the
// owner's list here and meeting inboxTrustCapsLocked. It is never true for the built-in companion.
func (n *Node) runtimeTrustedForInbox(h *runtimeConn) bool {
	if n == nil || h == nil {
		return false
	}
	h.mu.Lock()
	ok, id := h.inboxTrustCapsLocked(), h.hello.Runtime
	h.mu.Unlock()
	return ok && n.inboxTrustedRuntime(id)
}

// runtimeAcceptsInbox is the origin:inbox gate where no manager call carries its own list (session.modes,
// session.attest_origin): the verified built-in companion, or a runtime this node trusts. The conversation got there
// through runtimeAcceptsInboxCall, and session.attest_origin still needs a one-time token only such a call issues.
func (n *Node) runtimeAcceptsInbox(h *runtimeConn) bool {
	return n.runtimeSupportsInbox(h) || n.runtimeTrustedForInbox(h)
}

// runtimeAcceptsInboxCall is the origin:inbox gate for assistant.send and session.send: the verified built-in
// companion, or a runtime this node trusts that the calling manager's own list (inbox_trusted_runtimes on the call)
// also names. Without the manager's word on the call, a third-party runtime is refused as before.
func (n *Node) runtimeAcceptsInboxCall(ctx context.Context, h *runtimeConn) bool {
	if n.runtimeSupportsInbox(h) {
		return true
	}
	if !n.runtimeTrustedForInbox(h) {
		return false
	}
	return slices.Contains(inboxTrustedCallFrom(ctx), h.id())
}

type inboxTrustedCallKey struct{}

// withInboxTrustedCall is ctx carrying the runtime ids the calling manager trusts with origin:inbox on this call
// (assistant.send / session.send inbox_trusted_runtimes, assistantwire.InboxTrustedRuntimesParam).
func withInboxTrustedCall(ctx context.Context, ids []string) context.Context {
	if len(ids) == 0 {
		return ctx
	}
	return context.WithValue(ctx, inboxTrustedCallKey{}, normalizeInboxTrustedRuntimes(ids))
}

// inboxTrustedCallFrom is what withInboxTrustedCall put in ctx; nil when the call named none.
func inboxTrustedCallFrom(ctx context.Context) []string {
	ids, _ := ctx.Value(inboxTrustedCallKey{}).([]string)
	return ids
}

// inboxTrustedLauncherLocked reports whether launcher l, as h's form lists it, is an owner-trusted runtime's assistant
// launcher (proto.Launcher.InboxTrusted). trusted is the node's set (Node.inboxTrustedRuntime); nil trusts none.
// Callers hold h.mu.
func (h *runtimeConn) inboxTrustedLauncherLocked(l proto.Launcher, trusted func(string) bool) bool {
	return trusted != nil && l.Assistant && !l.BuiltinCompanion && h.inboxTrustCapsLocked() && trusted(h.hello.Runtime)
}

// personadExecutable reports whether exe, the executable of the process at the other end of the runtime socket, is
// personad (by this node's own path, or by its program name, older name included): a relay such as the manager's
// egress proxy for an extension's sandbox, never a runtime of its own.
func personadExecutable(exe, self string) bool {
	if exe == "" {
		return false
	}
	if self != "" && (filepath.Clean(exe) == filepath.Clean(self) || filepath.Base(exe) == filepath.Base(self)) {
		return true
	}
	base := strings.TrimSuffix(strings.ToLower(filepath.Base(exe)), ".exe")
	return base == "personad" || base == compat.DaemonBinary
}

// peerRunsPersonad is personadExecutable for process pid. An executable that cannot be read counts as personad: an
// unknown peer is never trusted with the Inbox.
func peerRunsPersonad(pid int) bool {
	if pid <= 0 {
		return false
	}
	exe, err := processExecPath(pid)
	if err != nil || exe == "" {
		return true
	}
	self, _ := os.Executable()
	return personadExecutable(exe, self)
}
