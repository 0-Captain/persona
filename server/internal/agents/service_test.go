package agents

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"
	"sync"
	"testing"

	"github.com/nwverse/persona/server/internal/lark"
)

type fakeBridge struct {
	mu       sync.Mutex
	sessions []lark.AgentSession
	sends    []string // clientIds
	sendErr  error
	reads    []string
	listN    int
	avatars  map[string]string
}

func (f *fakeBridge) AgentBridgeStatus(context.Context) (*lark.AgentBridgeState, error) {
	return &lark.AgentBridgeState{Enabled: true}, nil
}
func (f *fakeBridge) AgentBridgeFeed(context.Context) (*lark.AgentFeed, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	feed := &lark.AgentFeed{Enabled: true}
	for k, v := range f.avatars {
		b, _ := json.Marshal(map[string]string{"feedId": k, "avatarUrl": v})
		feed.Items = append(feed.Items, b)
	}
	return feed, nil
}
func (f *fakeBridge) AgentSessions(context.Context) ([]lark.AgentSession, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.listN++
	return append([]lark.AgentSession(nil), f.sessions...), nil
}
func (f *fakeBridge) AgentSessionSearch(context.Context, string) ([]lark.AgentSearchHit, error) {
	return []lark.AgentSearchHit{{SessionKey: "k"}}, nil
}
func (f *fakeBridge) AgentMessages(_ context.Context, key, cursor string, _ int) (*lark.AgentMessagePage, error) {
	return &lark.AgentMessagePage{Session: &lark.AgentSession{SessionKey: key}, NextCursor: cursor + "x"}, nil
}
func (f *fakeBridge) AgentSend(_ context.Context, _, clientID, _ string) (json.RawMessage, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.sends = append(f.sends, clientID)
	return nil, f.sendErr
}
func (f *fakeBridge) AgentDeleteMessage(context.Context, string, string) error { return nil }
func (f *fakeBridge) AgentMarkRead(_ context.Context, key string) error {
	f.reads = append(f.reads, key)
	return nil
}

type memKV struct{ m map[string][]byte }

func (k *memKV) Setting(_ context.Context, key string, out any) (bool, error) {
	b, ok := k.m[key]
	if !ok {
		return false, nil
	}
	return true, json.Unmarshal(b, out)
}
func (k *memKV) PutSetting(_ context.Context, key string, v any) error {
	b, err := json.Marshal(v)
	k.m[key] = b
	return err
}

const key = "agent:grok_bot:a:8f79/"
const id = "olk-bridge:" + key

func newSvc(f *fakeBridge, kv KV) (*Service, *[][]string) {
	var changes [][]string
	var mu sync.Mutex
	s := NewService(kv, func(ids []string) { mu.Lock(); changes = append(changes, ids); mu.Unlock() }, nil, Bridge{API: f})
	return s, &changes
}

func status(err error) int { return HTTPStatus(err) }

func TestSendIdempotentByClientID(t *testing.T) {
	FollowUps = nil
	f := &fakeBridge{sessions: []lark.AgentSession{{SessionKey: key, CanSend: true}}}
	kv := &memKV{m: map[string][]byte{}}
	s, _ := newSvc(f, kv)
	ctx := context.Background()
	cid := NewClientID()
	for i := 0; i < 3; i++ {
		r, err := s.Send(ctx, id, cid, "hi", "app")
		if err != nil {
			t.Fatal(err)
		}
		if r.Duplicate != (i > 0) || r.Entry.Status != OutSent {
			t.Fatalf("send %d: %+v", i, r)
		}
	}
	if len(f.sends) != 1 {
		t.Fatalf("source got %d sends", len(f.sends))
	}
	// the outbox survives a restart (persisted in the settings store)
	s2, _ := newSvc(f, kv)
	if r, err := s2.Send(ctx, id, strings.ToUpper(cid), "hi", "app"); err != nil || !r.Duplicate {
		t.Fatalf("after restart: %+v %v", r, err)
	}
	if len(f.sends) != 1 {
		t.Fatal("resent after restart")
	}
}

func TestSendRetriesFailedWithSameClientID(t *testing.T) {
	FollowUps = nil
	f := &fakeBridge{sessions: []lark.AgentSession{{SessionKey: key, CanSend: true}}, sendErr: errors.New("down")}
	s, _ := newSvc(f, nil)
	ctx := context.Background()
	if _, err := s.Send(ctx, id, "", "hi", "app"); err == nil {
		t.Fatal("no error")
	}
	cid := f.sends[0]
	if e := s.Outbox(ctx, id, 0); len(e) != 1 || e[0].Status != OutFailed {
		t.Fatalf("outbox %+v", e)
	}
	f.sendErr = nil
	r, err := s.Send(ctx, id, cid, "hi", "app")
	if err != nil || r.Duplicate || r.Entry.Attempts != 2 || f.sends[1] != cid {
		t.Fatalf("retry %+v %v %v", r, err, f.sends)
	}
}

