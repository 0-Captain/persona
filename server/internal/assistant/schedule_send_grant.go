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
// and its Always allow was dropped. The start grant's model (schedule_grant.go) now covers that send too:
//
//   - only the node's command gate names, on a bypass card, the sends a grant could cover
//     (proto.Interaction.RoutineSends): each a plain text message created in one exact chat through one gate of one
//     extension, as one known account (POST /conversations/<chat>/messages), nothing else;
//   - on such a card in a round of the task (scheduledRoundOf, grantEligible, a conversation known to be Claude Code's)
//     the card's Always allow is offered as this task's (offerSendGrant, its label naming the chats), and the owner's
//     own Always on that very card (an answer the hub vouches came from a full-access device of theirs:
//     devicewire.IsOwnerAnswer) adds those sends, on the computer the round ran on, to the task's SendGrant before the
//     answer is taken (claimRoutineSend). An answer that cannot be kept (not the owner's, the task changed, the offer
//     was lost to a restart, the save failed) is refused with its reason, so the card stays and nothing silently
//     becomes a one-time allow;
//   - a later card is answered by the manager itself (routineSendGrant) only when the task's live grant has every send
//     it names on that computer and the round is clean up to this very call (cleanRoundTo with a strict read: the hub
//     started it fresh, no live snapshot, nothing but the prompt and Persona's own safe tools before the send, whose
//     tool-use id is the hook's). The node lets the call through as it does a kept Always (res.Remembered), so a gate
//     the node does not proxy is covered too; a proxied gate's send is recorded in the Sent ledger as routine_grant;
//   - another chat, account, extension or computer, a reply, a file or image, Markdown, mail, deletion, a conversation
//     that is not the task's round, a round after outside content, a space or health conversation and a guest still
//     ask; the grant drops when the task's prompt or where it runs changes (grantBasis), and the task's page lists and
//     removes it.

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
// a send grant: the task's own round as the hub and the conversation say (scheduledRoundOf), a task whose rounds can
// be clean (grantEligible), in a conversation the machine lists as Claude Code's (the only one whose rounds can be).
func (s *Service) sendRound(ctx context.Context, ix proto.Interaction) (Task, bool) {
	if routineSends(ix) == nil {
		return Task{}, false
	}
	if _, live := s.liveRound(ix.MachineID, ix.SessionID, time.Now()); !live {
		return Task{}, false // not a round the hub has under way: no read of the conversation
	}
	if c, ok := s.session(ctx, ix.MachineID, ix.SessionID); !ok || c.Agent != "" && c.Agent != "claude" {
		return Task{}, false
	}
	t, ok := s.scheduledRoundOf(ctx, ix.MachineID, ix.SessionID)
	if !ok || !t.grantEligible() {
		return Task{}, false
	}
	return t, true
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
// the chats, and the owner's answer is kept by claimRoutineSend before the card is answered.
func (s *Service) offerSendGrant(ctx context.Context, ix *proto.Interaction, round Task) {
	kept := true
	l := s.lang(ctx)
	ix.AlwaysHonored = &kept
	ix.AlwaysLabel = i18n.T(l, "assistant-schedule.send_grant_always",
		i18n.Args{"task": round.labelIn(l), "chats": sendGrantChats(l, routineSends(*ix))})
	offered := *ix
	offered.RoutineSends = slices.Clone(ix.RoutineSends)
	s.noteSendOffer(ix.ID, sendOffer{task: round.ID, basis: round.runGrantBasis, ix: offered, at: time.Now()})
}

// routineSendGrant answers ix itself when the live send grant of round's task has every send it names on this
// computer and the round is clean up to this very call: the hub started it fresh and its conversation, read afresh
// from the transcript, is the prompt, the agent's own safe work and then this Bash call, by the hook's tool-use id.
// False keeps the card.
func (s *Service) routineSendGrant(ctx context.Context, ix proto.Interaction, round Task) bool {
	current, ok := s.scheduledTask(ctx, round.ID)
	if !ok {
		return false
	}
	basis, err := s.taskGrantBasis(ctx, current)
	if err != nil || basis != round.runGrantBasis || !sendGrantCovers(current.liveSendGrant(basis), ix.MachineID, routineSends(ix)) {
		return false
	}
	command := bashCommand(ix.ToolInput)
	if command == "" || ix.ToolUseID == "" {
		return false
	}
	return s.cleanRoundTo(ctx, round, ix.MachineID, ix.SessionID, true, func(it proto.Item) bool {
		return it.Role == "assistant" && it.Kind == proto.KindToolUse && it.ToolName == "Bash" && it.ToolUseID == ix.ToolUseID &&
			bashCommand(it.ToolInput) == command
	})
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

// noteSendOffer keeps offer for card id until it is answered (claimRoutineSend) or a round's time is over.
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
// sends. Another occurrence under the same id (one admission refused after it displaced the offer) has none.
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

// claimRoutineSend keeps the owner's Always on a card that offers a scheduled task's send grant before the card takes
// the answer (resolveActiveAnswer): only an answer the hub vouches is the owner's own on a full-access device, for the
// occurrence that was offered, while the task is what its round ran under. A person's Always that cannot be kept (an
// extension's or a chat's answer, a changed task, an offer lost or displaced, a failed save) refuses the answer with
// the reason, and the card stays for an Allow (once) or a Deny: it is never taken as a one-time allow. An answer someone
// gave for the owner (the assistant, a default) is taken without its Always.
func (s *Service) claimRoutineSend(ctx context.Context, id string, r proto.Resolution, expected *interactionExpectation) (proto.Resolution, error) {
	ix, ok := s.pendingIx(id)
	if !ok || len(ix.RoutineSends) == 0 || !r.Always || r.Allow == nil || !*r.Allow || ix.AlwaysHonored == nil || !*ix.AlwaysHonored ||
		!expected.matches(ix) {
		return r, nil
	}
	if r.AnsweredBy != "" {
		r.Always = false // not the owner's own answer: allowed once at most
		return r, nil
	}
	if !r.UserAllowed() || !devicewire.IsOwnerAnswer(ctx) {
		return r, errRoutineSendOwner
	}
	offer, ok := s.sendOfferFor(ix)
	if !ok {
		return r, errRoutineSendStale
	}
	gctx, cancel := context.WithTimeout(context.WithoutCancel(ctx), historyTimeout)
	defer cancel()
	if err := s.grantRoutineSends(gctx, offer, ix); err != nil {
		return r, err
	}
	s.dropSendOffer(id)
	return r, nil
}

// grantRoutineSends adds the sends ix names, on its computer, to offer's task's send grant, while the task is still what
// the round ran under. errRoutineSendStale when it is not (gone, changed, no longer eligible).
func (s *Service) grantRoutineSends(ctx context.Context, offer sendOffer, ix proto.Interaction) error {
	sends := routineSends(ix)
	if len(sends) == 0 {
		return errRoutineSendStale
	}
	s.models.mu.Lock()
	defer s.models.mu.Unlock()
	sc, err := s.lockedSchedule(ctx)
	if err != nil {
		return fmt.Errorf("%w: %v", errRoutineSendStale, err)
	}
	i := sc.indexLocked(offer.task)
	if i < 0 || !sc.tasks[i].grantEligible() {
		sc.mu.Unlock() // gone, or no longer the schedule whose round the owner saw: nothing granted
		return errRoutineSendStale
	}
	basis, err := s.taskGrantBasis(ctx, sc.tasks[i])
	if err != nil || basis != offer.basis {
		sc.mu.Unlock()
		return errRoutineSendStale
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
	for _, send := range sends {
		key := grantedSendKey(ix.MachineID, send)
		if slices.ContainsFunc(g.Sends, func(have proto.GrantedSend) bool { return have.Key == key }) {
			continue
		}
		g.Sends = append(g.Sends, proto.GrantedSend{Key: key, Machine: ix.MachineID, Plugin: send.Plugin, Gate: send.Gate,
			Account: send.Account, Chat: send.Chat, Route: send.Route, ChatName: send.ChatName, Title: ix.ToolName, GrantedAt: now})
	}
	tasks[i].SendGrant = g
	err = s.saveLocked(sc, tasks)
	sc.mu.Unlock()
	if err != nil {
		s.logf("send grant: task %s: %v", offer.task, err)
		return fmt.Errorf("%w: %v", errRoutineSendStale, err)
	}
	s.logf("send grant: task %s may send %d message route(s) in its clean rounds", offer.task, len(g.Sends))
	s.broadcastSchedule()
	return nil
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
