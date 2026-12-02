package assistant

import (
	"context"
	"testing"

	"github.com/nwverse/persona/server/internal/proto"
)

// The extensions' session slots read a session as the apps get it, never as the node lists it (#21056): the node's
// rows say nothing of an assistant or guest conversation, a space, a folder's Hide or a deletion, and SessionsAsShown
// marks each of them.
func TestSessionsAsShownMarksWhatHides(t *testing.T) {
	ft := newFleetTest(t)
	setSettings(t, ft.s, func(v *Settings) { v.MachineID = "mac" })
	useAgentDirs(ft.s).set(t, "mac", proto.HiddenAgentDir{Pattern: "/work/secret", Enabled: true})
	// as the node lists them: Assistant cleared, no space, no Hide, no deletion, no unified state
	rows := []proto.Session{
		{SessionID: "work", Title: "Fix the build", Cwd: "/work/app", Status: proto.StatusWorking},
		{SessionID: "chat", Title: "Chat", Cwd: "/home/me/.persona/assistant", Status: proto.StatusIdle},
		{SessionID: "guest", Title: "A guest's question", Cwd: "/home/me/.persona/state/guest-meeting/g1", Status: proto.StatusIdle},
		{SessionID: "health", Title: "Health", Cwd: "/home/me/.persona/health", Status: proto.StatusIdle},
		{SessionID: "hidden", Title: "Hidden", Cwd: "/work/secret/app", Status: proto.StatusIdle},
		{SessionID: "old-chat", Title: "Old chat", Cwd: "/home/me/.persona/assistant", Status: proto.StatusIdle},
	}
	ft.d.setSessions("mac", rows)
	if err := ft.s.deleteConversation(context.Background(), "mac", "old-chat"); err != nil {
		t.Fatal(err)
	}
	got := map[string]proto.Session{}
	for _, s := range ft.s.SessionsAsShown(context.Background(), "mac", []string{"work", "chat", "guest", "health", "hidden", "old-chat", "nosuch"}) {
		if s.MachineID != "mac" {
			t.Fatalf("another computer's row: %+v", s)
		}
		got[s.SessionID] = s
	}
	if _, ok := got["nosuch"]; ok || len(got) != len(rows) {
		t.Fatalf("the rows asked for that the node lists: %v", got)
	}
	if w := got["work"]; w.Assistant || w.Space != "" || w.HiddenByDirectory() || w.IsDeleted() || w.State == "" {
		t.Fatalf("an Agent session, with its unified state: %+v", w)
	}
	for _, id := range []string{"chat", "guest", "health"} {
		if !got[id].Assistant {
			t.Errorf("%s: an assistant or guest conversation: %+v", id, got[id])
		}
	}
	if got["health"].Space != "health" {
		t.Errorf("the health space's: %+v", got["health"])
	}
	if hidden := got["hidden"]; !hidden.HiddenByDirectory() {
		t.Errorf("in a folder set to Hide: %+v", got["hidden"])
	}
	if deleted := got["old-chat"]; !deleted.IsDeleted() {
		t.Errorf("deleted: %+v", got["old-chat"])
	}
	for _, none := range [][]string{nil, {}} {
		if rows := ft.s.SessionsAsShown(context.Background(), "mac", none); len(rows) != 0 {
			t.Fatalf("nothing asked: %v", rows)
		}
	}
	if rows := ft.s.SessionsAsShown(context.Background(), "nosuch", []string{"work"}); len(rows) != 0 {
		t.Fatalf("an unknown computer: %v", rows)
	}
}
