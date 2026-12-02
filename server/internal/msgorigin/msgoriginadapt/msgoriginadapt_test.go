package msgoriginadapt_test

import (
	"encoding/json"
	"testing"

	"github.com/nwverse/persona/server/internal/msgorigin"
	"github.com/nwverse/persona/server/internal/msgorigin/msgoriginadapt"
	"github.com/nwverse/persona/server/internal/proto"
)

// names is every wire name the set has, the names MessageSource.Kind carried before #21045 first: they stay as they
// were on the wire.
var names = []proto.MessageOriginName{
	"conversation", "patrol", "followup", "auto-continue", "supervision", "notice", "scheduled_task", "meeting",
	"extension", "side_conversation", "weekly_review", "project_review", "task_notice",
	"unknown", "owner_device", "owner_voice", "channel", "a2a", "agent_send", "conversation_relay", "task_handoff",
	"inbox_wake", "pr_event", "extension_event", "agents_api",
}

// Every holds each origin once, each has its own name, and each name reads back as its origin.
func TestEveryOriginHasOneNameThatReadsBack(t *testing.T) {
	seen := map[proto.MessageOriginName]bool{}
	for _, o := range msgoriginadapt.Every() {
		n := msgoriginadapt.Stamp(o).Origin
		if seen[n] {
			t.Errorf("%s twice", n)
		}
		seen[n] = true
		if got := msgoriginadapt.FromWire(n); got != o {
			t.Errorf("FromWire(%q) = %s", n, msgoriginadapt.Log(got))
		}
	}
	if len(seen) != len(names) {
		t.Errorf("%d origins, want %d", len(seen), len(names))
	}
	for _, n := range names {
		if !seen[n] {
			t.Errorf("no origin is named %q", n)
		}
	}
}

// Names a reader does not know, the empty one and another case included, decode to unknown.
func TestUnknownNamesDecodeToUnknown(t *testing.T) {
	for _, raw := range []proto.MessageOriginName{"", "unknown", "OWNER_DEVICE", "owner-device", " a2a", "user", "owner", "assistant"} {
		if got := msgoriginadapt.FromWire(raw); got != msgorigin.OriginUnknown() {
			t.Errorf("FromWire(%q) = %s, want unknown", raw, msgoriginadapt.Log(got))
		}
	}
}

// A peer that cannot vouch for the owner never claims an owner origin: not in a MessageOrigin, not in a MessageSource.
func TestAPeerCannotClaimAnOwnerOrigin(t *testing.T) {
	for _, raw := range []proto.MessageOriginName{proto.OriginOwnerDevice, proto.OriginOwnerVoice} {
		if got := msgoriginadapt.FromPeer(raw); got != msgorigin.OriginUnknown() {
			t.Errorf("FromPeer(%q) = %s, want unknown", raw, msgoriginadapt.Log(got))
		}
		if got := msgoriginadapt.FromSource(&proto.MessageSource{Kind: raw}); got != msgorigin.OriginUnknown() {
			t.Errorf("FromSource(%q) = %s, want unknown", raw, msgoriginadapt.Log(got))
		}
	}
	for _, o := range msgoriginadapt.Every() {
		if n := msgoriginadapt.Stamp(o).Origin; !o.IsOwner() && msgoriginadapt.FromPeer(n) != o {
			t.Errorf("FromPeer(%q) = %s", n, msgoriginadapt.Log(msgoriginadapt.FromPeer(n)))
		}
	}
	if got := msgoriginadapt.FromSource(nil); got != msgorigin.OriginUnknown() {
		t.Errorf("FromSource(nil) = %s", msgoriginadapt.Log(got))
	}
	if got := msgoriginadapt.FromSource(&proto.MessageSource{Kind: proto.SourceSupervision}); got != msgorigin.OriginSupervision() {
		t.Errorf("FromSource(supervision) = %s", msgoriginadapt.Log(got))
	}
}

// A MessageOrigin round-trips through an older peer that knows none of it: the peer keeps only what it decodes, and a
// newer reader of what the older one wrote back (no origin) reads unknown. A newer peer's name stops as unknown.
func TestWireRoundTripWithAnOlderPeer(t *testing.T) {
	stamped := msgoriginadapt.Stamp(msgorigin.OriginA2A())
	stamped.Manager, stamped.MachineID, stamped.ChainID, stamped.Hop = "assistant", "mac", "ctx-1", 2
	stamped.Channel = &proto.MessageChannel{ID: "feishu", Kind: "im", Name: "Feishu"}
	raw, err := json.Marshal(map[string]any{"session_id": "s1", "text": "hi", proto.ParamMessageOrigin: stamped})
	if err != nil {
		t.Fatal(err)
	}
	var older struct {
		SessionID string `json:"session_id"`
		Text      string `json:"text"`
	}
	if err := json.Unmarshal(raw, &older); err != nil || older.SessionID != "s1" || older.Text != "hi" {
		t.Fatalf("an older peer reads %+v, %v", older, err)
	}
	var newer struct {
		Origin *proto.MessageOrigin `json:"message_origin"`
	}
	if err := json.Unmarshal(raw, &newer); err != nil || newer.Origin == nil || *newer.Origin.Channel != *stamped.Channel ||
		newer.Origin.Hop != 2 || msgoriginadapt.FromPeer(newer.Origin.Origin) != msgorigin.OriginA2A() {
		t.Fatalf("a newer peer reads %+v, %v", newer.Origin, err)
	}
	back, _ := json.Marshal(older)
	newer.Origin = nil
	if err := json.Unmarshal(back, &newer); err != nil || newer.Origin != nil {
		t.Fatalf("what an older peer writes back carries %+v, %v", newer.Origin, err)
	}
	if got := msgoriginadapt.FromPeer("a_name_from_a_newer_peer"); got != msgorigin.OriginUnknown() {
		t.Errorf("a newer peer's name = %s", msgoriginadapt.Log(got))
	}
}
