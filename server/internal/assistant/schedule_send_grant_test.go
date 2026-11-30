package assistant

import (
	"context"
	"encoding/json"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/proto"
)

// postTask is a routine whose whole job is to post one text message into one chat, in bypassPermissions (#18642).
func postTask() Task {
	return Task{ID: "post", Title: "Weekly reminder", Prompt: "Post the weekly reminder to the team chat", Repeat: repeatDaily,
		Time: "09:00", Enabled: true, PermissionMode: proto.ModeBypass, CreatedBy: "assistant"}
}

func sendCommand(chat string) string {
	return `ex POST /conversations/` + chat + `/messages '{"text":"Weekly reminder"}'`
}

// bashUse is the agent's Bash call of command, as its transcript has it while the hook asks.
func bashUse(command string) proto.Item {
	input, _ := json.Marshal(map[string]string{"command": command, "description": "Post the reminder"})
	return proto.Item{Role: "assistant", Kind: proto.KindToolUse, ToolName: "Bash", ToolInput: input}
}

// sendRound is round for a send: the round's conversation ends with the Bash call of the send into chat instead of a
// task_plan call.
func (g *grantFixture) sendRound(id, chat string, extra ...proto.Item) (string, string) {
	g.t.Helper()
	machine, session := g.round(id, nil, extra...)
	g.mu.Lock()
	g.items[len(g.items)-1] = bashUse(sendCommand(chat))
	numberItems(g.items)
	g.mu.Unlock()
	return machine, session
}

// sendCard is the node's bypass card for the send into chat from session: one plain text message, as the node names it.
func sendCard(id, machine, session, chat string) proto.Interaction {
	input, _ := json.Marshal(map[string]string{"command": sendCommand(chat), "description": "Post the reminder"})
	return proto.Interaction{ID: id, MachineID: machine, SessionID: session, Kind: proto.IxPermission, ToolName: "Lark",
		ToolInput: input, OutwardWrite: true, ExpiresAt: time.Now().Add(time.Hour),
		RoutineSends: []proto.RoutineSend{{Gate: "ex", Chat: chat, Route: proto.RoutineSendRoute(chat), ChatName: "Team"}}}
}

