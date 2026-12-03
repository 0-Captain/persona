package assistant

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/nwverse/persona/server/internal/prompts"
	"github.com/nwverse/persona/server/internal/proto"
)

// One relay turn may carry several queued system messages of the same kind (#20894). Only two kinds merge: extension
// events (extension_event.go) and the results of approvals (approval_journal.go). Everything else, the owner's own
// answers and a detached approval's one-time continuation included, goes one per turn, as before.
//
// How it works. When drainRelays has picked the message that goes next (pickLocked: rank, the owner's presence, the
// owner-turn gate, the retry gaps all decided already), mergeBatchLocked adds the messages that could go right after it
// in the same turn. The head keeps its own place in the queue and takes the others' snapshots in relayMsg.Merged and a
// delivery id made from all the members' ids (relayMsg.OnceID); the followers stay in the queue untouched, only
// reserved (pickLocked passes them over while a head carries them, replaces leave them alone). So:
//   - nothing is lost if a version that does not know Merged saves the queue: it sends the head alone and the others
//     afterwards, as before;
//   - a failed or doubtful send leaves the same batch queued and retries it as one under the same once_id: no member
//     goes in as a turn of its own, none is dropped, none twice (the try's start is saved with the head, as for any message);
//   - the whole turn is acknowledged together: takeRelayHeadLocked removes the head and its followers in one write, and
//     relayDelivered runs for each member, so each keeps its own hop / push / receipt bookkeeping and its own id.
//
// A batch is only formed from messages with no try that may have gone in (untried: no TriedAt, no doubt): a message
// whose earlier send may have landed is retried alone under its own id, which is the id the node's once_id log and the
// transcript check know.
//
// Invariant: once formed, a batch keeps its members and its id until it is delivered, refused as a whole, or shown
// never to have been sent. The node knows a turn by the batch id only, so whatever may have been sent under it is
// retried under it. A batch is therefore taken apart (the head loses Merged and the batch id; the members stay queued
// under their own ids and the next drain chooses and groups again) in two cases only: the write before the send failed,
// or the first send failed with nothing tried before and sendNotTaken(err) says it took nothing. Every other failure
// leaves the head marked as tried, and the retry looks in the transcript, then sends under the same id; a doubtful
// batch is held as long as its longest-held member (pickLocked).
const (
	// relayBatchMost is the most messages one turn carries. Eight is the bound of extEventQueueMost (10) rounded down
	// to what one prompt can weigh: a burst of events from one source (a monitor that fires many keys) is one turn or
	// two, and a model still reads every frame (a larger batch makes the later frames easier to skim past).
	relayBatchMost = 8
	// relayBatchRunes is the most characters the members' texts add up to. The head always goes; a follower that
	// would take the turn past it waits for the next turn. An extension event is up to ~5,000 characters.
	relayBatchRunes = 16000
)

// relayBatchKind is the kind of message a batch can be made of, "" for the ones that never merge.
func (m relayMsg) relayBatchKind() string {
	switch {
	case m.Merged != "", m.Owner, m.Withdrawn, m.Interject, m.Internal, m.Quote != nil, m.Chat != nil, m.Handover != "", m.Answers != "",
		m.TodoDeliveryID != "", m.Card != "", !m.Due.IsZero():
		return ""
	case m.Tool == extensionEventTool:
		return extensionEventTool
	case m.Tool == askAnswerTool && strings.HasPrefix(m.From, approvalResultFrom) && !m.Continuation && m.ApprovalResultMarker != "":
		return askAnswerTool
	}
	return ""
}

// untried: no send of it may have gone in, so its own id has nothing to look for.
func (m relayMsg) untried() bool {
	return m.TriedAt.IsZero() && m.DoubtedAt.IsZero() && m.Looks == 0 && m.LookAfter.IsZero() && !m.DeliveryQueued && m.ConfirmFails == 0
}

// batchMembers are the messages a turn carries, the head first: msg alone when it is not a batch.
func (m relayMsg) batchMembers() []relayMsg {
	head := m
	head.Merged, head.OnceID = "", ""
	if m.Merged == "" {
		return []relayMsg{m}
	}
	var followers []relayMsg
	if json.Unmarshal([]byte(m.Merged), &followers) != nil {
		return []relayMsg{head}
	}
	return append([]relayMsg{head}, followers...)
}

// batchIDs are the delivery ids the followers of head are queued under.
func (m relayMsg) batchFollowerIDs(to string) []string {
	var ids []string
	for _, f := range m.batchMembers()[1:] {
		ids = append(ids, relayMsgID(to, f))
	}
	return ids
}

// relayBatchID is the delivery id of a turn that carries these messages: it changes with the members, so a node that
// has seen another set of them under the same id cannot swallow it.
func relayBatchID(to string, members []relayMsg) string {
	h := sha256.New()
	for _, m := range members {
		h.Write([]byte(relayMsgID(to, m)))
		h.Write([]byte{0})
	}
	return "relay-b" + hex.EncodeToString(h.Sum(nil)[:12])
}

