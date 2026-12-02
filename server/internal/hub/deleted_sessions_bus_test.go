package hub

import (
	"bytes"
	"context"
	"errors"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/assistantwire"
)

// busLines is a manager connection's transport in a test: what the hub writes to it.
type busLines struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *busLines) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *busLines) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

// deletedSessionsHub is a hub with notes in memory whose computer "desk-mac" is manager "desk"'s; every other computer
// is the built-in manager's.
func deletedSessionsHub(t *testing.T) *Hub {
	t.Helper()
	h := newTestHub(t)
	h.store = &settingsStore{vals: map[string][]byte{}}
	h.devices.mu.Lock()
	h.devices.kept = map[string]string{"desk-mac": "desk"}
	h.devices.mu.Unlock()
	return h
}

// Each manager is handed the notes of its own computers only, in its hello's answer, and never in manager.updated.
func TestDeletedSessionsInTheHelloAreTheManagersOwn(t *testing.T) {
	h := deletedSessionsHub(t)
	at := time.Date(2026, 12, 1, 12, 0, 0, 0, time.UTC)
	for _, n := range []struct{ machine, id string }{{"box", "s1"}, {"box", "s2"}, {"desk-mac", "s3"}} {
		if err := h.noteDeleted(t.Context(), n.machine, n.id, at); err != nil {
			t.Fatal(err)
		}
	}
	mine, _ := h.helloDeletedSessions(assistantwire.AssistantID)
	if mine == nil || len(mine.Deleted) != 2 || !mine.Deleted["box/s1"].Equal(at) || !mine.Deleted["box/s2"].Equal(at) {
		t.Fatalf("the built-in manager's notes: %+v", mine)
	}
	desk, _ := h.helloDeletedSessions("desk")
	if desk == nil || len(desk.Deleted) != 1 || !desk.Deleted["desk-mac/s3"].Equal(at) {
		t.Fatalf("desk's notes: %+v", desk)
	}
	if none, ok := h.helloDeletedSessions("other"); none != nil || !ok {
		t.Fatalf("a manager with no computers got notes: %+v", none)
	}
	hello := h.assistantHelloFor(context.Background(), "desk")
	if hello.DeletedSessions == nil || len(hello.DeletedSessions.Deleted) != 1 {
		t.Fatalf("the hello's answer to desk: %+v", hello.DeletedSessions)
	}
	if updatedHello(hello).DeletedSessions != nil {
		t.Fatal("manager.updated would carry the notes")
	}
}

// With no notes, or while they cannot be read, the hello carries none (as an older hub's), and the notes follow once
// they can be read.
func TestDeletedSessionsHelloWithoutNotes(t *testing.T) {
	h := deletedSessionsHub(t)
	if d, ok := h.helloDeletedSessions(assistantwire.AssistantID); d != nil || !ok {
		t.Fatalf("notes with none made: %+v (read %v)", d, ok)
	}
	st := &flakyDeleted{settingsStore: settingsStore{vals: map[string][]byte{}}}
	st.fail.Store(true)
	if err := st.PutSetting(context.Background(), deletedSessionsKey, map[string]time.Time{"box/s1": time.Now().UTC()}); err != nil {
		t.Fatal(err)
	}
	h2 := newTestHub(t)
	h2.store = st
	if d, ok := h2.helloDeletedSessions(assistantwire.AssistantID); d != nil || ok {
		t.Fatalf("unreadable notes in the hello: %+v (read %v)", d, ok)
	}
	if _, read := h2.assistantHello(context.Background(), assistantwire.AssistantID); read {
		t.Fatal("the hello reports unreadable notes read: no retry would start")
	}
	if h2.deletedReadable() {
		t.Fatal("unreadable notes reported readable")
	}
	every, tries := mutesRetryEvery, mutesRetries
	mutesRetryEvery, mutesRetries = 20*time.Millisecond, 500
	t.Cleanup(func() { mutesRetryEvery, mutesRetries = every, tries })
	w := &busLines{}
	rosterConn(h2, assistantwire.AssistantID, w)
	done := make(chan struct{})
	go func() { h2.deletedSessionsRetry(assistantwire.AssistantID); close(done) }()
	time.Sleep(100 * time.Millisecond)
	if strings.Contains(w.String(), assistantwire.EventDeletedSessions) {
		t.Fatalf("unreadable notes sent: %s", w.String())
	}
	st.fail.Store(false)
	select {
	case <-done:
	case <-time.After(10 * time.Second):
		t.Fatal("the retry did not end once the notes could be read")
	}
	eventually(t, 5*time.Second, "the notes once readable", func() bool {
		got := w.String()
		return strings.Contains(got, assistantwire.EventDeletedSessions) && strings.Contains(got, "box/s1")
	})
}

// A new note goes to its computer's manager at once, and a computer handed to another manager brings its notes there.
func TestDeletedSessionNoteGoesToItsComputersManager(t *testing.T) {
	h := deletedSessionsHub(t)
	mine, desk := &busLines{}, &busLines{}
	rosterConn(h, assistantwire.AssistantID, mine)
	rosterConn(h, "desk", desk)
	at := time.Date(2026, 12, 1, 12, 0, 0, 0, time.UTC)
	if err := h.noteDeleted(t.Context(), "desk-mac", "s3", at); err != nil {
		t.Fatal(err)
	}
	eventually(t, 5*time.Second, "desk got the note", func() bool {
		return strings.Contains(desk.String(), assistantwire.EventDeletedSessions) && strings.Contains(desk.String(), "desk-mac/s3")
	})
	if strings.Contains(mine.String(), assistantwire.EventDeletedSessions) {
		t.Fatalf("another manager got desk's note: %s", mine.String())
	}

	if err := h.noteDeleted(t.Context(), "box", "s1", at); err != nil {
		t.Fatal(err)
	}
	h.deletedSessionsHandedOver("box", "desk")
	eventually(t, 5*time.Second, "desk got the handed-over computer's notes", func() bool {
		return strings.Contains(desk.String(), "box/s1")
	})
}

// flakyDeleted is a store whose deletion notes cannot be read while fail is set.
type flakyDeleted struct {
	settingsStore
	fail atomic.Bool
}

func (s *flakyDeleted) Setting(ctx context.Context, key string, out any) (bool, error) {
	if key == deletedSessionsKey && s.fail.Load() {
		return false, errors.New("database hiccup")
	}
	return s.settingsStore.Setting(ctx, key, out)
}
