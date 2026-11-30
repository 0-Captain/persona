package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/db"
	"github.com/nwverse/persona/server/internal/devicewire"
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

// bashUse is the agent's Bash call id of command, as its transcript has it while the hook asks.
func bashUse(id, command string) proto.Item {
	input, _ := json.Marshal(map[string]string{"command": command, "description": "Post the reminder"})
	return proto.Item{Role: "assistant", Kind: proto.KindToolUse, ToolName: "Bash", ToolUseID: id, ToolInput: input}
}

// sendRound is round for a send: the round's conversation ends with the Bash call (toolu_<chat>) of the send into chat
// instead of a task_plan call, and the computer lists the conversation as Claude Code's.
func (g *grantFixture) sendRound(id, chat string, extra ...proto.Item) (string, string) {
	g.t.Helper()
	machine, session := g.round(id, nil, extra...)
	g.mu.Lock()
	g.items[len(g.items)-1] = bashUse("toolu_"+chat, sendCommand(chat))
	numberItems(g.items)
	g.mu.Unlock()
	g.f.setSessions(machine, proto.Session{MachineID: machine, SessionID: session, Agent: "claude"})
	return machine, session
}

// strictReads records whether each read of a round's conversation asked for a strict (fresh) read.
func (g *grantFixture) strictReads() func() []bool {
	var mu sync.Mutex
	var reads []bool
	g.f.answerNode(DeviceSessionItems, func(_ string, raw json.RawMessage) (any, error) {
		var p struct {
			Strict bool `json:"strict_read"`
		}
		_ = json.Unmarshal(raw, &p)
		mu.Lock()
		reads = append(reads, p.Strict)
		mu.Unlock()
		g.mu.Lock()
		defer g.mu.Unlock()
		return map[string]any{"items": slices.Clone(g.items), "has_more": false}, nil
	})
	return func() []bool { mu.Lock(); defer mu.Unlock(); return slices.Clone(reads) }
}

// sendCard is the node's bypass card for the send into chat from session: one plain text message, as the gate names
// it, with the hook's tool-use id.
func sendCard(id, machine, session, chat string) proto.Interaction {
	input, _ := json.Marshal(map[string]string{"command": sendCommand(chat), "description": "Post the reminder"})
	return proto.Interaction{ID: id, MachineID: machine, SessionID: session, Kind: proto.IxPermission, ToolName: "Lark",
		ToolUseID: "toolu_" + chat, ToolInput: input, OutwardWrite: true, Detachable: true, CreatedAt: time.Now().UTC(), ExpiresAt: time.Now().Add(time.Hour),
		RoutineSends: []proto.RoutineSend{{Plugin: "chat-ext", Gate: "ex", Chat: chat, Route: proto.RoutineSendRoute(chat), ChatName: "Team"}}}
}

// ownerAnswer is an answer the hub vouches came from the owner's own full-access device (devicewire.IsOwnerAnswer).
func ownerAnswer() context.Context { return devicewire.WithOwnerAnswer(context.Background()) }

// shownCard is a card the apps were shown, with what the node hears once it is answered.
type shownCard struct {
	t     *testing.T
	s     *Service
	ix    proto.Interaction
	heard chan proto.Resolution
}

