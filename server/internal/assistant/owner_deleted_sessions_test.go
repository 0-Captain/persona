package assistant

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/domainkit/clock/clocktest"
	"github.com/nwverse/persona/server/internal/proto"
)

// deletedEvent hands s the hub's fleet.deleted_sessions with notes.
func deletedEvent(t *testing.T, s *Service, notes map[string]time.Time) {
	t.Helper()
	raw, err := json.Marshal(assistantwire.FleetDeletedSessions{Deleted: notes})
	if err != nil {
		t.Fatal(err)
	}
	if !s.FleetEvent(t.Context(), assistantwire.EventDeletedSessions, raw) {
		t.Fatalf("%s was not taken", assistantwire.EventDeletedSessions)
	}
}

func TestSessionDeletedByOwnerFollowsTheHubsNotes(t *testing.T) {
	s := newTestService(t, newFakeHub())
	at := time.Date(2026, 12, 1, 12, 0, 0, 0, time.UTC)
	offline := proto.Session{MachineID: "box", SessionID: "s1", Status: proto.StatusOffline, UpdatedAt: at.Add(-time.Hour)}

	// An older hub sends no notes: nothing is hidden by them.
	if s.sessionDeletedByOwner("box", offline) {
		t.Fatal("a session is hidden with no notes from the hub")
	}

	deletedEvent(t, s, map[string]time.Time{"box/s1": at})
	if !s.sessionDeletedByOwner("box", offline) {
		t.Fatal("a session the owner deleted is still shown")
	}
	if s.sessionDeletedByOwner("other", offline) {
		t.Fatal("another computer's session of the same id is hidden")
	}
	other := offline
	other.SessionID = "s2"
	if s.sessionDeletedByOwner("box", other) {
		t.Fatal("a session that was not deleted is hidden")
	}

	// Used again after its deletion (a newer turn, a running one, a card, an archive or restore): shown again.
	used := offline
	used.UpdatedAt = at.Add(time.Minute)
	running := offline
	running.Status = proto.StatusWorking
	asking := offline
	asking.PendingInteractions = 1
	restored := offline
	later := at.Add(time.Minute)
	restored.ArchiveChangedAt = &later
	for name, c := range map[string]proto.Session{"used": used, "running": running, "asking": asking, "restored": restored} {
		if s.sessionDeletedByOwner("box", c) {
			t.Errorf("%s: a session used since its deletion stays hidden", name)
		}
	}

	// The notes only add up: an event with an older time for the same session does not move it back, and one without
	// notes (an empty or garbled event) changes nothing.
	deletedEvent(t, s, map[string]time.Time{"box/s1": at.Add(-2 * time.Hour)})
	if !s.sessionDeletedByOwner("box", offline) {
		t.Fatal("an older note replaced the newer one")
	}
	deletedEvent(t, s, nil)
	if !s.FleetEvent(t.Context(), assistantwire.EventDeletedSessions, json.RawMessage(`{"deleted":42}`)) {
		t.Fatal("a garbled event was not taken")
	}
	if !s.sessionDeletedByOwner("box", offline) {
		t.Fatal("an empty or garbled event dropped the notes")
	}
}

func TestOwnerDeletedSessionsComeWithTheHello(t *testing.T) {
	s := newTestService(t, newFakeHub())
	b := NewBusHub(BusOptions{Logf: t.Logf})
	ctx, cancel := context.WithCancel(context.Background())
	cancel() // what onHello starts once a connection is up never starts: none is
	b.mu.Lock()
	b.svc, b.ctx = s, ctx
	b.mu.Unlock()
	b.client.OnConnecting()

	at := time.Date(2026, 12, 1, 12, 0, 0, 0, time.UTC)
	// A note the hub sent while its hello's answer was on its way is kept when the answer is taken after it.
	deletedEvent(t, s, map[string]time.Time{"box/late": at})
	raw, err := json.Marshal(map[string]any{"deleted_sessions": assistantwire.FleetDeletedSessions{Deleted: map[string]time.Time{"box/s1": at}}})
	if err != nil {
		t.Fatal(err)
	}
	if err := b.onHello(raw); err != nil {
		t.Fatal(err)
	}
	for _, id := range []string{"s1", "late"} {
		if !s.sessionDeletedByOwner("box", proto.Session{SessionID: id, Status: proto.StatusOffline, UpdatedAt: at.Add(-time.Minute)}) {
			t.Errorf("%s: a session the hub noted deleted is shown", id)
		}
	}
}

func TestAgentsHighlightsLeaveOutSessionsTheOwnerDeleted(t *testing.T) {
	st := &memStore{}
	f := newFakeHub().withMachine()
	d := newFleetDevs()
	d.add("box", "Box")
	s := withSettings(t, f, New(Options{Hub: f, Devices: d, Store: func() Store { return st }, Logf: testLogf(t)}))
	now := time.Date(2026, 11, 30, 12, 0, 0, 0, time.UTC)
	d.setSessions("box", []proto.Session{
		{MachineID: "box", SessionID: "s-kept", Title: "Kept", Cwd: "/workspace/a", Status: proto.StatusBlocked,
			State: proto.StateNeedsYou, PendingInteractions: 1, UpdatedAt: now.Add(-2 * time.Minute)},
		{MachineID: "box", SessionID: "s-gone", Title: "Deleted", Cwd: "/workspace/b", Status: proto.StatusIdle,
			State: proto.StateIdle, UpdatedAt: now.Add(-6 * time.Hour)},
	})
	s.recordSessionOpenedAt(t.Context(), "box", "s-gone", now.Add(-12*time.Hour))
	listed := func() map[string]bool {
		out := map[string]bool{}
		for _, g := range s.agentsHighlightsAt(context.Background(), now, clocktest.Fixed(now).Now()).Groups {
			for _, it := range g.Items {
				out[it.SessionID] = true
			}
		}
		return out
	}
	if got := listed(); !got["s-kept"] || !got["s-gone"] {
		t.Fatalf("before the deletion: highlights %v, want both sessions", got)
	}
	deletedEvent(t, s, map[string]time.Time{"box/s-gone": now.Add(-time.Hour)})
	if got := listed(); !got["s-kept"] || got["s-gone"] {
		t.Fatalf("after the deletion: highlights %v, want s-kept only", got)
	}
}

func TestEntityLinksHideSessionsTheOwnerDeleted(t *testing.T) {
	st := &memStore{}
	f := newFakeHub().withMachine()
	d := newFleetDevs()
	d.add("box", "Box")
	s := withSettings(t, f, New(Options{Hub: f, Devices: d, Store: func() Store { return st }, Logf: testLogf(t)}))
	at := time.Date(2026, 11, 30, 12, 0, 0, 0, time.UTC)
	d.setSessions("box", []proto.Session{{MachineID: "box", SessionID: "s1", Status: proto.StatusOffline, UpdatedAt: at.Add(-time.Hour)}})
	// A scoped device's token: shown a listed session of no space, as the session lists show it.
	r := httptest.NewRequest(http.MethodGet, "/api/v1/entities/links", nil)
	r.Header.Set(RoleHeader, "scoped")
	ref := proto.EntityRef("session:box/s1")
	if s.hiddenSessionRef(r)(ref) {
		t.Fatal("a listed session outside any space is hidden before its deletion")
	}
	deletedEvent(t, s, map[string]time.Time{"box/s1": at})
	if !s.hiddenSessionRef(r)(ref) {
		t.Fatal("a token that is not a full device's is shown a session the owner deleted")
	}
}
