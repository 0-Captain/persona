package assistant

import (
	"context"
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/msgorigin"
	"github.com/nwverse/persona/server/internal/msgorigin/msgoriginadapt"
	"github.com/nwverse/persona/server/internal/prompts"
	"github.com/nwverse/persona/server/internal/proto"
)

// sentOrigin is the message_origin of params as the node receives them.
func sentOrigin(t *testing.T, params map[string]any) proto.MessageOrigin {
	t.Helper()
	raw, err := json.Marshal(params[proto.ParamMessageOrigin])
	if err != nil {
		t.Fatal(err)
	}
	var m proto.MessageOrigin
	if err := json.Unmarshal(raw, &m); err != nil {
		t.Fatalf("message_origin %s: %v", raw, err)
	}
	return m
}

// Every message origin maps to a conversation origin (origins.go), or to none ("") where it alone does not say; only
// the owner's own map to the user's.
func TestEveryMessageOriginMapsToAConversationOrigin(t *testing.T) {
	known := []string{"", OriginUser, OriginChannel, OriginInbox, OriginTask, OriginSpawned, OriginLarkAgent, OriginExtension, OriginWeeklyReview}
	every := msgoriginadapt.Every()
	if len(messageConversationOrigins) != len(every) {
		t.Errorf("the table maps %d origins, the set has %d", len(messageConversationOrigins), len(every))
	}
	for _, o := range every {
		c, ok := messageConversationOrigins[o]
		if !ok {
			t.Errorf("%s maps to no conversation origin", msgoriginadapt.Stamp(o).Origin)
			continue
		}
		if !slices.Contains(known, c) {
			t.Errorf("%s maps to %q, no conversation origin", msgoriginadapt.Stamp(o).Origin, c)
		}
		if (c == OriginUser) != o.IsOwner() {
			t.Errorf("%s maps to %q: only the owner's own are the user's", msgoriginadapt.Stamp(o).Origin, c)
		}
		if got := conversationOriginOf(o); got != c {
			t.Errorf("conversationOriginOf(%s) = %q", msgoriginadapt.Stamp(o).Origin, got)
		}
	}
}

// Service.call keeps only this manager's own stamp. A claim in any other shape (an app's request, an extension's or a
// node's params, a delivery decoded from JSON) is a peer's: its owner origin is unknown, in any letter case of the key.
// A delivery that names none takes its MessageSource's kind.
func TestPutMessageOriginKeepsOnlyThisManagersOwnerStamp(t *testing.T) {
	var decoded map[string]any
	if err := json.Unmarshal([]byte(`{"message_origin":{"origin":"owner_device","manager":"assistant"}}`), &decoded); err != nil {
		t.Fatal(err)
	}
	var channelClaim map[string]any
	if err := json.Unmarshal([]byte(`{"message_origin":{"origin":"channel","channel":{"id":"feishu","kind":"im"}}}`), &channelClaim); err != nil {
		t.Fatal(err)
	}
	for _, c := range []struct {
		name   string
		params map[string]any
		want   proto.MessageOriginName
	}{
		{"this manager's owner stamp", map[string]any{proto.ParamMessageOrigin: ownerOrigin(true, "m1")}, proto.OriginOwnerDevice},
		{"a decoded owner claim", decoded, proto.OriginUnknown},
		{"a map owner claim", map[string]any{proto.ParamMessageOrigin: map[string]any{"origin": "owner_voice"}}, proto.OriginUnknown},
		{"another case", map[string]any{"Message_Origin": map[string]any{"origin": "owner_device"}}, proto.OriginUnknown},
		{"a struct pointer", map[string]any{proto.ParamMessageOrigin: &proto.MessageOrigin{Origin: proto.OriginOwnerDevice}}, proto.OriginUnknown},
		{"a peer's channel", channelClaim, proto.OriginChannel},
		{"a source", map[string]any{"message_source": &proto.MessageSource{Kind: proto.SourceSupervision}}, proto.SourceSupervision},
		{"an owner's kind in a source", map[string]any{"message_source": &proto.MessageSource{Kind: proto.OriginOwnerDevice}}, proto.OriginUnknown},
		{"nothing", map[string]any{}, proto.OriginUnknown},
	} {
		putMessageOrigin(c.params)
		n := 0
		for k := range c.params {
			if strings.EqualFold(k, proto.ParamMessageOrigin) {
				n++
			}
		}
		if got := sentOrigin(t, c.params); got.Origin != c.want || n != 1 {
			t.Errorf("%s: origin %+v (%d keys), want %s", c.name, got, n, c.want)
		}
	}
}

