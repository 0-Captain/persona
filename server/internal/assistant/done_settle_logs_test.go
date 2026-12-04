package assistant

import (
	"context"
	"errors"
	"fmt"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/nwverse/persona/server/internal/proto"
)

func captureServiceLogs(s *Service) func() []string {
	var mu sync.Mutex
	var lines []string
	prev := s.logf
	s.logf = func(format string, args ...any) {
		mu.Lock()
		lines = append(lines, fmt.Sprintf(format, args...))
		mu.Unlock()
		if prev != nil {
			prev(format, args...)
		}
	}
	return func() []string {
		mu.Lock()
		defer mu.Unlock()
		return slices.Clone(lines)
	}
}

func TestSuperviseJudgedLogsNonDoneAndError(t *testing.T) {
	longReason := strings.Repeat("r", 220)
	cases := []struct {
		name       string
		check      taskDoneCheck
		err        error
		wantLog    string
		wantSignal string
		wantWait   bool
	}{
		{
			name:       "needs_user",
			check:      taskDoneCheck{Verdict: verdictNeedsUser, Reason: "Owner must approve\n production deploy"},
			wantLog:    "judged needs_user (Owner must approve production deploy)",
			wantSignal: sigIdle,
			wantWait:   true,
		},
		{
			name:       "unsure",
			check:      taskDoneCheck{Verdict: verdictUnsure, Reason: "Insufficient verification evidence"},
			wantLog:    "judged unsure (Insufficient verification evidence)",
			wantSignal: sigUnjudged,
		},
		{
			name:       "not_done",
			check:      taskDoneCheck{Verdict: verdictNotDone, Reason: longReason},
			wantLog:    "judged not_done (" + clip(oneLine(longReason), 200) + ")",
			wantSignal: sigIdle,
		},
		{
			name:       "undelivered",
			check:      taskDoneCheck{Verdict: verdictUndelivered, Reason: "PR still open", Delivery: &TodoDelivery{State: deliveryPR, Gate: "checks"}},
			wantLog:    "judged undelivered (PR still open)",
			wantSignal: sigIdle,
		},
		{
			name:       "waiting",
			check:      taskDoneCheck{Verdict: verdictWaiting, Reason: "Waiting on CI run"},
			wantLog:    "judged waiting (Waiting on CI run)",
			wantSignal: sigIdle,
		},
		{
			name:       "error",
			check:      taskDoneCheck{},
			err:        errors.New("judge upstream timeout\nretry later"),
			wantLog:    "judged error (judge upstream timeout retry later)",
			wantSignal: sigUnjudged,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			s, _, todo := newSupervisedService(t)
			// Hold the digest timer so pending signals stay observable without racing a flush.
			superviseTimed(t, s, superviseTimings{gather: time.Hour, every: time.Hour, urgent: time.Hour})
			logs := captureServiceLogs(s)

			work := time.Now().UTC()
			s.superviseJudged(t.Context(), todo, work, tc.check, tc.err)

			wantLine := fmt.Sprintf("task %s: %s", todo.ID, tc.wantLog)
			gotLogs := logs()
			if !slices.Contains(gotLogs, wantLine) {
				t.Fatalf("logs = %q, want line %q", gotLogs, wantLine)
			}

			cur := todoNow(s, todo.ID)
			if tc.wantWait {
				if cur.Supervision == nil || cur.Supervision.Waits == nil {
					t.Fatalf("needs_user did not record owner wait: %+v", cur.Supervision)
				}
			} else if cur.Supervision != nil && cur.Supervision.State == reviewPending {
				t.Fatalf("non-done judgment entered pending review: %+v", cur.Supervision)
			}

			s.supervise.mu.Lock()
			sig, ok := s.supervise.pending[todo.ID+"|"+tc.wantSignal]
			s.supervise.mu.Unlock()
			if !ok {
				t.Fatalf("expected pending signal %q for %s", tc.wantSignal, tc.name)
			}
			if tc.err != nil && !sig.JudgeDown {
				t.Fatalf("judge error signal missing JudgeDown: %+v", sig)
			}
		})
	}
}

