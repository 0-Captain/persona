package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/nwverse/persona/server/internal/apierr"
	"github.com/nwverse/persona/server/internal/devicewire"
	"github.com/nwverse/persona/server/internal/i18n"
	"github.com/nwverse/persona/server/internal/proto"
)

// A scheduled task's own send grant (#18642, docs/assistant/unified-entry.md "A scheduled task's own send grant").
//
// A routine whose job is to post one message into one chat runs in bypassPermissions, yet a message sent as the owner
// is a hard boundary of the command gate (node/larkgate.go): every round raised a send card and waited on the phone,
// and its Always allow was dropped. The start grant's model (schedule_grant.go) now covers that send too, leaning the
// safe way wherever something cannot be proven:
//
//   - only the node's command gate names, on a bypass card of a gate it proxies, the sends a grant could cover
//     (proto.Interaction.RoutineSends): plain text messages into exact chats, as a known account, through one gate of
//     one extension. A gate the node does not proxy keeps the per-send card with Allow once only;
//   - only behind a hub that can relay the grant's removal (Hello.SendGrantRevoke) is one offered, created or used;
//   - on such a card in a round of the task (sendRound: its own round, eligible, a Claude Code conversation of the
//     node's own, and the hook's call already in the transcript within hookCallWait) the card's Always is offered as
//     this task's (offerSendGrant), noted once this occurrence is admitted (noteSendOfferOn);
//   - the owner's own Always (devicewire.IsOwnerAnswer) is checked before any claim (routineSendIntent) and written by
//     the claim that wins the card (persistRoutineGrant): under p.persisting on an ordinary card, under a reservation on
//     a prepared one, taken back out when that claim does not end in an applied allow. A person's Always that cannot be
//     kept is refused with its reason (403 / 409) and the card stays;
//   - a later card is answered by the manager itself (routineSendGrant) only when the grant has every send it names on
//     this computer and the round is clean up to this very call, read strictly and acknowledged (cleanRoundTo).

var (
	errRoutineSendOwner = i18n.Err("assistant-schedule.send_grant_owner")
	errRoutineSendStale = i18n.Err("assistant-schedule.send_grant_stale")
)

// liveSendGrant is t's send grant while it still applies: given under t as it is now, with a send in it.
func (t Task) liveSendGrant(basis ...string) *proto.RoutineSendGrant {
	want := t.grantBasis()
	if len(basis) > 0 {
		want = basis[0]
	}
	g := t.SendGrant
	if g == nil || len(g.Sends) == 0 || g.Basis != want {
		return nil
	}
	return g
}

// grantedSendKey is what a grant keeps a send by: the computer its round ran on and the send's own key.
func grantedSendKey(machine string, send proto.RoutineSend) string { return machine + "|" + send.Key() }

// sendGrantCovers: g has every one of sends, each from a round on machine.
func sendGrantCovers(g *proto.RoutineSendGrant, machine string, sends []proto.RoutineSend) bool {
	if g == nil || len(sends) == 0 || machine == "" {
		return false
	}
	for _, want := range sends {
		if !slices.ContainsFunc(g.Sends, func(have proto.GrantedSend) bool {
			return have.Key == grantedSendKey(machine, want) && have.Machine == machine && have.Route == want.Route
		}) {
			return false
		}
	}
	return true
}

// routineSends is what a node's card names (proto.Interaction.RoutineSends), nil unless every one is well formed.
func routineSends(ix proto.Interaction) []proto.RoutineSend {
	if ix.Kind != proto.IxPermission || ix.SessionID == "" || ix.MachineID == "" || len(ix.RoutineSends) == 0 ||
		len(ix.RoutineSends) > maxAlwaysKeys {
		return nil
	}
	for _, s := range ix.RoutineSends {
		if !s.Valid() {
			return nil
		}
	}
	return ix.RoutineSends
}

// sendOffer is a send card whose Always allow is offered as a scheduled task's send grant (offerSendGrant): the task,
// the basis its round ran under, and the card as it was offered (its occurrence and the sends it names).
type sendOffer struct {
	task, basis string
	ix          proto.Interaction
	at          time.Time
}