func TestSendRefusals(t *testing.T) {
	FollowUps = nil
	f := &fakeBridge{sessions: []lark.AgentSession{{SessionKey: key, CanSend: false}, {SessionKey: "ok", CanSend: true}}}
	s, _ := newSvc(f, nil)
	ctx := context.Background()
	cases := []struct {
		id, cid, text string
		want          int
	}{
		{id, "", "hi", http.StatusConflict}, // canSend=false
		{"olk-bridge:ok", "", strings.Repeat("a", 20001), http.StatusRequestEntityTooLarge},
		{"olk-bridge:ok", "", strings.Repeat("😀", 10001), http.StatusRequestEntityTooLarge}, // 20002 UTF-16 units
		{"olk-bridge:ok", "", "  ", http.StatusBadRequest},
		{"olk-bridge:ok", "nope", "hi", http.StatusBadRequest},
		{"olk-bridge:missing", "", "hi", http.StatusNotFound},
		{"other:ok", "", "hi", http.StatusNotFound},
		{"bad", "", "hi", http.StatusBadRequest},
	}
	for _, c := range cases {
		if _, err := s.Send(ctx, c.id, c.cid, c.text, ""); status(err) != c.want {
			t.Errorf("%s %q: got %v (%d), want %d", c.id, c.text[:min(len(c.text), 5)], err, status(err), c.want)
		}
	}
	if len(f.sends) != 0 {
		t.Fatalf("source called %d times", len(f.sends))
	}
	if _, err := s.Send(ctx, "olk-bridge:ok", "", strings.Repeat("a", 20000), ""); err != nil {
		t.Fatalf("20000 chars refused: %v", err)
	}
	cid := f.sends[0]
	if _, err := s.Send(ctx, id, cid, "hi", ""); status(err) != http.StatusConflict {
		t.Fatalf("clientId reused across sessions: %v", err)
	}
}

func TestUpstreamStatusPassesThrough(t *testing.T) {
	if HTTPStatus(&lark.APIError{Status: 403}) != 403 || HTTPStatus(&lark.APIError{Status: 401}) != 502 || HTTPStatus(errors.New("x")) != 502 {
		t.Fatal("mapping")
	}
}

func TestPollReportsChangedSessionsOnly(t *testing.T) {
	f := &fakeBridge{sessions: []lark.AgentSession{{SessionKey: "a", RankTimeMs: 1}, {SessionKey: "b", RankTimeMs: 1}}}
	s, changes := newSvc(f, nil)
	ctx := context.Background()
	s.PollOnce(ctx)
	if len(*changes) != 0 {
		t.Fatalf("baseline reported %v", *changes)
	}
	f.sessions[1].UnreadCount = 3
	f.sessions = append(f.sessions, lark.AgentSession{SessionKey: "c"})
	s.PollOnce(ctx)
	if len(*changes) != 1 || strings.Join((*changes)[0], ",") != "olk-bridge:b,olk-bridge:c" {
		t.Fatalf("changes %v", *changes)
	}
}

func TestCacheInvalidatedByUpdate(t *testing.T) {
	f := &fakeBridge{sessions: []lark.AgentSession{{SessionKey: key, CanSend: true}}}
	s, changes := newSvc(f, nil)
	ctx := context.Background()
	for i := 0; i < 2; i++ {
		if l, err := s.Sessions(ctx, "", "grok_bot"); err != nil || len(l) != 0 { // provider unset in fake
			t.Fatal(l, err)
		}
	}
	if f.listN != 1 {
		t.Fatalf("listed %d times, want cached", f.listN)
	}
	s.Updated(OLKBridge, []string{key})
	if _, _ = s.Sessions(ctx, "", ""); f.listN != 2 {
		t.Fatalf("not refreshed after update (%d)", f.listN)
	}
	if got := (*changes)[0]; len(got) != 1 || got[0] != id {
		t.Fatalf("change ids %v", got)
	}
	if err := s.MarkRead(ctx, id); err != nil || f.reads[0] != key {
		t.Fatalf("read %v %v", err, f.reads)
	}
	p, err := s.Messages(ctx, id, "c1", 10)
	if err != nil || p.NextCursor != "c1x" || p.Session.ID != id {
		t.Fatalf("page %+v %v", p, err)
	}
}

func TestPrefsPersist(t *testing.T) {
	kv := &memKV{m: map[string][]byte{}}
	s, _ := newSvc(&fakeBridge{}, kv)
	if _, err := s.PutPrefs(context.Background(), Prefs{Pins: []string{"x"}, View: View{Sort: "name"}}); err != nil {
		t.Fatal(err)
	}
	s2, _ := newSvc(&fakeBridge{}, kv)
	p, err := s2.Prefs(context.Background())
	if err != nil || len(p.Pins) != 1 || p.Pins[0] != "x" || p.View.Sort != "name" {
		t.Fatalf("%v %+v", err, p)
	}
}
