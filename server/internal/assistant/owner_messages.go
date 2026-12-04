package assistant

import (
	"cmp"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"path"
	"regexp"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/nwverse/persona/server/internal/db"
	"github.com/nwverse/persona/server/internal/proto"
	"github.com/nwverse/persona/server/internal/transcript"
)

// owner_messages (#22324): the owner's own messages over a fixed window, from the Persona conversations and every
// reachable computer's Agent sessions, each with its source and why that is known (owner_messages_source.go). It
// reads what the apps read, each node's session list and its session.items pages from the newest back to the window's
// start, so nothing ssh-es anywhere and no node needs a new method. A computer that cannot be read is listed as unread,
// never counted as zero; a read that runs out of its budget names the sessions it did not finish. Health stays out, as
// it stays out of the weekly review: the health space's conversations and every session working in it.

const ownerMessagesTool = "owner_messages"

const (
	ownerMaxSpan      = 31 * 24 * time.Hour
	ownerPageSize     = 500
	ownerPageBudget   = 4000 // pages one read takes at most, across every session
	ownerReadTimeout  = 4 * time.Minute
	ownerCallTimeout  = 30 * time.Second
	ownerReaders      = 4 // sessions read at once
	ownerCacheTTL     = 10 * time.Minute
	ownerCacheMax     = 4
	ownerDefaultLimit = 50
	ownerMaxLimit     = 200
	ownerRecordSlack  = time.Minute // a record is kept when the hub took the send, just before its line was written
)

type ownerMessagesArgs struct {
	Since       string   `json:"since"`
	Until       string   `json:"until"`
	Machine     string   `json:"machine"`
	Sources     []string `json:"sources"`
	AgentPrefix string   `json:"agent_prefix"`
	Limit       int      `json:"limit"`
	Cursor      string   `json:"cursor"`
}

// ownerRow is one message as owner_messages lists it.
type ownerRow struct {
	At      string `json:"at"`
	Machine string `json:"machine"`
	Session string `json:"session"`
	Title   string `json:"title,omitempty"`
	Link    string `json:"link,omitempty"`
	Source  string `json:"source"`
	Why     string `json:"why"`
	Text    string `json:"text"`
	at      time.Time
}

type ownerResult struct {
	Since      string         `json:"since"`
	Until      string         `json:"until"`
	Counts     map[string]int `json:"counts"`
	Total      int            `json:"total"`
	Unread     []string       `json:"unread,omitempty"`
	Incomplete []string       `json:"incomplete,omitempty"`
	Messages   []ownerRow     `json:"messages"`
	NextCursor string         `json:"next_cursor,omitempty"`
}

// ownerTarget is one conversation or session to read.
type ownerTarget struct {
	machine, machineName, session string
	title, link                   string
	pane                          string // the pane it runs in now, when its node says
	persona                       bool
}

// ownerPage is a session.items page counted back from the end.
type ownerPage struct {
	Items   []proto.Item `json:"items"`
	HasMore bool         `json:"has_more"`
}

// ownerReader reads the page of a session's items before seq before (0: the latest).
type ownerReader func(ctx context.Context, machine, session string, before int) (ownerPage, error)

// ownerScanned is a user line read, with the target it is in.
type ownerScanned struct {
	line   ownerLine
	target *ownerTarget
}

// ownerScan is what one read of a window found, kept a while so the next page of rows does not read it all again.
type ownerScan struct {
	lines      []ownerScanned
	evidence   ownerEvidence
	disk       ownerDisk
	unread     []string
	incomplete []string
	at         time.Time
}

type ownerScanKey struct {
	from, until time.Time
	machine     string
}

// ownerMessagesBook keeps the last few scans; read is the page reader for tests (nil: the node's).
type ownerMessagesBook struct {
	mu    sync.Mutex
	scans map[ownerScanKey]*ownerScan
	read  ownerReader
}