// sendRound is the scheduled task whose round raised ix, a card naming routine sends, when that round may be offered
// a send grant: the hub can relay the grant's removal (Hello.SendGrantRevoke), the task's own round as the hub and the
// conversation say (scheduledRoundOf), a task whose rounds can be clean (grantEligible), in a conversation the machine
// lists as Claude Code's own (the only one whose rounds can be clean; not a runtime's, whose transcript page the node
// cannot vouch for), and the hook's call already in its transcript (awaitHookCall).
func (s *Service) sendRound(ctx context.Context, ix proto.Interaction) (Task, bool) {
	if routineSends(ix) == nil || !s.hello(ctx).SendGrantRevoke {
		return Task{}, false
	}
	if _, live := s.liveRound(ix.MachineID, ix.SessionID, time.Now()); !live {
		return Task{}, false // not a round the hub has under way: no read of the conversation
	}
	if c, ok := s.session(ctx, ix.MachineID, ix.SessionID); !ok || c.Agent != "" && c.Agent != "claude" || c.SourceKind == proto.SourceRuntime {
		return Task{}, false
	}
	if !s.awaitHookCall(ctx, ix) {
		return Task{}, false
	}
	t, ok := s.scheduledRoundOf(ctx, ix.MachineID, ix.SessionID)
	if !ok || !t.grantEligible() {
		return Task{}, false
	}
	return t, true
}

// hookCallWait bounds how long a send card waits for its own Bash call to reach the transcript: Claude Code may run
// the hook a little before it writes the call (#18642 review). Past it the card asks; an earlier call never stands in.
var hookCallWait = []time.Duration{0, 60 * time.Millisecond, 120 * time.Millisecond, 200 * time.Millisecond, 250 * time.Millisecond}

// awaitHookCall: a strict read of ix's conversation, acknowledged as one, ends with ix's own Bash call (by the hook's
// tool-use id), within hookCallWait. A read that fails or is not acknowledged ends the wait.
func (s *Service) awaitHookCall(ctx context.Context, ix proto.Interaction) bool {
	if ix.ToolUseID == "" || bashCommand(ix.ToolInput) == "" {
		return false
	}
	for _, d := range hookCallWait {
		if d > 0 {
			select {
			case <-ctx.Done():
				return false
			case <-time.After(d):
			}
		}
		items, acknowledged := s.strictRoundItems(ctx, ix.MachineID, ix.SessionID)
		if !acknowledged {
			return false
		}
		if len(items) > 0 && hookCall(ix)(items[len(items)-1]) {
			return true
		}
	}
	return false
}

// strictRoundItems reads the last turns of session afresh: acknowledged only when the node says it read the transcript
// itself (strict_read), not a cache or a page someone else served.
func (s *Service) strictRoundItems(ctx context.Context, machine, session string) ([]proto.Item, bool) {
	var res struct {
		Items  []proto.Item `json:"items"`
		Strict bool         `json:"strict_read"`
	}
	cctx, cancel := context.WithTimeout(ctx, 5*time.Second)
	defer cancel()
	if err := s.call(cctx, machine, DeviceSessionItems, map[string]any{"session_id": session, "turns": 10, "strict_read": true}, &res); err != nil {
		return nil, false
	}
	return res.Items, res.Strict
}

// hookCall says whether an item is ix's own Bash call: the hook's tool-use id and the same command.
func hookCall(ix proto.Interaction) func(proto.Item) bool {
	command := bashCommand(ix.ToolInput)
	return func(it proto.Item) bool {
		return ix.ToolUseID != "" && command != "" && it.Role == "assistant" && it.Kind == proto.KindToolUse && it.ToolName == "Bash" &&
			it.ToolUseID == ix.ToolUseID && bashCommand(it.ToolInput) == command
	}
}

// sendGrantChats names the chats sends go into for the card's label: each by its name when the gate read one.
func sendGrantChats(l i18n.Lang, sends []proto.RoutineSend) string {
	var names []string
	for _, send := range sends {
		name := strings.TrimSpace(send.ChatName)
		if name == "" {
			name = send.Chat
		}
		if send.Account != "" {
			name = i18n.T(l, "assistant-schedule.send_grant_chat_account", i18n.Args{"chat": name, "account": send.Account})
		}
		names = append(names, name)
	}
	return strings.Join(names, i18n.T(l, "assistant-schedule.send_grant_chat_separator"))
}

// offerSendGrant makes ix's Always allow the round's task's send grant (round, sendRound's): the card says so, naming
// the chats. The offer it returns is noted only once this very occurrence of the card is admitted (noteSendOfferOn), and
// the owner's answer is kept with the claim that wins the card (routineSendIntent, persistRoutineGrant).
func (s *Service) offerSendGrant(ctx context.Context, ix *proto.Interaction, round Task) sendOffer {
	kept := true
	l := s.lang(ctx)
	ix.AlwaysHonored = &kept
	ix.AlwaysLabel = i18n.T(l, "assistant-schedule.send_grant_always",
		i18n.Args{"task": round.labelIn(l), "chats": sendGrantChats(l, routineSends(*ix))})
	offered := *ix
	offered.RoutineSends = slices.Clone(ix.RoutineSends)
	return sendOffer{task: round.ID, basis: round.runGrantBasis, ix: offered, at: time.Now()}
}

