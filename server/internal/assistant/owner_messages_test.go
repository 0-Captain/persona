package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/db"
	"github.com/nwverse/persona/server/internal/prompts"
	"github.com/nwverse/persona/server/internal/proto"
)

var ownerT0 = time.Date(2026, 11, 25, 9, 0, 0, 0, time.UTC)

func ownerText(seq int, at time.Time, text string) proto.Item {
	return proto.Item{ID: "u" + string(rune('a'+seq%26)), Seq: seq, TS: at, Role: "user", Kind: proto.KindText, Text: text}
}

func ownerToolUse(seq int, at time.Time, name string, input map[string]any) proto.Item {
	raw, _ := json.Marshal(input)
	return proto.Item{ID: "t" + string(rune('a'+seq%26)), Seq: seq, TS: at, Role: "assistant", Kind: proto.KindToolUse, ToolName: name, ToolInput: raw}
}

// Whether a line is the owner's words is the chat search index's rule; what it leaves out is sorted by why, and what
// it keeps by what proves the sender (#22324).
func TestOwnerLineSources(t *testing.T) {
	relay := prompts.RenderRelay(prompts.Relay{FromID: "c1", FromTitle: "Research", Tool: "conversation_send", Hop: 1, MaxHops: 4, Text: "Which branch?"})
	notice := prompts.MessageSourceText("The task is done.", &proto.MessageSource{Kind: proto.SourceNotice, Title: "Persona"})
	followup := "⏰ Check（你之前安排的跟进）\n\nRead the result." // i18n-ignore: exact legacy generated template
	words := "Make the sign-in button obvious on the first screen."
	withID := ownerText(1, ownerT0, words)
	withID.ClientMsgID = "op-1"
	fromPeer := ownerText(1, ownerT0, words)
	fromPeer.From = "lane-7"
	injected := ownerText(1, ownerT0, "Done.")
	injected.Injected = &proto.Injected{Kind: proto.InjectedTaskNotice, Line: "Done."}
	reply := ownerText(1, ownerT0, words)
	reply.Role = "assistant"

	for _, c := range []struct {
		name    string
		line    ownerLine
		want    string // "" for no row
		wantWhy string
	}{
		{"the app in a Persona conversation", ownerLine{item: withID, persona: true, typedTurn: true}, ownerSourceApp, "Persona conversation"},
		{"nothing proven in an Agent session", ownerLine{item: ownerText(1, ownerT0, words), typedTurn: true}, ownerSourceTyped, "no other sender"},
		{"the send route without the owner's record", ownerLine{item: withID, typedTurn: true}, ownerSourceRoute, "message route"},
		{"a relay a card delivered", ownerLine{item: ownerText(1, ownerT0, relay), typedTurn: true}, ownerSourceRelay, "Research"},
		{"a notice", ownerLine{item: ownerText(1, ownerT0, notice), typedTurn: true}, ownerSourceSystem, "notice"},
		{"a scheduled follow-up", ownerLine{item: ownerText(1, ownerT0, followup), typedTurn: true}, ownerSourceSystem, "followup"},
		{"another Claude session", ownerLine{item: fromPeer, typedTurn: true}, ownerSourceAgent, "lane-7"},
		{"Persona's line for the model", ownerLine{item: injected, typedTurn: true}, ownerSourceSystem, "task_notice"},
		{"not a typed turn", ownerLine{item: ownerText(1, ownerT0, words)}, ownerSourceSystem, "typed turn"},
		{"a command", ownerLine{item: ownerText(1, ownerT0, "/compact"), typedTurn: true}, "", ""},
		{"the assistant's reply", ownerLine{item: reply, typedTurn: true}, "", ""},
	} {
		v := judgeOwnerLine(c.line)
		if c.want == "" {
			if !v.skip {
				t.Errorf("%s: listed as %s (%s)", c.name, v.source, v.why)
			}
			continue
		}
		if v.skip || v.source != c.want || !strings.Contains(v.why, c.wantWhy) {
			t.Errorf("%s: got %q (%s), skip=%v; want %s with %q", c.name, v.source, v.why, v.skip, c.want, c.wantWhy)
		}
	}
}