// toolOwnerMessages answers owner_messages.
func (s *Service) toolOwnerMessages(ctx context.Context, machine, session string, raw json.RawMessage) (string, error) {
	_, guest, err := s.guestOf(ctx, machine, session)
	if err != nil || guest || isOutwardReader(ctx) {
		return "", errors.New("owner_messages is only available in the owner's own assistant conversations")
	}
	var a ownerMessagesArgs
	if err := strictParams(ownerMessagesTool, raw, &a); err != nil {
		return "", err
	}
	loc := s.location(ctx)
	from, err := ownerTime(a.Since, loc)
	if err != nil {
		return "", fmt.Errorf("since: %w", err)
	}
	until, err := ownerTime(a.Until, loc)
	if err != nil {
		return "", fmt.Errorf("until: %w", err)
	}
	if !until.After(from) || until.Sub(from) > ownerMaxSpan {
		return "", errors.New("the window runs from since to until, at most 31 days")
	}
	for _, src := range a.Sources {
		if !slices.Contains(ownerSources, src) {
			return "", fmt.Errorf("sources: %q is not one of %s", src, strings.Join(ownerSources, ", "))
		}
	}
	prefix, err := ownerAgentPrefix(a.AgentPrefix)
	if err != nil {
		return "", fmt.Errorf("agent_prefix: %w", err)
	}
	limit := a.Limit
	if limit <= 0 {
		limit = ownerDefaultLimit
	}
	limit = min(limit, ownerMaxLimit)
	offset := 0
	if a.Cursor != "" {
		if offset, err = strconv.Atoi(a.Cursor); err != nil || offset < 0 {
			return "", errors.New("cursor: pass next_cursor as it came, with the same arguments")
		}
	}
	targets, machineID, err := s.ownerTargets(ctx, a.Machine, from)
	if err != nil {
		return "", err
	}
	scan := s.ownerScanCached(ctx, ownerScanKey{from: from, until: until, machine: machineID}, targets)
	rows := ownerRowsOf(scan, s.ownerRecords(ctx, from), prefix, loc)
	res := ownerResult{Since: from.In(loc).Format(time.RFC3339), Until: until.In(loc).Format(time.RFC3339),
		Counts: map[string]int{}, Unread: scan.unread, Incomplete: scan.incomplete, Messages: []ownerRow{}}
	var kept []ownerRow
	for _, r := range rows {
		res.Counts[r.Source]++
		if len(a.Sources) == 0 || slices.Contains(a.Sources, r.Source) {
			kept = append(kept, r)
		}
	}
	res.Total = len(kept)
	if offset < len(kept) {
		end := min(offset+limit, len(kept))
		res.Messages = kept[offset:end]
		if end < len(kept) {
			res.NextCursor = strconv.Itoa(end)
		}
	}
	out, err := json.Marshal(res)
	return string(out), err
}

// ownerTime reads a window's end: a date (midnight where the owner lives), a date and time there, or an RFC 3339 time.
func ownerTime(s string, loc *time.Location) (time.Time, error) {
	s = strings.TrimSpace(s)
	if s == "" {
		return time.Time{}, errors.New("required: a fixed date or time, never a relative one")
	}
	if t, err := time.Parse(time.RFC3339, s); err == nil {
		return t, nil
	}
	for _, layout := range []string{"2006-01-02", "2006-01-02T15:04", "2006-01-02 15:04", "2006-01-02T15:04:05"} {
		if t, err := time.ParseInLocation(layout, s, loc); err == nil {
			return t, nil
		}
	}
	return time.Time{}, fmt.Errorf("%q is not a date (2026-11-20), a local time (2026-11-20T08:00) or an RFC 3339 time", s)
}

