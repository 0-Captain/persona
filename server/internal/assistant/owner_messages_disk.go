package assistant

import (
	"context"
	"sort"
	"strconv"
	"time"

	"github.com/nwverse/persona/server/internal/proto"
)

// The sender of a line nothing among the sessions read proves (owner_messages_source.go), looked for on the disk of
// the computer it arrived on (proto.MethodSessionsSenders, #22324): an Agent that typed into another Agent's pane
// may be a session its node no longer lists, a lane closed days ago, whose transcript is still on that disk. The node
// matches the line's runs of words against the calls it keeps and answers with the sender's session, tool, target
// pane and delay, never with words. A node from before the method answers it as unknown: that computer's lines with no
// sender are unverified rather than the owner's.

const (
	ownerDiskTimeout = 3 * time.Minute
)

// ownerDiskSender is the sender a computer found for a line.
type ownerDiskSender struct {
	who, tool, pane string
	delay           time.Duration
}

// ownerDiskVerdict is what a line's computer said: its sender, or whether its disk was searched at all (and why not).
type ownerDiskVerdict struct {
	sender   *ownerDiskSender
	searched bool
	reason   string
}

// ownerDisk is what every computer asked said, by line and by computer.
type ownerDisk struct {
	senders  map[string]*ownerDiskSender
	searched map[string]bool   // the computers whose disk was searched through
	reasons  map[string]string // why one was not
}

// of is the verdict for line l.
func (d ownerDisk) of(l ownerLine) ownerDiskVerdict {
	if l.persona {
		return ownerDiskVerdict{searched: true}
	}
	reason := d.reasons[l.machine]
	if reason == "" {
		reason = "its node was not asked"
	}
	return ownerDiskVerdict{sender: d.senders[ownerLineID(l)], searched: d.searched[l.machine], reason: reason}
}

// ownerLineID names a line in a sessions.senders request.
func ownerLineID(l ownerLine) string {
	return l.machine + "\x00" + l.session + "\x00" + l.item.ID + "\x00" + strconv.Itoa(l.item.Seq)
}

// ownerDiskSenders asks each computer about the lines that arrived on it and that nothing read so far gives a sender.
func (s *Service) ownerDiskSenders(ctx context.Context, sc *ownerScan) {
	sc.disk = ownerDisk{senders: map[string]*ownerDiskSender{}, searched: map[string]bool{}, reasons: map[string]string{}}
	byMachine := map[string][]proto.SenderQuery{}
	machines := map[string]bool{}
	for _, l := range sc.lines {
		if l.line.persona {
			continue
		}
		machines[l.line.machine] = true
		v := judgeOwnerLine(l.line)
		if v.skip || (v.source != ownerSourceTyped && v.source != ownerSourceRoute) {
			continue
		}
		if _, ok := sc.evidence.sender(v.words, l.line.item.TS, l.line.machine, l.line.session); ok {
			continue
		}
		windows, lookback := ownerWindows(v.words)
		if len(windows) == 0 {
			continue // too short to tell by its words
		}
		byMachine[l.line.machine] = append(byMachine[l.line.machine], proto.SenderQuery{ID: ownerLineID(l.line),
			At: l.line.item.TS, Session: l.line.session, Pane: l.line.pane, Windows: windows, Lookback: int(lookback / time.Second)})
	}
	ids := make([]string, 0, len(machines))
	for m := range machines {
		ids = append(ids, m)
	}
	sort.Strings(ids)
	for _, m := range ids {
		lines := byMachine[m]
		if len(lines) == 0 {
			sc.disk.searched[m] = true // nothing to look for
			continue
		}
		searched, reason := s.ownerAskDisk(ctx, m, lines, sc)
		sc.disk.searched[m] = searched
		if !searched {
			sc.disk.reasons[m] = reason
		}
	}
}

// ownerAskDisk asks machine's node about lines, in requests of at most proto.SendersMaxLines; false and why when its
// disk could not be searched through.
func (s *Service) ownerAskDisk(ctx context.Context, machine string, lines []proto.SenderQuery, sc *ownerScan) (bool, string) {
	ctx, cancel := context.WithTimeout(ctx, ownerDiskTimeout)
	defer cancel()
	for start := 0; start < len(lines); start += proto.SendersMaxLines {
		batch := lines[start:min(start+proto.SendersMaxLines, len(lines))]
		var res proto.SendersResult
		if err := s.nodeCall(ctx, machine, proto.MethodSessionsSenders, proto.SendersRequest{Lines: batch}, &res); err != nil {
			if isUnknownMethod(err) {
				return false, "its node is older than the transcript search"
			}
			sc.incomplete = append(sc.incomplete, s.machineName(machine)+": transcript search failed: "+err.Error())
			return false, "the search failed"
		}
		for _, m := range res.Senders {
			who := "a session no longer listed (" + shortID(m.Session) + ")"
			if c, ok := s.nodeSession(machine, m.Session); ok {
				if t := ownTitle(c); t != "" {
					who = s.machineName(machine) + " / " + t
				} else {
					who = s.machineName(machine) + " / " + c.Cwd
				}
			}
			sc.disk.senders[m.ID] = &ownerDiskSender{who: who, tool: m.Tool, pane: m.Pane, delay: time.Duration(m.DelayMS) * time.Millisecond}
		}
		if !res.Stats.Complete {
			sc.incomplete = append(sc.incomplete, s.machineName(machine)+": transcript search stopped at its deadline")
			return false, "the search stopped at its deadline"
		}
	}
	return true, ""
}

// shortID is the first 8 characters of an id.
func shortID(id string) string {
	return id[:min(len(id), 8)]
}
