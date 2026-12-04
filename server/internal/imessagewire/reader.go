package imessagewire

import (
	"strings"
	"time"
)

// The reader contract: the JSON shapes the Mac's iMessage reader answers with over the node's connector.* RPCs
// (docs/architecture/core-and-modules.md "Provider seams"). The Mac program and the manager decode these same types,
// so a reader built into the node and the official installed package answer byte-identical pages and status. The
// module internal/modules/imessage aliases the types here and keeps its reading logic.

// Method names of the reader's connector.* RPCs (the node's dispatch labels stay these literals).
const (
	// MethodList is connector.list: one status entry per connector this computer serves.
	MethodList = "connector.list"
	// MethodChats is connector.chats: a page of conversations.
	MethodChats = "connector.chats"
	// MethodOlder is connector.older: a page of one conversation's messages.
	MethodOlder = "connector.older"
	// MethodChanges is connector.changes: new messages after a cursor.
	MethodChanges = "connector.changes"
	// MethodSearch is connector.search: messages matching a query.
	MethodSearch = "connector.search"
)

// Keep modes of the content reads: which conversations go to Persona.
const (
	// KeepContacts: one where someone is in this Mac's contacts, or the user has written: what a person would call a
	// conversation, without the codes, banks and parcels that come from numbers nobody saved.
	KeepContacts = "contacts"
	// KeepAll lists every conversation (the app's own Messages view).
	KeepAll = "all"
)

// ValidChat says whether id looks like a conversation id: ID + "-" followed by exactly 12 lowercase hex characters
// (the reader hashes a conversation key to imessage-<6 bytes hex>). Nothing else is sent to the Mac.
func ValidChat(id string) bool {
	const prefix = ID + "-"
	if len(id) != len(prefix)+12 || !strings.HasPrefix(id, prefix) {
		return false
	}
	for _, c := range id[len(prefix):] {
		if !(c >= '0' && c <= '9' || c >= 'a' && c <= 'f') {
			return false
		}
	}
	return true
}

// ReaderStatus is whether this Mac's messages can be read, and if not, how to fix it.
type ReaderStatus struct {
	State string   `json:"status"` // ok | not_configured | no_permission | error
	Error string   `json:"error,omitempty"`
	Guide []string `json:"guide,omitempty"` // steps on this Mac, when State is no_permission
	Via   string   `json:"via,omitempty"`
}

// ReaderEntry is one entry of connector.list: the connector's id and its reader status.
type ReaderEntry struct {
	ID string `json:"id"`
	ReaderStatus
}

// ReaderList is connector.list's answer.
type ReaderList struct {
	Connectors []ReaderEntry `json:"connectors"`
}

// Person is someone in a conversation: their number or address, and their name in this Mac's contacts.
type Person struct {
	Handle string `json:"handle"`
	Name   string `json:"name,omitempty"`
}

// Chat is a conversation as the list shows it.
type Chat struct {
	ID       string    `json:"id"`
	Name     string    `json:"name"`
	Group    bool      `json:"group,omitempty"`
	Members  []Person  `json:"members"` // the others; for a one-to-one chat, the one
	Services []string  `json:"services"`
	Last     time.Time `json:"last"`
	Preview  string    `json:"preview,omitempty"`
	FromMe   bool      `json:"from_me,omitempty"` // the last message is the user's
	Unread   int       `json:"unread,omitempty"`
}

// Message is one message, or a line about the group (Kind event).
type Message struct {
	ID          string       `json:"id"`
	At          time.Time    `json:"at"`
	Kind        string       `json:"kind"` // message | event
	FromMe      bool         `json:"from_me,omitempty"`
	Sender      *Person      `json:"sender,omitempty"` // who wrote it, when not the user
	Text        string       `json:"text,omitempty"`
	Service     string       `json:"service,omitempty"`
	Attachments []Attachment `json:"attachments,omitempty"`
	ReplyTo     string       `json:"reply_to,omitempty"` // the start of the message it answers
	Edited      bool         `json:"edited,omitempty"`
	Unsent      bool         `json:"unsent,omitempty"`
	Unread      bool         `json:"unread,omitempty"`
	// Undecoded: the text is archived in a form this reader does not understand; the app says so.
	Undecoded bool `json:"undecoded,omitempty"`
}

// Attachment is described, not copied: its file stays on the Mac.
type Attachment struct {
	Kind string `json:"kind"` // image | video | audio | file
	Name string `json:"name,omitempty"`
	Mime string `json:"mime,omitempty"`
	Size int64  `json:"size,omitempty"`
}

// ChatsPage is a page of conversations, newest first; Before asks for the next one.
type ChatsPage struct {
	Chats  []Chat `json:"chats"`
	More   bool   `json:"more,omitempty"`
	Before string `json:"before,omitempty"`
}

// MessagesPage is a page of one conversation's messages, oldest first; Before asks for the older ones.
type MessagesPage struct {
	Chat     Chat      `json:"chat"`
	Messages []Message `json:"messages"`
	More     bool      `json:"more,omitempty"`
	Before   string    `json:"before,omitempty"`
}
