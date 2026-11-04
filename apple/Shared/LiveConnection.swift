import Foundation
import Observation

/// One message of a terminal stream (docs/protocol.md「终端流」).
nonisolated enum TerminalEvent: Sendable {
    /// VT bytes for a cols × rows grid; a full one is the whole screen.
    case frame(epoch: String, seq: Int, full: Bool, cols: Int, rows: Int, data: Data)
    /// The hub dropped the stream; unsupported: read the screen instead of subscribing again.
    case ended(String, unsupported: Bool)
    /// The WebSocket connected again: subscribe again (continuing from the last frame).
    case reconnected
    /// How driving the terminal at the phone's size went (docs/terminal.md): active (cols × rows), busy (another
    /// program holds it: ask before taking over), taken / lost (back to watching), unsupported (only watching).
    case control(state: String, cols: Int?, rows: Int?, why: String?)
}

/// A plugin's badge on an entry it put in the main navigation: a number or a short word, in one of the tones.
nonisolated struct PluginBadge: Codable, Hashable, Sendable {
    var text: String
    /// neutral | positive | caution | danger; anything else reads as neutral.
    var tone: String?
}

nonisolated enum ServerEvent: Sendable {
    /// features: what the hub supports beyond the first protocol (proto.Features); which hub it is and its group
    /// (docs/plan-hub-mesh.md 2.6); its build and protocol (docs/hub-update.md).
    case hello(HubHello)
    case machines([Machine])
    case sessions(machineID: String, [Session])
    /// What changed in a machine's list since the last (a hub that has `sessions_delta`, asked for on connect): the
    /// sessions new or different, whole, and the ids gone (docs/protocol.md「会话增量」).
    case sessionsDelta(machineID: String, upsert: [Session], remove: [String])
    /// hasMore is nil when the event cannot know (a catch-up after since_seq): only pages from the end tell. moreAfter:
    /// the hub capped a catch-up, more came after these.
    case items(SessionKey, [Item], backlog: Bool, hasMore: Bool?, span: ItemSpan, moreAfter: Bool)
    case screen(SessionKey, text: String, status: SessionStatus)
    case delta(SessionKey, text: String)
    case interaction(Interaction)
    case interactionResolved(String)
    case toolCall(callID: String, name: String, args: JSONValue)
    case hookEvent(SessionKey, event: String, message: String?, lastText: String?)
    /// Transcripts that grew on a machine (session id → rev): pull them before they are opened.
    case revs(machineID: String, [String: Int64])
    /// Feishu conversations with new or changed messages (Open Lark's realtime events, relayed by the hub); account:
    /// the Feishu account they are in when it is not the hub's own (`ol_account`).
    case lark(feedIDs: [String], settingsChanged: Bool, account: Int?)
    /// Personal agent sessions (Open Lark agent-bridge, hub/agents.go) that changed: `<source>:<sessionKey>` ids, empty
    /// for "something changed, re-pull the list".
    case agents(sessionIDs: [String])
    /// The unified inbox changed (hub/inbox.go): pull it.
    case inbox
    /// The Fleet Live Activity's content changed (hub/liveactivity.go).
    case fleet(FleetState)
    /// The hub updating itself: checking, downloading, waiting for idle, restarting… (docs/hub-update.md).
    case hubUpdate(HubUpdateStatus)
    /// The desktop apps connected to the hub now (sent on connect and whenever one comes or goes).
    case desktops([DesktopDevice])
    /// Tasks from an assistant conversation (docs/unified-entry.md): the todos changed (pull them), a conversation's
    /// feed grew, a plan changed.
    case todos
    case assistantFeed(FeedItem)
    case taskPlan(TaskPlan)
    case terminal(SessionKey, TerminalEvent)
    /// A plugin changed the badge on one of its main-navigation entries (docs/plugins.md「UI 插槽」角标): nil clears it.
    case pluginBadge(plugin: String, id: String, badge: PluginBadge?)
    case error(SessionKey?, String)

    private struct Envelope: Decodable {
        var type: String
        var machineID: String?
        var sessionID: String?
        var machines: [Machine]?
        var sessions: [Session]?
        var upsert: [Session]?
        var remove: [String]?
        var items: [Item]?
        var backlog: Bool?
        var hasMore: Bool?
        var moreAfter: Bool?
        var history: String?
        var fromSeq: Int?
        var toSeq: Int?
        var text: String?
        var status: SessionStatus?
        var interaction: Interaction?
        var id: String?
        var callID: String?
        var name: String?
        var args: JSONValue?
        var event: String?
        var message: String?
        var lastAssistantMessage: String?
        var error: String?
        var revs: [String: Int64]?
        var feedIDs: [String]?
        var settingsChanged: Bool?
        var olAccount: Int?
        var sessionIDs: [String]?
        var fleet: FleetState?
        var desktops: [DesktopDevice]?
        var features: [String]?
        var channel: String?
        var build: Int64?
        var protocolVersion: Int?
        var minAppBuild: Int?
        var update: HubUpdateStatus?
        var epoch: String?
        var seq: Int?
        var full: Bool?
        var cols: Int?
        var rows: Int?
        var data: String?
        var unsupported: Bool?
        var state: String?
        var hubID: String?
        var hubName: String?
        var mesh: MeshField?
        var item: FeedItem?
        var plan: TaskPlan?
        var plugin: String?
        var badge: PluginBadge?

        enum CodingKeys: String, CodingKey {
            case type, machines, sessions, upsert, remove, items, backlog, text, status, interaction, id, name, args, event, message, error, revs, fleet, history
            case features, epoch, seq, full, cols, rows, data, unsupported, state, desktops, mesh, channel, build, update, item, plan
            case plugin, badge
            case hubID = "hub_id", hubName = "hub_name", protocolVersion = "protocol", minAppBuild = "min_app_build"
            case settingsChanged = "settings_changed", olAccount = "ol_account"
            case machineID = "machine_id", sessionID = "session_id", hasMore = "has_more", callID = "call_id",
                 moreAfter = "more_after", fromSeq = "from_seq", toSeq = "to_seq",
                 lastAssistantMessage = "last_assistant_message", feedIDs = "feed_ids", sessionIDs = "session_ids"
        }
    }

    /// The hello's `mesh`; anything else there is no mesh rather than a lost hello.
    private struct MeshField: Decodable {
        var hubs: [MeshHub]?
        enum CodingKeys: String, CodingKey { case hubs }
        init(from decoder: Decoder) throws {
            hubs = (try? decoder.container(keyedBy: CodingKeys.self)).flatMap { try? $0.decodeIfPresent([MeshHub].self, forKey: .hubs) }
        }
    }

    static func decode(_ data: Data) -> ServerEvent? {
        guard let e = try? JSON.decoder.decode(Envelope.self, from: data) else { return nil }
        let key = e.machineID.flatMap { m in e.sessionID.map { SessionKey(machineID: m, sessionID: $0) } }
        switch e.type {
        case "hello": return .hello(HubHello(features: e.features ?? [], hubID: e.hubID, hubName: e.hubName, mesh: e.mesh?.hubs,
                                             channel: e.channel, build: e.build, protocolVersion: e.protocolVersion,
                                             minAppBuild: e.minAppBuild))
        case "hub_update": return e.update.map { .hubUpdate($0) }
        case "machines": return e.machines.map { .machines($0) }
        case "sessions":
            guard let m = e.machineID else { return nil }
            return .sessions(machineID: m, (e.sessions ?? []).map { var s = $0; s.machineID = m; return s })
        case "sessions_delta":
            guard let m = e.machineID else { return nil }
            return .sessionsDelta(machineID: m, upsert: (e.upsert ?? []).map { var s = $0; s.machineID = m; return s }, remove: e.remove ?? [])
        case "items":
            guard let key else { return nil }
            return .items(key, e.items ?? [], backlog: e.backlog ?? false, hasMore: e.hasMore,
                          span: ItemSpan(history: e.history, from: e.fromSeq, to: e.toSeq), moreAfter: e.moreAfter ?? false)
        case "screen":
            guard let key else { return nil }
            return .screen(key, text: e.text ?? "", status: e.status ?? .unknown)
        case "delta":
            guard let key else { return nil }
            return .delta(key, text: e.text ?? "")
        case "interaction": return e.interaction.map { .interaction($0) }
        case "interaction_resolved": return e.id.map { .interactionResolved($0) }
        case "tool_call":
            guard let id = e.callID, let name = e.name else { return nil }
            return .toolCall(callID: id, name: name, args: e.args ?? .object([:]))
        case "hook_event":
            guard let key else { return nil }
            return .hookEvent(key, event: e.event ?? "", message: e.message, lastText: e.lastAssistantMessage)
        case "error": return .error(key, e.error ?? "未知错误")
        case "revs":
            guard let m = e.machineID, let revs = e.revs else { return nil }
            return .revs(machineID: m, revs)
        case "lark": return .lark(feedIDs: e.feedIDs ?? [], settingsChanged: e.settingsChanged ?? false, account: e.olAccount)
        case "agents": return .agents(sessionIDs: e.sessionIDs ?? [])
        // the list prefs changed on another device: a non-session id wakes only the lists, which re-pull the prefs
        case "agents.prefs": return .agents(sessionIDs: ["agents.prefs"])
        case "inbox": return .inbox
        case "todos": return .todos
        case "assistant_feed": return e.item.map { .assistantFeed($0) }
        case "task_plan": return e.plan.map { .taskPlan($0) }
        case "fleet": return e.fleet.map { .fleet($0) }
        case "desktops": return .desktops(e.desktops ?? [])
        case "terminal":
            guard let key else { return nil }
            if let error = e.error { return .terminal(key, .ended(error, unsupported: e.unsupported ?? false)) }
            guard let epoch = e.epoch, let seq = e.seq, let data = e.data.flatMap({ Data(base64Encoded: $0) }) else { return nil }
            return .terminal(key, .frame(epoch: epoch, seq: seq, full: e.full ?? false, cols: e.cols ?? 0, rows: e.rows ?? 0, data: data))
        case "plugin_ui":
            guard let plugin = e.plugin, let id = e.id else { return nil }
            return .pluginBadge(plugin: plugin, id: id, badge: e.badge.flatMap { $0.text.isEmpty ? nil : $0 })
        case "terminal_control":
            guard let key, let state = e.state else { return nil }
            return .terminal(key, .control(state: state, cols: e.cols, rows: e.rows, why: e.error))
        default: return nil
        }
    }
}

