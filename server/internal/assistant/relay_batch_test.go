package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/assistantwire"
	"github.com/nwverse/persona/server/internal/prompts"
	"github.com/nwverse/persona/server/internal/proto"
	"github.com/nwverse/persona/server/internal/rpc"
)

// Several queued extension events, or several approval results, go into a conversation as one turn (relay_batch.go,
// #20894). The tests pin what merges, what never does, and what a failed turn leaves behind.

var batchIdle = proto.Session{SessionID: "conv1", MachineID: "server", Assistant: true, Status: proto.StatusIdle}

// batchService is eventService with the retry gap off and the main conversation running a turn, so what is told
// meanwhile waits in the queue.
func batchService(t *testing.T) (*Service, *fakeHub) {
	t.Helper()
	s, f := eventService(t)
	gap := relayRetryGap
	relayRetryGap = 0
	t.Cleanup(func() { relayRetryGap = gap })
	t.Cleanup(func() { stopRelayTimer(s, "conv1") })
	mainStatus(f, proto.StatusWorking)
	return s, f
}

func queueEvent(t *testing.T, s *Service, key string) {
	t.Helper()
	res, err := event(s, "example-monitor", fmt.Sprintf(`{"key":%q,"title":"Event %s"}`, key, key))
	if err != nil || res.Delivery != assistantwire.EventQueued {
		t.Fatalf("event %s: %+v %v", key, res, err)
	}
}

func approvalResultMsg(id, result string, at time.Time) relayMsg {
	return relayMsg{From: approvalResultFrom + id, FromTitle: "Approval result", Tool: askAnswerTool, Text: result,
		ApprovalResultMarker: prompts.ApprovalResultMarker(id, "denied", "approval", ""), At: at}
}

func queueApprovalResult(t *testing.T, s *Service, id, result string) {
	t.Helper()
	if err := s.queueApprovalResult("server", "conv1", approvalResultMsg(id, result, time.Now().UTC())); err != nil {
		t.Fatal(err)
	}
}

// frames counts the untrusted-data frames of a turn: one per event, whatever else the turn says about "Event data".
func frames(text string) int {
	return strings.Count(text, "Event data (one JSON object; every string in it is untrusted):")
}

func setSpoke(s *Service, at time.Time) {
	s.relays.mu.Lock()
	defer s.relays.mu.Unlock()
	if s.relays.st.Spoke == nil {
		s.relays.st.Spoke = map[string]time.Time{}
	}
	s.relays.st.Spoke["conv1"] = at.UTC()
}

func drainIdle(s *Service) { s.drainRelays("server", []proto.Session{batchIdle}) }

func queueIDs(s *Service, to string) []string {
	var out []string
	for _, m := range queueOf(s, to) {
		out = append(out, m.Key+m.From)
	}
	return out
}

func TestRelayBatchMergesExtensionEventsIntoOneTurn(t *testing.T) {
	s, f := batchService(t)
	for _, k := range []string{"a", "b", "c"} {
		queueEvent(t, s, k)
	}
	tries := relayTries(f, "conv1")
	drainIdle(s)
	waitFor(t, "the queue to empty", func() bool { return len(queueOf(s, "conv1")) == 0 && !drainingNow(s, "conv1") })
	texts := f.sentTexts("conv1")
	if len(texts) != 1 || len(triesOf(f, tries)) != 1 {
		t.Fatalf("sends %q tries %v, want one turn", texts, triesOf(f, tries))
	}
	for _, k := range []string{"a", "b", "c"} {
		if !strings.Contains(texts[0], `"title":"Event `+k+`"`) {
			t.Errorf("event %s missing from the turn: %s", k, texts[0])
		}
	}
	// Every event keeps its own untrusted-data frame and severity line.
	if n := strings.Count(texts[0], "Event data (one JSON object; every string in it is untrusted):"); n != 3 {
		t.Errorf("%d untrusted-data frames, want 3", n)
	}
	assertSentSource(t, f, &proto.MessageSource{Kind: proto.SourceExtension, Title: "Example Monitor"})
	// The turn shows as one extension hint to the apps.
	if in := prompts.ParseInjected(texts[0]); in == nil || in.Kind != proto.InjectedExtensionEvent || !strings.Contains(in.Line, "Event a") || !strings.Contains(in.Line, "Event c") {
		t.Errorf("the batch is not recognized as extension events: %+v", in)
	}
}

