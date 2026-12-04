import Foundation
import Testing

@testable import PersonaWire

/// The node's machine problems in the latest sample (#20496, docs/server/machines.md "Health problems"): decoded from
/// any hub, old or new, and shown with the node's severity.
@Suite struct MachineProblemTests {
    private func sample(_ problems: String?) throws -> MetricSample {
        let tail = problems.map { #","problems":\#($0)"# } ?? ""
        let json = #"{"t":1790003600,"mem_used":50,"mem_total":100,"swap_used":0,"swap_total":0,"disk_used":10,"disk_total":100\#(tail)}"#
        return try JSONDecoder().decode(MetricSample.self, from: Data(json.utf8))
    }

    private func problem(_ kind: String, _ severity: String, used: Int64, limit: Int64, culprit: String? = nil) -> MachineProblem {
        MachineProblem(kind: kind, severity: severity, used: used, limit: limit, culprit: culprit, culpritCount: culprit == nil ? nil : 912)
    }

    @Test func decodesTheNodesProblems() throws {
        let s = try sample(#"""
        [{"kind":"disk","severity":"critical","used":107000000000,"limit":107374182400,"mount":"/","holds":["persona","home","system"]},
         {"kind":"processes","severity":"warning","used":2410,"limit":2666,"culprit":"Helper","culprit_count":312},
         {"kind":"open_files","severity":"warning","used":9310,"limit":10240}]
        """#)
        let p = try #require(s.problems)
        #expect(p.map(\.knownKind) == [.disk, .processes, .openFiles])
        #expect(p[0].mount == "/" && p[0].holds == ["persona", "home", "system"] && p[0].free == 374_182_400)
        #expect(p[1].culprit == "Helper" && p[1].culpritCount == 312 && p[1].level == .warning)
        #expect(p[2].share == 9310.0 / 10240.0)
    }

    /// Older nodes and hubs send none, and nothing new in a problem breaks the sample around it.
    @Test func olderHubsAndUnknownValuesStillDecode() throws {
        #expect(try sample(nil).problems == nil)
        #expect(try sample("null").problems == nil)
        #expect(try sample("[]").problems == [])
        let s = try sample(#"""
        [{"kind":"inodes","severity":"warning","used":1,"limit":2},
         {"kind":"processes","severity":"dire","used":2666,"limit":2666},
         {"kind":"processes","severity":"critical","used":"many","limit":2666.0,"culprit":7},
         "not a problem"]
        """#)
        let p = try #require(s.problems)
        #expect(p.count == 4)
        #expect(p[0].knownKind == nil)
        #expect(p[1].level == nil)
        #expect(p[2].used == 0 && p[2].limit == 2666 && p[2].culprit == nil)
        #expect(p[3].kind.isEmpty)
        // Nothing shows for an unknown kind, an unknown severity or no problem at all.
        #expect(MetricAlert.of(MetricSample(t: 0, memUsed: 0, memTotal: 0, swapUsed: 0, swapTotal: 0, diskUsed: 0, diskTotal: 0,
                                            problems: [p[0], p[1], p[3]]), cores: nil).isEmpty)
    }

    /// The node's severity, not a threshold of the app's: processes and open files first, then the percentages.
    @Test func problemsAreAlertsWithTheNodesSeverity() {
        let s = MetricSample(t: 0, cpu: 95, memUsed: 10, memTotal: 100, swapUsed: 0, swapTotal: 0, diskUsed: 10, diskTotal: 100,
                             problems: [problem("open_files", "warning", used: 9310, limit: 10240),
                                        problem("processes", "critical", used: 2666, limit: 2666, culprit: "ExampleHelper")])
        let alerts = MetricAlert.of(s, cores: nil)
        #expect(alerts.map(\.kind) == [.processes, .cpu, .openFiles])
        #expect(alerts.map(\.level) == [.critical, .critical, .warning])
        #expect(alerts[0].problem?.culprit == "ExampleHelper")
        #expect(alerts[2].problem?.used == 9310)
        // No limit: nothing to measure against, so nothing to show.
        #expect(MetricAlert(problem: problem("processes", "critical", used: 5, limit: 0)) == nil)
    }

    /// One full disk among large empty ones: the node's problem stands in for the percentage of every disk added up.
    @Test func aDiskProblemReplacesTheDiskPercentage() throws {
        var s = MetricSample(t: 0, memUsed: 10, memTotal: 100, swapUsed: 0, swapTotal: 0, diskUsed: 10, diskTotal: 100,
                             problems: [problem("disk", "critical", used: 459 << 30, limit: 460 << 30)])
        var alerts = MetricAlert.of(s, cores: nil)
        #expect(alerts.count == 1)
        let disk = try #require(alerts.first)
        #expect(disk.kind == .disk && disk.level == .critical && disk.problem?.free == 1 << 30)
        #expect(disk.label.contains(MetricFormat.bytes(Int64(1 << 30))))
        // A warning from the node wins over a critical percentage: the node knows the disk; the sum does not.
        s.diskUsed = 95
        s.problems = [problem("disk", "warning", used: 400 << 30, limit: 460 << 30)]
        alerts = MetricAlert.of(s, cores: nil)
        #expect(alerts.map(\.level) == [.warning] && alerts.first?.problem != nil)
        // Without one, the percentage as before.
        s.problems = nil
        #expect(MetricAlert.of(s, cores: nil).map { $0.problem == nil && $0.level == .critical } == [true])
    }

    /// Two problems of one kind (two disks): the worse one, by severity and then by the room left.
    @Test func theWorseOfAKind() {
        let s = MetricSample(t: 0, memUsed: 10, memTotal: 100, swapUsed: 0, swapTotal: 0, diskUsed: 10, diskTotal: 100,
                             problems: [problem("disk", "warning", used: 90 << 30, limit: 100 << 30),
                                        problem("disk", "warning", used: 499 << 30, limit: 500 << 30),
                                        problem("disk", "warning", used: 18 << 30, limit: 20 << 30)])
        #expect(MetricAlert.of(s, cores: nil).map { $0.problem?.free } == [1 << 30])
        let worse = MetricSample(t: 0, memUsed: 10, memTotal: 100, swapUsed: 0, swapTotal: 0, diskUsed: 10, diskTotal: 100,
                                 problems: [problem("disk", "warning", used: 499 << 30, limit: 500 << 30),
                                            problem("disk", "critical", used: 19 << 30, limit: 20 << 30)])
        #expect(MetricAlert.of(worse, cores: nil).map(\.level) == [.critical])
    }

    @Test func countAgainstItsLimit() {
        #expect(MetricFormat.ofLimit(2666, 2666).contains(Int64(2666).formatted()))
    }
}