nonisolated extension ServerEvent {
    /// The event with the group of the connection it came on (docs/multi-hub.md) on every key, session, machine and
    /// interaction in it. The default group's events are left as they are.
    func stamped(_ group: String) -> ServerEvent {
        guard !group.isEmpty else { return self }
        func k(_ key: SessionKey) -> SessionKey { var key = key; key.group = group; return key }
        switch self {
        case .machines(let list): return .machines(list.map { var m = $0; m.group = group; return m })
        case .sessions(let machine, let list): return .sessions(machineID: machine, list.map { var s = $0; s.group = group; return s })
        case .items(let key, let items, let backlog, let hasMore, let span, let moreAfter):
            return .items(k(key), items, backlog: backlog, hasMore: hasMore, span: span, moreAfter: moreAfter)
        case .screen(let key, let text, let status): return .screen(k(key), text: text, status: status)
        case .delta(let key, let text): return .delta(k(key), text: text)
        case .interaction(let ix): var ix = ix; ix.group = group; return .interaction(ix)
        case .hookEvent(let key, let event, let message, let lastText):
            return .hookEvent(k(key), event: event, message: message, lastText: lastText)
        case .terminal(let key, let event): return .terminal(k(key), event)
        case .error(let key, let message): return .error(key.map(k), message)
        case .sessionsDelta(let machine, let upsert, let remove):
            return .sessionsDelta(machineID: machine, upsert: upsert.map { var s = $0; s.group = group; return s }, remove: remove)
        case .hello, .interactionResolved, .toolCall, .revs, .lark, .agents, .inbox, .fleet, .hubUpdate, .desktops, .todos,
             .assistantFeed, .taskPlan, .pluginBadge: return self
        }
    }
}