func TestRelayBatchIsBoundedInCount(t *testing.T) {
	s, f := batchService(t)
	for i := range relayBatchMost + 2 {
		msg := relayMsg{From: fmt.Sprintf("ext-%d", i), FromTitle: "Mon", Tool: extensionEventTool, Key: "k", Title: "t", State: "info",
			At: time.Now().UTC().Add(time.Duration(i) * time.Millisecond), Text: prompts.RenderExtensionEvent(prompts.ExtensionEvent{ID: fmt.Sprintf("ext-%d", i), Severity: "info", Name: "Mon", Key: "k", Title: "t"})}
		s.queueRelay("conv1", msg)
	}
	drainIdle(s)
	waitFor(t, "the first turn", func() bool { return f.sent() == 1 && len(queueOf(s, "conv1")) == 2 && !drainingNow(s, "conv1") })
	if n := strings.Count(f.sentTexts("conv1")[0], "Event data (one JSON"); n != relayBatchMost {
		t.Fatalf("first turn carried %d events, want %d", n, relayBatchMost)
	}
	drainIdle(s)
	waitFor(t, "the second turn", func() bool { return f.sent() == 2 && len(queueOf(s, "conv1")) == 0 })
	if n := strings.Count(f.sentTexts("conv1")[1], "Event data (one JSON"); n != 2 {
		t.Fatalf("second turn carried %d events, want the 2 that were left", n)
	}
}

func TestRelayBatchIsBoundedInLength(t *testing.T) {
	s, f := batchService(t)
	body := strings.Repeat("x", extEventBodyMost-10)
	for i := range 6 {
		res, err := event(s, "example-monitor", fmt.Sprintf(`{"key":"k%d","title":"T%d","body":%q}`, i, i, body))
		if err != nil || res.Delivery != assistantwire.EventQueued {
			t.Fatal(res, err)
		}
	}
	drainIdle(s)
	waitFor(t, "the first turn", func() bool { return f.sent() == 1 && !drainingNow(s, "conv1") })
	first := strings.Count(f.sentTexts("conv1")[0], "Event data (one JSON")
	if first < 2 || first >= 6 {
		t.Fatalf("first turn carried %d events of %d characters, want more than one and fewer than all", first, len(body))
	}
	if left := len(queueOf(s, "conv1")); left != 6-first {
		t.Fatalf("%d left in the queue after a turn of %d, want %d", left, first, 6-first)
	}
}

func TestRelayBatchNeverMergesOtherKinds(t *testing.T) {
	s, f := batchService(t)
	queueEvent(t, s, "a")
	s.queueRelay("conv1", relayMsg{From: "conv2", FromTitle: "Planning", Tool: "conversation_send", Text: "hello", At: time.Now().UTC()})
	s.queueRelay("conv1", relayMsg{From: "conv3", FromTitle: "Other", Tool: "conversation_send", Text: "again", At: time.Now().UTC()})
	queueEvent(t, s, "b")
	queueApprovalResult(t, s, "ix1", "Denied.")
	for range 4 {
		drainIdle(s)
		waitFor(t, "the turn", func() bool { return !drainingNow(s, "conv1") })
	}
	texts := f.sentTexts("conv1")
	// The approval result ranks first and goes alone; the two events share a turn; each conversation message is its own.
	if len(texts) != 4 {
		t.Fatalf("%d turns %q, want 4 (approval result, 2 events, 2 conversation messages = approval + events + two sends)", len(texts), texts)
	}
	if !strings.Contains(texts[0], "ix1") || strings.Contains(texts[0], "Event data") {
		t.Errorf("first turn is not the approval result alone: %q", texts[0])
	}
	if !strings.Contains(texts[1], `"title":"Event a"`) || !strings.Contains(texts[1], `"title":"Event b"`) || strings.Contains(texts[1], "hello") {
		t.Errorf("second turn is not the two events alone: %q", texts[1])
	}
	for i, want := range []string{"hello", "again"} {
		if !strings.Contains(texts[2+i], want) || strings.Contains(texts[2+i], "Event data") {
			t.Errorf("turn %d: %q does not carry just %q", 2+i, texts[2+i], want)
		}
	}
}