// shown asks with ix and returns the card as the apps get it, with a function that answers it with r and returns what
// the node hears.
func shown(t *testing.T, s *Service, ix proto.Interaction) (proto.Interaction, func(proto.Resolution) proto.Resolution) {
	t.Helper()
	out := make(chan proto.Resolution, 1)
	go func() { res, _ := s.nodeInteraction(context.Background(), ix); out <- res }()
	deadline := time.Now().Add(5 * time.Second)
	for {
		for _, p := range s.pendingInteractions() {
			if p.ID == ix.ID {
				return p, func(r proto.Resolution) proto.Resolution {
					t.Helper()
					if err := s.resolve(ix.ID, r); err != nil {
						t.Fatalf("answer %s: %v", ix.ID, err)
					}
					select {
					case got := <-out:
						return got
					case <-time.After(5 * time.Second):
						t.Fatalf("%s: no answer", ix.ID)
					}
					return proto.Resolution{}
				}
			}
		}
		select {
		case got := <-out:
			t.Fatalf("%s was answered without a card: %+v", ix.ID, got)
		default:
		}
		if time.Now().After(deadline) {
			t.Fatalf("%s never showed", ix.ID)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// answeredAtOnce asks with ix and returns what the node hears, failing when a card shows instead.
func answeredAtOnce(t *testing.T, s *Service, ix proto.Interaction) proto.Resolution {
	t.Helper()
	out := make(chan proto.Resolution, 1)
	go func() { res, _ := s.nodeInteraction(context.Background(), ix); out <- res }()
	select {
	case got := <-out:
		return got
	case <-time.After(3 * time.Second):
		t.Fatalf("%s showed a card (pending %d)", ix.ID, len(s.pendingInteractions()))
	}
	return proto.Resolution{}
}

// grantOnce runs the first round of post, whose send card offers the grant, and answers it Always allow as the owner.
func grantOnce(t *testing.T, g *grantFixture) {
	t.Helper()
	machine, session := g.sendRound("post", "oc_team")
	card, answer := shown(t, g.s, sendCard("ix_first", machine, session, "oc_team"))
	if card.AlwaysHonored == nil || !*card.AlwaysHonored || !strings.Contains(card.AlwaysLabel, "Weekly reminder") {
		t.Fatalf("a routine's send card does not offer its grant: honored %v label %q", card.AlwaysHonored, card.AlwaysLabel)
	}
	yes := true
	if got := answer(proto.Resolution{Allow: &yes, Always: true}); got.Allow == nil || !*got.Allow || got.Remembered || got.RoutineGranted {
		t.Fatalf("the owner's own answer: %+v", got)
	}
	task, _ := taskByID(g.s, "post")
	g2 := task.liveSendGrant()
	if g2 == nil || len(g2.Sends) != 1 || g2.Sends[0].Chat != "oc_team" || g2.Sends[0].Key != "ex||POST /conversations/oc_team/messages" ||
		g2.Sends[0].ChatName != "Team" || g2.Sends[0].Title != "Lark" {
		t.Fatalf("the routine's send grant: %+v", task.SendGrant)
	}
	g.s.endRound(machine, session, "post")
}

// The owner answers Always allow on the send card of a routine's round; its next round, a clean one, sends into that
// chat with no card (#18642). On main every round asked and the Always was dropped.
func TestRoutineSendsWhereItsOwnerGranted(t *testing.T) {
	g := newGrantFixture(t, postTask())
	grantOnce(t, g)

	machine, session := g.sendRound("post", "oc_team", toolUse("ToolSearch"), toolResult())
	if !g.s.cleanRoundSession(session) {
		t.Fatal("a routine with a send grant did not start a clean round")
	}
	got := answeredAtOnce(t, g.s, sendCard("ix_granted", machine, session, "oc_team"))
	if got.Allow == nil || !*got.Allow || !got.Remembered || !got.RoutineGranted {
		t.Fatalf("the granted send: %+v", got)
	}
	if n := len(g.s.pendingInteractions()); n != 0 {
		t.Fatalf("%d cards pending for a granted send", n)
	}
}

// What the grant does not cover still asks, and its card does not take the routine's grant for a conversation that
// is not the routine's.
func TestRoutineSendGrantStillAsks(t *testing.T) {
	no := false
	t.Run("another chat", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_other")
		_, answer := shown(t, g.s, sendCard("ix_other", machine, session, "oc_other"))
		answer(proto.Resolution{Allow: &no})
	})
	t.Run("not the routine's conversation", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		card, answer := shown(t, g.s, sendCard("ix_ordinary", "box", "ordinary-chat", "oc_team"))
		if card.AlwaysLabel != "" {
			t.Fatalf("an ordinary conversation's card offers a routine's grant: %q", card.AlwaysLabel)
		}
		answer(proto.Resolution{Allow: &no})
	})
	t.Run("after outside content", func(t *testing.T) {
		for _, tool := range []string{"Read", "WebFetch", "Bash", "mcp__persona__inbox_list"} {
			g := newGrantFixture(t, postTask())
			grantOnce(t, g)
			machine, session := g.sendRound("post", "oc_team", toolUse(tool), toolResult())
			_, answer := shown(t, g.s, sendCard("ix_outside", machine, session, "oc_team"))
			answer(proto.Resolution{Allow: &no})
		}
	})
	t.Run("a message in the round", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team", proto.Item{Role: "user", Kind: proto.KindText, Text: "also say hi"})
		_, answer := shown(t, g.s, sendCard("ix_msg", machine, session, "oc_team"))
		answer(proto.Resolution{Allow: &no})
	})
	t.Run("another command than the transcript's", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team")
		ix := sendCard("ix_cmd", machine, session, "oc_team")
		ix.ToolInput = json.RawMessage(`{"command":"ex POST /conversations/oc_team/messages '{\"text\":\"other\"}'"}`)
		_, answer := shown(t, g.s, ix)
		answer(proto.Resolution{Allow: &no})
	})
	t.Run("a route the grant does not name", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team")
		ix := sendCard("ix_route", machine, session, "oc_team")
		ix.RoutineSends[0].Route = "POST /conversations/oc_team/files"
		card, answer := shown(t, g.s, ix)
		if card.AlwaysLabel != "" {
			t.Fatalf("a malformed send is offered a grant: %q", card.AlwaysLabel)
		}
		answer(proto.Resolution{Allow: &no})
	})
	t.Run("the prompt changed", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		body := `{"title":"Weekly reminder","prompt":"Post the weekly reminder and the agenda","repeat":"daily","time":"09:00","enabled":true,"permission_mode":"bypassPermissions"}`
		if w := scheduleRequest(g.s, "PUT", "tasks/post", body); w.Code != http.StatusOK {
			t.Fatalf("PUT: %d %s", w.Code, w.Body)
		}
		if task, _ := taskByID(g.s, "post"); task.SendGrant != nil {
			t.Fatalf("a prompt change kept the send grant: %+v", task.SendGrant)
		}
		machine, session := g.sendRound("post", "oc_team")
		_, answer := shown(t, g.s, sendCard("ix_changed", machine, session, "oc_team"))
		answer(proto.Resolution{Allow: &no})
	})
}

