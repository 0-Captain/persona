package hub

import (
	"encoding/json"
	"testing"

	"github.com/nwverse/persona/server/internal/extwire"
	"github.com/nwverse/persona/server/internal/proto"
)

// A Linux computer's desktop (#18142) is the manager's to report: the hub projects it onto the machine row as it
// came, opens the live screen's port only when the report says so, and tells the apps again when it changes.
func TestLinuxDesktopFromTheManagersReport(t *testing.T) {
	h := newTestHub(t)
	m := newMachine(h, MachineConfig{ID: "m1", Name: "m1"})
	m.mu.Lock()
	m.info = proto.NodeInfo{OS: "linux"}
	m.mu.Unlock()

	if s := m.snapshot(); s.Desktop != nil || h.screenAllowed(m) || h.portAllowed(m, screenPort) {
		t.Fatalf("no report: no desktop, no screen: %+v", s.Desktop)
	}

	raw, _ := json.Marshal(proto.Desktop{VNC: true, Version: "RFB 003.008", SecurityTypes: []int{19, 2}})
	answering := map[string]extwire.MachineExtras{"m1": {Desktop: raw, ScreenPort: true}}
	h.ext.report.Store(&extwire.Report{Machines: answering})
	s := m.snapshot()
	if s.Desktop == nil || !s.Desktop.VNC || s.Desktop.Version != "RFB 003.008" || len(s.Desktop.SecurityTypes) != 2 {
		t.Fatalf("the machine row carries the handshake: %+v", s.Desktop)
	}
	if s.Computer != nil || s.Browser != nil {
		t.Fatal("nothing Mac-specific comes with it")
	}
	if !h.screenAllowed(m) || !h.portAllowed(m, screenPort) || h.portAllowed(m, 5901) {
		t.Fatal("no port reported: 5900, and only it, is open through the same relay gate as a Mac's")
	}

	// A VNC server on another port (configured on the node, or display :1): that port is the screen's, 5900 is not.
	raw, _ = json.Marshal(proto.Desktop{VNC: true, Port: 5901, Version: "RFB 003.008"})
	h.ext.report.Store(&extwire.Report{Machines: map[string]extwire.MachineExtras{"m1": {Desktop: raw, ScreenPort: true}}})
	if s := m.snapshot(); s.Desktop == nil || s.Desktop.Port != 5901 {
		t.Fatalf("the port goes to the apps: %+v", s.Desktop)
	}
	if !h.portAllowed(m, 5901) || h.portAllowed(m, screenPort) {
		t.Fatal("only the reported VNC port is open")
	}

	silent, _ := json.Marshal(proto.Desktop{})
	gone := map[string]extwire.MachineExtras{"m1": {Desktop: silent}}
	if machineExtrasEqual(answering, gone) {
		t.Fatal("a desktop that stopped answering is a change the apps hear about (its ScreenPort)")
	}
	h.ext.report.Store(&extwire.Report{Machines: gone})
	if s := m.snapshot(); s.Desktop == nil || s.Desktop.VNC || h.screenAllowed(m) {
		t.Fatalf("no server (or offline): no VNC, the port shut: %+v", s.Desktop)
	}
}