func TestRelayBatchStaysInOneConversation(t *testing.T) {
	s, f := batchService(t)
	f.known["conv2"] = true
	f.setSessions("server", proto.Session{SessionID: "conv1", MachineID: "server", Assistant: true, Status: proto.StatusWorking},
		proto.Session{SessionID: "conv2", MachineID: "server", Assistant: true, Status: proto.StatusWorking})
	for i, to := range []string{"conv1", "conv1", "conv2", "conv2"} {
		s.queueRelay(to, relayMsg{From: "example-monitor", FromTitle: "Mon", Tool: extensionEventTool, Key: fmt.Sprint(i), Title: "t", State: "info", At: time.Now().UTC(),
			Text: prompts.RenderExtensionEvent(prompts.ExtensionEvent{ID: "example-monitor", Severity: "info", Name: "Mon", Key: fmt.Sprint(i), Title: fmt.Sprintf("for %s %d", to, i)})})
	}
	idle2 := proto.Session{SessionID: "conv2", MachineID: "server", Assistant: true, Status: proto.StatusIdle}
	s.drainRelays("server", []proto.Session{batchIdle, idle2})
	waitFor(t, "both turns", func() bool { return f.sent() == 2 && !drainingNow(s, "conv1") && !drainingNow(s, "conv2") })
	for _, to := range []string{"conv1", "conv2"} {
		texts := f.sentTexts(to)
		if len(texts) != 1 || frames(texts[0]) != 2 || strings.Contains(texts[0], "for conv"+map[string]string{"conv1": "2", "conv2": "1"}[to]) {
			t.Errorf("%s: %q", to, texts)
		}
	}
}

func TestRelayBatchWaitsForTheOwnersRound(t *testing.T) {
	s, f := batchService(t)
	queueEvent(t, s, "a")
	queueEvent(t, s, "b")
	s.relays.mu.Lock()
	s.relays.ownerSpokeLocked("conv1", time.Now())
	s.relays.mu.Unlock()
	drainIdle(s)
	if f.sent() != 0 || drainingNow(s, "conv1") {
		t.Fatalf("the batch went in on the owner's round: sent %d", f.sent())
	}
	s.relays.mu.Lock()
	delete(s.relays.ownerTurns, "conv1")
	s.relays.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the batch", func() bool { return f.sent() == 1 && len(queueOf(s, "conv1")) == 0 })
	if frames(f.sentTexts("conv1")[0]) != 2 {
		t.Fatalf("not one turn of two: %q", f.sentTexts("conv1"))
	}
}

func TestRelayBatchOfApprovalResultsWaitsForAPresentOwner(t *testing.T) {
	s, f := batchService(t)
	queueApprovalResult(t, s, "ix1", "Denied one.")
	queueApprovalResult(t, s, "ix2", "Denied two.")
	setSpoke(s, time.Now())
	drainIdle(s)
	if f.sent() != 0 {
		t.Fatalf("approval results went in while the owner is present: %q", f.sentTexts("conv1"))
	}
	setSpoke(s, time.Now().Add(-ownerPresentFor-time.Second))
	drainIdle(s)
	waitFor(t, "the batch", func() bool { return f.sent() == 1 && len(queueOf(s, "conv1")) == 0 })
	text := f.sentTexts("conv1")[0]
	if !strings.Contains(text, "ix1") || !strings.Contains(text, "ix2") || !strings.Contains(text, "Denied one.") || !strings.Contains(text, "Denied two.") {
		t.Fatalf("both results are in the one turn: %q", text)
	}
}