// reservedLocked are the ids of the messages of conversation to's queue that a batch carries (b.mu held): they go in
// with their head, not as turns of their own.
func (b *relayBook) reservedLocked(to string) map[string]bool {
	var reserved map[string]bool
	for _, m := range b.st.Queue[to] {
		if m.Merged == "" {
			continue
		}
		if reserved == nil {
			reserved = map[string]bool{}
		}
		for _, id := range m.batchFollowerIDs(to) {
			reserved[id] = true
		}
	}
	return reserved
}

// mergeBatchLocked makes message i of conversation to's queue, the one that goes next, the head of a batch: the
// messages of its kind that may go in right behind it join, in the order they queued, up to relayBatchMost messages and
// relayBatchRunes characters. A follower has to pass what the head passed: not held for the owner (holdLocked), not in
// a retry gap, with no try that may have gone in, of the same rank (so no message of a better rank and none of the same rank that
// queued earlier is made to wait longer for its turn). b.mu is held; true when a batch was made.
func (b *relayBook) mergeBatchLocked(to string, i int, lead bool, now time.Time) bool {
	q := b.st.Queue[to]
	head := q[i]
	kind := head.relayBatchKind()
	if kind == "" || !head.untried() {
		return false
	}
	if last, stuck := b.stuck[to]; stuck && head == last {
		return false // it failed before: it goes alone, as the retry of that message
	}
	reserved := b.reservedLocked(to)
	if reserved[relayMsgID(to, head)] {
		return false
	}
	runes := utf8.RuneCountInString(head.Text) + utf8.RuneCountInString(head.ApprovalResultMarker)
	members := []relayMsg{head}
	for j, m := range q {
		if len(members) >= relayBatchMost {
			break
		}
		if j == i || m.relayBatchKind() != kind || !m.untried() || reserved[relayMsgID(to, m)] || m.rankIn(lead) != head.rankIn(lead) ||
			m.Private != head.Private {
			continue
		}
		if last, stuck := b.stuck[to]; stuck && m == last {
			continue
		}
		if b.holdLocked(to, m, now) > 0 || b.msgBackoffLocked(to, m, now) > 0 {
			continue
		}
		n := utf8.RuneCountInString(m.Text) + utf8.RuneCountInString(m.ApprovalResultMarker)
		if runes+n > relayBatchRunes {
			break // the next turn: later ones do not jump over it
		}
		runes += n
		members = append(members, m)
	}
	if len(members) < 2 {
		return false
	}
	raw, err := json.Marshal(members[1:])
	if err != nil {
		return false
	}
	q[i].Merged = string(raw)
	q[i].OnceID = relayBatchID(to, members)
	return true
}

// batchText is what a turn that carries msg's batch says (msg.Merged is set). Every member keeps its own text and so
// its own untrusted-data frame (extension events) or its own result marker (approvals).
func (m relayMsg) batchText() string {
	members := m.batchMembers()
	if members[0].Tool == extensionEventTool {
		texts := make([]string, len(members))
		for i, f := range members {
			texts[i] = f.Text
		}
		return prompts.RenderExtensionEventBatch(texts)
	}
	parts := make([]string, len(members))
	for i, f := range members {
		parts[i] = relayDeliveryText(f)
	}
	return strings.Join(parts, "\n\n")
}

// batchSourceTitle is who a turn of extension events says it is from: each extension's name, once.
func (m relayMsg) batchSourceTitle() string {
	var names []string
	for _, f := range m.batchMembers() {
		if t := f.FromTitle; t != "" && !slices.Contains(names, t) {
			names = append(names, t)
		}
	}
	return cutRunes(strings.Join(names, ", "), extEventNameMost)
}

// relayBatchArrived says whether the turn of a batch is in the transcript items, by the batch's identity only. Events
// carry the batch's delivery id in the text (sendRelay); approval results carry the id of every member in its marker, so
// the text of the whole turn, every marker included, is the identity. Words alone never confirm a batch: the same words
// under other ids are another turn.
func relayBatchArrived(to string, msg relayMsg, items []proto.Item) bool {
	id := relayMsgID(to, msg)
	want := relayWords(relayDeliveryText(msg))
	for _, it := range items {
		if it.Role != "user" || it.Kind != proto.KindText || it.From != "" {
			continue
		}
		if !it.TS.IsZero() && it.TS.Before(msg.TriedAt.Add(-relayClockSlack)) {
			continue
		}
		if msg.Tool == extensionEventTool {
			if prompts.RelayMessageID(it.Text) == id {
				return true
			}
			continue
		}
		if prompts.UserAuthoredContext(it.Text) || it.ClientMsgID != "" && it.ClientMsgID != proto.SegmentOnceIDPrefix+id {
			continue
		}
		if relayWords(it.Text) == want {
			return true
		}
	}
	return false
}
