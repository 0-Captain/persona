package proto

import "time"

// The owner deletes a finished Agent session from the Agents list (issue #801): the hub notes when, by
// "<machine>/<ConversationID>", and leaves the session out of what it shows while the note still holds. The hub owns
// the notes; it hands its managers those of their own computers (assistantwire.EventDeletedSessions, #21216), so the
// hub and the managers decide with this one rule.

// StaysDeletedSince reports whether s stays out of the lists given that the owner deleted it at at: it has not run or
// been used since. Finished, seen (idle) and interrupted sessions count like offline: the user asked for it to go, and
// only new work brings it back (#6433 follow-up). Status alone is no use: being looked at turns done into idle, a Codex
// App thread reads done / idle for days after its last turn, and a restart can mark an unchanged transcript
// interrupted. What counts is a turn running (working, blocked) or a newer updated_at, the session's last real exchange.
func (s *Session) StaysDeletedSince(at time.Time) bool {
	finished := s.Status == StatusOffline || s.Status == StatusDone || s.Status == StatusIdle ||
		s.Status == StatusUnknown || s.Status == StatusInterrupted
	return finished && !s.Starting && !s.Assistant && s.PendingInteractions == 0 && !s.UpdatedAt.After(at)
}

// HiddenByOwnerDeletion reports whether the owner's deletion at at still hides s, in normal and archived lists alike:
// an explicit archive or restore after it brings the session back, as does any use (StaysDeletedSince).
func (s *Session) HiddenByOwnerDeletion(at time.Time) bool {
	return (s.ArchiveChangedAt == nil || !s.ArchiveChangedAt.After(at)) && s.StaysDeletedSince(at)
}