// shown asks with ix and returns the card as the apps get it.
func shown(t *testing.T, s *Service, ix proto.Interaction) *shownCard {
	t.Helper()
	c := &shownCard{t: t, s: s, heard: make(chan proto.Resolution, 1)}
	go func() { res, _ := s.nodeInteraction(context.Background(), ix); c.heard <- res }()
	deadline := time.Now().Add(5 * time.Second)
	for {
		for _, p := range s.pendingInteractions() {
			if p.ID == ix.ID {
				c.ix = p
				return c
			}
		}
		select {
		case got := <-c.heard:
			t.Fatalf("%s was answered without a card: %+v", ix.ID, got)
		default:
		}
		if time.Now().After(deadline) {
			t.Fatalf("%s never showed", ix.ID)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

// try answers the card from ctx and returns the error the answer got (the card stays when there is one).
func (c *shownCard) try(ctx context.Context, r proto.Resolution) error {
	return c.s.resolveApproved(ctx, c.ix.ID, r, nil)
}

// answer answers the card as the owner and returns what the node hears.
func (c *shownCard) answer(r proto.Resolution) proto.Resolution {
	c.t.Helper()
	if err := c.try(ownerAnswer(), r); err != nil {
		c.t.Fatalf("answer %s: %v", c.ix.ID, err)
	}
	select {
	case got := <-c.heard:
		return got
	case <-time.After(5 * time.Second):
		c.t.Fatalf("%s: no answer", c.ix.ID)
	}
	return proto.Resolution{}
}

func (c *shownCard) pending() bool {
	return slices.ContainsFunc(c.s.pendingInteractions(), func(p proto.Interaction) bool { return p.ID == c.ix.ID })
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

var yes, no = true, false

// grantOnce runs the first round of post, whose send card offers the grant, and answers it Always allow as the owner.
func grantOnce(t *testing.T, g *grantFixture) {
	t.Helper()
	machine, session := g.sendRound("post", "oc_team")
	card := shown(t, g.s, sendCard("ix_first", machine, session, "oc_team"))
	if card.ix.AlwaysHonored == nil || !*card.ix.AlwaysHonored || !strings.Contains(card.ix.AlwaysLabel, "Weekly reminder") ||
		!strings.Contains(card.ix.AlwaysLabel, "Team") {
		t.Fatalf("a routine's send card does not offer its grant for the chat: honored %v label %q", card.ix.AlwaysHonored, card.ix.AlwaysLabel)
	}
	if got := card.answer(proto.Resolution{Allow: &yes, Always: true}); got.Allow == nil || !*got.Allow || got.Remembered || got.RoutineGranted {
		t.Fatalf("the owner's own answer: %+v", got)
	}
	task, _ := taskByID(g.s, "post")
	g2 := task.liveSendGrant()
	want := machine + "|chat-ext|ex||POST /conversations/oc_team/messages"
	if g2 == nil || len(g2.Sends) != 1 || g2.Sends[0].Chat != "oc_team" || g2.Sends[0].Key != want || g2.Sends[0].Machine != machine ||
		g2.Sends[0].Plugin != "chat-ext" || g2.Sends[0].ChatName != "Team" || g2.Sends[0].Title != "Lark" {
		t.Fatalf("the routine's send grant: %+v", task.SendGrant)
	}
	g.s.endRound(machine, session, "post")
}

// The owner answers Always allow on the send card of a routine's round; its next round, a clean one, sends into that
// chat with no card (#18642), after a strict read of the round. On main every round asked and the Always was dropped.
func TestRoutineSendsWhereItsOwnerGranted(t *testing.T) {
	g := newGrantFixture(t, postTask())
	grantOnce(t, g)

	reads := g.strictReads()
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
	if r := reads(); len(r) == 0 || !r[len(r)-1] {
		t.Fatalf("the round's conversation was not read strictly: %v", r)
	}
}

// What the grant does not cover still asks, and its card does not take the routine's grant for a conversation that
// is not the routine's.
func TestRoutineSendGrantStillAsks(t *testing.T) {
	t.Run("another chat", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_other")
		shown(t, g.s, sendCard("ix_other", machine, session, "oc_other")).answer(proto.Resolution{Allow: &no})
	})
	t.Run("not the routine's conversation", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		card := shown(t, g.s, sendCard("ix_ordinary", "box", "ordinary-chat", "oc_team"))
		if card.ix.AlwaysLabel != "" {
			t.Fatalf("an ordinary conversation's card offers a routine's grant: %q", card.ix.AlwaysLabel)
		}
		card.answer(proto.Resolution{Allow: &no})
	})
	t.Run("after outside content", func(t *testing.T) {
		for _, tool := range []string{"Read", "WebFetch", "Bash", "mcp__persona__inbox_list"} {
			g := newGrantFixture(t, postTask())
			grantOnce(t, g)
			machine, session := g.sendRound("post", "oc_team", toolUse(tool), toolResult())
			shown(t, g.s, sendCard("ix_outside", machine, session, "oc_team")).answer(proto.Resolution{Allow: &no})
		}
	})
	t.Run("a message in the round", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team", proto.Item{Role: "user", Kind: proto.KindText, Text: "also say hi"})
		shown(t, g.s, sendCard("ix_msg", machine, session, "oc_team")).answer(proto.Resolution{Allow: &no})
	})
	t.Run("another command than the transcript's", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team")
		ix := sendCard("ix_cmd", machine, session, "oc_team")
		ix.ToolInput = json.RawMessage(`{"command":"ex POST /conversations/oc_team/messages '{\"text\":\"other\"}'"}`)
		shown(t, g.s, ix).answer(proto.Resolution{Allow: &no})
	})
	// Review finding 6: a read that has not caught up with the hook ends with an earlier identical Bash call; its
	// tool-use id is not the hook's, so it is not this call.
	t.Run("an earlier identical call in a stale read", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team")
		ix := sendCard("ix_stale", machine, session, "oc_team")
		ix.ToolUseID = "toolu_new_call_not_read_yet"
		shown(t, g.s, ix).answer(proto.Resolution{Allow: &no})
	})
	t.Run("a card without the hook's tool-use id", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team")
		ix := sendCard("ix_noid", machine, session, "oc_team")
		ix.ToolUseID = ""
		shown(t, g.s, ix).answer(proto.Resolution{Allow: &no})
	})
	t.Run("a route the grant does not name", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team")
		ix := sendCard("ix_route", machine, session, "oc_team")
		ix.RoutineSends[0].Route = "POST /conversations/oc_team/files"
		card := shown(t, g.s, ix)
		if card.ix.AlwaysLabel != "" {
			t.Fatalf("a malformed send is offered a grant: %q", card.ix.AlwaysLabel)
		}
		card.answer(proto.Resolution{Allow: &no})
	})
	// Review finding 7: a grant is the computer's its round ran on; the same routine running elsewhere asks.
	t.Run("another computer", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		task, _ := taskByID(g.s, "post")
		moved := *task.SendGrant
		moved.Sends = slices.Clone(moved.Sends)
		moved.Sends[0].Machine = "elsewhere"
		moved.Sends[0].Key = strings.Replace(moved.Sends[0].Key, "server|", "elsewhere|", 1)
		task.SendGrant = &moved
		setTasks(g.s, task)
		machine, session := g.sendRound("post", "oc_team")
		shown(t, g.s, sendCard("ix_elsewhere", machine, session, "oc_team")).answer(proto.Resolution{Allow: &no})
	})
	t.Run("another account", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team")
		ix := sendCard("ix_account", machine, session, "oc_team")
		ix.RoutineSends[0].Account = "2"
		card := shown(t, g.s, ix)
		if !strings.Contains(card.ix.AlwaysLabel, "account 2") && !strings.Contains(card.ix.AlwaysLabel, "账号 2") {
			t.Fatalf("the offer does not name the account it sends as: %q", card.ix.AlwaysLabel)
		}
		card.answer(proto.Resolution{Allow: &no})
	})
	t.Run("another extension's gate of the same name", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		grantOnce(t, g)
		machine, session := g.sendRound("post", "oc_team")
		ix := sendCard("ix_plugin", machine, session, "oc_team")
		ix.RoutineSends[0].Plugin = "other-ext"
		shown(t, g.s, ix).answer(proto.Resolution{Allow: &no})
	})
	// Review finding 4: a conversation the machine does not list as Claude Code's is not offered a grant.
	t.Run("a conversation not listed as Claude Code's", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		machine, session := g.sendRound("post", "oc_team")
		g.f.setSessions(machine)
		card := shown(t, g.s, sendCard("ix_unlisted", machine, session, "oc_team"))
		if card.ix.AlwaysLabel != "" || card.ix.AlwaysHonored == nil || *card.ix.AlwaysHonored {
			t.Fatalf("an unlisted conversation's card offers a grant: %v %q", card.ix.AlwaysHonored, card.ix.AlwaysLabel)
		}
		card.answer(proto.Resolution{Allow: &no})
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
		shown(t, g.s, sendCard("ix_changed", machine, session, "oc_team")).answer(proto.Resolution{Allow: &no})
	})
}

