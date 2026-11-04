import Foundation

/// Keeps Feishu current while the app is open and online. Push: the hub relays Open Lark's realtime events as
/// `lark` (which conversations changed); the inbox and an open chat refresh on them instead of waiting for a poll.
/// Pull: the latest page of each changed conversation goes into the cache its chat paints from, so opening it shows
/// the new messages at once; on (re)connect the first page of the inbox is checked the same way.
/// Conversations go by `LarkConversation.key`: a chat of another Feishu account than the hub's own is apart from the
/// same feed in the hub's own account.
@MainActor
final class LarkSync {
    static let shared = LarkSync()

    static let concurrency = 2
    /// One conversation is fetched at most this often, however busy it is (its last change is still fetched).
    static let minGap: Duration = .seconds(3)
    /// On (re)connect, how many of the most recent conversations are brought up to date.
    static let reconnectCount = 20

    /// An open chat (a listener of one conversation) hears of its changes at most this often: each one has it fetch
    /// and decode its latest page, and a busy group changes more often than that (#674).
    static let chatGap: Duration = .seconds(1)

    private var listeners: [UUID: (key: String?, cont: AsyncStream<Void>.Continuation)] = [:]
    private var gates: [UUID: LarkChangeGate] = [:]
    /// Conversations from the inbox list: a topic group needs its own kind of page, and only listed ones are fetched.
    private var known: [String: LarkConversation] = [:]
    /// The `updatedAt` each conversation had when its page was cached; kept across launches.
    private var fetched: [String: Date]
    private var queue: [String] = []
    private var running = Set<String>()
    private var cooling = Set<String>() // fetched within minGap
    private var dirty = Set<String>()   // changed again while running / cooling
    private let saver = Debouncer(.seconds(2))
    private static let stateName = "lark-sync"

    private init() {
        fetched = StateCache.load(Self.stateName, as: [String: Date].self) ?? [:]
    }

    /// Fires on every relayed change (`key` nil), or on those touching one conversation (its `LarkConversation.key`,
    /// at most once per `chatGap`). Bursts collapse into one.
    func changes(of key: String? = nil) -> AsyncStream<Void> {
        AsyncStream(bufferingPolicy: .bufferingNewest(1)) { cont in
            let id = UUID()
            listeners[id] = (key, cont)
            cont.onTermination = { _ in Task { @MainActor in
                LarkSync.shared.listeners[id] = nil
                LarkSync.shared.gates[id] = nil
            } }
        }
    }

    /// The chat caches were cleared: fetch the recent conversations again.
    func forget() {
        fetched = [:]
        reconnected()
    }

    /// The inbox learned its conversations.
    func know(_ convs: [LarkConversation]) {
        for c in convs { known[c.key] = c }
    }

    /// The hub's `lark` event: feeds of `account` (nil: the hub's own).
    func received(_ feedIDs: [String], account: Int? = nil) {
        let keys = feedIDs.map { LarkConversation.key($0, account: account) }
        for (id, l) in listeners {
            guard let key = l.key else { l.cont.yield(); continue }
            if keys.contains(key) { tell(id) }
        }
        enqueue(keys.filter { known[$0] != nil })
    }

    /// One conversation's listener: told now, or once `chatGap` since it was last told is up.
    private func tell(_ id: UUID) {
        var gate = gates[id] ?? LarkChangeGate(gap: Self.chatGap)
        let now = ContinuousClock.now
        switch gate.arrive(at: now) {
        case .now:
            listeners[id]?.cont.yield()
        case .later(let at):
            Task {
                try? await Task.sleep(until: at)
                guard var g = self.gates[id] else { return }
                g.fired(at: .now)
                self.gates[id] = g
                self.listeners[id]?.cont.yield()
            }
        case .pending:
            break
        }
        gates[id] = gate
    }

    /// The socket came (back) up: whatever happened while away is pulled now.
    func reconnected() {
        for l in listeners.values where l.key == nil { l.cont.yield() }
        Task {
            // A hub without Feishu chats (no Open Lark plugin, `LarkFeatures`) has nothing to pull.
            guard AppModel.shared.larkFeatures.chats, let api = AppModel.shared.api,
                  let r = try? await api.larkConversations() else { return }
            know(r.conversations)
            let stale = r.conversations.prefix(Self.reconnectCount).filter { c in
                guard let at = c.updatedAt else { return false }
                return fetched[c.key].map { $0 < at } ?? true
            }
            enqueue(stale.map(\.key))
        }
    }

    private func enqueue(_ ids: [String]) {
        for id in ids where !isOpen(id) {
            if running.contains(id) || cooling.contains(id) { dirty.insert(id) } else if !queue.contains(id) { queue.append(id) }
        }
        pump()
    }

    /// An open chat keeps itself current (and caches what it shows).
    private func isOpen(_ key: String) -> Bool { listeners.values.contains { $0.key == key } }

    private func pump() {
        while running.count < Self.concurrency, !queue.isEmpty {
            let id = queue.removeFirst()
            guard let conv = known[id], AppModel.shared.live.state == .connected, let api = AppModel.shared.api?.lark(conv.account) else { continue }
            running.insert(id)
            Task {
                if let r = try? await api.larkMessages(conv.id, topic: conv.isTopic ?? false), r.hasNewer != true {
                    StateCache.save(LarkMessage.cacheName(conv), Array(r.messages.suffix(80)))
                    fetched[id] = .now
                    let snapshot = fetched
                    saver.run { StateCache.save(Self.stateName, snapshot) }
                }
                running.remove(id)
                cooling.insert(id)
                pump()
                try? await Task.sleep(for: Self.minGap)
                cooling.remove(id)
                if dirty.remove(id) != nil { enqueue([id]) }
            }
        }
    }
}

/// When a change reaches a listener that wants at most one per `gap`: at once after a quiet spell, else once the gap
/// since the last one is up, the changes meanwhile folded into that one. A value; `LarkChangeGateTests`.
nonisolated struct LarkChangeGate {
    enum When: Equatable { case now, later(ContinuousClock.Instant), pending }
    let gap: Duration
    private var last: ContinuousClock.Instant?
    private var waiting = false

    init(gap: Duration) { self.gap = gap }

    mutating func arrive(at now: ContinuousClock.Instant) -> When {
        if waiting { return .pending }
        if let last, now < last + gap {
            waiting = true
            return .later(last + gap)
        }
        last = now
        return .now
    }

    /// The delayed one went out.
    mutating func fired(at now: ContinuousClock.Instant) {
        waiting = false
        last = now
    }
}