type registeredHookKey struct{}

// noteSendOfferOn returns ctx with offer noted when the card it was made for is the one admitted under its id: a
// duplicate occurrence admission refuses (or one that resumes another) notes nothing (waitRegisteredInteraction).
func (s *Service) noteSendOfferOn(ctx context.Context, offer sendOffer) context.Context {
	return context.WithValue(ctx, registeredHookKey{}, func(p *pending) {
		s.fleet.mu.Lock()
		admitted := !p.claimed && sameSendCard(p.ix, offer.ix)
		s.fleet.mu.Unlock()
		if admitted {
			s.noteSendOffer(offer.ix.ID, offer)
		}
	})
}

func registeredHook(ctx context.Context) func(*pending) {
	h, _ := ctx.Value(registeredHookKey{}).(func(*pending))
	return h
}

// routineSendGrant answers ix itself when the live send grant of round's task has every send it names on this
// computer and the round is clean up to this very call: the hub started it fresh and its conversation, read afresh
// from the transcript and acknowledged as such, is the prompt, the agent's own safe work and then this Bash call, by
// the hook's tool-use id. False keeps the card.
func (s *Service) routineSendGrant(ctx context.Context, ix proto.Interaction, round Task) bool {
	current, ok := s.scheduledTask(ctx, round.ID)
	if !ok {
		return false
	}
	basis, err := s.taskGrantBasis(ctx, current)
	if err != nil || basis != round.runGrantBasis || !sendGrantCovers(current.liveSendGrant(basis), ix.MachineID, routineSends(ix)) {
		return false
	}
	return s.cleanRoundTo(ctx, round, ix.MachineID, ix.SessionID, true, hookCall(ix))
}

// bashCommand is a Bash call's command, "" when its input has none.
func bashCommand(input json.RawMessage) string {
	var a struct {
		Command string `json:"command"`
	}
	if json.Unmarshal(input, &a) != nil {
		return ""
	}
	return a.Command
}

// noteSendOffer keeps offer for card id until it is answered (persistRoutineGrant) or a round's time is over.
func (s *Service) noteSendOffer(id string, offer sendOffer) {
	if id == "" {
		return
	}
	s.sched.mu.Lock()
	defer s.sched.mu.Unlock()
	if s.sched.sendOffers == nil {
		s.sched.sendOffers = map[string]sendOffer{}
	}
	for k, o := range s.sched.sendOffers {
		if offer.at.Sub(o.at) > roundTTL {
			delete(s.sched.sendOffers, k)
		}
	}
	s.sched.sendOffers[id] = offer
}

// sendOfferFor is the offer made for ix as the apps were shown it: the same occurrence of the card naming the same
// sends.
func (s *Service) sendOfferFor(ix proto.Interaction) (sendOffer, bool) {
	s.sched.mu.Lock()
	o, ok := s.sched.sendOffers[ix.ID]
	s.sched.mu.Unlock()
	if !ok || time.Since(o.at) > roundTTL || !sameSendCard(o.ix, ix) {
		return sendOffer{}, false
	}
	return o, true
}

// sameSendCard: a and b are one occurrence of one send card: its id, computer, conversation, creation, tool call and
// input, and the sends it names.
func sameSendCard(a, b proto.Interaction) bool {
	return a.ID == b.ID && a.MachineID == b.MachineID && a.SessionID == b.SessionID && !a.CreatedAt.IsZero() &&
		a.CreatedAt.Equal(b.CreatedAt) && a.ToolUseID == b.ToolUseID && string(a.ToolInput) == string(b.ToolInput) &&
		slices.Equal(a.RoutineSends, b.RoutineSends)
}

func (s *Service) dropSendOffer(id string) {
	s.sched.mu.Lock()
	delete(s.sched.sendOffers, id)
	s.sched.mu.Unlock()
}