// A message of a better rank is not made to wait for a batch of a lower one, and a follower that is held is left out.
func TestRelayBatchKeepsRankAndHolds(t *testing.T) {
	s, f := batchService(t)
	queueEvent(t, s, "a")
	queueEvent(t, s, "b")
	queueApprovalResult(t, s, "ix1", "Denied.")
	// A third event is not due yet (past the relay rate): it is not carried.
	s.queueRelay("conv1", relayMsg{From: "example-monitor", FromTitle: "Mon", Tool: extensionEventTool, Key: "later", Title: "later", State: "info",
		At: time.Now().UTC(), Due: time.Now().Add(time.Hour), Text: prompts.RenderExtensionEvent(prompts.ExtensionEvent{ID: "example-monitor", Severity: "info", Name: "Mon", Key: "later", Title: "later"})})
	drainIdle(s)
	waitFor(t, "the first turn", func() bool { return f.sent() == 1 && !drainingNow(s, "conv1") })
	if first := f.sentTexts("conv1")[0]; !strings.Contains(first, "ix1") || strings.Contains(first, "Event data") {
		t.Fatalf("the approval result (rank 1) did not go first and alone: %q", first)
	}
	drainIdle(s)
	waitFor(t, "the second turn", func() bool { return f.sent() == 2 && !drainingNow(s, "conv1") })
	second := f.sentTexts("conv1")[1]
	if frames(second) != 2 || strings.Contains(second, "later") {
		t.Fatalf("the events (and not the one that is not due) share the second turn: %q", second)
	}
	if got := queueIDs(s, "conv1"); len(got) != 1 || !strings.HasPrefix(got[0], "later") {
		t.Fatalf("queue %v, want the held event left", got)
	}
}

func TestRelayBatchFailureKeepsEveryMemberAndRetriesOneTurn(t *testing.T) {
	s, f := batchService(t)
	for _, k := range []string{"a", "b", "c"} {
		queueEvent(t, s, k)
	}
	tries := relayTries(f, "conv1")
	f.mu.Lock()
	f.failAssistant = errors.New("node unreachable")
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the failed try", func() bool { return !drainingNow(s, "conv1") && len(triesOf(f, tries)) == 1 })
	if f.sent() != 0 {
		t.Fatalf("a failed send counted: %d", f.sent())
	}
	if got := queueIDs(s, "conv1"); len(got) != 3 {
		t.Fatalf("queue %v, want all three still waiting", got)
	}
	// The members that ride along are not turns of their own: nothing but the head is picked again, and it is the
	// whole batch.
	f.mu.Lock()
	f.failAssistant = nil
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the retry", func() bool { return f.sent() == 1 && len(queueOf(s, "conv1")) == 0 && !drainingNow(s, "conv1") })
	ids := triesOf(f, tries)
	if len(ids) != 2 || ids[0] != ids[1] || !strings.HasPrefix(ids[0], "relay-b") {
		t.Fatalf("tries %v, want two under the one batch id", ids)
	}
	if frames(f.sentTexts("conv1")[0]) != 3 {
		t.Fatalf("the retry is not the whole batch: %q", f.sentTexts("conv1"))
	}
	// Nothing is left to go in as a turn of its own.
	drainIdle(s)
	if f.sent() != 1 {
		t.Fatalf("a member went in again: %d sends", f.sent())
	}
}

func TestRelayBatchRestartKeepsTheBatchAndItsMembers(t *testing.T) {
	s, f := batchService(t)
	for _, k := range []string{"a", "b"} {
		queueEvent(t, s, k)
	}
	f.mu.Lock()
	f.failAssistant = errors.New("node unreachable")
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the failed try", func() bool { return !drainingNow(s, "conv1") })
	st := s.store()
	f.mu.Lock()
	f.failAssistant = nil
	f.mu.Unlock()
	restarted := New(Options{Hub: f, Store: func() Store { return st }})
	if q := queueOf(restarted, "conv1"); len(q) != 2 || q[0].Merged == "" {
		t.Fatalf("restored queue %+v, want the head still carrying its batch and the follower queued", q)
	}
	restarted.drainRelays("server", []proto.Session{batchIdle})
	waitFor(t, "the batch", func() bool { return f.sent() == 1 && len(queueOf(restarted, "conv1")) == 0 })
}

func TestRelayBatchInDoubtLooksForTheWholeTurnAndSendsNothingTwice(t *testing.T) {
	s, f := batchService(t)
	queueEvent(t, s, "a")
	queueEvent(t, s, "b")
	tries := relayTries(f, "conv1")
	f.mu.Lock()
	prev := f.onAssistantSend
	f.onAssistantSend = func(f *fakeHub, p map[string]any) {
		prev(f, p)
		text, _ := p["text"].(string)
		f.items = append(f.items, proto.Item{Seq: len(f.items) + 1, Role: "user", Kind: proto.KindText, Text: text, TS: time.Now()})
	}
	f.failAssistant = context.DeadlineExceeded
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the doubt to reconcile", func() bool { return len(queueOf(s, "conv1")) == 0 && !drainingNow(s, "conv1") })
	if got := triesOf(f, tries); len(got) != 1 {
		t.Fatalf("sent %d times (%q), want 1 when the whole turn is already in the transcript", len(got), got)
	}
}

