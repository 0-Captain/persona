package assistant

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgconn"

	"github.com/nwverse/persona/server/internal/prompts"
	"github.com/nwverse/persona/server/internal/proto"
)

// The batch tests again on the real store (Postgres, through todoTestDB: they skip without PERSONA_TEST_DATABASE_URL):
// what the in-memory store cannot show is the whole-key write of the relay queue, a write that fails the way a real
// one does, and a manager that restarts and reads back what the database kept.

// pgBatchService is batchService on store st: the retry gap off and the main conversation running a turn.
func pgBatchService(t *testing.T, st Store, gap time.Duration) (*Service, *fakeHub) {
	t.Helper()
	f := newFakeHub().withMachine()
	f.known["conv1"] = true
	s := withSettings(t, f, New(Options{Hub: f, Store: func() Store { return st }, Logf: testLogf(t)}))
	setSettings(t, s, func(v *Settings) { v.MachineID, v.Main = "server", "conv1" })
	mainStatus(f, proto.StatusWorking)
	was := relayRetryGap
	relayRetryGap = gap
	t.Cleanup(func() { relayRetryGap = was })
	t.Cleanup(func() { stopRelayTimer(s, "conv1"); stopRelayTimer(s, "conv2") })
	return s, f
}

// pgBatchFailStore refuses the write of the relay queue with err while it is set.
type pgBatchFailStore struct {
	Store
	mu  sync.Mutex
	err error
}

func (c *pgBatchFailStore) failWith(err error) {
	c.mu.Lock()
	c.err = err
	c.mu.Unlock()
}

func (c *pgBatchFailStore) PutSetting(ctx context.Context, key string, v any) error {
	c.mu.Lock()
	err := c.err
	c.mu.Unlock()
	if key == relayKey && err != nil {
		return err
	}
	return c.Store.PutSetting(ctx, key, v)
}

// The node took the batch and its answer was lost; the manager restarts before it confirmed. The database kept the
// batch and its try; the restarted manager finds the whole turn in the transcript under the batch id and sends
// nothing again.
func TestRelayBatchPostgresRestartAfterTheNodeTookItBeforeConfirmation(t *testing.T) {
	st := todoTestDB(t)
	s, f := pgBatchService(t, st, 0)
	queueEvent(t, s, "a")
	queueEvent(t, s, "b")
	var sentMu sync.Mutex
	var sentText string
	sentNow := func() string {
		sentMu.Lock()
		defer sentMu.Unlock()
		return sentText
	}
	f.mu.Lock()
	f.onAssistantSend = func(f *fakeHub, p map[string]any) {
		sentMu.Lock()
		sentText, _ = p["text"].(string)
		sentMu.Unlock()
	}
	f.failAssistant = context.DeadlineExceeded
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the doubtful try", func() bool { return !drainingNow(s, "conv1") && sentNow() != "" })
	f.mu.Lock()
	f.failAssistant = nil
	f.onAssistantSend = nil
	f.items = []proto.Item{{Seq: 1, Role: "user", Kind: proto.KindText, Text: sentNow(), TS: time.Now()}} // the node did take it
	f.mu.Unlock()
	restarted := New(Options{Hub: f, Store: func() Store { return st }})
	q := queueOf(restarted, "conv1")
	if len(q) != 2 || q[0].Merged == "" || q[0].TriedAt.IsZero() || !strings.HasPrefix(q[0].OnceID, "relay-b") {
		t.Fatalf("the database kept %+v, want the batch with its try", q)
	}
	b := &restarted.relays
	b.mu.Lock()
	b.st.Queue["conv1"][0].LookAfter = time.Time{}
	b.mu.Unlock()
	restarted.drainRelays("server", []proto.Session{batchIdle})
	waitFor(t, "the confirmation", func() bool { return len(queueOf(restarted, "conv1")) == 0 && !drainingNow(restarted, "conv1") })
	if n := f.sent(); n != 0 {
		t.Fatalf("%d sends after the restart, want none: the turn was in the transcript", n)
	}
	if again := queueOf(New(Options{Hub: f, Store: func() Store { return st }}), "conv1"); len(again) != 0 {
		t.Fatalf("the database still holds %+v after the confirmation", again)
	}
}

// The write before the send fails the ways a real one does (a full disk, a connection the server closed, a deadline):
// nothing is sent, no batch stands, and once the database takes writes again each member goes in once.
func TestRelayBatchPostgresFailedWriteBeforeTheSendLeavesNoBatch(t *testing.T) {
	for name, werr := range map[string]error{
		"disk full":      errors.New("could not extend file: No space left on device"),
		"admin shutdown": &pgconn.PgError{Code: "57P01", Message: "terminating connection due to administrator command"},
		"deadline":       fmt.Errorf("save conversation relay: %w", context.DeadlineExceeded),
	} {
		t.Run(name, func(t *testing.T) {
			st := &pgBatchFailStore{Store: todoTestDB(t)}
			s, f := pgBatchService(t, st, time.Hour)
			queueEvent(t, s, "a")
			queueEvent(t, s, "b")
			tries := relayTries(f, "conv1")
			st.failWith(werr)
			drainIdle(s)
			waitFor(t, "the failed write", func() bool { return !drainingNow(s, "conv1") })
			q := queueOf(s, "conv1")
			if len(q) != 2 || q[0].Merged != "" || q[0].OnceID != "" || len(triesOf(f, tries)) != 0 {
				t.Fatalf("queue %+v, %d tries: want both waiting, no batch, nothing sent", q, len(triesOf(f, tries)))
			}
			st.failWith(nil)
			relayRetryGap = 0
			for range 4 {
				if len(queueOf(s, "conv1")) == 0 {
					break
				}
				drainIdle(s)
				waitFor(t, "the drain", func() bool { return !drainingNow(s, "conv1") })
			}
			all := strings.Join(f.sentTexts("conv1"), "\n")
			if q := queueOf(New(Options{Hub: f, Store: func() Store { return st }}), "conv1"); len(q) != 0 ||
				strings.Count(all, `"title":"Event a"`) != 1 || strings.Count(all, `"title":"Event b"`) != 1 {
				t.Fatalf("the database holds %+v, delivered %q: want both events once", q, f.sentTexts("conv1"))
			}
		})
	}
}

