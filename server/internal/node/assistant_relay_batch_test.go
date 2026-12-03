package node

import (
	"encoding/json"
	"strings"
	"testing"
)

// A merged relay turn (the manager's relay_batch.go, #20894) is one assistant.send under one batch once_id. The node's
// once_id log is what makes the manager's retry of it, after a closed link or a lost answer, safe: the same id asked
// again goes to the runtime once, and a member's own id, which the node has not seen, is a different send.
func TestAssistantSendOfAMergedRelayTurnRunsOncePerBatchID(t *testing.T) {
	n, hub := runtimeNode(t)
	assistantHub(hub)
	host := dialRuntime(t, n, assistantRuntimeHello())
	sid := startedAssistant(t, n, host)

	turn := "Event 1 of 2\nfirst\n\nEvent 2 of 2\nsecond"
	sends := func() int {
		count := 0
		for _, raw := range host.got("session.send") {
			var p map[string]any
			if json.Unmarshal(raw, &p) == nil && strings.Contains(p["text"].(string), "Event 2 of 2") {
				count++
			}
		}
		return count
	}
	req := map[string]any{"session_id": sid, "text": turn, "once_id": "relay-bdeadbeef", "client_msg_id": "segment-once:relay-bdeadbeef"}
	for range 3 { // the first try, and two retries after a lost answer or a link that closed
		if _, err := nodeCall(t, n, "assistant.send", req); err != nil {
			t.Fatalf("assistant.send: %v", err)
		}
	}
	if got := sends(); got != 1 {
		t.Fatalf("the same batch id ran %d times, want once", got)
	}
	// The same words under a member's own id are another send: the node knows the batch id only. This is the one
	// repeat a batch can cause when the journal hands a member over again after the batch went in.
	req["once_id"], req["client_msg_id"] = "relay-member1", "segment-once:relay-member1"
	if _, err := nodeCall(t, n, "assistant.send", req); err != nil {
		t.Fatalf("assistant.send under a member's id: %v", err)
	}
	if got := sends(); got != 2 {
		t.Fatalf("%d runs after the member's own id, want 2", got)
	}
}
