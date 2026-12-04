package assistant

import (
	"context"
	"encoding/json"
	"errors"
	"time"

	"github.com/nwverse/persona/server/internal/assistant/kernel/seam"
	"github.com/nwverse/persona/server/internal/assistant/ownerwords/source"
	"github.com/nwverse/persona/server/internal/proto"
)

// owner_messages (#22324) is a component of its own, ownerwords/source; this file only wires it up: the module that
// registers its tool through the kernel (the closure holds the component, so Service keeps no field for it), and the
// host it reads the computers, conversations and sessions through. Only the owner's own conversations may call it: a
// guest, one that writes to other people (an inbox twin, a Lark /agent chat, an extension's) and the hub's own calls
// are refused.

type ownerWordsModule struct{ s *Service }

func (ownerWordsModule) Name() seam.ModuleName { return seam.NewModuleName("owner-words") }

func (m ownerWordsModule) Register(k seam.Kernel) {
	reader := source.New(ownerWordsHost{m.s})
	k.Tool(seam.NewTool(source.ToolName, func(ctx context.Context, args json.RawMessage) (string, error) {
		c, _ := ctx.Value(toolCallerKey{}).(toolCaller)
		if c.conversation == "" || isOutwardReader(ctx) {
			return "", errOwnerMessagesRefused
		}
		if _, guest, err := m.s.guestOf(ctx, c.machine, c.conversation); err != nil || guest {
			return "", errOwnerMessagesRefused
		}
		return reader.Answer(ctx, args)
	}))
}

var errOwnerMessagesRefused = errors.New("owner_messages is only available in the owner's own assistant conversations")

// ownerWordsHost is source.Host over the Service.
type ownerWordsHost struct{ s *Service }

func (h ownerWordsHost) Location(ctx context.Context) *time.Location { return h.s.location(ctx) }

func (h ownerWordsHost) Machines(each func(id, name string, reachable bool)) {
	if h.s.devs == nil {
		return
	}
	for _, d := range h.s.devs.List() {
		each(d.ID, d.Name, d.Reachable)
	}
}

func (h ownerWordsHost) Canonical(id string) string   { return h.s.canonical(id) }
func (h ownerWordsHost) MachineName(id string) string { return h.s.machineName(id) }

// PersonaConversations are the assistant's own conversations (archived too) changed since since, health left out,
// each titled as tool results and relays name it.
func (h ownerWordsHost) PersonaConversations(ctx context.Context, since time.Time) []proto.Session {
	list, main := h.s.conversations(ctx, true, "")
	out := list[:0]
	for _, c := range list {
		if (!c.UpdatedAt.IsZero() && c.UpdatedAt.Before(since)) || runSpace(c) == SpaceHealth {
			continue
		}
		c.Title = conversationName(c, main)
		out = append(out, c)
	}
	return out
}

// AgentSessions are machine's Agent sessions changed since since, without the assistant's conversations, subagents,
// placeholders, deleted sessions and the health space's.
func (h ownerWordsHost) AgentSessions(machine string, since time.Time) []proto.Session {
	fm, known := h.s.fleetMachine(machine)
	rows, _ := h.s.nodeSessionsWhere(machine, func(c *proto.Session) bool {
		return !c.Assistant && !c.IsSubagent && !c.LogicalPlaceholder && !c.IsDeleted() &&
			(c.UpdatedAt.IsZero() || !c.UpdatedAt.Before(since)) && runSpace(*c) != SpaceHealth && !(known && fm.isAssistant(*c))
	})
	return rows
}

func (h ownerWordsHost) SessionLinks(ctx context.Context) func(machine, session string, persona bool) string {
	web := h.s.webBase(ctx)
	return func(machine, session string, persona bool) string { return sessionLink(web, machine, session, persona) }
}

func (h ownerWordsHost) SessionItems(ctx context.Context, machine, session string, before, limit int) ([]proto.Item, bool, error) {
	params := map[string]any{"session_id": session, "limit": limit, "lazy_images": true}
	if before > 0 {
		params["before_seq"] = before
	}
	var page struct {
		Items   []proto.Item `json:"items"`
		HasMore bool         `json:"has_more"`
	}
	err := h.s.call(ctx, machine, DeviceSessionItems, params, &page)
	return page.Items, page.HasMore, err
}

// OwnerAppInputs reads the owner-input records of the owner's app sends (owner_agent_words.go).
func (h ownerWordsHost) OwnerAppInputs(ctx context.Context, since time.Time, each func(at time.Time, machine, session, text string)) error {
	st := h.s.workDB()
	if st == nil {
		return nil
	}
	events, err := st.WorkEvents(ctx, since)
	if err != nil {
		return err
	}
	for _, e := range events {
		if e.Kind != ownerAgentInputEvent {
			continue
		}
		if text := ownerAgentInputText(e.Detail); text != "" {
			each(e.At, e.MachineID, e.SessionID, text)
		}
	}
	return nil
}

func (h ownerWordsHost) Senders(ctx context.Context, machine string, req proto.SendersRequest) (proto.SendersResult, error) {
	var res proto.SendersResult
	err := h.s.nodeCall(ctx, machine, proto.MethodSessionsSenders, req, &res)
	return res, err
}

func (h ownerWordsHost) Session(machine, session string) (proto.Session, bool) {
	return h.s.nodeSession(machine, session)
}

func (h ownerWordsHost) Logf(format string, args ...any) { h.s.logf(format, args...) }