// Only the owner's own Always, from a full-access device the hub vouches for, adds to the grant (review finding 1:
// an extension may answer a visible card). An Allow once or the assistant's answer add nothing; an Always that cannot
// be kept is refused with its reason and the card stays (review finding 8), never taken as a one-time allow.
func TestRoutineSendGrantIsTheOwnersOnly(t *testing.T) {
	for name, task := range map[string]Task{
		"facts":          func() Task { t := postTask(); t.Facts = true; return t }(),
		"a space's task": func() Task { t := postTask(); t.Space = "health"; return t }(),
	} {
		t.Run(name, func(t *testing.T) {
			g := newGrantFixture(t, task)
			machine, session := g.sendRound("post", "oc_team")
			card := shown(t, g.s, sendCard("ix_1", machine, session, "oc_team"))
			if card.ix.AlwaysLabel != "" {
				t.Fatalf("a round that may read outside content offers the grant: %q", card.ix.AlwaysLabel)
			}
			card.answer(proto.Resolution{Allow: &yes, Always: true})
			if task, _ := taskByID(g.s, "post"); task.SendGrant != nil {
				t.Fatalf("granted: %+v", task.SendGrant)
			}
		})
	}
	t.Run("allow once and the assistant", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		machine, session := g.sendRound("post", "oc_team")
		card := shown(t, g.s, sendCard("ix_once", machine, session, "oc_team"))
		card.answer(proto.Resolution{Allow: &yes})
		machine, session = g.sendRound("post", "oc_team")
		card = shown(t, g.s, sendCard("ix_assistant", machine, session, "oc_team"))
		card.answer(proto.Resolution{Allow: &yes, Always: true, AnsweredBy: proto.AnsweredByAssistant, Reason: "routine"})
		if task, _ := taskByID(g.s, "post"); task.SendGrant != nil {
			t.Fatalf("granted without the owner's own Always: %+v", task.SendGrant)
		}
	})
	t.Run("an extension's answer", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		machine, session := g.sendRound("post", "oc_team")
		card := shown(t, g.s, sendCard("ix_ext", machine, session, "oc_team"))
		ext := db.WithEndedBy(context.Background(), db.EndedByExtension)
		if err := card.try(ext, proto.Resolution{Allow: &yes, Always: true}); !errors.Is(err, errRoutineSendOwner) {
			t.Fatalf("an extension's Always: %v", err)
		}
		if task, _ := taskByID(g.s, "post"); task.SendGrant != nil || !card.pending() {
			t.Fatalf("an extension's Always granted (%+v) or took the card (pending %v)", task.SendGrant, card.pending())
		}
		card.answer(proto.Resolution{Allow: &yes}) // the owner can still allow it once
	})
	t.Run("the task changed before the answer", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		machine, session := g.sendRound("post", "oc_team")
		card := shown(t, g.s, sendCard("ix_edit", machine, session, "oc_team"))
		body := `{"title":"Weekly reminder","prompt":"Post the agenda instead","repeat":"daily","time":"09:00","enabled":true,"permission_mode":"bypassPermissions"}`
		if w := scheduleRequest(g.s, "PUT", "tasks/post", body); w.Code != http.StatusOK {
			t.Fatalf("PUT: %d %s", w.Code, w.Body)
		}
		if err := card.try(ownerAnswer(), proto.Resolution{Allow: &yes, Always: true}); !errors.Is(err, errRoutineSendStale) || !card.pending() {
			t.Fatalf("an Always for a changed task: %v (pending %v)", err, card.pending())
		}
		card.answer(proto.Resolution{Allow: &yes})
	})
	t.Run("an app cannot claim the manager's answer", func(t *testing.T) {
		g := newGrantFixture(t, postTask())
		machine, session := g.sendRound("post", "oc_team")
		card := shown(t, g.s, sendCard("ix_forged", machine, session, "oc_team"))
		if got := card.answer(proto.Resolution{Allow: &yes, RoutineGranted: true}); got.RoutineGranted {
			t.Fatalf("an answer claimed a send grant: %+v", got)
		}
	})
}

