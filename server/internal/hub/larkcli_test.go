package hub

import (
	"context"
	"reflect"
	"testing"

	"github.com/nwverse/persona/server/internal/connector"
	"github.com/nwverse/persona/server/internal/lark"
	"github.com/nwverse/persona/server/internal/proto"
)

// With only lark-cli in hub.json (docs/plan-lark-cli.md), the assistant's machine learns how to run it, and there is
// no Open Lark token to hand out (asking Open Lark would fail: it is not configured).
func TestAssistantLarkWithLarkCLIOnly(t *testing.T) {
	h := newTestHub(t)
	h.cfg.Lark = lark.Config{CLI: &lark.CLIConfig{Bin: "/opt/lark/bin/lark-cli", Profile: "work"}, Prefer: "cli"}
	h.cfg.ConnectorGate = []connector.Rule{{Connector: "lark", Action: "CLI /im/+messages-send", Decision: "allow"}}
	h.cfg.LarkGate = []proto.LarkRule{{Method: "CLI", Path: "/docs/**", Action: "deny"}}
	h.lark = lark.New(h.cfg.Lark)
	m := newMachine(h, MachineConfig{ID: "server", Name: "服务器", Kind: "local"})
	h.machines, h.byID["server"] = []*Machine{m}, m

	out, err := m.onRequest(context.Background(), "assistant.lark", nil)
	if err != nil {
		t.Fatal(err)
	}
	got := out.(proto.AssistantLark)
	if got.CLI == nil || got.CLI.Bin != "/opt/lark/bin/lark-cli" || got.CLI.Profile != "work" || got.Prefer != "cli" {
		t.Fatalf("lark-cli config not passed on: %+v", got)
	}
	// connector_gate's lark rules first, then the older lark_gate ones.
	if want := []proto.LarkRule{{Method: "CLI", Path: "/im/+messages-send", Action: "allow"}, h.cfg.LarkGate[0]}; !reflect.DeepEqual(got.Rules, want) {
		t.Fatalf("rules: %+v, want %+v", got.Rules, want)
	}
	if got.Base != "" || got.Token != "" {
		t.Fatalf("no Open Lark, no token: %+v", got)
	}
}

func TestLarkPreferValidated(t *testing.T) {
	for prefer, ok := range map[string]bool{"": true, "open-lark": true, "cli": true, "lark-cli": false} {
		if err := (lark.Config{Prefer: prefer}).Validate(); (err == nil) != ok {
			t.Errorf("prefer %q: %v", prefer, err)
		}
	}
	if (lark.Config{CLI: &lark.CLIConfig{}}).OpenLarkConfigured() || !(lark.Config{Container: "open-lark"}).OpenLarkConfigured() {
		t.Error("OpenLarkConfigured reads token / container only")
	}
}
