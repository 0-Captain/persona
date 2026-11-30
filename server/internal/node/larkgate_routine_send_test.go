package node

import (
	"context"
	"net/http"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/extension"
	"github.com/nwverse/persona/server/internal/proto"
)

// envAuthGate is the example gate as the hub hands over one whose file says auth {"env": true}: the script holds its
// secret itself, so the node does not proxy it (extension.GateFile.ProxyAuth is nil) and its calls never reach the
// gate proxy or the Sent ledger.
func envAuthGate(t *testing.T) proto.AssistantLark {
	t.Helper()
	cfg := olCfg()
	file := extension.GateFile{Command: "ex", BaseEnv: "EXAMPLE_BASE", Secret: []string{"EXAMPLE_TOKEN"},
		Auth: &extension.GateFileAuth{Env: true}}
	cfg.Gates[0].Auth = file.ProxyAuth()
	if cfg.Gates[0].Auth != nil {
		t.Fatal("a gate with auth env is proxied")
	}
	return cfg
}

// routineSendCard runs command through the gate of an assistant conversation in mode, with the example gate (not
// proxied, as one with auth env, unless proxied), answered no, and returns the one card it raised.
func routineSendCard(t *testing.T, mode, command string, proxied bool) proto.Interaction {
	t.Helper()
	needsLarkGateForCommand(t, command)
	n := codexTestNode(t)
	fh := withFakeHub(t, n)
	const sid = "11111111-1111-4111-8111-111111111111"
	cfg := envAuthGate(t)
	if proxied {
		cfg.Gates[0].Auth = &proto.GateAuth{Header: "Authorization", Value: "Bearer ${EXAMPLE_TOKEN}"}
	}
	n.mu.Lock()
	n.larkCfg, n.larkCfgAt = cfg, time.Now().Add(time.Hour)
	n.procs[sid] = &assistantProc{id: sid, agent: "claude", exited: make(chan struct{})}
	n.mu.Unlock()
	n.persistModes(sid, mode, "")
	fh.mu.Lock()
	fh.answer = func(proto.Interaction) proto.Resolution { no := false; return proto.Resolution{Allow: &no} }
	fh.mu.Unlock()
	decision, reason, err := n.larkCheck(context.Background(), sid, t.TempDir(), command,
		proto.Interaction{SessionID: sid, Cwd: "/home/me/.persona/assistant", ExpiresAt: time.Now().Add(time.Minute)})
	cards := fh.interactions()
	if err != nil || decision != "deny" || len(cards) != 1 {
		t.Fatalf("decision=%q reason=%q err=%v cards=%d, want one card answered no", decision, reason, err, len(cards))
	}
	return cards[0]
}

// A bypassPermissions card names the sends a scheduled task's own send grant may cover (#18642) only when every call
// it asks about is a plain text message into one exact chat, through a proxied gate or one with auth env; a reply, a file, an
// image, a mention, a query or anything mixed in names none.
func TestBypassCardNamesOnlyPlainSendsIntoOneChat(t *testing.T) {
	send := func(chat string) proto.RoutineSend {
		return proto.RoutineSend{Gate: "ex", Chat: chat, Route: proto.RoutineSendRoute(chat)}
	}
	for _, tc := range []struct {
		name, command string
		want          []proto.RoutineSend
	}{
		{"plain send", `ex POST /conversations/oc_team/messages '{"text":"Weekly reminder"}'`, []proto.RoutineSend{send("oc_team")}},
		{"text message type", `ex POST /conversations/oc_team/messages '{"msg_type":"text","text":"hi"}'`, []proto.RoutineSend{send("oc_team")}},
		{"two chats", `ex POST /conversations/oc_team/messages '{"text":"hi"}'; ex POST /conversations/oc_other/messages '{"text":"hi"}'`,
			[]proto.RoutineSend{send("oc_team"), send("oc_other")}},
		{"reply in a chat", `ex POST /conversations/oc_team/messages/om_1/replies '{"text":"hi"}'`, nil},
		{"reply to a message", `ex POST /messages/om_1/replies '{"text":"hi"}'`, nil},
		{"reply field", `ex POST /conversations/oc_team/messages '{"text":"hi","reply_to":"om_1"}'`, nil},
		{"mention", `ex POST /conversations/oc_team/messages '{"text":"hi","mentions":[{"id":"ou_1","name":"A"}]}'`, nil},
		{"file", `ex POST /conversations/oc_team/files '{"path":"/tmp/a.txt"}'`, nil},
		{"image", `ex POST /conversations/oc_team/images '{"path":"/tmp/a.png"}'`, nil},
		{"card body", `ex POST /conversations/oc_team/messages '{"msg_type":"interactive","content":"{}"}'`, nil},
		{"query", `ex POST '/conversations/oc_team/messages?uuid=1' '{"text":"hi"}'`, nil},
		{"variable chat", `ex POST /conversations/$CHAT/messages '{"text":"hi"}'`, nil},
		{"send and delete", `ex POST /conversations/oc_team/messages '{"text":"hi"}'; ex DELETE /files/example`, nil},
		{"recall", `ex POST /messages/om_1/recall '{}'`, nil},
	} {
		for _, proxied := range []bool{false, true} {
			if proxied && tc.name == "variable chat" {
				continue // a proxied gate refuses a write it cannot read whole without a card
			}
			name := tc.name + "/auth env"
			if proxied {
				name = tc.name + "/proxied"
			}
			t.Run(name, func(t *testing.T) {
				card := routineSendCard(t, proto.ModeBypass, tc.command, proxied)
				if len(card.RoutineSends) != len(tc.want) {
					t.Fatalf("routine sends = %+v, want %+v", card.RoutineSends, tc.want)
				}
				for i, s := range card.RoutineSends {
					if s.Gate != tc.want[i].Gate || s.Chat != tc.want[i].Chat || s.Route != tc.want[i].Route || s.Account != "" || !s.Valid() {
						t.Fatalf("routine send %d = %+v, want %+v", i, s, tc.want[i])
					}
				}
				if len(card.AlwaysKeys) != 0 {
					t.Fatalf("a bypass card names conversation Always keys it never keeps: %v", card.AlwaysKeys)
				}
			})
		}
	}
}