// ownerTargets are the Persona conversations and the Agent sessions to read, of every machine or of the one named
// (by id or name; its canonical id comes back), leaving out what has not changed since the window began.
func (s *Service) ownerTargets(ctx context.Context, machine string, from time.Time) ([]ownerTarget, string, error) {
	if s.devs == nil {
		return nil, "", ErrNoDevice
	}
	want := ""
	if machine = strings.TrimSpace(machine); machine != "" {
		for _, d := range s.devs.List() {
			if d.ID == machine || strings.EqualFold(d.Name, machine) || d.ID == s.devs.Canonical(machine) {
				want = d.ID
				break
			}
		}
		if want == "" {
			return nil, "", fmt.Errorf("no machine %q (machines_list has them)", machine)
		}
	}
	since := from.Add(-ownerLookback) // a sender's call may come before the window
	changed := func(c *proto.Session) bool { return c.UpdatedAt.IsZero() || !c.UpdatedAt.Before(since) }
	web := s.webBase(ctx)
	var out []ownerTarget
	seen := map[[2]string]bool{}
	list, main := s.conversations(ctx, true, "")
	for i := range list {
		c := &list[i]
		mid := s.canonical(c.MachineID)
		if (want != "" && mid != want) || !changed(c) || runSpace(*c) == SpaceHealth || seen[[2]string{mid, c.SessionID}] {
			continue
		}
		seen[[2]string{mid, c.SessionID}] = true
		out = append(out, ownerTarget{machine: mid, machineName: s.machineName(mid), session: c.SessionID,
			title: conversationName(*c, main), link: sessionLink(web, mid, c.SessionID, true), persona: true})
	}
	for _, d := range s.devs.List() {
		if want != "" && d.ID != want {
			continue
		}
		m := fleetMachine{ID: d.ID, Name: d.Name, Home: d.Home, HomeReal: d.HomeReal, DataDir: d.DataDir, manager: s.id}
		rows, _ := s.nodeSessionsWhere(d.ID, func(c *proto.Session) bool {
			return !c.Assistant && !c.IsSubagent && !c.LogicalPlaceholder && !c.IsDeleted() && changed(c) &&
				runSpace(*c) != SpaceHealth && !m.isAssistant(*c)
		})
		for _, c := range rows {
			if seen[[2]string{d.ID, c.SessionID}] {
				continue
			}
			seen[[2]string{d.ID, c.SessionID}] = true
			title := ownTitle(c)
			if title == "" {
				title = path.Base(c.Cwd)
			}
			out = append(out, ownerTarget{machine: d.ID, machineName: s.machineName(d.ID), session: c.SessionID,
				title: title, link: sessionLink(web, d.ID, c.SessionID, false), pane: c.PaneID})
		}
	}
	return out, want, nil
}

// ownerScanCached is the scan of key, read again when it is older than ownerCacheTTL: the pages of one answer come
// from one read, and a window still open shows what came since only after that.
func (s *Service) ownerScanCached(ctx context.Context, key ownerScanKey, targets []ownerTarget) *ownerScan {
	b := &s.ownerMsgs
	b.mu.Lock()
	if sc, ok := b.scans[key]; ok && time.Since(sc.at) < ownerCacheTTL {
		b.mu.Unlock()
		return sc
	}
	read := b.read
	b.mu.Unlock()
	if read == nil {
		read = s.ownerReadPage
	}
	unread := s.ownerUnread(key.machine)
	sc := ownerScanTargets(ctx, targets, key.from, key.until, read, unread)
	s.ownerDiskSenders(ctx, sc) // owner_messages_disk.go
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.scans == nil {
		b.scans = map[ownerScanKey]*ownerScan{}
	}
	for len(b.scans) >= ownerCacheMax { // the oldest goes when the book is full
		var oldest ownerScanKey
		var at time.Time
		for k, old := range b.scans {
			if at.IsZero() || old.at.Before(at) {
				oldest, at = k, old.at
			}
		}
		delete(b.scans, oldest)
	}
	b.scans[key] = sc
	return sc
}

// ownerUnread are the machines (all, or the one) whose node cannot be reached: their sessions are not read.
func (s *Service) ownerUnread(machine string) map[string]string {
	out := map[string]string{}
	for _, d := range s.devs.List() {
		if (machine == "" || d.ID == machine) && !d.Reachable {
			out[d.ID] = cmp.Or(d.Name, d.ID)
		}
	}
	return out
}

// ownerReadPage reads one page from the node.
func (s *Service) ownerReadPage(ctx context.Context, machine, session string, before int) (ownerPage, error) {
	params := map[string]any{"session_id": session, "limit": ownerPageSize, "lazy_images": true}
	if before > 0 {
		params["before_seq"] = before
	}
	ctx, cancel := context.WithTimeout(ctx, ownerCallTimeout)
	defer cancel()
	var p ownerPage
	err := s.call(ctx, machine, DeviceSessionItems, params, &p)
	return p, err
}