/// The 体验模式 hub's end of the socket (Persona/App/DemoHub.swift): what the app sends goes to `receive`, and it
/// answers through `deliver` with the same JSON a hub sends.
protocol LocalSocket: AnyObject {
    func open(deliver: @escaping (Data) -> Void)
    func receive(_ message: [String: Any])
    func close()
}

/// The app's WebSocket to the hub: reconnects with backoff and replays subscriptions.
@Observable
final class LiveConnection {
    enum State: Equatable {
        case idle, connecting, connected
        case failed(String)
    }

    private(set) var state: State = .idle { didSet { if state != oldValue { onChange?() } } }
    /// Connected, but a ping has gone unanswered for `slowAfter`, or its pong came that late: a weak or stalled
    /// network. Only a prompt pong clears it (a late one alone made the title flip every ping), and pings go every
    /// `slowPingEvery` meanwhile. The socket is only declared dead after `deadAfter`; until then the app says
    /// 连接中… (ConnectionStatus).
    private(set) var stalled = false { didSet { if stalled != oldValue { onChange?() } } }
    /// Round trip of the last answered ping.
    private(set) var rtt: TimeInterval?
    /// When the next attempt starts while the hub is out of reach.
    private(set) var nextTry: Date?
    /// The socket went while connected and is not back yet (docs/hub-restart.md): nil once it is, or after
    /// `disconnect`.
    private(set) var drop: LinkDrop?
    /// Within the drop's grace (8 s, 30 s after the hub said it was restarting): the app keeps looking connected and
    /// writes keep trying instead of waiting in the outbox. Off once connected again, or when the grace runs out.
    private(set) var inGrace = false { didSet { if inGrace != oldValue { onChange?() } } }
    /// The grace ran out without the socket coming back: the titles say so right away (no second delay on top).
    private(set) var graceOver = false
    /// Connected, or dropped a moment ago and coming back: what the app shows as "connected".
    var looksConnected: Bool { state == .connected || inGrace }
    /// A write may go now: connected and answering, or in a drop's grace (it keeps trying through the gap; after the
    /// grace it waits in the outbox).
    var takesWrites: Bool { (state == .connected && !stalled) || inGrace }
    /// This connection's hello resumed the hub's broadcast stream (`resumed: true`): it replays what this app missed,
    /// so nothing needs fetching again (AppModel.didConnect). Set before `onConnected`.
    @ObservationIgnored private(set) var resumed = false
    /// Where the app is in the hub's numbered broadcasts: kept across reconnects, cleared with another hub.
    @ObservationIgnored private(set) var cursor = EventCursor()
    @ObservationIgnored var onEvent: ((ServerEvent) -> Void)?
    /// The state or `stalled` changed.
    @ObservationIgnored var onChange: (() -> Void)?
    @ObservationIgnored var prepareEvent: (@Sendable (ServerEvent) -> Void)?
    @ObservationIgnored var onConnected: (() -> Void)?
    /// Picks where each attempt goes when a group has several hubs (HubRoute, docs/multi-hub.md「选路」): asked before
    /// every attempt; nil keeps the config given to `connect`.
    @ObservationIgnored var route: (@MainActor () async -> ServerConfig?)?

