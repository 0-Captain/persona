package assistant

import (
	"context"
	"encoding/json"
	"slices"
	"time"

	"github.com/nwverse/persona/server/internal/devicewire"
	"github.com/nwverse/persona/server/internal/nodeproto"
)

// Owner-trusted runtimes for the Inbox's AI twin (docs/integrations/runtimes.md "Inbox AI twin on an owner-trusted
// runtime"): manager.json inbox.agent.trusted_runtimes (ownconfig.go), carried on the hello as
// HubModels.InboxTrustedRuntimes. The manager hands the list to each computer's node (node.configure
// inbox_trusted_runtimes): on a new connection when it is not empty (nodeConnectCalls), and to every computer online
// when it changes (syncInboxTrustToNodes, from BusHub.setHello). Only a node announcing nodeproto.InboxTrustedRuntimes
// gets it: an older node would read a node.configure with only that field as a full handover. The list also goes on
// every Inbox send (putInboxPermissionMode), and the model configuration admits a launcher for inbox.agent only when
// its node flags it inbox_trusted and this list names its source (inboxTrustedRuntimeLauncher).

// inboxTrustAnnounced reports whether machine's node takes inbox_trusted_runtimes in node.configure.
func (s *Service) inboxTrustAnnounced(machine string) bool {
	nodes, ok := s.physicalDevices().(nodeAnnouncer)
	return ok && nodes.NodeAnnounced(machine, nodeproto.InboxTrustedRuntimes)
}

// inboxTrustNodeCall is a new connection's node.configure with the owner-trusted runtimes (nodeConnectCalls): none when
// the list is empty (a new node starts with none) or the node does not announce the capability.
func (s *Service) inboxTrustNodeCall(ctx context.Context, machine string) (devicewire.NodeCall, bool) {
	if !s.inboxTrustAnnounced(machine) {
		return devicewire.NodeCall{}, false
	}
	trusted := s.hello(ctx).Models.InboxTrustedRuntimes
	if len(trusted) == 0 {
		return devicewire.NodeCall{}, false
	}
	raw, err := json.Marshal(map[string][]string{"inbox_trusted_runtimes": slices.Clone(trusted)})
	if err != nil {
		return devicewire.NodeCall{}, false
	}
	return devicewire.NodeCall{MachineID: machine, Method: "node.configure", Params: raw}, true
}

// syncInboxTrustToNodes hands the current list ([] when empty, which clears it) to every computer online whose node
// announces the capability, after manager.json's list changed. Each push sends the list as it is when it goes out, so
// of two changes at once the nodes end on the last. A computer offline gets it when it next connects.
func (s *Service) syncInboxTrustToNodes(ctx context.Context) {
	d := s.devs
	if d == nil {
		return
	}
	for _, m := range d.List() {
		if !m.Online || s.machinePending(ctx, m.ID) || !s.inboxTrustAnnounced(m.ID) {
			continue
		}
		machineID := m.ID
		go func() {
			s.inbox.trustPush.Lock()
			defer s.inbox.trustPush.Unlock()
			cctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 10*time.Second)
			defer cancel()
			trusted := slices.Clone(s.hello(cctx).Models.InboxTrustedRuntimes)
			if trusted == nil {
				trusted = []string{}
			}
			raw, _ := json.Marshal(map[string][]string{"inbox_trusted_runtimes": trusted})
			if _, err := d.CallNode(cctx, machineID, "node.configure", raw); err != nil {
				s.logf("[%s] inbox trusted runtimes configure: %v", machineID, err)
			}
		}()
	}
}

// trustedRuntimesOf is the owner-trusted runtimes a hello carries (manager.json's, set by ownConfig.over).
func trustedRuntimesOf(h Hello) []string { return h.Models.InboxTrustedRuntimes }

// trustedRuntimesChanged hands the computers online the owner-trusted runtimes when a new hello's differ from the
// ones before it: BusHub.setHello's part of manager.json's change, kept here with the rest.
func (s *Service) trustedRuntimesChanged(ctx context.Context, before []string, h Hello) {
	if s == nil || ctx == nil || slices.Equal(before, trustedRuntimesOf(h)) {
		return
	}
	go s.syncInboxTrustToNodes(ctx)
}