// ownerScanTargets reads every target's lines in [from, until) and tool calls from ownerLookback before it, a few
// sessions at once, within ownerPageBudget pages and ownerReadTimeout; the targets of an unread machine are skipped.
func ownerScanTargets(ctx context.Context, targets []ownerTarget, from, until time.Time, read ownerReader, unread map[string]string) *ownerScan {
	ctx, cancel := context.WithTimeout(ctx, ownerReadTimeout)
	defer cancel()
	sc := &ownerScan{at: time.Now()}
	for _, name := range unread {
		sc.unread = append(sc.unread, name+": offline")
	}
	var mu sync.Mutex
	var budget atomic.Int64
	budget.Store(ownerPageBudget)
	failed := map[string]int{}
	tried := map[string]int{}
	work := make(chan *ownerTarget)
	var wg sync.WaitGroup
	for range ownerReaders {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for t := range work {
				lines, ev, done, err := ownerReadTarget(ctx, t, from, until, read, &budget)
				mu.Lock()
				sc.lines = append(sc.lines, lines...)
				sc.evidence.calls = append(sc.evidence.calls, ev...)
				tried[t.machine]++
				switch {
				case err != nil:
					failed[t.machine]++
					sc.incomplete = append(sc.incomplete, t.machineName+" / "+t.title+" ("+t.session+"): "+err.Error())
				case !done:
					sc.incomplete = append(sc.incomplete, t.machineName+" / "+t.title+" ("+t.session+"): not read back to the window's start (read budget)")
				}
				mu.Unlock()
			}
		}()
	}
	for i := range targets {
		if _, off := unread[targets[i].machine]; off {
			continue
		}
		work <- &targets[i]
	}
	close(work)
	wg.Wait()
	// A machine none of whose sessions could be read is unread, not a machine with nothing to say.
	for m, n := range failed {
		if n == tried[m] {
			name := m
			for i := range targets {
				if targets[i].machine == m {
					name = targets[i].machineName
					break
				}
			}
			sc.unread = append(sc.unread, name+": every read failed")
		}
	}
	sort.Strings(sc.unread)
	sort.Strings(sc.incomplete)
	sc.evidence.sort()
	return sc
}

// ownerReadTarget reads one target back from its latest page until a page reaches before the lookback: its user
// lines in the window, and its tool calls from the lookback before it. done: it read back that far.
func ownerReadTarget(ctx context.Context, t *ownerTarget, from, until time.Time, read ownerReader, budget *atomic.Int64) (lines []ownerScanned, calls []ownerCall, done bool, err error) {
	start := from.Add(-ownerLookback)
	who := t.machineName + " / " + t.title
	var ev ownerEvidence
	before := 0
	for {
		if ctx.Err() != nil || budget.Add(-1) < 0 {
			return lines, ev.calls, false, nil
		}
		page, err := read(ctx, t.machine, t.session, before)
		if err != nil {
			if ctx.Err() != nil {
				return lines, ev.calls, false, nil
			}
			return lines, ev.calls, false, err
		}
		typed := map[int]bool{}
		for _, pos := range transcript.UserInputPositions(page.Items) {
			typed[pos.Seq] = true
		}
		first, reached := 0, false
		for _, it := range page.Items {
			if first == 0 || it.Seq < first {
				first = it.Seq
			}
			if it.TS.IsZero() {
				continue
			}
			if it.TS.Before(start) {
				reached = true
				continue
			}
			if !it.TS.Before(until) {
				continue
			}
			if it.Kind == proto.KindToolUse {
				ev.add(it, t.machine, t.session, who)
				continue
			}
			if it.Role == "user" && !it.TS.Before(from) {
				lines = append(lines, ownerScanned{target: t, line: ownerLine{item: it, machine: t.machine, session: t.session,
					pane: t.pane, persona: t.persona, typedTurn: typed[it.Seq]}})
			}
		}
		if reached || !page.HasMore || len(page.Items) == 0 || first <= 1 || (before > 0 && first >= before) {
			return lines, ev.calls, true, nil
		}
		before = first
	}
}

// ownerRecord is one owner-input record: the owner's app sent these words to this session (owner_agent_words.go).
type ownerRecord struct {
	at    time.Time
	words string // ownerSquash of the words, at most ownerWindowRunes runes
	used  bool
}

