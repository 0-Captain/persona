package assistant

import (
	"context"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/prompts"
	"github.com/nwverse/persona/server/internal/proto"
)

func TestApprovalBatchRecoveryAfterQueueHandoff(t *testing.T) {
	for _, tc := range []struct {
		name    string
		drained bool
		legacy  bool
	}{
		{name: "batch still queued"},
		{name: "batch already drained", drained: true},
		{name: "legacy batch drains before journal recovery", drained: true, legacy: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s, f := batchService(t)
			st := s.store()
			queueApprovalResult(t, s, "ixa", "Denied a.")
			entry := approvalJournalEntry{ID: "ixb", MachineID: "server", SessionID: "conv1", Kind: proto.IxPermission,
				Status: "denied", Result: "Denied b.", Finalized: true, UpdatedAt: time.Now().UTC()}
			if err := st.PutSetting(t.Context(), approvalJournalKey, []approvalJournalEntry{entry}); err != nil {
				t.Fatal(err)
			}
			// Stop after handoff, before the journal can remove its copy.
			if err := s.deliverApprovalResult(entry); err != nil {
				t.Fatal(err)
			}
			stored := storedRelayState(t, st)
			q := stored.Queue[entry.SessionID]
			memberID := relayMsgID(entry.SessionID, approvalResultMsg(entry.ID, entry.Result, entry.UpdatedAt))
			if len(q) != 1 || !q[0].holdsID(entry.SessionID, memberID) || !stored.ApprovalHandoffs[memberID] {
				t.Fatalf("expected the member and its handoff in the same saved queue: %+v", stored)
			}
			batchID := relayMsgID(entry.SessionID, q[0])
			tries := relayTries(f, entry.SessionID)
			mainStatus(f, proto.StatusIdle)
			restart := func() *Service {
				s := New(Options{Hub: f, Store: func() Store { return st }})
				t.Cleanup(func() { stopRelayTimer(s, entry.SessionID) })
				return s
			}
			drain := func(s *Service) {
				drainIdle(s)
				waitFor(t, "the batch to drain", func() bool {
					return !drainingNow(s, entry.SessionID) && len(queueOf(s, entry.SessionID)) == 0
				})
			}
			if tc.legacy {
				stored.ApprovalHandoffs = nil
				if err := st.PutSetting(t.Context(), relayKey, stored); err != nil {
					t.Fatal(err)
				}
			}
			if tc.drained {
				drain(restart())
				stored := storedRelayState(t, st)
				if len(stored.Queue[entry.SessionID]) != 0 || !stored.ApprovalHandoffs[memberID] {
					t.Fatalf("removing the batch must keep its handoff until journal cleanup: %+v", stored)
				}
			}
			recovered := restart()
			recovered.recoverApprovalJournals(t.Context())
			var journal []approvalJournalEntry
			if _, err := st.Setting(t.Context(), approvalJournalKey, &journal); err != nil || len(journal) != 0 {
				t.Fatalf("journal after recovery = %+v, %v", journal, err)
			}
			if !tc.drained {
				if got := triesOf(f, tries); len(got) != 0 {
					t.Fatalf("recovery sent the result before the batch drained: %v", got)
				}
				drain(recovered)
			}
			if got := triesOf(f, tries); len(got) != 1 || got[0] != batchID {
				t.Fatalf("tried delivery IDs %v, want only batch %s", got, batchID)
			}
		})
	}
}

func TestExtensionBatchTimeoutRequiresItsOwnTranscriptID(t *testing.T) {
	s, f := batchService(t)
	tries := relayTries(f, "conv1")
	queueBatch := func() relayMsg {
		queueEvent(t, s, "a")
		queueEvent(t, s, "b")
		q := queueOf(s, "conv1")
		if len(q) != 1 || !q[0].isExtensionBatch() {
			t.Fatalf("expected one queued batch: %+v", q)
		}
		return q[0]
	}
	first := queueBatch()
	drainIdle(s)
	waitFor(t, "the first batch to drain", func() bool {
		return f.sent() == 1 && !drainingNow(s, "conv1") && len(queueOf(s, "conv1")) == 0
	})
	firstItem := proto.Item{Seq: 1, Role: "user", Kind: proto.KindText, Text: f.sentTexts("conv1")[0], TS: time.Now()}
	f.setItems(firstItem)
	second := queueBatch()
	firstID, secondID := relayMsgID("conv1", first), relayMsgID("conv1", second)
	if first.Text != second.Text || firstID == secondID {
		t.Fatal("expected identical event frames under different delivery IDs")
	}
	if got := prompts.RelayMessageID(firstItem.Text); got != firstID {
		t.Errorf("first transcript delivery ID = %q, want %s", got, firstID)
	}
	f.mu.Lock()
	prev := f.onAssistantSend
	var secondText string
	f.onAssistantSend = func(f *fakeHub, p map[string]any) {
		prev(f, p)
		secondText, _ = p["text"].(string)
	}
	f.failAssistant = context.DeadlineExceeded
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the second send to time out", func() bool {
		return !drainingNow(s, "conv1") && len(triesOf(f, tries)) == 2
	})
	q := queueOf(s, "conv1")
	if len(q) != 1 || relayMsgID("conv1", q[0]) != secondID || q[0].LookAfter.IsZero() {
		t.Fatalf("the earlier transcript item retired the second batch: %+v", q)
	}
	f.mu.Lock()
	secondItem := proto.Item{Seq: 2, Role: "user", Kind: proto.KindText, Text: secondText, TS: time.Now()}
	f.mu.Unlock()
	if got := prompts.RelayMessageID(secondItem.Text); got != secondID {
		t.Fatalf("second transcript delivery ID = %q, want %s", got, secondID)
	}
	f.setItems(firstItem, secondItem)
	dueNow(s)
	drainIdle(s)
	waitFor(t, "the second batch to reconcile", func() bool {
		return !drainingNow(s, "conv1") && len(queueOf(s, "conv1")) == 0
	})
	if got := triesOf(f, tries); len(got) != 2 || got[0] != firstID || got[1] != secondID {
		t.Fatalf("tried delivery IDs %v, want one try per batch", got)
	}
}
