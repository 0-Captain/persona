package modapi

import (
	"context"
	"errors"

	"github.com/nwverse/persona/sdk/go/wire"
)

// InboxScope is one scope an installed extension offers for the Inbox, as the apps list it. ID is the manager's own
// ("<extension>/<contribution>/<scope>"), opaque to the apps; Provider is the contribution's name.
type InboxScope struct {
	ID       string                  `json:"id"`
	Name     string                  `json:"name"`
	Provider string                  `json:"provider"`
	Session  *wire.InboxScopeSession `json:"session,omitempty"`
}

// InboxScopeChannel is items of one connector a scope covers: one channel of it, or all of it without an ID.
type InboxScopeChannel struct {
	Source string `json:"source"`
	ID     string `json:"id,omitempty"`
}

// ErrInboxScopeUnknown: no enabled provider offers the scope. Any other error of InboxScopeChannels means the
// provider could not be asked now.
var ErrInboxScopeUnknown = errors.New("unknown inbox scope")

// InboxScopeSource is where the Inbox reads its scopes from. Providers are only ever given their own contribution
// and scope ids; a provider that fails is left out of InboxScopes and is an error of InboxScopeChannels.
type InboxScopeSource interface {
	InboxScopes(ctx context.Context) []InboxScope
	InboxScopeChannels(ctx context.Context, id string) (InboxScope, []InboxScopeChannel, error)
}