func TestApplyTaskDoneLogsDeferredRecentOwnerInput(t *testing.T) {
	s, f, todo := newSupervisedService(t)
	ctx := t.Context()
	clock := &fakeClock{now: time.Date(2026, 12, 4, 10, 0, 0, 0, time.UTC)}
	s.taskActivity.now = clock.Now
	s.UserSpoke(ctx, SessionRef{MachineID: "box", SessionID: "s1"})
	until := s.taskInputDeadline(ctx, todo)
	e := takeReportingTurn(t, s, f, todo, "defer-log", 10)
	logs := captureServiceLogs(s)

	s.applyTaskDone(ctx, todo, e.Work, true, taskDoneCheck{Verdict: verdictDone, Reason: "Verified"}, nil)

	wantLine := fmt.Sprintf("task %s: review deferred until %s (recent owner input)", todo.ID, until.UTC().Format(time.RFC3339))
	gotLogs := logs()
	if !slices.Contains(gotLogs, wantLine) {
		t.Fatalf("logs = %q, want line %q", gotLogs, wantLine)
	}
	turn, ok := s.turnOf(ctx, todo.ID)
	if !ok || turn.deferredAction() == nil || !turn.deferredAction().DeferUntil.Equal(until) {
		t.Fatalf("deferred action not saved as expected: ok=%t turn=%+v", ok, turn)
	}
	if got := todoNow(s, todo.ID).Supervision.State; got == reviewPending {
		t.Fatalf("deferred review unexpectedly transitioned to reviewPending")
	}
}

