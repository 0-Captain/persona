// Package connector is how a source of the user's information (GitHub, iMessage, later Feishu and mail) plugs into
// the hub: one connector per source, and each pipe the hub has — the assistant's tools, writes behind a gate, the
// settings page's status, realtime kicks — picks up what the connector implements, so adding a source does not
// touch those pipes (docs/plan-connectors.md).
//
// A connector implements Connector; everything else is an optional capability the hub finds with a type assertion.
package connector

import (
	"context"
	"encoding/json"
	"time"

	"github.com/chyroc/jarvis/server/internal/kb"
	"github.com/chyroc/jarvis/server/internal/proto"
)

// Connector is what every connector provides: who it is.
type Connector interface {
	// ID names it everywhere: the key in hub.json, the prefix of its tools ("github_read"), InboxItem.Source.
	// Lowercase letters and digits only.
	ID() string
	// Name is for people: GitHub, 信息.
	Name() string
}

// States of a connector (Status.State).
const (
	StateOK            = "ok"
	StateNotConfigured = "not_configured"
	StateNotSignedIn   = "not_signed_in"
	StateNoPermission  = "no_permission"
	StateRateLimited   = "rate_limited"
	StateError         = "error"
	// StateDisabled: the user switched it off (Registry.SetEnabled): it does not run, offer tools or bring anything in.
	StateDisabled = "disabled"
)

// Status is how a connector is doing, for 设置 › 连接器 and the assistant: only an ok connector offers tools.
type Status struct {
	State string
	// Account is the account it reads as, for display (a GitHub login, 「这台 Mac 上的信息」).
	Account string
	// Via says where the sign-in comes from (「来自 <机器> 的 gh 登录」).
	Via string
	// Error is one sentence for people when State is not ok (「<机器> 上的 gh 登录失效了…」); never a secret.
	Error string
	// Guide is how to fix it, a step a sentence, when the user can (「打开系统设置 › …」); shown under Error.
	Guide     []string
	LastSync  time.Time
	LastEvent time.Time
}

// Accounts is a connector that knows how it is doing. Status answers from memory (it is called on every tool list
// and settings page): whatever finds out runs in the connector's own loop. A connector without it is always ok.
type Accounts interface {
	Status(ctx context.Context) Status
}

// ReadTools are tools that only read, offered to the assistant without asking the user (like lark_*). Every name
// starts with "<ID>_"; descriptions and schemas of built-in connectors are in prompts/mcp/<id>/ (docs/prompts.md).
type ReadTools interface {
	Tools() []proto.Tool
	Call(ctx context.Context, name string, args json.RawMessage) (string, error)
}

// Action is what the user is shown before a write: Visible says who will see it (「example-org/example-repo#12
// 的所有参与者」), and the card always says so.
type Action struct {
	Name    string
	Visible string
}

// Actions are tools that write (comment, send). They never run without the gate letting them through (Gate): by
// default the user allows each one on the phone.
type Actions interface {
	Actions() []proto.Tool
	// Describe turns the arguments into what the phone's card says (the conversation, the object, the full text to
	// send). It works offline: what it cannot look up it lists as given.
	Describe(ctx context.Context, name string, args json.RawMessage) (Action, string)
	Do(ctx context.Context, name string, args json.RawMessage) (string, error)
}

// Options is a connector with settings of its own the user changes in the app (GitHub's: which CI failures, muted
// repositories): JSON both ways, shown in GET /api/v1/connectors, set with PUT …/{id}/settings {"options": …}.
// SetOptions refuses what it cannot use; the hub keeps what it accepted and gives it back at the next start.
type Options interface {
	Options() json.RawMessage
	SetOptions(json.RawMessage) error
}

// AgentTools is a connector whose tools also go to the coding agents (mail), not only to the assistant.
type AgentTools interface {
	ForAgents() bool
}

// Validator checks an action's arguments before the gate asks the user: a call that cannot run is refused without
// a card.
type Validator interface {
	Validate(name string, args json.RawMessage) error
}

// Events are changes the connector hears about as they happen (a realtime socket, a file that changed). Watch runs
// until ctx ends, calling changed with what changed; the hub restarts it with a backoff when it returns an error.
type Events interface {
	Watch(ctx context.Context, changed func(scope string)) error
}

// Scopes of a change (Events): the knowledge base's chats or items, or the inbox.
const (
	ScopeChats = "chats"
	ScopeItems = "items"
	ScopeInbox = "inbox"
)

// Runner is a connector with work of its own (checking its sign-in, polling): the hub runs it until ctx ends.
type Runner interface {
	Run(ctx context.Context)
}

// Machines is a connector that depends on one of the user's computers (a token read there, data on its disk): the
// hub tells it when one connects.
type Machines interface {
	MachineOnline(id string)
}

// Hosts are the web hosts a connector's links live on (github.com, or an Enterprise host only the config knows):
// the app uses them for the link card's icon and 「在 GitHub 打开」.
type Hosts interface {
	Hosts() []string
}

// Poller is a connector the hub asks for changes (Archive) at its own pace rather than the hub's default.
type Poller interface {
	NextPoll() time.Duration
}

// Chats is a connector whose conversations the knowledge base reads chat by chat, each with its own cursor
// (Feishu's chats, 字节圈 posts): one kb.Source per stream, its Name the prefix of its chats' ids (which never
// changes). A source that can read further back also implements kb.Backfiller.
type Chats interface {
	ChatSources() []kb.Source
}

// Items is a connector with documents, meetings, events… for the knowledge base's items.
type Items interface {
	ItemSource() kb.ItemSource
}