// An Agent typing into a pane leaves a line the transcript cannot tell from the owner's: its own tool call, in another
// session, made before the line arrived and carrying the same words, is what gives it away. Only calls before it count:
// an Agent often copies the owner's words into a report afterwards.
func TestOwnerSenderIsAnEarlierToolCallElsewhere(t *testing.T) {
	words := "车道 relay：PR #22318 已合并，门槛全过，等部署后再跑一次 reindex 核对计数。"
	at := ownerT0.Add(10 * time.Minute)
	line := ownerLine{item: ownerText(5, at, words), machine: "mbp", session: "lane", typedTurn: true}
	quoted := "herdr agent prompt w1:p2 \"车道 relay：PR #22318 已合并，门槛全过，\n等部署后再跑一次 reindex 核对计数。\""

	for _, c := range []struct {
		name     string
		call     proto.Item
		machine  string
		session  string
		prefix   string
		recorded bool
		want     string
	}{
		{"a herdr prompt a minute before, wrapped by the shell", ownerToolUse(1, at.Add(-time.Minute), "Bash", map[string]any{"command": quoted}), "mbp", "main", "", false, ownerSourceAgent},
		{"the same call after the line (a report)", ownerToolUse(1, at.Add(time.Minute), "Bash", map[string]any{"command": quoted}), "mbp", "main", "", false, ownerSourceTyped},
		{"the session's own call", ownerToolUse(1, at.Add(-time.Minute), "Bash", map[string]any{"command": quoted}), "mbp", "lane", "", false, ownerSourceTyped},
		{"a call before the lookback", ownerToolUse(1, at.Add(-ownerLookback-time.Minute), "Bash", map[string]any{"command": quoted}), "mbp", "main", "", false, ownerSourceTyped},
		{"agent_send from the assistant", ownerToolUse(1, at.Add(-3*time.Second), "mcp__persona__agent_send", map[string]any{"session_id": "lane", "text": words}), "hub", "persona", "", false, ownerSourceAgent},
		{"an unrelated call", ownerToolUse(1, at.Add(-time.Minute), "Bash", map[string]any{"command": "git status"}), "mbp", "main", "", false, ownerSourceTyped},
		{"the caller's Agent prefix", ownerToolUse(1, at.Add(-time.Minute), "Bash", map[string]any{"command": "ls"}), "mbp", "main", `车道 \S+：`, false, ownerSourceAgent},
		{"the owner's app record wins", ownerToolUse(1, at.Add(-time.Minute), "Bash", map[string]any{"command": quoted}), "mbp", "main", "", true, ownerSourceApp},
	} {
		var e ownerEvidence
		e.add(c.call, c.machine, c.session, c.machine+" / "+c.session)
		e.sort()
		prefix, err := ownerAgentPrefix(c.prefix)
		if err != nil {
			t.Fatal(err)
		}
		v := judgeOwnerSender(judgeOwnerLine(line), line, c.recorded, &e, ownerDiskVerdict{searched: true}, prefix)
		if v.source != c.want {
			t.Errorf("%s: got %s (%s), want %s", c.name, v.source, v.why, c.want)
		}
	}
}

