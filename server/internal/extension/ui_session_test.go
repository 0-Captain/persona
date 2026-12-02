package extension

import (
	"fmt"
	"strings"
	"testing"

	"github.com/nwverse/persona/sdk/go/wire"
)

// The session slots (#21056): in the slot table with their size, context and UI version, shown before installing, and
// the ui point's version moved with them.
func TestSessionSlots(t *testing.T) {
	if UIVersion != 14 || Points["ui"].Version != UIVersion {
		t.Fatalf("the ui point is version 14: UIVersion %d, point %d", UIVersion, Points["ui"].Version)
	}
	for name, size := range map[string]string{"session_section": SizeFull, "session_badge": SizeCompact} {
		slot, ok := Slot(name)
		if !ok || slot.Size != size || slot.Context != "session" || !slot.Shown || slot.Badge || slot.Since != 14 {
			t.Fatalf("%s: %+v %v", name, slot, ok)
		}
		if !SessionSlot(name) || !strings.Contains(strings.Join(wire.Placements, ","), name) {
			t.Fatalf("%s is a session slot and a schema placement", name)
		}
	}
	for _, name := range []string{"machine_section", "nav_page", "widget", ""} {
		if SessionSlot(name) {
			t.Fatalf("%q is not a session slot", name)
		}
	}

	m := mustParse(t)(with(t, func(m map[string]any) {
		m["contributes"] = map[string]any{"ui": []any{
			map[string]any{"id": "review", "title": "评审", "placement": "session_section"},
			map[string]any{"id": "ci", "title": "CI", "placement": "session_badge"}}}
	}))
	if strings.Join(m.Surfaces(), ",") != "session_section,session_badge" {
		t.Fatalf("shown before installing: %v", m.Surfaces())
	}
	explained := fmt.Sprint(Explain(m))
	if !strings.Contains(explained, "Agent 会话页里的一节（会读到该会话的标题、Agent、文件夹和状态）：评审") ||
		!strings.Contains(explained, "Agent 列表里会话上的短标签（会读到列出的每个会话的标题、Agent、文件夹和状态）：CI") {
		t.Fatal(explained)
	}
	for _, extra := range []map[string]any{{"opens": "review"}, {"icon": "chart"}, {"hosts": []any{"example.com"}}, {"connector": "x"}} {
		item := map[string]any{"id": "ci", "title": "CI", "placement": "session_badge"}
		for k, v := range extra {
			item[k] = v
		}
		if _, err := Parse(with(t, func(m map[string]any) {
			m["contributes"] = map[string]any{"ui": []any{item}}
		})); err == nil {
			t.Fatalf("a session_badge takes no %v", extra)
		}
	}
}

// A session badge is held to what the apps draw: 1 to 24 characters, a known tone, a tooltip of at most 120.
func TestCheckSessionBadge(t *testing.T) {
	ok := SessionBadgeAnswer{MachineID: "m", SessionID: "s", Text: strings.Repeat("字", SessionBadgeTextMost), Tone: "caution",
		Tooltip: strings.Repeat("x", SessionBadgeTooltipMost)}
	if err := CheckSessionBadge(ok); err != nil {
		t.Fatal(err)
	}
	for name, b := range map[string]SessionBadgeAnswer{
		"empty":        {Text: ""},
		"long":         {Text: strings.Repeat("字", SessionBadgeTextMost+1)},
		"long tooltip": {Text: "ok", Tooltip: strings.Repeat("x", SessionBadgeTooltipMost+1)},
		"tone":         {Text: "ok", Tone: "loud"},
	} {
		if CheckSessionBadge(b) == nil {
			t.Fatalf("%s: accepted", name)
		}
	}
}