func TestRelayBatchApprovalResultsKeepTheirReceiptsTogether(t *testing.T) {
	s, f := batchService(t)
	queueApprovalResult(t, s, "ix1", "Denied one.")
	queueApprovalResult(t, s, "ix2", "Denied two.")
	f.mu.Lock()
	f.failAssistant = errors.New("node unreachable")
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the failed try", func() bool { return !drainingNow(s, "conv1") })
	if q := queueOf(s, "conv1"); len(q) != 2 {
		t.Fatalf("queue %+v: a failed turn must leave both results waiting", q)
	}
	// An identical result for a member that is waiting is not queued a second time.
	if err := s.queueApprovalResult("server", "conv1", approvalResultMsg("ix2", "Denied two.", queueOf(s, "conv1")[1].At)); err != nil {
		t.Fatal(err)
	}
	if q := queueOf(s, "conv1"); len(q) != 2 {
		t.Fatalf("queue %+v: the same result was queued again", q)
	}
	f.mu.Lock()
	f.failAssistant = nil
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the turn", func() bool { return f.sent() == 1 && len(queueOf(s, "conv1")) == 0 })
	p := f.lastSend(t)
	if raw, _ := json.Marshal(p["message_source"]); string(raw) != "null" {
		t.Errorf("an approval result has no source: %s", raw)
	}
}

func TestRelayBatchRefusedForGoodLeavesTheWholeTurnOnce(t *testing.T) {
	s, f := batchService(t)
	queueEvent(t, s, "a")
	queueEvent(t, s, "b")
	refuseSendsTo(f, "conv1", &rpc.Error{Code: "unheard_of", Message: "no"})
	drainIdle(s)
	waitFor(t, "the refusal", func() bool { return !drainingNow(s, "conv1") && len(queueOf(s, "conv1")) == 0 })
	if pushes := len(f.pushList()); pushes != 1 {
		t.Fatalf("%d pushes for one refused turn, want 1", pushes)
	}
}

// A member the turn carries is not replaced by a newer event of its key (the one going in is not either): the newer
// one waits as an event of its own.
func TestRelayBatchMembersAreNotReplacedOnceCarried(t *testing.T) {
	s, f := batchService(t)
	queueEvent(t, s, "a")
	queueEvent(t, s, "b")
	f.mu.Lock()
	f.failAssistant = errors.New("node unreachable")
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the failed try", func() bool { return !drainingNow(s, "conv1") })
	for _, k := range []string{"a", "b"} {
		res, err := event(s, "example-monitor", fmt.Sprintf(`{"key":%q,"title":"Newer %s"}`, k, k))
		if err != nil || res.Delivery != assistantwire.EventQueued {
			t.Fatalf("%s: %+v %v, want a new queued event, not a replacement", k, res, err)
		}
	}
	if q := queueOf(s, "conv1"); len(q) != 4 || strings.Contains(q[0].Text, "Newer") || strings.Contains(q[1].Text, "Newer") {
		t.Fatalf("queue %+v", q)
	}
}

// A member that is gone from the queue before the turn goes (cleared by hand) does not stop the turn: the turn is
// what was kept with the head.
func TestRelayBatchMemberGoneBeforeTheSendDoesNotLoseTheOthers(t *testing.T) {
	s, f := batchService(t)
	for _, k := range []string{"a", "b", "c"} {
		queueEvent(t, s, k)
	}
	f.mu.Lock()
	f.failAssistant = errors.New("node unreachable")
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the failed try", func() bool { return !drainingNow(s, "conv1") })
	s.relays.mu.Lock()
	q := s.relays.st.Queue["conv1"]
	s.relays.st.Queue["conv1"] = append(q[:1:1], q[2])
	s.relays.mu.Unlock()
	f.mu.Lock()
	f.failAssistant = nil
	f.mu.Unlock()
	drainIdle(s)
	waitFor(t, "the turn", func() bool { return f.sent() == 1 && len(queueOf(s, "conv1")) == 0 })
	if frames(f.sentTexts("conv1")[0]) != 3 {
		t.Fatalf("the turn lost a member: %q", f.sentTexts("conv1"))
	}
}

