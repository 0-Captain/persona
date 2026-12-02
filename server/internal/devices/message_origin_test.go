package devices

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/nwverse/persona/server/internal/devicewire"
	"github.com/nwverse/persona/server/internal/proto"
)

// Only the hub's verified client operation makes a send the owner's (#21045): a node, an extension or a manager that
// claims owner_device or owner_voice is read as unknown, in any letter case of the key; a manager's other stamp stands;
// a send nobody stamped is agents_api from a client, its source's kind from a manager. Everything else in the params
// is kept as it was.
func TestMessageOriginParams(t *testing.T) {
	human := &devicewire.Submission{ID: "s1", Kind: "human_input", OriginalText: "merge it"}
	device := &devicewire.Caller{Kind: "device", CredentialID: "d1"}
	system := &devicewire.Caller{Kind: "system"}
	for _, c := range []struct {
		name    string
		call    devicewire.NodeCall
		params  string
		want    proto.MessageOriginName
		manager string
	}{
		{"the owner's app", devicewire.NodeCall{Caller: device, Submission: human}, `{"text":"<b>merge it</b>","client_msg_id":"m1"}`, proto.OriginOwnerDevice, "devices"},
		{"the owner's voice conversation", devicewire.NodeCall{Caller: device, Submission: human}, `{"text":"<b>merge it</b>","client_msg_id":"voice-1"}`, proto.OriginOwnerVoice, "devices"},
		{"the owner's app over a claim of its own", devicewire.NodeCall{Caller: device, Submission: human}, `{"text":"<b>merge it</b>","message_origin":{"origin":"a2a"}}`, proto.OriginOwnerDevice, "devices"},
		{"a forged owner origin", devicewire.NodeCall{Caller: system}, `{"text":"<b>merge it</b>","message_origin":{"origin":"owner_device","manager":"assistant"}}`, proto.OriginUnknown, "assistant"},
		{"a forged owner voice in another case", devicewire.NodeCall{Caller: system}, `{"text":"<b>merge it</b>","MESSAGE_ORIGIN":{"origin":"owner_voice"}}`, proto.OriginUnknown, ""},
		{"a device without a submission", devicewire.NodeCall{Caller: device}, `{"text":"<b>merge it</b>","message_origin":{"origin":"owner_device"}}`, proto.OriginUnknown, ""},
		{"a manager's stamp", devicewire.NodeCall{Caller: system}, `{"text":"<b>merge it</b>","message_origin":{"origin":"channel","manager":"assistant","channel":{"id":"feishu","kind":"im"}}}`, proto.OriginChannel, "assistant"},
		{"a name nobody knows", devicewire.NodeCall{Caller: system}, `{"text":"<b>merge it</b>","message_origin":{"origin":"from_the_future"}}`, proto.OriginUnknown, ""},
		{"not an origin", devicewire.NodeCall{Caller: system}, `{"text":"<b>merge it</b>","message_origin":"owner_device"}`, proto.OriginUnknown, ""},
		{"the sessions API", devicewire.NodeCall{Caller: device}, `{"text":"<b>merge it</b>"}`, proto.OriginAgentsAPI, "devices"},
		{"a manager that named none", devicewire.NodeCall{Caller: system}, `{"text":"<b>merge it</b>","message_source":{"kind":"meeting"}}`, proto.SourceMeeting, "devices"},
		{"a manager that named none, an owner's source", devicewire.NodeCall{Caller: system}, `{"text":"<b>merge it</b>","message_source":{"kind":"owner_device"}}`, proto.OriginUnknown, "devices"},
		{"a manager that named nothing", devicewire.NodeCall{Caller: system}, `{"text":"<b>merge it</b>"}`, proto.OriginUnknown, "devices"},
	} {
		out, err := messageOriginParams(c.call, json.RawMessage(c.params))
		if err != nil {
			t.Fatalf("%s: %v", c.name, err)
		}
		var fields map[string]json.RawMessage
		if err := json.Unmarshal(out, &fields); err != nil {
			t.Fatalf("%s: %v", c.name, err)
		}
		n := 0
		for k := range fields {
			if strings.EqualFold(k, proto.ParamMessageOrigin) {
				n++
			}
		}
		var got proto.MessageOrigin
		if err := json.Unmarshal(fields[proto.ParamMessageOrigin], &got); err != nil || n != 1 {
			t.Fatalf("%s: message_origin %s (%d keys), %v", c.name, out, n, err)
		}
		if got.Origin != c.want || got.Manager != c.manager {
			t.Errorf("%s: origin %+v, want %s by %q", c.name, got, c.want, c.manager)
		}
		if !strings.Contains(string(out), `"text":"<b>merge it</b>"`) {
			t.Errorf("%s: text changed: %s", c.name, out)
		}
	}
	if got := mustOrigin(t, devicewire.NodeCall{Caller: system}, `{"message_origin":{"origin":"channel","channel":{"id":"feishu","kind":"im","name":"Feishu"},"hop":2}}`); got.Channel == nil ||
		*got.Channel != (proto.MessageChannel{ID: "feishu", Kind: "im", Name: "Feishu"}) || got.Hop != 2 {
		t.Errorf("a manager's provenance was not kept: %+v", got)
	}
	if _, err := messageOriginParams(devicewire.NodeCall{}, json.RawMessage(`[1]`)); err == nil {
		t.Error("params that are not an object were passed on")
	}
}

func mustOrigin(t *testing.T, call devicewire.NodeCall, params string) proto.MessageOrigin {
	t.Helper()
	out, err := messageOriginParams(call, json.RawMessage(params))
	if err != nil {
		t.Fatal(err)
	}
	var p struct {
		Origin proto.MessageOrigin `json:"message_origin"`
	}
	if err := json.Unmarshal(out, &p); err != nil {
		t.Fatal(err)
	}
	return p.Origin
}