// routineGrant is the owner's Always on a card that offers a scheduled task's send grant, checked before the card is
// claimed (routineSendIntent) and written only by the claim that wins it (persistRoutineGrant): ordinary cards persist
// it under the claim (p.persisting), prepared ones under a reservation (approval_resolve.go). added are the keys it put
// into the grant, for rollback when the claim does not end in an allow.
type routineGrant struct {
	offer sendOffer
	ix    proto.Interaction
	added []string
	// written: the grant was saved for this answer; committed: the claim ended in the allow it was given with.
	written, committed bool
}

// routineSendIntent checks an answer to card id before any claim: a person's Always on a card naming routine sends is
// kept only when it is the owner's own (the hub vouches for a full-access device: devicewire.IsOwnerAnswer) and the
// card still carries a valid offer (this occurrence, an offer not lost to a restart, the task unchanged); otherwise
// the answer is refused with its reason and the card stays for Allow (once) or Deny. Nothing is written here. An answer
// someone gave for the owner (the assistant, a default) is taken without its Always.
func (s *Service) routineSendIntent(ctx context.Context, id string, r proto.Resolution, expected *interactionExpectation) (proto.Resolution, *routineGrant, error) {
	ix, ok := s.pendingIx(id)
	if !ok || len(ix.RoutineSends) == 0 || !r.Always || r.Allow == nil || !*r.Allow || !expected.matches(ix) {
		return r, nil, nil
	}
	if r.AnsweredBy != "" {
		r.Always = false // not the owner's own answer: allowed once at most
		return r, nil, nil
	}
	offer, offered := s.sendOfferFor(ix)
	if !offered || ix.AlwaysHonored == nil || !*ix.AlwaysHonored {
		return r, nil, errRoutineSendStale // a card restored after a restart, or one whose offer is gone: say so
	}
	if !r.UserAllowed() || !devicewire.IsOwnerAnswer(ctx) {
		return r, nil, errRoutineSendOwner
	}
	current, ok := s.scheduledTask(ctx, offer.task)
	if !ok || !current.grantEligible() {
		return r, nil, errRoutineSendStale
	}
	if basis, err := s.taskGrantBasis(ctx, current); err != nil || basis != offer.basis {
		return r, nil, errRoutineSendStale
	}
	return r, &routineGrant{offer: offer, ix: ix}, nil
}

// persistRoutineGrant writes g, for the claim that won its card. Its error leaves nothing written.
func (s *Service) persistRoutineGrant(ctx context.Context, g *routineGrant) error {
	ctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), historyTimeout)
	defer cancel()
	added, err := s.grantRoutineSends(ctx, g.offer, g.ix)
	if err != nil {
		return err
	}
	g.added, g.written = added, true
	return nil
}

// commitRoutineGrant ends g's offer once its claim ended in the allow it was given with.
func (s *Service) commitRoutineGrant(g *routineGrant) {
	g.committed = true
	s.dropSendOffer(g.ix.ID)
}

// rollbackRoutineGrant takes out what g added when the claim it was written for did not end in an allow (the caller
// went away, the card expired meanwhile, the operation was not applied).
func (s *Service) rollbackRoutineGrant(g *routineGrant) {
	if g == nil || len(g.added) == 0 {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), historyTimeout)
	defer cancel()
	for _, key := range g.added {
		if _, err := s.revokeSendGrant(ctx, g.offer.task, key); err != nil {
			s.logf("send grant: task %s: roll back %s: %v", g.offer.task, key, err)
		}
	}
	g.added = nil
}

// finishRoutineGrantClaim ends an ordinary card's claim held while g was written: a failed write releases the claim,
// so the card stays answerable and the waiter arbitrates again (questionPersistence.retry).
func (s *Service) finishRoutineGrantClaim(p *pending, err error) error {
	s.fleet.mu.Lock()
	attempt := p.persisting
	if err != nil {
		p.claimed, p.resolution = false, nil
		p.answeredBy, p.answeredReason, p.answeredWith = "", "", nil
		attempt.retry = true
	}
	attempt.err = err
	p.persisting = nil
	close(attempt.done)
	s.fleet.mu.Unlock()
	return err
}