// Two conversations each draining a batch at the same moment, each writing the whole queue key: both turns go in
// once, and the database holds nothing afterwards.
func TestRelayBatchPostgresTwoConversationsDrainTogether(t *testing.T) {
	st := todoTestDB(t)
	s, f := pgBatchService(t, st, 0)
	f.known["conv2"] = true
	f.setSessions("server", proto.Session{SessionID: "conv1", MachineID: "server", Assistant: true, Status: proto.StatusWorking},
		proto.Session{SessionID: "conv2", MachineID: "server", Assistant: true, Status: proto.StatusWorking})
	for _, to := range []string{"conv1", "conv2"} {
		for _, k := range []string{"1", "2", "3"} {
			s.queueRelay(to, relayMsg{From: "example-monitor", FromTitle: "Mon", Tool: extensionEventTool, Key: k, Title: "t", State: "info", At: time.Now().UTC(),
				Text: prompts.RenderExtensionEvent(prompts.ExtensionEvent{ID: "example-monitor", Severity: "info", Name: "Mon", Key: k, Title: "for " + to + " " + k})})
		}
	}
	idle2 := proto.Session{SessionID: "conv2", MachineID: "server", Assistant: true, Status: proto.StatusIdle}
	s.drainRelays("server", []proto.Session{batchIdle, idle2})
	waitFor(t, "both turns", func() bool {
		return len(f.sentTexts("conv1")) == 1 && len(f.sentTexts("conv2")) == 1 && !drainingNow(s, "conv1") && !drainingNow(s, "conv2")
	})
	for _, to := range []string{"conv1", "conv2"} {
		text := f.sentTexts(to)[0]
		if frames(text) != 3 {
			t.Errorf("%s: %q", to, text)
		}
	}
	restarted := New(Options{Hub: f, Store: func() Store { return st }})
	if a, b := queueOf(restarted, "conv1"), queueOf(restarted, "conv2"); len(a)+len(b) != 0 {
		t.Fatalf("the database holds %+v %+v after both turns", a, b)
	}
}

// The other conversation's batch, untried, goes to the database with this one's pre-send write; a restart reads it
// back as it was and it goes in once under the same id.
func TestRelayBatchPostgresAnotherConversationsUntriedBatchSurvivesARestart(t *testing.T) {
	st := todoTestDB(t)
	s, f := pgBatchService(t, st, 0)
	f.known["conv2"] = true
	f.setSessions("server", proto.Session{SessionID: "conv1", MachineID: "server", Assistant: true, Status: proto.StatusWorking},
		proto.Session{SessionID: "conv2", MachineID: "server", Assistant: true, Status: proto.StatusWorking})
	for _, to := range []string{"conv1", "conv2"} {
		for _, k := range []string{"1", "2"} {
			s.queueRelay(to, relayMsg{From: "example-monitor", FromTitle: "Mon", Tool: extensionEventTool, Key: k, Title: "t", State: "info", At: time.Now().UTC(),
				Text: prompts.RenderExtensionEvent(prompts.ExtensionEvent{ID: "example-monitor", Severity: "info", Name: "Mon", Key: k, Title: "for " + to + " " + k})})
		}
	}
	b := &s.relays
	b.mu.Lock()
	now := time.Now()
	if !b.mergeBatchLocked("conv1", 0, false, now) || !b.mergeBatchLocked("conv2", 0, false, now) {
		b.mu.Unlock()
		t.Fatal("no batches were made")
	}
	b.st.Queue["conv1"][0].TriedAt = now.UTC()
	err := s.saveRelayLocked()
	id := b.st.Queue["conv2"][0].OnceID
	b.mu.Unlock()
	if err != nil {
		t.Fatal(err)
	}
	restarted := New(Options{Hub: f, Store: func() Store { return st }})
	if q := queueOf(restarted, "conv2"); len(q) != 2 || q[0].Merged == "" || q[0].OnceID != id {
		t.Fatalf("the database returned %+v, want the batch as it was saved", q)
	}
	tries := relayTries(f, "conv2")
	idle2 := proto.Session{SessionID: "conv2", MachineID: "server", Assistant: true, Status: proto.StatusIdle}
	restarted.drainRelays("server", []proto.Session{idle2})
	waitFor(t, "the turn", func() bool {
		return len(f.sentTexts("conv2")) == 1 && len(queueOf(restarted, "conv2")) == 0 && !drainingNow(restarted, "conv2")
	})
	if got := triesOf(f, tries); len(got) != 1 || got[0] != id || frames(f.sentTexts("conv2")[0]) != 2 {
		t.Fatalf("tries %v, turn %q: want one turn of both under %q", got, f.sentTexts("conv2"), id)
	}
}