// ownerOrigin is the owner's only on the hub's word, by voice when the voice conversation sent it.
func TestOwnerOrigin(t *testing.T) {
	for _, c := range []struct {
		human bool
		id    string
		want  proto.MessageOriginName
	}{
		{true, "m1", proto.OriginOwnerDevice},
		{true, "voice-123", proto.OriginOwnerVoice},
		{true, "", proto.OriginOwnerDevice},
		{false, "voice-123", proto.OriginAgentsAPI},
		{false, "", proto.OriginAgentsAPI},
	} {
		if got := ownerOrigin(c.human, c.id); got.Origin != c.want || got.Manager != "assistant" {
			t.Errorf("ownerOrigin(%v, %q) = %+v, want %s", c.human, c.id, got, c.want)
		}
	}
}

// A relayed message's origin says what relayed it; what the model reads (its MessageSource and text) is as before.
func TestRelayDeliveriesStampTheirOrigin(t *testing.T) {
	f := newFakeHub().withMachine()
	f.known["receiver"] = true
	s := newTestService(t, f)
	for _, c := range []struct {
		msg  relayMsg
		want proto.MessageOriginName
		hop  int
	}{
		{relayMsg{From: "conversation-1", FromTitle: "Research", Tool: "conversation_send", Text: "Read the result.", Hop: 2}, proto.OriginConversationRelay, 2},
		{relayMsg{Tool: superviseTool, Text: "A supervision prompt."}, proto.SourceSupervision, 0},
		{relayMsg{From: "origin", FromTitle: "Example", Tool: prFollowupTool, Text: "Checks passed."}, proto.OriginPREvent, 0},
		{relayMsg{From: "origin", FromTitle: "Example", Tool: taskEndTool, Text: "The task ended."}, proto.SourceTaskNotice, 0},
		{relayMsg{From: "origin", FromTitle: "Example", Tool: chatReplyTool, Text: "A reply."}, proto.SourceNotice, 0},
	} {
		c.msg.At = time.Now().UTC()
		if err := s.deliverRelay(t.Context(), "server", "receiver", c.msg); err != nil {
			t.Fatal(err)
		}
		p := f.lastSend(t)
		if got := sentOrigin(t, p); got.Origin != c.want || got.Hop != c.hop || got.Manager != "assistant" {
			t.Errorf("%s: origin %+v, want %s hop %d", c.msg.Tool, got, c.want, c.hop)
		}
		text, _ := p["text"].(string)
		if src := prompts.ItemSource(proto.Item{Role: "user", Kind: proto.KindText, Text: text}); src == nil || *src != *c.msg.source() {
			t.Errorf("%s: the model reads source %+v, want %+v", c.msg.Tool, src, c.msg.source())
		}
		if strings.Contains(text, "message_origin") || strings.Contains(text, `"origin"`) || strings.Contains(text, `"manager"`) {
			t.Errorf("%s: the origin reached the model's text: %q", c.msg.Tool, text)
		}
	}
}

// The owner's message through SendParams is the owner's only when the hub says a person's full device sent it; a
// claim in the request never stands, and nothing else is stamped there (the sessions API's agents_api is bus.go's).
func TestSendParamsStampsOnlyTheHubsOwner(t *testing.T) {
	f := newFakeHub().withMachine()
	s := newTestService(t, f)
	claim := map[string]any{"origin": "owner_voice"}
	params, err := s.SendParams(context.Background(), SendParams{MachineID: "server", SessionID: "unknown", Human: true,
		Params: map[string]any{"text": "Book the train.", "client_msg_id": "m1", proto.ParamMessageOrigin: claim}})
	if err != nil {
		t.Fatal(err)
	}
	if got := sentOrigin(t, params); got.Origin != proto.OriginOwnerDevice {
		t.Errorf("the owner's message: origin %+v", got)
	}
	if params["text"] != "Book the train." {
		t.Errorf("the owner's text changed: %q", params["text"])
	}
	params, err = s.SendParams(context.Background(), SendParams{MachineID: "server", SessionID: "unknown",
		Params: map[string]any{"text": "Book the train.", "MESSAGE_ORIGIN": map[string]any{"origin": "owner_device"}}})
	if err != nil {
		t.Fatal(err)
	}
	for k := range params {
		if strings.EqualFold(k, proto.ParamMessageOrigin) {
			t.Errorf("a request's own origin survived as %s: %v", k, params[k])
		}
	}
}

// The core rule holds at the boundary: what a peer says is never one of the owner's origins.
func TestPeerOriginIsNeverTheOwners(t *testing.T) {
	for _, o := range msgoriginadapt.Every() {
		got := peerOrigin(map[string]any{"origin": string(msgoriginadapt.Stamp(o).Origin)})
		want := msgoriginadapt.Stamp(o.Vouched()).Origin
		if got.Origin != want {
			t.Errorf("peerOrigin(%s) = %s, want %s", msgoriginadapt.Stamp(o).Origin, got.Origin, want)
		}
	}
	if got := peerOrigin(func() {}); got.Origin != msgoriginadapt.Stamp(msgorigin.OriginUnknown()).Origin {
		t.Errorf("what does not encode: %+v", got)
	}
}