// Review finding 5: the offer is the occurrence the apps were shown. Another occurrence under the same id (one that
// admission refused after it displaced the offer) cannot make the owner's Always grant a chat they never saw.
func TestRoutineSendOfferIsTheShownOccurrence(t *testing.T) {
	g := newGrantFixture(t, postTask())
	machine, session := g.sendRound("post", "oc_team")
	card := shown(t, g.s, sendCard("ix_twice", machine, session, "oc_team"))
	other := sendCard("ix_twice", machine, session, "oc_other")
	other.CreatedAt = card.ix.CreatedAt.Add(time.Second)
	round, _ := taskByID(g.s, "post")
	g.s.noteSendOffer(other.ID, sendOffer{task: "post", basis: round.grantBasis(), ix: other, at: time.Now()})
	if err := card.try(ownerAnswer(), proto.Resolution{Allow: &yes, Always: true}); !errors.Is(err, errRoutineSendStale) {
		t.Fatalf("an Always after another occurrence displaced the offer: %v", err)
	}
	if task, _ := taskByID(g.s, "post"); task.SendGrant != nil {
		t.Fatalf("granted another occurrence's chat: %+v", task.SendGrant)
	}
	card.answer(proto.Resolution{Allow: &no})
}

// Review finding 8: the offer lives in memory, so a card restored after a restart no longer offers its Always.
func TestRestoredRoutineSendCardOffersNoAlways(t *testing.T) {
	g := newGrantFixture(t, postTask())
	kept := true
	ix := sendCard("ix_restored", "server", "s1", "oc_team")
	ix.AlwaysHonored, ix.AlwaysLabel = &kept, "from now on…"
	g.s.restoreInteractionPolicy(context.Background(), &ix)
	if ix.AlwaysHonored == nil || *ix.AlwaysHonored || ix.AlwaysLabel != "" {
		t.Fatalf("a restored routine send card: honored %v label %q", ix.AlwaysHonored, ix.AlwaysLabel)
	}
}