    @ObservationIgnored private var config: ServerConfig?
    /// Where the socket goes (or went last): the config given to `connect`, or the one `route` picked.
    var currentConfig: ServerConfig? { config }
    @ObservationIgnored private var task: URLSessionWebSocketTask?
    /// The demo config's socket, made by `makeLocal` (DemoHub registers it at launch).
    @ObservationIgnored private var local: LocalSocket?
    @ObservationIgnored static var makeLocal: (() -> LocalSocket)?
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var backoff: TimeInterval = 1
    /// The hub said `hub_restarting` on this socket: its close is a restart whatever the close code.
    @ObservationIgnored private var restartNotice = false
    /// Attempts since the drop: in the quick phase after a restart, and after it (LinkDrop.retryDelay).
    @ObservationIgnored private var fastTries = 0
    @ObservationIgnored private var tries = 0
    /// The heartbeat gave up on a quiet socket: our own close, not the hub's 1001.
    @ObservationIgnored private var closedQuiet = false
    @ObservationIgnored private let session = URLSession(configuration: .default)
    /// When the hub last answered (any message or a pong): a socket that went quiet on a network change can sit
    /// "connected" forever, and the chat would silently stop updating.
    @ObservationIgnored private var lastHeard = Date.distantPast
    static let pingEvery: Duration = .seconds(20)
    static let deadAfter: TimeInterval = 45
    static let slowAfter: TimeInterval = 5
    static let slowPingEvery: Duration = .seconds(5)
    @ObservationIgnored private var lastPong = Date.distantPast
    /// The app is in the background: nothing opens the socket (a reconnect after a failure, the network coming back, a
    /// refresh finishing) but `wake()`, for a silent push. iOS suspends an app with its socket open, and the hub takes
    /// a connected phone for an open app: no wake push for its phone_* calls, no Live Activity pushes (it draws its
    /// own), until the pings time out.
    @ObservationIgnored var suspended = false