// A line shorter than a window is matched whole and only within seconds of the call; a very short one never is.
func TestOwnerShortLines(t *testing.T) {
	at := ownerT0
	for _, c := range []struct {
		name, words string
		ago         time.Duration
		want        string
	}{
		{"short, just sent", "合并吧，谢谢", 20 * time.Second, ownerSourceAgent},
		{"short, long before", "合并吧，谢谢", 10 * time.Minute, ownerSourceTyped},
		{"too short to tell", "好的", 5 * time.Second, ownerSourceTyped},
	} {
		line := ownerLine{item: ownerText(2, at, c.words), machine: "mbp", session: "lane", typedTurn: true}
		var e ownerEvidence
		e.add(ownerToolUse(1, at.Add(-c.ago), "Bash", map[string]any{"command": "herdr pane run p1 '" + c.words + "'"}), "mbp", "main", "main")
		e.sort()
		if v := judgeOwnerSender(judgeOwnerLine(line), line, false, &e, ownerDiskVerdict{searched: true}, nil); v.source != c.want {
			t.Errorf("%s: got %s, want %s", c.name, v.source, c.want)
		}
	}
}

// Each owner-input record proves one line: a message sent twice from the app and once typed is two app rows and one
// typed, whichever order they come in.
func TestOwnerRecordsProveOneLineEach(t *testing.T) {
	words := "Ship it after the review."
	events := []db.WorkEvent{
		{At: ownerT0.Add(-time.Second), MachineID: "mbp", SessionID: "a", Kind: ownerAgentInputEvent, Detail: map[string]any{"text": words}},
		{At: ownerT0.Add(time.Minute), MachineID: "mbp", SessionID: "a", Kind: ownerAgentInputEvent, Detail: map[string]any{"text": words}},
		{At: ownerT0, MachineID: "mbp", SessionID: "a", Kind: "triaged", Detail: map[string]any{"line": words}},
	}
	records := ownerRecordsOf(events, func(m string) string { return m })
	target := &ownerTarget{machine: "mbp", machineName: "MBP", session: "a", title: "web"}
	sc := &ownerScan{disk: ownerDisk{searched: map[string]bool{"mbp": true}}}
	for i, d := range []time.Duration{0, time.Minute, 2 * time.Minute} {
		sc.lines = append(sc.lines, ownerScanned{target: target, line: ownerLine{item: ownerText(i+1, ownerT0.Add(d), words), machine: "mbp", session: "a", typedTurn: true}})
	}
	rows := ownerRowsOf(sc, records, nil, time.UTC)
	var got []string
	for _, r := range rows {
		got = append(got, r.Source)
	}
	if strings.Join(got, ",") != "owner_app,owner_app,owner_typed" {
		t.Fatalf("sources %v", got)
	}
}

// resume and fork leave one message in two transcripts: one row per machine, second and words, the better-proven kept.
func TestOwnerRowsDropResumeCopies(t *testing.T) {
	words := "Use the staging database for this."
	old := &ownerTarget{machine: "mbp", machineName: "MBP", session: "before-resume", title: "api"}
	resumed := &ownerTarget{machine: "mbp", machineName: "MBP", session: "after-resume", title: "api"}
	other := &ownerTarget{machine: "studio", machineName: "Studio", session: "x", title: "api"}
	withID := ownerText(9, ownerT0.Add(300*time.Millisecond), words)
	withID.ClientMsgID = "op-9"
	sc := &ownerScan{disk: ownerDisk{searched: map[string]bool{"mbp": true, "studio": true}}, lines: []ownerScanned{
		{target: old, line: ownerLine{item: ownerText(3, ownerT0, words), machine: "mbp", session: old.session, typedTurn: true}},
		{target: resumed, line: ownerLine{item: withID, machine: "mbp", session: resumed.session, typedTurn: true}},
		{target: other, line: ownerLine{item: ownerText(4, ownerT0, words), machine: "studio", session: "x", typedTurn: true}},
	}}
	rows := ownerRowsOf(sc, nil, nil, time.UTC)
	if len(rows) != 2 {
		t.Fatalf("rows %+v", rows)
	}
	if rows[0].Session != "after-resume" || rows[0].Source != ownerSourceRoute || rows[1].Machine != "Studio" {
		t.Fatalf("kept %+v", rows)
	}
}