func TestSettleTurnReportingLogsDoneSilentExits(t *testing.T) {
	now := time.Date(2026, 12, 4, 10, 0, 0, 0, time.UTC)

	setProgress := func(s *Service, id, kind string) {
		s.todos.mu.Lock()
		td := s.todos.todos[id]
		if td.Supervision == nil {
			td.Supervision = &Supervision{Supervisor: "conv1"}
		}
		if kind == "" {
			td.Supervision.Progress = nil
		} else {
			td.Supervision.Progress = &TaskProgress{Kind: kind, Text: "Reported", At: now}
		}
		s.todos.mu.Unlock()
	}

	t.Run("taskOf miss with empty origin", func(t *testing.T) {
		f := newFakeHub().withMachine()
		s := newTestService(t, f)
		todo := Todo{
			ID:     "todo_no_origin",
			Title:  "Manual task without origin",
			Origin: "",
			Supervision: &Supervision{
				Supervisor: "conv1",
				Progress:   &TaskProgress{Kind: upReportDone, Text: "Finished", At: now},
			},
			Agents: []TodoAgent{{MachineID: "box", SessionID: "s1", Cwd: "/code/app"}},
		}
		putTodo(s, todo)
		logs := captureServiceLogs(s)

		if got := s.settleTurnReporting(context.Background(), "box", "s1", "", nil); got != settleRefused {
			t.Fatalf("settleTurnReporting = %v, want settleRefused", got)
		}
		gotLogs := strings.Join(logs(), "\n")
		if !strings.Contains(gotLogs, todo.ID) || !strings.Contains(gotLogs, "origin empty") {
			t.Fatalf("logs = %q, want task id %q and %q", gotLogs, todo.ID, "origin empty")
		}

		// Control: without upReportDone, stays silent.
		setProgress(s, todo.ID, upReportProgress)
		logs = captureServiceLogs(s)
		if got := s.settleTurnReporting(context.Background(), "box", "s1", "", nil); got != settleRefused {
			t.Fatalf("control settleTurnReporting = %v, want settleRefused", got)
		}
		if got := strings.Join(logs(), "\n"); strings.Contains(got, "origin empty") {
			t.Fatalf("non-done progress should not log origin empty: %q", got)
		}
	})

	t.Run("unreachable node and unsettled agent", func(t *testing.T) {
		for _, tc := range []struct {
			name        string
			setup       func(f *fakeHub)
			wantReached string
			wantAgents  string
			wantUnreach bool
		}{
			{
				name: "unreachable",
				setup: func(f *fakeHub) {
					f.mu.Lock()
					f.sessionsFail["box"] = 100
					f.mu.Unlock()
				},
				wantReached: "reached=false",
				wantAgents:  "agents=0",
				wantUnreach: true,
			},
			{
				name: "agent still working",
				setup: func(f *fakeHub) {
					f.setSessions("box", proto.Session{
						MachineID: "box", SessionID: "s1", Status: proto.StatusWorking, State: proto.StateWorking, UpdatedAt: now,
					})
				},
				wantReached: "reached=true",
				wantAgents:  "agents=1",
				wantUnreach: false,
			},
		} {
			t.Run(tc.name, func(t *testing.T) {
				reachA, reachB, reachM := agentReachAttempts, agentReachBackoff, agentReachMax
				agentReachAttempts, agentReachBackoff, agentReachMax = 1, time.Millisecond, 50*time.Millisecond
				t.Cleanup(func() { agentReachAttempts, agentReachBackoff, agentReachMax = reachA, reachB, reachM })
				s, f, todo := newSupervisedService(t)
				setProgress(s, todo.ID, upReportDone)
				tc.setup(f)
				logs := captureServiceLogs(s)

				var unreachable bool
				if got := s.settleTurnReporting(t.Context(), "box", "s1", "", &unreachable); got != settleLater {
					t.Fatalf("settleTurnReporting = %v, want settleLater", got)
				}
				if unreachable != tc.wantUnreach {
					t.Fatalf("unreachable = %t, want %t", unreachable, tc.wantUnreach)
				}
				gotLogs := strings.Join(logs(), "\n")
				if !strings.Contains(gotLogs, todo.ID) || !strings.Contains(gotLogs, tc.wantReached) || !strings.Contains(gotLogs, tc.wantAgents) {
					t.Fatalf("logs = %q, want %q, %q, %q", gotLogs, todo.ID, tc.wantReached, tc.wantAgents)
				}

				// Control: without upReportDone, stays silent.
				setProgress(s, todo.ID, upReportProgress)
				logs = captureServiceLogs(s)
				if got := s.settleTurnReporting(t.Context(), "box", "s1", "", &unreachable); got != settleLater {
					t.Fatalf("control settleTurnReporting = %v, want settleLater", got)
				}
				if got := strings.Join(logs(), "\n"); strings.Contains(got, "reached=") {
					t.Fatalf("non-done progress should not log settle deferred: %q", got)
				}
			})
		}
	})

	t.Run("awaiting answer", func(t *testing.T) {
		s, f, todo := newSupervisedService(t)
		setProgress(s, todo.ID, upReportDone)
		f.setSessions("box", proto.Session{
			MachineID: "box", SessionID: "s1", Status: proto.StatusDone, State: proto.StateUnread, Rev: 5, UpdatedAt: now,
		})
		f.setItems(
			proto.Item{ID: "p1", Seq: 1, Kind: proto.KindText, Role: "user", Text: "Finish task", TS: now.Add(-time.Minute)},
			proto.Item{ID: "t1", Seq: 2, Kind: proto.KindToolUse, Role: "assistant", ToolUseID: "call-1", ToolName: "report_to_supervisor", TS: now.Add(-2 * time.Second)},
			proto.Item{ID: "r1", Seq: 3, Kind: proto.KindToolResult, Role: "tool", ToolUseID: "call-1", Text: "ok", TS: now.Add(-time.Second)},
		)
		logs := captureServiceLogs(s)

		if got := s.settleTurnReporting(t.Context(), "box", "s1", "", nil); got != settleLater {
			t.Fatalf("settleTurnReporting = %v, want settleLater", got)
		}
		gotLogs := strings.Join(logs(), "\n")
		if !strings.Contains(gotLogs, todo.ID) || !strings.Contains(gotLogs, "awaiting answer") {
			t.Fatalf("logs = %q, want task id %q and %q", gotLogs, todo.ID, "awaiting answer")
		}
		s.tasks.mu.Lock()
		awaiting := s.tasks.awaitingAnswer[SessionRef{MachineID: "box", SessionID: "s1"}]
		s.tasks.mu.Unlock()
		if !awaiting {
			t.Fatal("awaitingAnswer flag was not recorded")
		}

		// Control: without upReportDone, stays silent.
		setProgress(s, todo.ID, upReportProgress)
		logs = captureServiceLogs(s)
		if got := s.settleTurnReporting(t.Context(), "box", "s1", "", nil); got != settleLater {
			t.Fatalf("control settleTurnReporting = %v, want settleLater", got)
		}
		if got := strings.Join(logs(), "\n"); strings.Contains(got, "awaiting answer") {
			t.Fatalf("non-done progress should not log awaiting answer: %q", got)
		}
	})

	t.Run("unheard non-empty stays silent across all exits", func(t *testing.T) {
		// 1) origin empty with unheard != ""
		f := newFakeHub().withMachine()
		s := newTestService(t, f)
		noOrigin := Todo{
			ID:     "todo_no_origin_watch",
			Title:  "Manual task without origin",
			Origin: "",
			Supervision: &Supervision{
				Supervisor: "conv1",
				Progress:   &TaskProgress{Kind: upReportDone, Text: "Finished", At: now},
			},
			Agents: []TodoAgent{{MachineID: "box", SessionID: "s1", Cwd: "/code/app"}},
		}
		putTodo(s, noOrigin)
		logs := captureServiceLogs(s)
		if got := s.settleTurnReporting(context.Background(), "box", "s1", noOrigin.ID, nil); got != settleRefused {
			t.Fatalf("origin empty with unheard = %v, want settleRefused", got)
		}
		if got := strings.Join(logs(), "\n"); strings.Contains(got, "origin empty") {
			t.Fatalf("watchTurn (unheard!=empty) logged origin empty: %q", got)
		}

		// 2) unsettled agent with unheard != ""
		s2, f2, todo := newSupervisedService(t)
		setProgress(s2, todo.ID, upReportDone)
		f2.setSessions("box", proto.Session{
			MachineID: "box", SessionID: "s1", Status: proto.StatusWorking, State: proto.StateWorking, UpdatedAt: now,
		})
		logs2 := captureServiceLogs(s2)
		if got := s2.settleTurnReporting(t.Context(), "box", "s1", todo.ID, nil); got != settleLater {
			t.Fatalf("unsettled with unheard = %v, want settleLater", got)
		}
		if got := strings.Join(logs2(), "\n"); strings.Contains(got, "reached=") {
			t.Fatalf("watchTurn (unheard!=empty) logged reached/agents: %q", got)
		}

		// 3) awaiting answer with unheard != "" (closed by userStoppedNotice between tool result and answer)
		f2.setSessions("box", proto.Session{
			MachineID: "box", SessionID: "s1", Status: proto.StatusDone, State: proto.StateUnread, Rev: 6, UpdatedAt: now,
		})
		f2.setItems(
			proto.Item{ID: "p1", Seq: 1, Kind: proto.KindText, Role: "user", Text: "Finish task", TS: now.Add(-time.Minute)},
			proto.Item{ID: "t1", Seq: 2, Kind: proto.KindToolUse, Role: "assistant", ToolUseID: "call-1", ToolName: "report_to_supervisor", TS: now.Add(-2 * time.Second)},
			proto.Item{ID: "r1", Seq: 3, Kind: proto.KindToolResult, Role: "tool", ToolUseID: "call-1", Text: "ok", TS: now.Add(-time.Second)},
			proto.Item{ID: "stop1", Seq: 4, Kind: proto.KindNotice, Role: "system", Text: userStoppedNotice, TS: now},
		)
		logs3 := captureServiceLogs(s2)
		if got := s2.settleTurnReporting(t.Context(), "box", "s1", todo.ID, nil); got != settleHeld {
			t.Fatalf("awaiting answer with unheard = %v, want settleHeld", got)
		}
		if got := strings.Join(logs3(), "\n"); strings.Contains(got, "awaiting answer") {
			t.Fatalf("watchTurn (unheard!=empty) logged awaiting answer: %q", got)
		}
	})
}