    func connect(_ config: ServerConfig) {
        if config != self.config { cursor = EventCursor() } // another hub or pairing: its stream is not ours
        self.config = config
        backoff = 1
        open()
    }

    func disconnect() {
        generation += 1
        task?.cancel(with: .goingAway, reason: nil)
        task = nil
        local?.close()
        local = nil
        endDrop()
        state = .idle
        stalled = false
        nextTry = nil
    }

    /// A silent push (`jarvis_wake`) in the background: connect for the hub's call, though suspended.
    func wake() {
        suspended = false
        ensureConnected()
    }

    /// Reconnect now if the socket is down (e.g. app came to foreground).
    func ensureConnected() {
        guard config != nil else { return }
        if state != .connected && state != .connecting { backoff = 1; open() }
    }

    /// The network came back or the user asked: try right away instead of after the backoff (up to 20 s), and also
    /// replace an attempt that hangs. A socket that works is left alone.
    func reconnectNow() {
        guard config != nil else { return }
        backoff = 1
        if state != .connected || stalled { open() }
    }

    /// The group's center answers again while the socket is on a member (AppModel.watchCenter): open a new socket,
    /// which asks `route` first and so goes to the center. Nothing while suspended or with no route to ask.
    func reroute() {
        guard config != nil, route != nil, !suspended else { return }
        backoff = 1
        open()
    }

    /// The network path changed (Wi-Fi to cellular): a socket on the old interface goes quiet without failing. Ping
    /// now, so a dead one shows as stalled in seconds instead of at the next heartbeat.
    func probe() {
        guard let task, state == .connected else { return }
        ping(task, generation)
    }

    private func open() {
        guard let config, !suspended else { return }
        generation += 1
        let gen = generation
        task?.cancel(with: .goingAway, reason: nil)
        local?.close()
        local = nil
        if config.isDemo {
            openLocal(gen)
            return
        }
        guard let route else { openSocket(config, gen); return }
        state = .connecting
        stalled = false
        nextTry = nil
        Task { @MainActor [weak self] in
            let picked = await route()
            guard let self, gen == self.generation, !self.suspended else { return }
            if let picked, picked != self.config {
                self.config = picked
                self.onRoute?(picked)
            }
            self.openSocket(self.config ?? config, gen)
        }
    }