// Outside bypassPermissions a card names no routine sends: its Always is the conversation's own (AlwaysKeys).
func TestDefaultModeCardNamesNoRoutineSends(t *testing.T) {
	card := routineSendCard(t, "default", `ex POST /conversations/oc_team/messages '{"text":"hi"}'`, false)
	if len(card.RoutineSends) != 0 || len(card.AlwaysKeys) == 0 {
		t.Fatalf("default card: routine sends %+v, always keys %v", card.RoutineSends, card.AlwaysKeys)
	}
}

// A gate with auth env is not proxied: the manager's answer from a scheduled task's send grant lets the call run
// through the hook alone, and there is nothing for the ledger (no gate proxy grant).
func TestRoutineGrantedAnswerAllowsAnUnproxiedGate(t *testing.T) {
	command := `ex POST /conversations/oc_team/messages '{"text":"hi"}'`
	needsLarkGateForCommand(t, command)
	n := codexTestNode(t)
	fh := withFakeHub(t, n)
	const sid = "11111111-1111-4111-8111-111111111111"
	n.mu.Lock()
	n.larkCfg, n.larkCfgAt = envAuthGate(t), time.Now().Add(time.Hour)
	n.procs[sid] = &assistantProc{id: sid, agent: "claude", exited: make(chan struct{})}
	n.mu.Unlock()
	n.persistModes(sid, proto.ModeBypass, "")
	fh.mu.Lock()
	fh.answer = func(ix proto.Interaction) proto.Resolution {
		if len(ix.RoutineSends) != 1 {
			t.Errorf("the card names %+v", ix.RoutineSends)
		}
		yes := true
		return proto.Resolution{Allow: &yes, Always: true, Remembered: true, RoutineGranted: true}
	}
	fh.mu.Unlock()
	out, err := n.larkCheckOutcome(context.Background(), sid, t.TempDir(), command,
		proto.Interaction{SessionID: sid, ExpiresAt: time.Now().Add(time.Minute)})
	if err != nil || out.decision != "allow" || out.card != (proto.LarkLetThrough{Kind: proto.LarkThroughRoutine}) {
		t.Fatalf("outcome = %+v, %v", out, err)
	}
	p := n.gates()
	p.mu.Lock()
	grants := len(p.grants)
	p.mu.Unlock()
	if grants != 0 {
		t.Fatalf("an unproxied gate's call left %d proxy grant(s)", grants)
	}
}

// A write the manager let through from a scheduled task's own send grant (remembered, routine_granted) is recorded
// in the ledger as routine_grant, through a proxied gate.
func TestGateReportRoutineGrantIsItsOwnKind(t *testing.T) {
	api := newFakeAPI(t)
	h := newScriptHub(t, func(context.Context, proto.Interaction) (any, error) {
		return proto.Resolution{Allow: boolp(true), Always: true, Remembered: true, RoutineGranted: true}, nil
	}, notifyOK)
	n := h.n
	n.mu.Lock()
	n.larkCfg, n.larkCfgAt = proto.AssistantLark{Gates: []proto.CommandGate{proxiedGate(api.URL)}}, time.Now()
	n.mu.Unlock()
	t.Cleanup(func() { n.gates().close() })
	base, release, err := n.gates().open("ex", "s1")
	if err != nil {
		t.Fatal(err)
	}
	defer release()
	ix := proto.Interaction{SessionID: "s1", ExpiresAt: time.Now().Add(time.Minute)}
	if d, _, err := n.larkCheck(context.Background(), "s1", t.TempDir(), `ex POST /conversations/F1/messages '{"text":"hi"}'`, ix); err != nil || d != "allow" {
		t.Fatalf("%s %v", d, err)
	}
	if code, _ := send(t, "POST", base+"/api/v1/conversations/F1/messages", `{"text":"hi"}`); code != http.StatusOK {
		t.Fatalf("the write: %d", code)
	}
	waitFor(t, "the report", func() bool {
		h.mu.Lock()
		defer h.mu.Unlock()
		return len(h.larkSent) == 1
	})
	h.mu.Lock()
	defer h.mu.Unlock()
	if r := h.larkSent[0]; r.SessionID != "s1" || r.LetThrough != (proto.LarkLetThrough{Kind: proto.LarkThroughRoutine}) {
		t.Fatalf("told %+v", r)
	}
}