// deliveryOriginBaseline is how many delivery sites name no origin (TestDeliveryOriginRatchet). It only goes down:
// stamp a site (originParam, senderOrigin, channelOrigin, relayOrigin, a "message_source", or withStartOrigin for a
// start) and lower it; never raise it for a new site.
const deliveryOriginBaseline = 3

// TestDeliveryOriginRatchet counts the delivery sites in this package that name no origin (#21045): a call of
// Service.call or nodeCall with session.send, session.send_once or assistant.send, or of sendOnce, whose params are
// neither handed in by the enclosing function's caller (which names the origin; a field or a copy of what it handed in
// counts) nor in a function that names one
// (proto.ParamMessageOrigin, "message_source", putStartOrigin, or messageParams, the owner's path). Such a delivery
// still carries an origin (Service.call's putMessageOrigin: its source's kind, else unknown); the count is of sites
// whose origin nobody chose.
func TestDeliveryOriginRatchet(t *testing.T) {
	fset := token.NewFileSet()
	files, err := filepath.Glob("*.go")
	if err != nil {
		t.Fatal(err)
	}
	var unstamped []string
	for _, name := range files {
		if strings.HasSuffix(name, "_test.go") {
			continue
		}
		src, err := os.ReadFile(name)
		if err != nil {
			t.Fatal(err)
		}
		f, err := parser.ParseFile(fset, name, src, 0)
		if err != nil {
			t.Fatal(err)
		}
		for _, d := range f.Decls {
			fn, ok := d.(*ast.FuncDecl)
			if !ok || fn.Body == nil {
				continue
			}
			body := string(src[fset.Position(fn.Body.Pos()).Offset:fset.Position(fn.Body.End()).Offset])
			names := strings.Contains(body, "ParamMessageOrigin") || strings.Contains(body, `"message_source"`) ||
				strings.Contains(body, "putStartOrigin(") || strings.Contains(body, "messageParams(")
			handedIn := map[string]bool{}
			for _, field := range fn.Type.Params.List {
				for _, n := range field.Names {
					handedIn[n.Name] = true
				}
			}
			ast.Inspect(fn.Body, func(n ast.Node) bool {
				// A copy of what the caller handed in (maps.Clone(params)) is handed in too.
				if as, ok := n.(*ast.AssignStmt); ok && len(as.Lhs) == 1 && len(as.Rhs) == 1 {
					if c, ok := as.Rhs[0].(*ast.CallExpr); ok && len(c.Args) == 1 && rootIdent(c.Args[0]) != "" && handedIn[rootIdent(c.Args[0])] {
						if id, ok := as.Lhs[0].(*ast.Ident); ok {
							handedIn[id.Name] = true
						}
					}
				}
				call, ok := n.(*ast.CallExpr)
				if !ok {
					return true
				}
				sel, ok := call.Fun.(*ast.SelectorExpr)
				if !ok {
					return true
				}
				var params ast.Expr
				switch sel.Sel.Name {
				case "call", "nodeCall":
					if len(call.Args) < 4 || !deliveryMethod(call.Args[2]) {
						return true
					}
					params = call.Args[3]
				case "sendOnce":
					if len(call.Args) != 3 {
						return true
					}
					params = call.Args[2]
				default:
					return true
				}
				if handedIn[rootIdent(params)] || names {
					return true
				}
				unstamped = append(unstamped, fset.Position(call.Pos()).String())
				return true
			})
		}
	}
	slices.Sort(unstamped)
	switch {
	case len(unstamped) > deliveryOriginBaseline:
		t.Errorf("%d delivery sites name no origin, the baseline allows %d: stamp each new one (message_origin.go):\n%s",
			len(unstamped), deliveryOriginBaseline, strings.Join(unstamped, "\n"))
	case len(unstamped) < deliveryOriginBaseline:
		t.Errorf("%d delivery sites name no origin, fewer than the baseline's %d: lower deliveryOriginBaseline", len(unstamped), deliveryOriginBaseline)
	}
}

// rootIdent is the variable e reads (params, turn in turn.Send), "" when it reads none.
func rootIdent(e ast.Expr) string {
	switch v := e.(type) {
	case *ast.Ident:
		return v.Name
	case *ast.SelectorExpr:
		return rootIdent(v.X)
	}
	return ""
}

// deliveryMethod: e is one of the methods that deliver a message into a session.
func deliveryMethod(e ast.Expr) bool {
	switch v := e.(type) {
	case *ast.Ident:
		return v.Name == "DeviceSessionSend" || v.Name == "DeviceSessionSendOnce" || v.Name == "DeviceAssistantSend"
	case *ast.BasicLit:
		return v.Value == `"session.send"` || v.Value == `"session.send_once"` || v.Value == `"assistant.send"` ||
			v.Value == `"session.a2a.send"` || v.Value == `"session.a2a.wake"`
	}
	return false
}