    /// The hub `route` picked for the next attempt.
    @ObservationIgnored var onRoute: ((ServerConfig) -> Void)?

    private func openSocket(_ config: ServerConfig, _ gen: Int) {
        var comps = URLComponents(url: config.url.appending(path: "/api/v1/ws"), resolvingAgainstBaseURL: false)!
        comps.scheme = config.url.scheme == "https" ? "wss" : "ws"
        comps.queryItems = Self.queryItems(cursor)
        var req = URLRequest(url: HubTransport.resolve(comps.url!, hub: config.url))
        req.setValue("Bearer \(config.token)", forHTTPHeaderField: "Authorization")
        req.timeoutInterval = 15
        resumed = false // until this socket's hello says so
        let t = session.webSocketTask(with: req)
        t.maximumMessageSize = 64 << 20
        task = t
        state = .connecting
        stalled = false
        nextTry = nil
        t.resume()
        receive(t, gen)
        heartbeat(t, gen)
    }

    /// The socket URL's query: session lists as deltas (an older hub ignores the question and sends whole lists), and
    /// where to resume the broadcasts from once a hello gave a stream.
    static func queryItems(_ cursor: EventCursor) -> [URLQueryItem] {
        [URLQueryItem(name: "features", value: "sessions_delta")] + cursor.queryItems
    }

    private func heartbeat(_ t: URLSessionWebSocketTask, _ gen: Int) {
        Task { @MainActor [weak self] in
            while true {
                try? await Task.sleep(for: self?.stalled == true ? Self.slowPingEvery : Self.pingEvery)
                guard let self, gen == self.generation else { return }
                guard self.state == .connected else { continue }
                if Date.now.timeIntervalSince(self.lastHeard) > Self.deadAfter {
                    self.closedQuiet = true
                    t.cancel(with: .goingAway, reason: nil) // its receive fails and schedules the reconnect
                    return
                }
                self.ping(t, gen)
            }
        }
    }

