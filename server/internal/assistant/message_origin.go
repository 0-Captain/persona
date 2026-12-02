package assistant

import (
	"context"
	"encoding/json"
	"strings"

	"github.com/nwverse/persona/server/internal/channel"
	"github.com/nwverse/persona/server/internal/msgorigin"
	"github.com/nwverse/persona/server/internal/msgorigin/msgoriginadapt"
	"github.com/nwverse/persona/server/internal/proto"
	"github.com/nwverse/persona/server/internal/wireids"
)

// Where a delivery into a session came from (#21045, docs/assistant/assistant.md "Message origin"): every
// assistant.send, session.send, session.send_once and A2A delivery this manager makes carries a proto.MessageOrigin in
// its "message_origin" param. It is informative only: nothing here routes, authorizes or renders by it, and the text
// the model reads (MessageSource, prompts.MessageSourceText) is unchanged.
//
// The site that builds a delivery says its origin (originParam); Service.call settles the param on every delivery
// (putMessageOrigin): a stamp this manager made stands, a value of any other shape (an app's request, an extension's
// params, a replayed delivery decoded from JSON) is read as a peer's, which never keeps an owner origin, and a delivery
// that names none takes its MessageSource's kind, else unknown. TestDeliveryOriginRatchet counts the sites that name
// none; it only goes down.

// messageOriginManager is the Manager this manager's stamps name.
const messageOriginManager = "assistant"

// voiceChannel is the voice conversation's channel id (channel.Reserved): the client_msg_id mark of what it sends
// (docs/extensions/channels.md "Source markers").
const voiceChannel = "voice"

// originParam is the message_origin of a delivery of origin o that this manager builds.
func originParam(o msgorigin.Origin) proto.MessageOrigin {
	m := msgoriginadapt.Stamp(o)
	m.Manager = messageOriginManager
	return m
}

// senderOrigin is originParam for a delivery another session sent from machine: agent_send, A2A, a relay.
func senderOrigin(o msgorigin.Origin, machine string) proto.MessageOrigin {
	m := originParam(o)
	m.MachineID = wireids.MachineID(machine)
	return m
}

// channelOrigin is the message_origin of a channel's message: the channel's id, kind and name ("" where the site does
// not have them).
func channelOrigin(id string, kind channel.Kind, name string) proto.MessageOrigin {
	m := originParam(msgorigin.OriginChannel())
	m.Channel = &proto.MessageChannel{ID: proto.MessageChannelID(id), Kind: proto.MessageChannelKind(kind), Name: name}
	return m
}

// feishuOrigin is channelOrigin for the built-in Feishu bot, an IM channel.
func feishuOrigin() proto.MessageOrigin {
	return channelOrigin(channel.Feishu, channel.KindIM, "")
}

// startOriginKey carries the message_origin of the first message of a conversation Start begins (withStartOrigin).
type startOriginKey struct{}

// withStartOrigin: the conversation a Start under ctx begins, begins with a message of origin m. Read only where that
// start sends its first message (putStartOrigin), so a later delivery under the same ctx is not taken for it.
func withStartOrigin(ctx context.Context, m proto.MessageOrigin) context.Context {
	return context.WithValue(ctx, startOriginKey{}, m)
}

// putStartOrigin puts the origin withStartOrigin gave ctx on a start's assistant.send params, unless they name one.
func putStartOrigin(ctx context.Context, params map[string]any) {
	if m, ok := ctx.Value(startOriginKey{}).(proto.MessageOrigin); ok {
		if _, named := params[proto.ParamMessageOrigin]; !named {
			params[proto.ParamMessageOrigin] = m
		}
	}
}

// relayOrigin is the message_origin of a relayed message (conversations.go sendRelay): what msg.Tool says it is, with
// its sender and hop. msg.source(), what the model reads, stays as it was.
func relayOrigin(msg relayMsg) proto.MessageOrigin {
	var o msgorigin.Origin
	switch {
	case msg.watchesCardWake():
		o = msgorigin.OriginNotice()
	case msg.Tool == "conversation_send" || msg.Tool == "conversation_new":
		o = msgorigin.OriginConversationRelay()
	case msg.Tool == superviseTool:
		o = msgorigin.OriginSupervision()
	case msg.Tool == prFollowupTool:
		o = msgorigin.OriginPREvent()
	case msg.Tool == extensionEventTool:
		o = msgorigin.OriginExtensionEvent()
	case msg.Tool == taskEndTool || msg.Tool == spawnNoticeTool:
		o = msgorigin.OriginTaskNotice()
	case msg.Tool == relayRefusedTool || msg.Tool == chatReplyTool || msg.Tool == cardAgentPermission:
		o = msgorigin.OriginNotice()
	default:
		o = msgoriginadapt.FromSource(msg.source())
	}
	m := originParam(o)
	if o == msgorigin.OriginConversationRelay() {
		m.Hop = msg.Hop
	}
	return m
}

