package msgoriginadapt

import (
	"github.com/nwverse/persona/server/internal/msgorigin"
	"github.com/nwverse/persona/server/internal/proto"
)

// FromWire is the origin a wire name names, for a reader that vouches for what it reads (this manager's own stamp):
// any other text, the empty one and another case included, is unknown. A name from a node, an extension, an app's
// request or a message's text goes through FromPeer instead.
func FromWire(raw proto.MessageOriginName) msgorigin.Origin {
	switch raw {
	case proto.OriginOwnerDevice:
		return msgorigin.OriginOwnerDevice()
	case proto.OriginOwnerVoice:
		return msgorigin.OriginOwnerVoice()
	case proto.OriginChannel:
		return msgorigin.OriginChannel()
	case proto.OriginA2A:
		return msgorigin.OriginA2A()
	case proto.OriginAgentSend:
		return msgorigin.OriginAgentSend()
	case proto.OriginConversationRelay:
		return msgorigin.OriginConversationRelay()
	case proto.OriginTaskHandoff:
		return msgorigin.OriginTaskHandoff()
	case proto.OriginInboxWake:
		return msgorigin.OriginInboxWake()
	case proto.OriginPREvent:
		return msgorigin.OriginPREvent()
	case proto.OriginExtensionEvent:
		return msgorigin.OriginExtensionEvent()
	case proto.OriginAgentsAPI:
		return msgorigin.OriginAgentsAPI()
	case proto.SourceConversation:
		return msgorigin.OriginConversation()
	case proto.SourcePatrol:
		return msgorigin.OriginPatrol()
	case proto.SourceFollowup:
		return msgorigin.OriginFollowup()
	case proto.SourceAutoContinue:
		return msgorigin.OriginAutoContinue()
	case proto.SourceSupervision:
		return msgorigin.OriginSupervision()
	case proto.SourceNotice:
		return msgorigin.OriginNotice()
	case proto.SourceScheduledTask:
		return msgorigin.OriginScheduledTask()
	case proto.SourceMeeting:
		return msgorigin.OriginMeeting()
	case proto.SourceExtension:
		return msgorigin.OriginExtension()
	case proto.SourceSideConversation:
		return msgorigin.OriginSideConversation()
	case proto.SourceWeeklyReview:
		return msgorigin.OriginWeeklyReview()
	case proto.SourceProjectReview:
		return msgorigin.OriginProjectReview()
	case proto.SourceTaskNotice:
		return msgorigin.OriginTaskNotice()
	default:
		return msgorigin.OriginUnknown()
	}
}

// FromPeer is the origin a peer that cannot vouch for the owner names (a node, an extension, an app's request, a
// replayed or stored delivery): as FromWire, except that an owner origin is unknown. Only the manager that read the
// hub's verified client operation stamps an owner origin.
func FromPeer(raw proto.MessageOriginName) msgorigin.Origin {
	return FromWire(raw).Vouched()
}

// FromSource is the origin a MessageSource names: unknown for none, for an empty or unknown kind, and for an owner's
// (MessageSource.Kind is what the model reads and never the owner's word).
func FromSource(src *proto.MessageSource) msgorigin.Origin {
	if src == nil {
		return msgorigin.OriginUnknown()
	}
	return FromPeer(src.Kind)
}

// Stamp is the MessageOrigin a delivery of origin o carries, with its provenance still to fill in. The zero Origin is
// a defect.
func Stamp(o msgorigin.Origin) proto.MessageOrigin {
	return proto.MessageOrigin{Origin: name(o)}
}

// Log is o's wire name for a log line, and only for one. The zero Origin is a defect.
func Log(o msgorigin.Origin) string {
	return string(name(o))
}

// Every is each origin once: what a table keyed by origin is checked against.
func Every() []msgorigin.Origin {
	return []msgorigin.Origin{
		msgorigin.OriginUnknown(),
		msgorigin.OriginOwnerDevice(),
		msgorigin.OriginOwnerVoice(),
		msgorigin.OriginChannel(),
		msgorigin.OriginA2A(),
		msgorigin.OriginAgentSend(),
		msgorigin.OriginConversationRelay(),
		msgorigin.OriginTaskHandoff(),
		msgorigin.OriginInboxWake(),
		msgorigin.OriginPREvent(),
		msgorigin.OriginExtensionEvent(),
		msgorigin.OriginAgentsAPI(),
		msgorigin.OriginConversation(),
		msgorigin.OriginPatrol(),
		msgorigin.OriginFollowup(),
		msgorigin.OriginAutoContinue(),
		msgorigin.OriginSupervision(),
		msgorigin.OriginNotice(),
		msgorigin.OriginScheduledTask(),
		msgorigin.OriginMeeting(),
		msgorigin.OriginExtension(),
		msgorigin.OriginSideConversation(),
		msgorigin.OriginWeeklyReview(),
		msgorigin.OriginProjectReview(),
		msgorigin.OriginTaskNotice(),
	}
}

func name(o msgorigin.Origin) proto.MessageOriginName {
	var w originWire
	o.Accept(&w)
	return w.name
}

// originWire is told an origin and keeps its wire name.
type originWire struct{ name proto.MessageOriginName }

func (w *originWire) VisitUnknown()           { w.name = proto.OriginUnknown }
func (w *originWire) VisitOwnerDevice()       { w.name = proto.OriginOwnerDevice }
func (w *originWire) VisitOwnerVoice()        { w.name = proto.OriginOwnerVoice }
func (w *originWire) VisitChannel()           { w.name = proto.OriginChannel }
func (w *originWire) VisitA2A()               { w.name = proto.OriginA2A }
func (w *originWire) VisitAgentSend()         { w.name = proto.OriginAgentSend }
func (w *originWire) VisitConversationRelay() { w.name = proto.OriginConversationRelay }
func (w *originWire) VisitTaskHandoff()       { w.name = proto.OriginTaskHandoff }
func (w *originWire) VisitInboxWake()         { w.name = proto.OriginInboxWake }
func (w *originWire) VisitPREvent()           { w.name = proto.OriginPREvent }
func (w *originWire) VisitExtensionEvent()    { w.name = proto.OriginExtensionEvent }
func (w *originWire) VisitAgentsAPI()         { w.name = proto.OriginAgentsAPI }
func (w *originWire) VisitConversation()      { w.name = proto.SourceConversation }
func (w *originWire) VisitPatrol()            { w.name = proto.SourcePatrol }
func (w *originWire) VisitFollowup()          { w.name = proto.SourceFollowup }
func (w *originWire) VisitAutoContinue()      { w.name = proto.SourceAutoContinue }
func (w *originWire) VisitSupervision()       { w.name = proto.SourceSupervision }
func (w *originWire) VisitNotice()            { w.name = proto.SourceNotice }
func (w *originWire) VisitScheduledTask()     { w.name = proto.SourceScheduledTask }
func (w *originWire) VisitMeeting()           { w.name = proto.SourceMeeting }
func (w *originWire) VisitExtension()         { w.name = proto.SourceExtension }
func (w *originWire) VisitSideConversation()  { w.name = proto.SourceSideConversation }
func (w *originWire) VisitWeeklyReview()      { w.name = proto.SourceWeeklyReview }
func (w *originWire) VisitProjectReview()     { w.name = proto.SourceProjectReview }
func (w *originWire) VisitTaskNotice()        { w.name = proto.SourceTaskNotice }