// ownerRecords are the owner-input records from the lookback before from, by machine and session; none without a
// database.
func (s *Service) ownerRecords(ctx context.Context, from time.Time) ownerRecordBook {
	st := s.workDB()
	if st == nil {
		return nil
	}
	events, err := st.WorkEvents(ctx, from.Add(-ownerLookback))
	if err != nil {
		s.logf("assistant: owner_messages: read the owner-input records: %v", err)
		return nil
	}
	return ownerRecordsOf(events, s.canonical)
}

// ownerRecordBook is the owner-input records by canonical machine and session.
type ownerRecordBook map[[2]string][]*ownerRecord

// ownerRecordsOf keeps the owner-input records among events, by canonical machine and session.
func ownerRecordsOf(events []db.WorkEvent, canonical func(string) string) ownerRecordBook {
	out := ownerRecordBook{}
	for _, e := range events {
		if e.Kind != ownerAgentInputEvent {
			continue
		}
		if words := ownerRecordWords(ownerAgentInputText(e.Detail)); words != "" {
			k := [2]string{canonical(e.MachineID), e.SessionID}
			out[k] = append(out[k], &ownerRecord{at: e.At, words: words})
		}
	}
	return out
}

// ownerRecordWords is what a record and a line are compared by: their first ownerWindowRunes runes, whitespace out.
func ownerRecordWords(s string) string {
	r := []rune(ownerSquash(strings.TrimSuffix(strings.TrimSpace(s), "…")))
	return string(r[:min(len(r), ownerWindowRunes)])
}

// ownerRecorded says whether one of the records unused yet is of these words, kept in the lookback before at (or
// just after it), and uses it.
func ownerRecorded(records []*ownerRecord, words string, at time.Time) bool {
	w := ownerRecordWords(words)
	if w == "" {
		return false
	}
	for _, r := range records {
		if r.used || r.words != w || r.at.Before(at.Add(-ownerLookback)) || r.at.After(at.Add(ownerRecordSlack)) {
			continue
		}
		r.used = true
		return true
	}
	return false
}

// ownerRowsOf judges every line of a scan (owner_messages_source.go), drops the copies resume and fork leave (one row
// per machine, second and words, the best-proven kept) and sorts them by time. Each record proves one line at most.
func ownerRowsOf(sc *ownerScan, records ownerRecordBook, prefix *regexp.Regexp, loc *time.Location) []ownerRow {
	lines := slices.Clone(sc.lines)
	sort.SliceStable(lines, func(i, j int) bool { return lines[i].line.item.TS.Before(lines[j].line.item.TS) })
	type kept struct {
		row  ownerRow
		rank int
	}
	byKey := map[string]int{}
	var out []kept
	for _, l := range lines {
		v := judgeOwnerLine(l.line)
		if v.skip {
			continue
		}
		recorded := false
		if v.source == ownerSourceTyped || v.source == ownerSourceRoute {
			recorded = ownerRecorded(records[[2]string{l.line.machine, l.line.session}], v.words, l.line.item.TS)
		}
		v = judgeOwnerSender(v, l.line, recorded, &sc.evidence, sc.disk.of(l.line), prefix)
		at := l.line.item.TS
		row := ownerRow{At: at.In(loc).Format(time.RFC3339), Machine: l.target.machineName, Session: l.target.session,
			Title: l.target.title, Link: l.target.link, Source: v.source, Why: v.why, Text: v.text, at: at}
		key := l.line.machine + "\x00" + strconv.FormatInt(at.Unix(), 10) + "\x00" + ownerSquash(v.text)
		rank := ownerRank(v.source)
		if i, dup := byKey[key]; dup {
			if rank > out[i].rank {
				out[i] = kept{row, rank}
			}
			continue
		}
		byKey[key] = len(out)
		out = append(out, kept{row, rank})
	}
	rows := make([]ownerRow, 0, len(out))
	for _, k := range out {
		rows = append(rows, k.row)
	}
	return rows
}

// ownerRank is how well a source is proven: of two copies of one message, the better-proven one is listed.
func ownerRank(source string) int {
	switch source {
	case ownerSourceTyped:
		return 0
	case ownerSourceRoute:
		return 1
	}
	return 2
}