// Continuation approvals and a message already tried before never join a batch.
func TestRelayBatchSkipsContinuationsAndTriedMessages(t *testing.T) {
	s, f := batchService(t)
	cont := approvalResultMsg("ix1", "Retry it.", time.Now().UTC())
	cont.Continuation, cont.ContinuationDigest = true, "digest"
	if relayBatchKindOf(cont) != "" {
		t.Fatalf("a continuation can be merged")
	}
	tried := approvalResultMsg("ix2", "Denied.", time.Now().UTC())
	tried.TriedAt = time.Now()
	if tried.untried() {
		t.Fatalf("a tried message counts as untried")
	}
	owner := approvalResultMsg("ix3", "Denied.", time.Now().UTC())
	owner.Owner = true
	if relayBatchKindOf(owner) != "" {
		t.Fatalf("the owner's own message can be merged")
	}
	_ = f
	_ = s
}

func relayBatchKindOf(m relayMsg) string { return m.relayBatchKind() }

// The turn that carries several events is golden: a prompt change is a reviewed change (UPDATE_GOLDEN=1 writes it).
func TestGoldenExtensionEventBatch(t *testing.T) {
	one := prompts.RenderExtensionEvent(prompts.ExtensionEvent{ID: "example-monitor", Severity: "warning", Name: "Example Monitor", Key: "disk", Title: "Disk almost full", Body: "92% used", State: "firing"})
	two := prompts.RenderExtensionEvent(prompts.ExtensionEvent{ID: "example-other", Severity: "info", Name: "Other", Key: "k", Title: "t"})
	golden(t, "extension_event_batch", prompts.RenderExtensionEventBatch([]string{one, two}))
}

// mergeBatchLocked on its own: what a batch takes and what it leaves.
func TestMergeBatchLockedChoosesOnlyUntriedMessagesOfTheKind(t *testing.T) {
	ev := func(key string) relayMsg {
		return relayMsg{From: "example-monitor", Tool: extensionEventTool, Key: key, Text: "event " + key, At: time.Now().UTC()}
	}
	now := time.Now()
	build := func(q ...relayMsg) *relayBook {
		b := &relayBook{}
		b.st.Queue = map[string][]relayMsg{"c": q}
		return b
	}
	tried := ev("tried")
	tried.TriedAt = now
	other := relayMsg{From: "conv2", Tool: "conversation_send", Text: "hi", At: now.UTC()}
	b := build(ev("a"), tried, other, ev("b"))
	if !b.mergeBatchLocked("c", 0, false, now) {
		t.Fatal("two untried events did not merge")
	}
	head := b.st.Queue["c"][0]
	members := head.batchMembers()
	if len(members) != 2 || members[1].Key != "b" || !strings.HasPrefix(head.OnceID, "relay-b") {
		t.Fatalf("members %+v id %q: want a and b only (not the tried event, not the conversation message)", members, head.OnceID)
	}
	if again := b.mergeBatchLocked("c", 0, false, now); again {
		t.Fatal("a batch was merged a second time")
	}
	// A tried head never merges; a lone message makes no batch.
	b = build(tried, ev("b"))
	if b.mergeBatchLocked("c", 0, false, now) {
		t.Fatal("a tried head merged")
	}
	if build(ev("a"), other).mergeBatchLocked("c", 0, false, now) {
		t.Fatal("an event merged with a conversation message")
	}
	// A follower held for the owner's round stays out.
	b = build(ev("a"), ev("b"))
	b.ownerTurns = map[string]ownerTurn{}
	b.ownerSpokeLocked("c", now) // the gate holds every message of "c"
	if b.holdLocked("c", b.st.Queue["c"][1], now) == 0 {
		t.Fatal("the gate does not hold: the test proves nothing")
	}
	if b.mergeBatchLocked("c", 0, false, now) {
		t.Fatal("a held follower was merged")
	}
}