    /// One ping: its pong refreshes `lastHeard` and the round trip, and decides `stalled`; no answer within
    /// `slowAfter` marks the link stalled.
    private func ping(_ t: URLSessionWebSocketTask, _ gen: Int) {
        let sent = Date.now
        t.sendPing { [weak self] error in
            guard error == nil else { return }
            Task { @MainActor in
                guard let self, gen == self.generation else { return }
                let rtt = Date.now.timeIntervalSince(sent)
                self.lastHeard = .now
                self.lastPong = .now
                self.rtt = rtt
                self.stalled = rtt > Self.slowAfter
            }
        }
        Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(Self.slowAfter))
            guard let self, gen == self.generation, self.state == .connected, self.lastPong < sent else { return }
            self.stalled = true
        }
    }

    private func receive(_ t: URLSessionWebSocketTask, _ gen: Int) {
        let prepare = prepareEvent
        t.receive { [weak self, prepare] result in
            // Decode here, off the main thread: session lists are large and arrive every second while agents
            // work (decoding them on the main thread showed up in scrolling profiles).
            let data: Data? = switch result {
            case .success(.string(let s)): s.data(using: .utf8)
            case .success(.data(let d)): d
            default: nil
            }
            let event = data.flatMap(ServerEvent.decode)
            let meta = data.map(FrameMeta.read) ?? FrameMeta()
            if let event { prepare?(event) }
            Task { @MainActor in
                guard let self, gen == self.generation else { return }
                switch result {
                case .success:
                    self.lastHeard = .now
                    let first = self.state != .connected
                    if first { self.endDrop() }
                    self.note(meta) // before onConnected: it reads whether this hello resumed
                    if first {
                        self.state = .connected
                        self.backoff = 1
                        self.onConnected?()
                    }
                    if let event { self.onEvent?(event) }
                    self.receive(t, gen)
                case .failure(let err):
                    let planned = self.restartNotice || (!self.closedQuiet && t.closeCode == .goingAway)
                    self.dropped(restart: planned)
                    self.state = .failed(err.localizedDescription)
                    self.stalled = false
                    self.scheduleReconnect(gen)
                }
            }
        }
    }

    /// 体验模式: no network, no heartbeat; the made-up hub's messages arrive like a socket's.
    private func openLocal(_ gen: Int) {
        guard let make = Self.makeLocal else {
            state = .failed("体验模式不可用")
            return
        }
        let socket = make()
        local = socket
        state = .connecting
        let prepare = prepareEvent
        socket.open { [weak self] data in
            guard let self, gen == self.generation, let event = ServerEvent.decode(data) else { return }
            prepare?(event)
            if self.state != .connected {
                self.state = .connected
                self.onConnected?()
            }
            self.lastHeard = .now
            self.onEvent?(event)
        }
    }

    /// What a message says about the connection: the broadcast stream's place, whether this hello resumed it, a
    /// restart coming.
    private func note(_ meta: FrameMeta) {
        if meta.type == "hello" {
            resumed = meta.resumed && meta.eventStream != nil && meta.eventStream == cursor.stream
            cursor = cursor.afterHello(stream: meta.eventStream, seq: meta.eventSeq, resumed: resumed)
        } else {
            cursor = cursor.afterEvent(meta.eventSeq)
        }
        if meta.isRestarting { restartNotice = true }
    }

    /// The socket failed. One that was connected starts a drop and its grace (a planned restart: the longer one);
    /// a failed attempt during a drop keeps it.
    private func dropped(restart: Bool) {
        restartNotice = false
        closedQuiet = false
        if drop == nil, state == .connected {
            let d = LinkDrop(at: .now, restart: restart)
            drop = d
            fastTries = 0
            tries = 0
            graceOver = false
            inGrace = true
            Task { @MainActor [weak self] in
                // Until this drop's grace is over, however long it is by then (a restart can lengthen it).
                while let self, let now = self.drop, now.at == d.at, self.state != .connected {
                    let left = now.graceUntil.timeIntervalSinceNow
                    guard left > 0 else {
                        self.graceOver = true
                        self.inGrace = false
                        return
                    }
                    try? await Task.sleep(for: .seconds(left))
                }
            }
        } else if restart, var d = drop, !d.restart {
            d.restart = true // the hub said so on a socket that came back only for a moment: the longer grace
            drop = d
        }
    }

    private func endDrop() {
        drop = nil
        graceOver = false
        inGrace = false
        restartNotice = false
        closedQuiet = false
    }

    private func scheduleReconnect(_ gen: Int) {
        let delay: TimeInterval
        if let drop {
            let since = Date.now.timeIntervalSince(drop.at)
            let fast = drop.restart && since < LinkDrop.restartFast
            delay = LinkDrop.retryDelay(attempt: fast ? fastTries : tries, restart: drop.restart, sinceDrop: since,
                                        rand: Double.random(in: 0..<1))
            if fast { fastTries += 1 } else { tries += 1 }
        } else {
            delay = backoff
            backoff = min(backoff * 2, 20)
        }
        nextTry = .now + delay
        Task { @MainActor in
            try? await Task.sleep(for: .seconds(delay))
            guard gen == self.generation else { return }
            self.open()
        }
    }

    func send(_ object: [String: Any]) {
        if let local {
            local.receive(object)
            return
        }
        guard let task, state == .connected,
              let data = try? JSONSerialization.data(withJSONObject: object),
              let s = String(data: data, encoding: .utf8) else { return }
        task.send(.string(s)) { _ in }
    }

    func send<T: Encodable>(encodable: T) {
        if let local {
            if let data = try? JSON.encoder.encode(encodable), let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                local.receive(object)
            }
            return
        }
        guard let task, state == .connected, let data = try? JSON.encoder.encode(encodable),
              let s = String(data: data, encoding: .utf8) else { return }
        task.send(.string(s)) { _ in }
    }
}