// senderCarriesAny: one of windows is a run of words without whitespace.
func senderCarriesAny(words string, windows []string) bool {
	for _, w := range windows {
		if strings.Contains(ownerSquash(words), w) {
			return true
		}
	}
	return false
}

// ownerPages is a fake node: each session's items, served newest page first as session.items counted back from the end.
type ownerPages struct {
	items  map[string][]proto.Item
	fail   map[string]bool
	calls  atomic.Int64
	before []int
}

func (p *ownerPages) read(_ context.Context, machine, session string, before int) (ownerPage, error) {
	p.calls.Add(1)
	if p.fail[machine] {
		return ownerPage{}, errors.New("offline")
	}
	all := p.items[machine+"/"+session]
	end := len(all)
	if before > 0 {
		end = 0
		for end < len(all) && all[end].Seq < before {
			end++
		}
	}
	start := max(0, end-2) // two items a page, to make it page
	return ownerPage{Items: all[start:end], HasMore: start > 0}, nil
}

// A session is read back from its latest page until a page reaches the lookback before the window: lines in the
// window, tool calls from the lookback on, nothing after until; a machine whose every read fails is unread, not empty.
func TestOwnerScanReadsBackToTheWindow(t *testing.T) {
	from, until := ownerT0, ownerT0.Add(24*time.Hour)
	pages := &ownerPages{items: map[string][]proto.Item{
		"mbp/a": {
			ownerText(1, from.Add(-2*time.Hour), "Before the window, never read."),
			ownerText(2, from.Add(-time.Hour), "Before the window too."),
			ownerToolUse(3, from.Add(-10*time.Minute), "Bash", map[string]any{"command": "echo in the lookback"}),
			ownerText(4, from.Add(time.Hour), "Inside the window."),
			ownerText(5, from.Add(2*time.Hour), "Also inside."),
			ownerText(6, until.Add(time.Hour), "After the window."),
		},
	}, fail: map[string]bool{"studio": true}}
	targets := []ownerTarget{
		{machine: "mbp", machineName: "MBP", session: "a", title: "web"},
		{machine: "studio", machineName: "Studio", session: "b", title: "api"},
		{machine: "laptop", machineName: "Laptop", session: "c", title: "docs"},
	}
	sc := ownerScanTargets(context.Background(), targets, from, until, pages.read, map[string]string{"laptop": "Laptop"})
	var texts []string
	for _, l := range sc.lines {
		texts = append(texts, l.line.item.Text)
	}
	if strings.Join(texts, "|") != "Inside the window.|Also inside." && strings.Join(texts, "|") != "Also inside.|Inside the window." {
		t.Fatalf("lines %q", texts)
	}
	if len(sc.evidence.calls) != 1 || !strings.Contains(sc.evidence.calls[0].words, "inthelookback") {
		t.Fatalf("calls %+v", sc.evidence.calls)
	}
	if strings.Join(sc.unread, "|") != "Laptop: offline|Studio: every read failed" {
		t.Fatalf("unread %q", sc.unread)
	}
	if len(sc.incomplete) != 1 || !strings.Contains(sc.incomplete[0], "Studio / api") {
		t.Fatalf("incomplete %q", sc.incomplete)
	}
	// mbp: pages (5,6], (3,4], (1,2]; the last reaches before the lookback and ends the read. studio: one failed read.
	if n := pages.calls.Load(); n != 4 {
		t.Fatalf("%d reads", n)
	}
}

// A window is fixed: both ends are required and absolute, and a date is midnight where the owner lives.
func TestOwnerTime(t *testing.T) {
	shanghai := time.FixedZone("CST", 8*3600)
	got, err := ownerTime("2026-11-20", shanghai)
	if err != nil || !got.Equal(time.Date(2026, 11, 19, 16, 0, 0, 0, time.UTC)) {
		t.Fatalf("date: %v %v", got, err)
	}
	got, err = ownerTime("2026-11-20T08:30:00Z", shanghai)
	if err != nil || !got.Equal(time.Date(2026, 11, 20, 8, 30, 0, 0, time.UTC)) {
		t.Fatalf("RFC 3339: %v %v", got, err)
	}
	for _, bad := range []string{"", "7d", "last week", "2026-11"} {
		if _, err := ownerTime(bad, shanghai); err == nil {
			t.Errorf("%q was read as a time", bad)
		}
	}
}