// grantRoutineSends adds the sends ix names, on its computer, to offer's task's send grant, while the task is still what
// the round ran under and the hub can relay the grant's removal. It returns the keys it added; errRoutineSendStale when
// it cannot (gone, changed, no longer eligible, the save failed).
func (s *Service) grantRoutineSends(ctx context.Context, offer sendOffer, ix proto.Interaction) ([]string, error) {
	sends := routineSends(ix)
	if len(sends) == 0 || !s.hello(ctx).SendGrantRevoke {
		return nil, errRoutineSendStale
	}
	s.models.mu.Lock()
	defer s.models.mu.Unlock()
	sc, err := s.lockedSchedule(ctx)
	if err != nil {
		return nil, fmt.Errorf("%w: %v", errRoutineSendStale, err)
	}
	i := sc.indexLocked(offer.task)
	if i < 0 || !sc.tasks[i].grantEligible() {
		sc.mu.Unlock() // gone, or no longer the schedule whose round the owner saw: nothing granted
		return nil, errRoutineSendStale
	}
	basis, err := s.taskGrantBasis(ctx, sc.tasks[i])
	if err != nil || basis != offer.basis {
		sc.mu.Unlock()
		return nil, errRoutineSendStale
	}
	tasks := slices.Clone(sc.tasks)
	now := time.Now().UTC()
	g := tasks[i].liveSendGrant(basis)
	if g == nil {
		g = &proto.RoutineSendGrant{Basis: basis, GrantedAt: now}
	} else {
		cp := *g
		cp.Sends = slices.Clone(g.Sends)
		g = &cp
	}
	var added []string
	for _, send := range sends {
		key := grantedSendKey(ix.MachineID, send)
		if slices.ContainsFunc(g.Sends, func(have proto.GrantedSend) bool { return have.Key == key }) {
			continue
		}
		g.Sends = append(g.Sends, proto.GrantedSend{Key: key, Machine: ix.MachineID, Plugin: send.Plugin, Gate: send.Gate,
			Account: send.Account, Chat: send.Chat, Route: send.Route, ChatName: send.ChatName, Title: ix.ToolName, GrantedAt: now})
		added = append(added, key)
	}
	tasks[i].SendGrant = g
	err = s.saveLocked(sc, tasks)
	sc.mu.Unlock()
	if err != nil {
		s.logf("send grant: task %s: %v", offer.task, err)
		return nil, fmt.Errorf("%w: %v", errRoutineSendStale, err)
	}
	s.logf("send grant: task %s may send %d message route(s) in its clean rounds", offer.task, len(g.Sends))
	s.broadcastSchedule()
	return added, nil
}

// revokeSendGrant removes the send keyed key from schedule id's send grant, or the whole grant when key is "". False
// when the task is gone.
func (s *Service) revokeSendGrant(ctx context.Context, id, key string) (bool, error) {
	sc, err := s.lockedSchedule(ctx)
	if err != nil {
		return false, err
	}
	i := sc.indexLocked(id)
	if i < 0 {
		sc.mu.Unlock()
		return false, nil
	}
	tasks := slices.Clone(sc.tasks)
	if g := tasks[i].SendGrant; g != nil && key != "" {
		cp := *g
		cp.Sends = slices.DeleteFunc(slices.Clone(g.Sends), func(have proto.GrantedSend) bool { return have.Key == key })
		tasks[i].SendGrant = &cp
		if len(cp.Sends) == 0 {
			tasks[i].SendGrant = nil
		}
	} else {
		tasks[i].SendGrant = nil
	}
	err = s.saveLocked(sc, tasks)
	sc.mu.Unlock()
	if err != nil {
		return true, err
	}
	s.broadcastSchedule()
	return true, nil
}

func (s *Service) sendGrantRoutes() {
	// The schedule's page removes one send (body {"key": "<machine>|<extension>|<gate>|<account>|POST /conversations/<chat>/messages"}) or
	// the whole grant (no body). No route adds one: only the owner's Always allow on a round's send card does.
	s.handle("DELETE /api/v1/assistant/tasks/{id}/send-grant", func(w http.ResponseWriter, r *http.Request) {
		if !fullRole(r) {
			apierr.Write(w, http.StatusForbidden, errors.New("read-only role cannot change scheduled tasks"))
			return
		}
		var in struct {
			Key string `json:"key"`
		}
		if r.ContentLength != 0 {
			if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<16)).Decode(&in); err != nil {
				apierr.Write(w, http.StatusBadRequest, err)
				return
			}
		}
		ok, err := s.revokeSendGrant(r.Context(), r.PathValue("id"), strings.TrimSpace(in.Key))
		if err != nil {
			apierr.Write(w, http.StatusServiceUnavailable, err)
			return
		}
		if !ok {
			apierr.Write(w, http.StatusNotFound, i18n.Err("assistant-schedule.gone"))
			return
		}
		v, _ := s.taskView(i18n.With(r.Context(), s.requestLang(r)), r.PathValue("id"))
		apierr.WriteJSON(w, map[string]any{"task": v})
	})
}