// ownerOrigin is the message_origin of a message SendParams takes from the hub (start.go messageParams). Human is the
// hub's own word that a person's full device sent it, the only thing that makes it the owner's: by voice when its
// client_msg_id carries the voice channel's mark. Anything else the sessions API was given is agents_api.
func ownerOrigin(human bool, clientMsgID string) proto.MessageOrigin {
	switch {
	case !human:
		return originParam(msgorigin.OriginAgentsAPI())
	case channel.FromClientMsgID(clientMsgID, []string{voiceChannel}) != "":
		return originParam(msgorigin.OriginOwnerVoice())
	default:
		return originParam(msgorigin.OriginOwnerDevice())
	}
}

// putMessageOrigin settles p's message_origin on a delivery as it leaves (Service.call). Only a proto.MessageOrigin
// value, which only Go code in this manager puts in a params map, is this manager's own stamp; JSON never decodes to
// one. Every other shape is a peer's claim, read with msgoriginadapt.FromPeer, so an owner origin nobody here stamped
// is unknown. Every spelling encoding/json would read as the key goes too (#9607's rule for owner_input).
func putMessageOrigin(p map[string]any) {
	var claimed any
	for k, v := range p {
		if strings.EqualFold(k, proto.ParamMessageOrigin) {
			if k == proto.ParamMessageOrigin {
				claimed = v
			} else if claimed == nil {
				claimed = v
			}
			delete(p, k)
		}
	}
	var stamped proto.MessageOrigin
	switch v := claimed.(type) {
	case proto.MessageOrigin:
		stamped = v
	case nil:
		src, _ := p["message_source"].(*proto.MessageSource)
		stamped = originParam(msgoriginadapt.FromSource(src))
	default:
		stamped = peerOrigin(v)
	}
	p[proto.ParamMessageOrigin] = stamped
}

// peerOrigin is a message_origin a peer put in params, as this manager keeps it: what it says, except that an owner
// origin, or a name nobody knows, is unknown.
func peerOrigin(v any) proto.MessageOrigin {
	var m proto.MessageOrigin
	if raw, err := json.Marshal(v); err == nil {
		_ = json.Unmarshal(raw, &m) // what does not decode is no origin: unknown below
	}
	m.Origin = msgoriginadapt.Stamp(msgoriginadapt.FromPeer(m.Origin)).Origin
	return m
}

// conversationOriginOf is the conversation origin (origins.go) a conversation would have that a message of origin o
// started: "" where o alone does not say (unknown, a notice, a meeting's batch, the sessions API), which the backfill
// reads as the user's. TestEveryMessageOriginMapsToAConversationOrigin holds the table to every origin.
func conversationOriginOf(o msgorigin.Origin) string {
	return messageConversationOrigins[o]
}

var messageConversationOrigins = map[msgorigin.Origin]string{
	msgorigin.OriginUnknown():           "",
	msgorigin.OriginOwnerDevice():       OriginUser,
	msgorigin.OriginOwnerVoice():        OriginUser,
	msgorigin.OriginChannel():           OriginChannel,
	msgorigin.OriginA2A():               OriginSpawned,
	msgorigin.OriginAgentSend():         OriginTask,
	msgorigin.OriginConversationRelay(): OriginSpawned,
	msgorigin.OriginTaskHandoff():       OriginTask,
	msgorigin.OriginInboxWake():         OriginInbox,
	msgorigin.OriginPREvent():           OriginTask,
	msgorigin.OriginExtensionEvent():    OriginExtension,
	msgorigin.OriginAgentsAPI():         "",
	msgorigin.OriginConversation():      OriginSpawned,
	msgorigin.OriginPatrol():            OriginTask,
	msgorigin.OriginFollowup():          OriginTask,
	msgorigin.OriginAutoContinue():      OriginTask,
	msgorigin.OriginSupervision():       OriginTask,
	msgorigin.OriginNotice():            "",
	msgorigin.OriginScheduledTask():     OriginTask,
	msgorigin.OriginMeeting():           "",
	msgorigin.OriginExtension():         OriginExtension,
	msgorigin.OriginSideConversation():  OriginSpawned,
	msgorigin.OriginWeeklyReview():      OriginWeeklyReview,
	msgorigin.OriginProjectReview():     OriginTask,
	msgorigin.OriginTaskNotice():        OriginTask,
}