// The tool end to end over a fake fleet: every machine's Agent sessions changed since the window began are read, the
// health space's, subagents and quiet sessions are not, an offline computer is listed as unread, and the counts cover
// every source while the rows are filtered and paged.
func TestOwnerMessagesTool(t *testing.T) {
	ft := newFleetTestNoStore(t)
	ft.d.add("studio", "Studio").away = true
	old := ft.d.add("old", "Old box")
	from := time.Date(2026, 11, 20, 0, 0, 0, 0, time.UTC)
	in := from.Add(36 * time.Hour)
	ft.d.setSessions("mac", []proto.Session{
		{SessionID: "web", Title: "Web", Cwd: "/home/u/code/web", UpdatedAt: in, PaneID: "w1:p2"},
		{SessionID: "lane", Title: "Lane", Cwd: "/home/u/code/lane", UpdatedAt: in},
		{SessionID: "health", Title: "Health", Cwd: "/home/u/code/x", Space: SpaceHealth, UpdatedAt: in},
		{SessionID: "sub", Title: "Sub", Cwd: "/home/u/code/web", IsSubagent: true, UpdatedAt: in},
		{SessionID: "quiet", Title: "Quiet", Cwd: "/home/u/code/old", UpdatedAt: from.Add(-48 * time.Hour)},
	})
	ft.d.setSessions("studio", []proto.Session{{SessionID: "api", Title: "API", Cwd: "/home/u/api", UpdatedAt: in}})
	ft.d.setSessions("old", []proto.Session{{SessionID: "box", Title: "Box", Cwd: "/home/u/box", UpdatedAt: in}})
	words := "Check the login redirect on the staging server first."
	fromGoneLane := "Then run the web build and send me the screenshots."
	pages := &ownerPages{items: map[string][]proto.Item{
		"mac/web": {
			ownerText(1, in, "Rename the settings tab to Preferences everywhere."),
			ownerText(2, in.Add(time.Minute), fromGoneLane),
			ownerText(3, in.Add(2*time.Minute), words),
		},
		"mac/lane": {ownerToolUse(1, in.Add(2*time.Minute-10*time.Second), "Bash", map[string]any{"command": "herdr agent prompt w1:p3 '" + words + "'"})},
		"old/box":  {ownerText(1, in, "Please double-check the cron schedule on this box.")},
	}}
	var asked []string
	ft.s.ownerMsgs.read = func(ctx context.Context, machine, session string, before int) (ownerPage, error) {
		asked = append(asked, machine+"/"+session)
		return pages.read(ctx, machine, session, before)
	}
	// The Mac's node finds the lane that sent one line on its disk; the old box's node does not know the method.
	var diskAsked []proto.SenderQuery
	ft.d.machines["mac"].call = func(method string, params json.RawMessage) (any, error) {
		if method != proto.MethodSessionsSenders {
			return map[string]any{}, nil
		}
		var req proto.SendersRequest
		if err := json.Unmarshal(params, &req); err != nil || !req.Valid() {
			t.Fatalf("sessions.senders request %s", params)
		}
		diskAsked = append(diskAsked, req.Lines...)
		res := proto.SendersResult{Senders: []proto.SenderMatch{}, Stats: proto.SendersStats{Complete: true}}
		for _, l := range req.Lines {
			if senderCarriesAny(fromGoneLane, l.Windows) {
				res.Senders = append(res.Senders, proto.SenderMatch{ID: l.ID, Session: "gone-lane", Tool: "Bash", Pane: "w1:p2", DelayMS: 2000})
			}
		}
		return res, nil
	}
	old.call = func(method string, _ json.RawMessage) (any, error) {
		return nil, errors.New("unknown method " + method)
	}
	call := func(args map[string]any) ownerResult {
		t.Helper()
		raw, _ := json.Marshal(args)
		out, err := ft.s.toolOwnerMessages(context.Background(), "mac", "main", raw)
		if err != nil {
			t.Fatal(err)
		}
		var res ownerResult
		if err := json.Unmarshal([]byte(out), &res); err != nil {
			t.Fatal(err)
		}
		return res
	}
	res := call(map[string]any{"since": "2026-11-20T00:00:00Z", "until": "2026-12-04T00:00:00Z", "sources": []string{ownerSourceAgent}, "limit": 1})
	if res.Counts[ownerSourceTyped] != 1 || res.Counts[ownerSourceAgent] != 2 || res.Counts[ownerSourceUnverified] != 1 || res.Total != 2 {
		t.Fatalf("counts %v total %d", res.Counts, res.Total)
	}
	if len(res.Messages) != 1 || res.Messages[0].Machine != "Mac" || res.Messages[0].Title != "Web" || res.NextCursor != "1" {
		t.Fatalf("first page %+v next %q", res.Messages, res.NextCursor)
	}
	if strings.Join(res.Unread, "|") != "Studio: offline" {
		t.Fatalf("unread %q", res.Unread)
	}
	for _, s := range asked {
		if s != "mac/web" && s != "mac/lane" && s != "old/box" {
			t.Fatalf("read %s", s)
		}
	}
	// Only the lines nothing read proves went to the disk, with the receiving session's pane.
	if len(diskAsked) != 2 || diskAsked[0].Session != "web" || diskAsked[0].Pane != "w1:p2" || diskAsked[0].Lookback != 1800 {
		t.Fatalf("asked the disk about %+v", diskAsked)
	}
	reads := len(asked)
	next := call(map[string]any{"since": "2026-11-20T00:00:00Z", "until": "2026-12-04T00:00:00Z", "sources": []string{ownerSourceAgent}, "limit": 1, "cursor": res.NextCursor})
	if len(next.Messages) != 1 || next.Messages[0].Text == res.Messages[0].Text || next.NextCursor != "" {
		t.Fatalf("second page %+v next %q", next.Messages, next.NextCursor)
	}
	if len(asked) != reads {
		t.Fatalf("the second page read the fleet again (%d reads, then %d)", reads, len(asked))
	}
	byText := map[string]ownerRow{}
	for _, r := range call(map[string]any{"since": "2026-11-20T00:00:00Z", "until": "2026-12-04T00:00:00Z"}).Messages {
		byText[r.Text] = r
	}
	if r := byText[fromGoneLane]; r.Source != ownerSourceAgent || !strings.Contains(r.Why, "no longer listed") || !strings.Contains(r.Why, "w1:p2") {
		t.Errorf("the gone lane's line: %+v", r)
	}
	if r := byText["Please double-check the cron schedule on this box."]; r.Source != ownerSourceUnverified || !strings.Contains(r.Why, "older") {
		t.Errorf("the old box's line: %+v", r)
	}

	for _, bad := range []map[string]any{
		{"since": "2026-11-20"},
		{"since": "2026-11-20", "until": "2026-12-25"},
		{"since": "2026-11-20", "until": "2026-11-21", "sources": []string{"phone"}},
		{"since": "2026-11-20", "until": "2026-11-21", "machine": "nowhere"},
		{"since": "2026-11-20", "until": "2026-11-21", "agent_prefix": "("},
	} {
		raw, _ := json.Marshal(bad)
		if _, err := ft.s.toolOwnerMessages(context.Background(), "mac", "main", raw); err == nil {
			t.Errorf("%v was accepted", bad)
		}
	}
}
