package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"slices"
	"strings"
	"time"

	"github.com/nwverse/persona/server/internal/apierr"
	"github.com/nwverse/persona/server/internal/i18n"
	"github.com/nwverse/persona/server/internal/proto"
)

// A scheduled task's own send grant (#18642, docs/assistant/unified-entry.md "A scheduled task's own send grant").
//
// A routine whose job is to post one message into one chat runs in bypassPermissions, yet a message sent as the owner
// is a hard boundary of the command gate (node/larkgate.go): every round raised a send card and waited on the phone,
// and its Always allow was dropped. The start grant's model (schedule_grant.go) now covers that send too:
//
//   - the node names, on a bypass card, the sends a grant could cover (proto.Interaction.RoutineSends): each a plain
//     text message created in one exact chat through one gate (POST /conversations/<chat>/messages), nothing else;
//   - on such a card in a round of the task (scheduledRoundOf, grantEligible, a Claude Code conversation) the card's
//     Always allow is offered as this task's (noteSendOffer), and only the owner's own Always allow on it adds those
//     sends to the task's SendGrant (keepRoutineSend): no tool, app body or someone else's answer does;
//   - a later card is answered by the manager itself (routineSendGrant) only when the task's live grant has every send it
//     names and the round is clean up to this very call (cleanRoundTo: the hub started it fresh, no live snapshot, and
//     nothing but the prompt and Persona's own safe tools before the send). The node lets the call through as it does a
//     kept Always (res.Remembered), so a gate without auth, whose calls never reach the gate proxy, is covered too; a
//     proxied gate's send is recorded in the Sent ledger as routine_grant;
//   - another chat, a reply, a file or image, mail, deletion, a conversation that is not the task's round, a round
//     after outside content, a space or health conversation and a guest still ask; the grant drops when the task's
//     prompt or where it runs changes (grantBasis), and the task's page lists and removes it.

// SendGrant is what the owner let one scheduled task's clean rounds send without the card.
type SendGrant struct {
	Sends []GrantedSend `json:"sends"`
	// Basis is the schedule's grantBasis when the owner gave it: another one drops it.
	Basis     string    `json:"basis"`
	GrantedAt time.Time `json:"granted_at"`
}

// GrantedSend is one send a SendGrant covers: a plain text message created in Chat through Gate as Account, by Route.
type GrantedSend struct {
	// Key is proto.RoutineSend.Key: the page removes a send by it.
	Key     string `json:"key"`
	Gate    string `json:"gate"`
	Account string `json:"account,omitempty"`
	Chat    string `json:"chat"`
	Route   string `json:"route"`
	// ChatName and Title are for people: the chat's name and the gate's (the card's tool name), as the card had them.
	ChatName  string    `json:"chat_name,omitempty"`
	Title     string    `json:"title,omitempty"`
	GrantedAt time.Time `json:"granted_at"`
}

