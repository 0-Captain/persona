package assistant

import (
	"time"

	"github.com/nwverse/persona/server/internal/proto"
)

// The owner deletes a finished Agent session from the Agents list on the hub (DELETE /api/v1/sessions/{mid}/{sid},
// issue #801). The hub keeps the notes and shows the apps its lists without those sessions; this manager is handed
// the notes of its own computers (#21216): all of them in the hello's answer (Hello.DeletedSessions) and each new one
// as it is made (fleet.deleted_sessions). The manager only reads them, to hide the same sessions wherever it decides
// what is shown (sessionDeletedByOwner). They are kept in memory only: whatever the manager shows goes out through a
// connected hub, whose next hello's answer brings them all again after a restart. An older hub sends none, and
// nothing is hidden by them.

// noteOwnerDeleted adds the hub's notes to the ones the manager has. The hub never takes a note back, and a session
// deleted again gets a later time, so the latest of each wins and the order notes arrive in does not matter (a hello's
// answer read before a deletion may be taken after that deletion's event).
func (s *Service) noteOwnerDeleted(notes map[string]time.Time) {
	if len(notes) == 0 {
		return
	}
	s.fleet.ownerDeletedMu.Lock()
	defer s.fleet.ownerDeletedMu.Unlock()
	if s.fleet.ownerDeleted == nil {
		s.fleet.ownerDeleted = make(map[string]time.Time, len(notes))
	}
	for k, at := range notes {
		if k == "" || at.IsZero() {
			continue
		}
		if was, ok := s.fleet.ownerDeleted[k]; !ok || at.After(was) {
			s.fleet.ownerDeleted[k] = at
		}
	}
}

// ownerDeletedAt is when the owner deleted conversation id on machine (proto.Session.ConversationID), if the hub said so.
func (s *Service) ownerDeletedAt(machine, id string) (time.Time, bool) {
	s.fleet.ownerDeletedMu.RLock()
	defer s.fleet.ownerDeletedMu.RUnlock()
	at, ok := s.fleet.ownerDeleted[machine+"/"+id]
	return at, ok
}

// sessionDeletedByOwner reports whether c, a row of machine's, is a session the owner deleted from the Agents list and
// has not used since, so it is shown nowhere the hub's lists would not show it: the hub's own rule
// (proto.Session.HiddenByOwnerDeletion) on the hub's notes. A session used, archived or restored after its deletion is
// shown again.
func (s *Service) sessionDeletedByOwner(machine string, c proto.Session) bool {
	at, ok := s.ownerDeletedAt(machine, c.ConversationID())
	return ok && c.HiddenByOwnerDeletion(at)
}
