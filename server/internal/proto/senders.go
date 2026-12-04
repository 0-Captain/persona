package proto

import "time"

// MethodSessionsSenders asks a node which of its sessions sent some lines into its Agents (#22324): owner_messages
// cannot tell an Agent typing into another Agent's pane from the owner typing there, except by the sender's own tool
// call, and the sessions that made those calls may be long gone from the node's session list while their transcripts
// are still on its disk. The manager sends each line's arrival time and a few runs of its words; the node answers
// with the sender's session, its tool, the pane it targeted and how long before the line it ran: never a transcript's
// words. A node from before the method answers it as an unknown method (docs/protocol/rolling-upgrade-compatibility.md).
const MethodSessionsSenders = "sessions.senders"

// SendersMaxLines and SendersMaxWindows bound one request.
const (
	SendersMaxLines   = 5000
	SendersMaxWindows = 3
)

// SendersRequest is a sessions.senders request: lines that arrived in sessions on this node.
type SendersRequest struct {
	Lines []SenderQuery `json:"lines"`
}

// SenderQuery is one line: an id the caller gives it, when it arrived, in which session (never its own sender) and,
// when known, the pane that session runs in (a call aimed at that pane is preferred); the runs of its words without
// whitespace a sender's call must carry one of; how long before the line the call may have run.
type SenderQuery struct {
	ID       string    `json:"id"`
	At       time.Time `json:"at"`
	Session  string    `json:"session"`
	Pane     string    `json:"pane,omitempty"`
	Windows  []string  `json:"windows"`
	Lookback int       `json:"lookback_s"`
}

// Valid: within the bounds, each line with an id, a time, a positive lookback and one to SendersMaxWindows runs.
func (r SendersRequest) Valid() bool {
	if len(r.Lines) == 0 || len(r.Lines) > SendersMaxLines {
		return false
	}
	for _, l := range r.Lines {
		if l.ID == "" || l.At.IsZero() || l.Lookback <= 0 || len(l.Windows) == 0 || len(l.Windows) > SendersMaxWindows {
			return false
		}
		for _, w := range l.Windows {
			if w == "" || len(w) > 256 {
				return false
			}
		}
	}
	return true
}

// SendersResult answers sessions.senders: a sender for each line one was found for, and what the read cost.
type SendersResult struct {
	Senders []SenderMatch `json:"senders"`
	Stats   SendersStats  `json:"stats"`
}

// SenderMatch is the session that sent line ID, the tool it sent it with, the pane that tool aimed at ("" when the
// call names none) and how long before the line it ran.
type SenderMatch struct {
	ID      string `json:"id"`
	Session string `json:"session"`
	Tool    string `json:"tool"`
	Pane    string `json:"pane,omitempty"`
	DelayMS int64  `json:"delay_ms"`
}

// SendersStats is what one answer read: transcript files looked at, read (in part, after their cached end), the
// bytes read, the sending calls known, how long it took; Complete false when it stopped at its deadline.
type SendersStats struct {
	Files     int   `json:"files"`
	Read      int   `json:"read"`
	Bytes     int64 `json:"bytes"`
	Calls     int   `json:"calls"`
	ElapsedMS int64 `json:"elapsed_ms"`
	Complete  bool  `json:"complete"`
}