// liveSendGrant is t's send grant while it still applies: given under t as it is now, with a send in it.
func (t Task) liveSendGrant(basis ...string) *SendGrant {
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

// covers: g has every one of sends.
func (g *SendGrant) covers(sends []proto.RoutineSend) bool {
	if g == nil || len(sends) == 0 {
		return false
	}
	for _, want := range sends {
		if !slices.ContainsFunc(g.Sends, func(have GrantedSend) bool { return have.Key == want.Key() && have.Route == want.Route }) {
			return false
		}
	}
	return true
}

// routineSends is what a node's card names (proto.Interaction.RoutineSends), nil unless every one is well formed.
func routineSends(ix proto.Interaction) []proto.RoutineSend {
	if ix.Kind != proto.IxPermission || ix.SessionID == "" || len(ix.RoutineSends) == 0 || len(ix.RoutineSends) > maxAlwaysKeys {
		return nil
	}
	for _, s := range ix.RoutineSends {
		if !s.Valid() {
			return nil
		}
	}
	return ix.RoutineSends
}

// sendOffer is a send card whose Always allow is offered as a scheduled task's send grant (noteSendOffer).
type sendOffer struct {
	task, basis, title string
	sends              []proto.RoutineSend
	at                 time.Time
}

// sendRound is the scheduled task whose round raised ix, a card naming routine sends, when that round may be offered
// a send grant: the task's own round as the hub and the conversation say (scheduledRoundOf), a task whose rounds can
// be clean (grantEligible), in a Claude Code conversation (the only one whose rounds can be).
func (s *Service) sendRound(ctx context.Context, ix proto.Interaction) (Task, bool) {
	if routineSends(ix) == nil {
		return Task{}, false
	}
	if _, live := s.liveRound(ix.MachineID, ix.SessionID, time.Now()); !live {
		return Task{}, false // not a round the hub has under way: no read of the conversation
	}
	t, ok := s.scheduledRoundOf(ctx, ix.MachineID, ix.SessionID)
	if !ok || !t.grantEligible() || !s.claudeConversation(ctx, ix.MachineID, ix.SessionID) {
		return Task{}, false
	}
	return t, true
}

// offerSendGrant makes ix's Always allow the round's task's send grant (round, sendRound's): the card says so, and the
// owner's answer is kept by keepRoutineSend.
func (s *Service) offerSendGrant(ctx context.Context, ix *proto.Interaction, round Task) {
	kept := true
	l := s.lang(ctx)
	ix.AlwaysHonored = &kept
	ix.AlwaysLabel = i18n.T(l, "assistant-schedule.send_grant_always", i18n.Args{"task": round.labelIn(l)})
	s.noteSendOffer(ix.ID, sendOffer{task: round.ID, basis: round.runGrantBasis, title: ix.ToolName,
		sends: slices.Clone(routineSends(*ix)), at: time.Now()})
}

// routineSendGrant answers ix itself when the live send grant of round's task has every send it names and the round
// is clean up to this very call: the hub started it fresh and its conversation is the prompt, the agent's own safe
// work and then this Bash call. False keeps the card.
func (s *Service) routineSendGrant(ctx context.Context, ix proto.Interaction, round Task) bool {
	current, ok := s.scheduledTask(ctx, round.ID)
	if !ok {
		return false
	}
	basis, err := s.taskGrantBasis(ctx, current)
	if err != nil || basis != round.runGrantBasis || !current.liveSendGrant(basis).covers(routineSends(ix)) {
		return false
	}
	command := bashCommand(ix.ToolInput)
	if command == "" {
		return false
	}
	return s.cleanRoundTo(ctx, round, ix.MachineID, ix.SessionID, func(it proto.Item) bool {
		return it.Role == "assistant" && it.Kind == proto.KindToolUse && it.ToolName == "Bash" && bashCommand(it.ToolInput) == command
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

// noteSendOffer keeps offer for card id until it is answered (takeSendOffer) or a round's time is over.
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

func (s *Service) takeSendOffer(id string) (sendOffer, bool) {
	s.sched.mu.Lock()
	defer s.sched.mu.Unlock()
	o, ok := s.sched.sendOffers[id]
	delete(s.sched.sendOffers, id)
	return o, ok && time.Since(o.at) <= roundTTL
}

// keepRoutineSend adds the sends of a card whose Always allow was offered as a scheduled task's send grant to that
// task's grant, when r is the owner's own Always allow on it (not the assistant's, someone else's or a kept one).
func (s *Service) keepRoutineSend(ix proto.Interaction, r proto.Resolution) {
	offer, ok := s.takeSendOffer(ix.ID)
	if !ok || !r.UserAllowed() || !r.Always || r.Remembered {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), historyTimeout)
	defer cancel()
	s.grantRoutineSends(ctx, offer)
}

// grantRoutineSends adds offer's sends to its task's send grant, while the task is still what the round ran under.
func (s *Service) grantRoutineSends(ctx context.Context, offer sendOffer) {
	s.models.mu.Lock()
	defer s.models.mu.Unlock()
	sc, err := s.lockedSchedule(ctx)
	if err != nil {
		s.logf("send grant: task %s: %v", offer.task, err)
		return
	}
	i := sc.indexLocked(offer.task)
	if i < 0 || !sc.tasks[i].grantEligible() {
		sc.mu.Unlock() // gone, or no longer the schedule whose round the owner saw: nothing granted
		return
	}
	basis, err := s.taskGrantBasis(ctx, sc.tasks[i])
	if err != nil || basis != offer.basis {
		sc.mu.Unlock()
		return
	}
	tasks := slices.Clone(sc.tasks)
	now := time.Now().UTC()
	g := tasks[i].liveSendGrant(basis)
	if g == nil {
		g = &SendGrant{Basis: basis, GrantedAt: now}
	} else {
		cp := *g
		cp.Sends = slices.Clone(g.Sends)
		g = &cp
	}
	for _, send := range offer.sends {
		if slices.ContainsFunc(g.Sends, func(have GrantedSend) bool { return have.Key == send.Key() }) {
			continue
		}
		g.Sends = append(g.Sends, GrantedSend{Key: send.Key(), Gate: send.Gate, Account: send.Account, Chat: send.Chat,
			Route: send.Route, ChatName: send.ChatName, Title: offer.title, GrantedAt: now})
	}
	tasks[i].SendGrant = g
	err = s.saveLocked(sc, tasks)
	sc.mu.Unlock()
	if err != nil {
		s.logf("send grant: task %s: %v", offer.task, err)
		return
	}
	s.logf("send grant: task %s may send %d message route(s) in its clean rounds", offer.task, len(g.Sends))
	s.broadcastSchedule()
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
		cp.Sends = slices.DeleteFunc(slices.Clone(g.Sends), func(have GrantedSend) bool { return have.Key == key })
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
	// The schedule's page removes one send (body {"key": "<gate>|<account>|POST /conversations/<chat>/messages"}) or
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