// Only the owner's own Always allow adds to the grant: an Allow once, the assistant's answer, or a card whose round
// may read outside content (a briefing's facts) add nothing.
func TestRoutineSendGrantIsTheOwnersOnly(t *testing.T) {
	yes := true
	for name, tc := range map[string]struct {
		task Task
		r    proto.Resolution
	}{
		"allow once":     {postTask(), proto.Resolution{Allow: &yes}},
		"the assistant":  {postTask(), proto.Resolution{Allow: &yes, Always: true, AnsweredBy: proto.AnsweredByAssistant, Reason: "routine"}},
		"facts":          {func() Task { t := postTask(); t.Facts = true; return t }(), proto.Resolution{Allow: &yes, Always: true}},
		"a space's task": {func() Task { t := postTask(); t.Space = "health"; return t }(), proto.Resolution{Allow: &yes, Always: true}},
	} {
		t.Run(name, func(t *testing.T) {
			g := newGrantFixture(t, tc.task)
			machine, session := g.sendRound("post", "oc_team")
			card, answer := shown(t, g.s, sendCard("ix_1", machine, session, "oc_team"))
			if (tc.task.Facts || tc.task.Space != "") && card.AlwaysLabel != "" {
				t.Fatalf("a round that may read outside content offers the grant: %q", card.AlwaysLabel)
			}
			answer(tc.r)
			if task, _ := taskByID(g.s, "post"); task.SendGrant != nil {
				t.Fatalf("granted by %s: %+v", name, task.SendGrant)
			}
		})
	}
	// An app cannot claim the manager's answer.
	g := newGrantFixture(t, postTask())
	machine, session := g.sendRound("post", "oc_team")
	_, answer := shown(t, g.s, sendCard("ix_forged", machine, session, "oc_team"))
	if got := answer(proto.Resolution{Allow: &yes, RoutineGranted: true}); got.RoutineGranted {
		t.Fatalf("an answer claimed a send grant: %+v", got)
	}
}

// The routine's page lists the grant and removes one send or all of it; no app body sets it.
func TestRoutineSendGrantRemoveAndNoAppBody(t *testing.T) {
	g := newGrantFixture(t, postTask())
	grantOnce(t, g)
	w := scheduleRequest(g.s, "DELETE", "tasks/post/send-grant", `{"key":"ex||POST /conversations/oc_other/messages"}`)
	if w.Code != http.StatusOK {
		t.Fatalf("remove another send: %d %s", w.Code, w.Body)
	}
	var v struct{ Task Task }
	if json.Unmarshal(w.Body.Bytes(), &v) != nil || v.Task.SendGrant == nil || len(v.Task.SendGrant.Sends) != 1 {
		t.Fatalf("the page's view after removing nothing: %s", w.Body)
	}
	if w := scheduleRequest(g.s, "DELETE", "tasks/post/send-grant", `{"key":"ex||POST /conversations/oc_team/messages"}`); w.Code != http.StatusOK {
		t.Fatalf("remove: %d %s", w.Code, w.Body)
	}
	if task, _ := taskByID(g.s, "post"); task.SendGrant != nil {
		t.Fatalf("the page's Remove kept the grant: %+v", task.SendGrant)
	}
	if w := scheduleRequest(g.s, "DELETE", "tasks/gone/send-grant", ``); w.Code != http.StatusNotFound {
		t.Fatalf("remove on a deleted task: %d", w.Code)
	}
	grant := `"send_grant":{"basis":"x","sends":[{"key":"ex||POST /conversations/oc_team/messages","gate":"ex","chat":"oc_team","route":"POST /conversations/oc_team/messages"}]}`
	v = struct{ Task Task }{}
	created := scheduleRequest(g.s, "POST", "tasks", `{"title":"New","prompt":"x","repeat":"daily","time":"09:00","enabled":true,`+grant+`}`)
	if created.Code != http.StatusOK || json.Unmarshal(created.Body.Bytes(), &v) != nil || v.Task.SendGrant != nil {
		t.Fatalf("an app's new task carried a send grant: %d %s", created.Code, created.Body)
	}
	body := `{"title":"Weekly reminder","prompt":"Post the weekly reminder to the team chat","repeat":"daily","time":"10:00","enabled":true,"permission_mode":"bypassPermissions",` + grant + `}`
	if w := scheduleRequest(g.s, "PUT", "tasks/post", body); w.Code != http.StatusOK {
		t.Fatalf("PUT: %d %s", w.Code, w.Body)
	}
	if task, _ := taskByID(g.s, "post"); task.SendGrant != nil {
		t.Fatalf("an app's edit set a send grant: %+v", task.SendGrant)
	}
}

// A node's command-gate card that names no Always keys (a bypassPermissions hard boundary) keeps nothing: the apps
// must not offer Always, even where the manager does not take the conversation for an assistant's (#18642).
func TestBypassGateCardOffersNoDroppedAlways(t *testing.T) {
	ix := alwaysIx("ix_gate", "conv")
	ix.Detachable = true
	if got := nodeCard(ix, true, false, false); honored(got) != "false" {
		t.Fatalf("a gate card with no keys: always_honored %s", honored(got))
	}
	ix.AlwaysKeys = []string{"lark:POST /conversations/*/messages"}
	if got := nodeCard(ix, true, false, true); honored(got) != "true" {
		t.Fatalf("a gate card with keys: always_honored %s", honored(got))
	}
	if got := nodeCard(alwaysIx("ix_agents", "agent"), true, false, false); honored(got) != "absent" {
		t.Fatalf("an Agents session's card: always_honored %s", honored(got))
	}
}