// The routine's page lists the grant and removes one send or all of it; no app body sets it.
func TestRoutineSendGrantRemoveAndNoAppBody(t *testing.T) {
	g := newGrantFixture(t, postTask())
	grantOnce(t, g)
	w := scheduleRequest(g.s, "DELETE", "tasks/post/send-grant", `{"key":"server|chat-ext|ex||POST /conversations/oc_other/messages"}`)
	if w.Code != http.StatusOK {
		t.Fatalf("remove another send: %d %s", w.Code, w.Body)
	}
	var v struct{ Task Task }
	if json.Unmarshal(w.Body.Bytes(), &v) != nil || v.Task.SendGrant == nil || len(v.Task.SendGrant.Sends) != 1 {
		t.Fatalf("the page's view after removing nothing: %s", w.Body)
	}
	key := v.Task.SendGrant.Sends[0].Key
	if w := scheduleRequest(g.s, "DELETE", "tasks/post/send-grant", `{"key":"`+key+`"}`); w.Code != http.StatusOK {
		t.Fatalf("remove: %d %s", w.Code, w.Body)
	}
	if task, _ := taskByID(g.s, "post"); task.SendGrant != nil {
		t.Fatalf("the page's Remove kept the grant: %+v", task.SendGrant)
	}
	grantOnce(t, g)
	if w := scheduleRequest(g.s, "DELETE", "tasks/post/send-grant", ``); w.Code != http.StatusOK {
		t.Fatalf("remove all: %d %s", w.Code, w.Body)
	}
	if task, _ := taskByID(g.s, "post"); task.SendGrant != nil {
		t.Fatalf("Remove all kept the grant: %+v", task.SendGrant)
	}
	if w := scheduleRequest(g.s, "DELETE", "tasks/gone/send-grant", ``); w.Code != http.StatusNotFound {
		t.Fatalf("remove on a deleted task: %d", w.Code)
	}
	grant := `"send_grant":{"basis":"x","sends":[{"key":"server|chat-ext|ex||POST /conversations/oc_team/messages","machine":"server","gate":"ex","chat":"oc_team","route":"POST /conversations/oc_team/messages"}]}`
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
