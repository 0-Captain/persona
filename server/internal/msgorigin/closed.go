package msgorigin

import "github.com/nwverse/persona/server/internal/domainkit/defect"

// Origin is where one message delivered into a session came from. The set is closed: a name a reader does not know
// is OriginUnknown, never a guess, and the two owner origins are only ever what the manager stamped from the hub's
// verified client operation. The zero Origin is no origin; only its constructors make one, and every method raises a
// defect on it.
type Origin struct{ origin uint8 }

// OriginUnknown is unknown: nothing says where the message came from; what a reader does not know is this too.
func OriginUnknown() Origin { return Origin{origin: 1} }

// OriginOwnerDevice is owner_device: the owner typed it on one of their own full devices, as the hub verified.
func OriginOwnerDevice() Origin { return Origin{origin: 2} }

// OriginOwnerVoice is owner_voice: the owner said it in a voice conversation on one of their own devices, as the hub verified.
func OriginOwnerVoice() Origin { return Origin{origin: 3} }

// OriginChannel is channel: a chat app's message through a channel.
func OriginChannel() Origin { return Origin{origin: 4} }

// OriginA2A is a2a: another session's, or an outside client's, A2A message.
func OriginA2A() Origin { return Origin{origin: 5} }

// OriginAgentSend is agent_send: a conversation's agent_send to an Agent.
func OriginAgentSend() Origin { return Origin{origin: 6} }

// OriginConversationRelay is conversation_relay: another conversation's conversation_send or conversation_new.
func OriginConversationRelay() Origin { return Origin{origin: 7} }

// OriginTaskHandoff is task_handoff: a to-do or a task handed to an Agent, or a task's continuation.
func OriginTaskHandoff() Origin { return Origin{origin: 8} }

// OriginInboxWake is inbox_wake: an Inbox item that woke or reached a session.
func OriginInboxWake() Origin { return Origin{origin: 9} }

// OriginPREvent is pr_event: a pull request's event routed to the session that owns it.
func OriginPREvent() Origin { return Origin{origin: 10} }

// OriginExtensionEvent is extension_event: an event an extension reported, delivered as a relay.
func OriginExtensionEvent() Origin { return Origin{origin: 11} }

// OriginAgentsAPI is agents_api: a send through the sessions API by a caller that is not a person's own full device.
func OriginAgentsAPI() Origin { return Origin{origin: 12} }

// OriginConversation is conversation: another conversation's message, as MessageSource has named it since before the closed set.
func OriginConversation() Origin { return Origin{origin: 13} }

// OriginPatrol is patrol: a scheduled task's daily or interval run.
func OriginPatrol() Origin { return Origin{origin: 14} }

// OriginFollowup is followup: a scheduled follow-up.
func OriginFollowup() Origin { return Origin{origin: 15} }

// OriginAutoContinue is auto-continue: Persona continuing after a transient error or a usage limit's reset.
func OriginAutoContinue() Origin { return Origin{origin: 16} }

// OriginSupervision is supervision: a lead's supervision message.
func OriginSupervision() Origin { return Origin{origin: 17} }

// OriginNotice is notice: a notice Persona relays.
func OriginNotice() Origin { return Origin{origin: 18} }

// OriginScheduledTask is scheduled_task: a scheduler outside Persona, such as a Codex heartbeat.
func OriginScheduledTask() Origin { return Origin{origin: 19} }

// OriginMeeting is meeting: a batch of a recorded meeting the session attends: other people's words.
func OriginMeeting() Origin { return Origin{origin: 20} }

// OriginExtension is extension: an event an extension observed, as MessageSource names it.
func OriginExtension() Origin { return Origin{origin: 21} }

// OriginSideConversation is side_conversation: another conversation's request to an Agent that already holds a task.
func OriginSideConversation() Origin { return Origin{origin: 22} }

// OriginWeeklyReview is weekly_review: a weekly review meeting's first message.
func OriginWeeklyReview() Origin { return Origin{origin: 23} }

// OriginProjectReview is project_review: a project review's request to an Agent.
func OriginProjectReview() Origin { return Origin{origin: 24} }

// OriginTaskNotice is task_notice: a node's own task notice.
func OriginTaskNotice() Origin { return Origin{origin: 25} }

// OriginVisitor is told which origin it is.
type OriginVisitor interface {
	VisitUnknown()
	VisitOwnerDevice()
	VisitOwnerVoice()
	VisitChannel()
	VisitA2A()
	VisitAgentSend()
	VisitConversationRelay()
	VisitTaskHandoff()
	VisitInboxWake()
	VisitPREvent()
	VisitExtensionEvent()
	VisitAgentsAPI()
	VisitConversation()
	VisitPatrol()
	VisitFollowup()
	VisitAutoContinue()
	VisitSupervision()
	VisitNotice()
	VisitScheduledTask()
	VisitMeeting()
	VisitExtension()
	VisitSideConversation()
	VisitWeeklyReview()
	VisitProjectReview()
	VisitTaskNotice()
}

// Accept tells v which origin it is; the zero Origin is a defect.
func (o Origin) Accept(v OriginVisitor) {
	switch o.origin {
	case 1:
		v.VisitUnknown()
	case 2:
		v.VisitOwnerDevice()
	case 3:
		v.VisitOwnerVoice()
	case 4:
		v.VisitChannel()
	case 5:
		v.VisitA2A()
	case 6:
		v.VisitAgentSend()
	case 7:
		v.VisitConversationRelay()
	case 8:
		v.VisitTaskHandoff()
	case 9:
		v.VisitInboxWake()
	case 10:
		v.VisitPREvent()
	case 11:
		v.VisitExtensionEvent()
	case 12:
		v.VisitAgentsAPI()
	case 13:
		v.VisitConversation()
	case 14:
		v.VisitPatrol()
	case 15:
		v.VisitFollowup()
	case 16:
		v.VisitAutoContinue()
	case 17:
		v.VisitSupervision()
	case 18:
		v.VisitNotice()
	case 19:
		v.VisitScheduledTask()
	case 20:
		v.VisitMeeting()
	case 21:
		v.VisitExtension()
	case 22:
		v.VisitSideConversation()
	case 23:
		v.VisitWeeklyReview()
	case 24:
		v.VisitProjectReview()
	case 25:
		v.VisitTaskNotice()
	default:
		defect.Raise("msgorigin.Origin.Accept", "the zero Origin")
	}
}

// IsOwner says whether o is one of the owner's own: OriginOwnerDevice or OriginOwnerVoice. A reader that cannot vouch
// for the owner (a node, an extension, the text of a message) never keeps such an origin. The zero Origin is a defect.
func (o Origin) IsOwner() bool {
	o.known("msgorigin.Origin.IsOwner")
	return o == OriginOwnerDevice() || o == OriginOwnerVoice()
}

// Vouched is o as a reader that cannot vouch for the owner keeps it: an owner origin is OriginUnknown, every other
// origin is itself. The zero Origin is a defect.
func (o Origin) Vouched() Origin {
	if o.IsOwner() {
		return OriginUnknown()
	}
	return o
}

// known raises a defect when o is the zero Origin, which no method takes; op names the method it was handed to.
func (o Origin) known(op string) {
	if o == (Origin{}) {
		defect.Raise(op, "the zero Origin")
	}
}
