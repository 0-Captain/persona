import Foundation
import Testing
@testable import Persona
import PersonaWire

/// A scheduled task's own send grant (#18642): a task's `send_grant` is read into sends (chat, its name, the service) and
/// never sent back; Remove sends DELETE …/send-grant with that send's key.
@MainActor
struct SendGrantTests {
    private func object(_ data: Data?) throws -> [String: Any] {
        let bytes = try #require(data)
        return try #require(try JSONSerialization.jsonObject(with: bytes) as? [String: Any])
    }

    @Test func aTaskReadsItsSendGrantAndNeverSendsIt() throws {
        let json = #"{"id":"t1","title":"Weekly reminder","prompt":"p","repeat":"daily","time":"09:00","enabled":true,"send_grant":{"basis":"x","granted_at":"2026-11-10T09:00:00Z","sends":[{"key":"ex||POST /conversations/oc_a/messages","gate":"ex","chat":"oc_a","route":"POST /conversations/oc_a/messages","chat_name":"Team","title":"Lark","account":"2","machine":"m1"},{"key":"ex||POST /conversations/oc_b/messages","gate":"ex","chat":"oc_b","route":"POST /conversations/oc_b/messages"},{"key":"","chat":"oc_c"}]}}"#
        let task = try JSON.decoder.decode(APIClient.ScheduledTask.self, from: Data(json.utf8))
        let sends = try #require(task.sendGrant?.sends)
        #expect(sends.map(\.key) == ["ex||POST /conversations/oc_a/messages", "ex||POST /conversations/oc_b/messages"])
        #expect(sends[0].place == "Team" && sends[0].service == "Lark")
        #expect(sends[0].account == "2" && sends[0].machine == "m1")
        #expect(sends[1].account == nil && sends[1].machine == nil)
        #expect(sends[1].place == "oc_b" && sends[1].service == "ex")
        #expect(task.sendGrant?.grantedAt != nil)

        let none = try JSON.decoder.decode(APIClient.ScheduledTask.self, from: Data(#"{"id":"t2","prompt":"p"}"#.utf8))
        #expect(none.sendGrant == nil)

        let body = try object(JSON.encoder.encode(task))
        #expect(body["send_grant"] == nil)
    }

    @Test func removeSendsTheKeyAndReadsTheTaskBack() async throws {
        let hub = FakeHub()
        hub.on("DELETE", "/api/v1/assistant/tasks/t1/send-grant",
               json: #"{"task":{"id":"t1","prompt":"p","repeat":"daily","send_grant":{"sends":[{"key":"ex||POST /conversations/oc_b/messages","gate":"ex","chat":"oc_b","route":"POST /conversations/oc_b/messages"}]}}}"#)
        let task = try await hub.client.revokeSendGrant(task: "t1", key: "ex||POST /conversations/oc_a/messages")
        #expect(task.sendGrant?.sends.map(\.chat) == ["oc_b"])
        let sent = hub.sent("DELETE", "/api/v1/assistant/tasks/t1/send-grant")
        #expect(sent.count == 1)
        #expect(try object(sent[0].body)["key"] as? String == "ex||POST /conversations/oc_a/messages")
    }

    @Test func theLedgerNamesASendGrantsSend() {
        let a = SentText.allowedBy(SentLetThrough(kind: "routine_grant"))
        #expect(a.label == "此定时任务已获允许" && a.tone == .neutral) // i18n-ignore
    }
}
