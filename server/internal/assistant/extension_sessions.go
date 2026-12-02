package assistant

import (
	"context"

	"github.com/nwverse/persona/server/internal/proto"
)

// SessionsAsShown are those of machine's sessions whose id is in ids, each as the apps get it (todoRunSessions: the
// node's rows decorated as listedSession decorates one, the archive's row for one the node no longer lists, the
// deleted ones marked) with its folder's Hide marked: the rows the extensions' session slots decide on
// (extmgr extension_session_slots.go, sessionShownToExtensions). The node's own rows say nothing of an assistant or
// guest conversation, a space, a folder's Hide or a deletion, so the slots never read them. None when the computer is
// unknown or does not answer: the slots show nothing then.
func (s *Service) SessionsAsShown(ctx context.Context, machine string, ids []string) []proto.Session {
	if machine == "" || machine == DeviceAll || len(ids) == 0 {
		return nil
	}
	want := make(map[string]bool, len(ids))
	for _, id := range ids {
		want[id] = true
	}
	list, err := s.todoRunSessions(ctx, machine, want)
	if err != nil {
		return nil
	}
	out := list[:0]
	for _, row := range list {
		if row.MachineID != "" && row.MachineID != machine {
			continue
		}
		row.MachineID = machine
		row.SetHiddenByDirectory(row.HiddenByDirectory() || s.hiddenByDirectory(machine, row))
		out = append(out, row)
	}
	return out
}
