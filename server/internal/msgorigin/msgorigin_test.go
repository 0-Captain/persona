package msgorigin_test

import (
	"slices"
	"testing"

	"github.com/nwverse/persona/server/internal/domainkit/defect"
	"github.com/nwverse/persona/server/internal/msgorigin"
)

// raises fails the test unless do raises the defect want ("<op>: <cause>").
func raises(t *testing.T, want string, do func()) {
	t.Helper()
	defer func() {
		t.Helper()
		r := recover()
		if d, ok := r.(defect.Defect); !ok || d.Error() != want {
			t.Errorf("raised %v, want the defect %q", r, want)
		}
	}()
	do()
}

func TestTheZeroOriginIsADefect(t *testing.T) {
	var zero msgorigin.Origin
	raises(t, "msgorigin.Origin.Accept: the zero Origin", func() { zero.Accept(nil) })
	raises(t, "msgorigin.Origin.IsOwner: the zero Origin", func() { zero.IsOwner() })
	raises(t, "msgorigin.Origin.IsOwner: the zero Origin", func() { zero.Vouched() })
}

// originNames is the test's own visitor: it keeps the name of each origin it is told.
type originNames struct{ names []string }

func (r *originNames) VisitUnknown()           { r.names = append(r.names, "unknown") }
func (r *originNames) VisitOwnerDevice()       { r.names = append(r.names, "owner_device") }
func (r *originNames) VisitOwnerVoice()        { r.names = append(r.names, "owner_voice") }
func (r *originNames) VisitChannel()           { r.names = append(r.names, "channel") }
func (r *originNames) VisitA2A()               { r.names = append(r.names, "a2a") }
func (r *originNames) VisitAgentSend()         { r.names = append(r.names, "agent_send") }
func (r *originNames) VisitConversationRelay() { r.names = append(r.names, "conversation_relay") }
func (r *originNames) VisitTaskHandoff()       { r.names = append(r.names, "task_handoff") }
func (r *originNames) VisitInboxWake()         { r.names = append(r.names, "inbox_wake") }
func (r *originNames) VisitPREvent()           { r.names = append(r.names, "pr_event") }
func (r *originNames) VisitExtensionEvent()    { r.names = append(r.names, "extension_event") }
func (r *originNames) VisitAgentsAPI()         { r.names = append(r.names, "agents_api") }
func (r *originNames) VisitConversation()      { r.names = append(r.names, "conversation") }
func (r *originNames) VisitPatrol()            { r.names = append(r.names, "patrol") }
func (r *originNames) VisitFollowup()          { r.names = append(r.names, "followup") }
func (r *originNames) VisitAutoContinue()      { r.names = append(r.names, "auto-continue") }
func (r *originNames) VisitSupervision()       { r.names = append(r.names, "supervision") }
func (r *originNames) VisitNotice()            { r.names = append(r.names, "notice") }
func (r *originNames) VisitScheduledTask()     { r.names = append(r.names, "scheduled_task") }
func (r *originNames) VisitMeeting()           { r.names = append(r.names, "meeting") }
func (r *originNames) VisitExtension()         { r.names = append(r.names, "extension") }
func (r *originNames) VisitSideConversation()  { r.names = append(r.names, "side_conversation") }
func (r *originNames) VisitWeeklyReview()      { r.names = append(r.names, "weekly_review") }
func (r *originNames) VisitProjectReview()     { r.names = append(r.names, "project_review") }
func (r *originNames) VisitTaskNotice()        { r.names = append(r.names, "task_notice") }

// every is each origin, in the order its constructors are declared.
func every() []msgorigin.Origin {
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

func TestOriginAcceptTellsEachOrigin(t *testing.T) {
	var got originNames
	for _, x := range every() {
		x.Accept(&got)
	}
	want := []string{"unknown", "owner_device", "owner_voice", "channel", "a2a", "agent_send", "conversation_relay", "task_handoff", "inbox_wake", "pr_event", "extension_event", "agents_api", "conversation", "patrol", "followup", "auto-continue", "supervision", "notice", "scheduled_task", "meeting", "extension", "side_conversation", "weekly_review", "project_review", "task_notice"}
	if !slices.Equal(got.names, want) {
		t.Errorf("Accept told %q, want %q", got.names, want)
	}
}

// Only the two owner origins are the owner's, and a reader that cannot vouch for the owner keeps neither.
func TestOnlyOwnerOriginsAreTheOwnersAndVouchedDropsThem(t *testing.T) {
	for _, o := range every() {
		owner := o == msgorigin.OriginOwnerDevice() || o == msgorigin.OriginOwnerVoice()
		if o.IsOwner() != owner {
			t.Errorf("IsOwner of %+v = %v", o, o.IsOwner())
		}
		want := o
		if owner {
			want = msgorigin.OriginUnknown()
		}
		if got := o.Vouched(); got != want {
			t.Errorf("Vouched of %+v = %+v, want %+v", o, got, want)
		}
	}
}
