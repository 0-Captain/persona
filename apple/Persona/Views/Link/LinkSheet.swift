import BeautifulUI
import SwiftUI
#if canImport(UIKit)
import UIKit
#endif
import WebKit

// Links open inside the app, Telegram-style (CLAUDE.md): a sheet that rises to 60%, drags up to full screen and down
// to close, with the chat behind it still usable. Feishu docs open in the native reader and 字节圈 links as the post
// (FeishuLinks.route); any other page in a
// WKWebView taken from a pool that preloads the links of the latest answers. Text selected on a page can go to the
// agent as an edit request (AI 修改) or ride along with the next message (作为上下文), both as <jarvis-context>.

/// A piece of a page the user picked, carried in a message as
/// `<jarvis-context kind="context|edit" title="…" url="…">text</jarvis-context>`.
nonisolated struct ContextRef: Identifiable, Hashable, Sendable {
    var id = UUID()
    var kind: String // "context" | "edit"
    var title: String
    var url: String
    var text: String

    var host: String { URL(string: url)?.host ?? url }

    var xml: String {
        func esc(_ s: String) -> String {
            s.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "\"", with: "&quot;")
                .replacingOccurrences(of: "<", with: "&lt;").replacingOccurrences(of: ">", with: "&gt;")
        }
        return "<jarvis-context kind=\"\(kind)\" title=\"\(esc(title))\" url=\"\(esc(url))\">\n\(text.replacingOccurrences(of: "</jarvis-context>", with: ""))\n</jarvis-context>"
    }

    private static let tagRe = try! NSRegularExpression(
        pattern: #"<jarvis-context\s+kind="([^"]*)"\s+title="([^"]*)"\s+url="([^"]*)">\s*([\s\S]*?)\s*</jarvis-context>\s*"#)

    /// The contexts in a message and the message without them.
    private static let memo = TextMemo<(refs: [ContextRef], rest: String)>()

    static func parse(_ text: String) -> (refs: [ContextRef], rest: String) { memo(text, scan) }

    private static func scan(_ text: String) -> (refs: [ContextRef], rest: String) {
        let ns = text as NSString
        var refs: [ContextRef] = []
        for m in tagRe.matches(in: text, range: NSRange(location: 0, length: ns.length)) {
            func g(_ i: Int) -> String {
                ns.substring(with: m.range(at: i)).replacingOccurrences(of: "&quot;", with: "\"")
                    .replacingOccurrences(of: "&lt;", with: "<").replacingOccurrences(of: "&gt;", with: ">")
                    .replacingOccurrences(of: "&amp;", with: "&")
            }
            refs.append(ContextRef(kind: g(1), title: g(2), url: g(3), text: g(4)))
        }
        let rest = tagRe.stringByReplacingMatches(in: text, range: NSRange(location: 0, length: ns.length), withTemplate: "")
        return (refs, rest.trimmingCharacters(in: .whitespacesAndNewlines))
    }
}

struct LinkTarget: Identifiable, Hashable {
    var url: URL
    /// A machine's port forwarded to the phone (docs/ports.md): what to call it ("机器名 :5173"); the url is the
    /// phone's loopback, which only this app serves.
    var forwarded: String? = nil
    var id: String { url.absoluteString }
}

extension EnvironmentValues {
    /// Opens a link in the in-app sheet (set by ChatView).
    @Entry var openLink: ((URL) -> Void)? = nil
    /// Inside the link sheet: hands picked text to the agent (text, "edit" | "context"). Native document views
    /// (the Feishu reader) show AI 修改 / 作为上下文 on long press when it is set.
    @Entry var docPick: ((String, String) -> Void)? = nil
}

/// The sheet's content: header (title, host, actions) over the page.
struct LinkSheet: View {
    @Environment(AppModel.self) private var model
    @Environment(\.dismiss) private var dismiss
    let target: LinkTarget
    var key: SessionKey? = nil
    @State private var title = ""
    @State private var editing: ContextRef?
    @State private var instruction = ""
    /// Opens full screen (2026-10-28: half a screen was too little to read); pull down to 0.6 to see the chat again.
    @State private var detent: PresentationDetent = .large

    private var isFeishuDoc: Bool { FeishuLinks.isDoc(target.url) }
    /// Feishu links with a native view (documents, 字节圈 posts).
    private var feishuRoute: FeishuRoute? { FeishuLinks.route(target.url) }

    var body: some View {
        VStack(spacing: 0) {
            header
            Divider()
            if let feishuRoute {
                NavigationStack {
                    FeishuRouteView(route: feishuRoute)
                        .toolbar(.hidden, for: .navigationBar)
                        .feishuRoutes()
                        .environment(\.docPick) { text, kind in pick(text, kind: kind) }
                }
            } else {
                PooledWebView(url: target.url, title: $title) { selected, kind in pick(selected, kind: kind) }
                    .ignoresSafeArea(.container, edges: .bottom) // full screen: the page runs under the home indicator
            }
        }
        .presentationDetents([.fraction(0.6), .large], selection: $detent)
        .presentationDragIndicator(.visible)
        .presentationBackground(Theme.pageBackground) // pages with a clear background let the chat show through
        .presentationBackgroundInteraction(.enabled(upThrough: .fraction(0.6))) // the chat stays usable behind
        .presentationContentInteraction(.resizes) // a swipe up grows the sheet before it scrolls the page
        .alert("让 Agent 改这段", isPresented: Binding(get: { editing != nil }, set: { if !$0 { editing = nil } })) {
            TextField("怎么改？", text: $instruction)
            Button("取消", role: .cancel) { instruction = "" }
            Button("发送") { sendEdit() }
        } message: {
            Text(editing.map { String($0.text.prefix(120)) } ?? "")
        }
    }

    private var header: some View {
        HStack(spacing: Theme.Space.m) {
            VStack(alignment: .leading, spacing: Theme.Space.xxs) {
                Text(title.isEmpty ? (isFeishuDoc ? "飞书文档" : feishuRoute != nil ? "字节圈" : (target.forwarded != nil ? nil : target.url.host) ?? "网页") : title)
                    .font(Theme.Font.secondaryStrong).lineLimit(1)
                Text(target.forwarded ?? target.url.host ?? target.url.absoluteString).font(Theme.Font.label).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer(minLength: 6)
            if isFeishuDoc, key != nil {
                // The native reader has no custom selection menu: the whole doc can still go along.
                Button { pick("", kind: "context") } label: { Image(systemName: Theme.Icon.addContext) }
                    .accessibilityLabel("把这篇文档作为上下文")
            }
            Menu {
                Button { UIPasteboard.general.url = target.url; Haptics.success() } label: { Label("拷贝链接", systemImage: Theme.Icon.link) }
                if target.forwarded == nil { browserItems } // the phone's loopback means nothing to another app
            } label: { Image(systemName: Theme.Icon.moreMenu) }
            Button { dismiss() } label: { Image(systemName: Theme.Icon.clear).symbolRenderingMode(.hierarchical) }
                .accessibilityLabel("关闭")
                .accessibilityIdentifier("link-close")
        }
        .font(Theme.Font.title)
        .padding(.horizontal, Theme.Space.l)
        .padding(.top, Theme.Space.l)
        .padding(.bottom, Theme.Space.s)
    }

    @ViewBuilder private var browserItems: some View {
        #if os(iOS)
        Button { UIApplication.shared.open(target.url) } label: { Label("在 Safari 打开", systemImage: Theme.Icon.safari) }
        #else
        Button { UIApplication.shared.open(target.url) } label: { Label("在浏览器打开", systemImage: Theme.Icon.safari) }
        #endif
        ShareLink(item: target.url) { Label("分享", systemImage: Theme.Icon.share) }
    }

    private func pick(_ text: String, kind: String) {
        guard let key else {
            model.toast = Toast("请从会话打开链接，再交给 Agent 处理", style: .info)
            return
        }
        let ref = ContextRef(kind: kind, title: title.isEmpty ? (target.url.host ?? "") : title, url: target.url.absoluteString,
                             text: text.isEmpty ? "（整篇）" : text)
        if kind == "edit" {
            instruction = ""
            editing = ref
        } else {
            model.composerContexts[key, default: []].append(ref)
            Haptics.success()
            model.toast = Toast("已作为上下文，会随下一条消息发送", style: .success)
        }
    }

    private func sendEdit() {
        guard let ref = editing, let key else { return }
        let ask = instruction.trimmingCharacters(in: .whitespacesAndNewlines)
        model.sendNow(key, text: ref.xml + "\n\n" + (ask.isEmpty ? "按上面选中的内容修改。" : "按要求修改上面选中的内容：" + ask))
        instruction = ""
        editing = nil
    }
}

// MARK: - Web views

/// WKWebViews kept warm: the links of the latest answers load in the background, so opening one shows a finished
/// page. All share the default (on-disk) website data store, so assets and logins carry over.
@MainActor
final class WebViewPool {
    static let shared = WebViewPool()
    private var views: [String: SelectableWebView] = [:]
    private var order: [String] = []
    private let limit = 6
    private let config: WKWebViewConfiguration = {
        let c = WKWebViewConfiguration()
        c.websiteDataStore = .default()
        #if os(iOS)
        c.allowsInlineMediaPlayback = true
        #endif
        return c
    }()

    /// A view for this url, already loading (or loaded) if it was preloaded.
    func view(for url: URL) -> SelectableWebView {
        let key = url.absoluteString
        if let v = views[key] { touch(key); return v }
        let v = SelectableWebView(frame: .zero, configuration: config)
        #if os(iOS)
        v.scrollView.showsVerticalScrollIndicator = false
        v.scrollView.showsHorizontalScrollIndicator = false
        #endif
        v.allowsBackForwardNavigationGestures = true
        var req = URLRequest(url: url)
        // A page seen before paints from disk at once; a machine's dev server (the phone's loopback) is always asked:
        // its page changes as the agent works.
        req.cachePolicy = ["localhost", "127.0.0.1"].contains(url.host() ?? "") ? .reloadIgnoringLocalCacheData : .returnCacheDataElseLoad
        v.load(req)
        views[key] = v
        touch(key)
        return v
    }

    /// The view for this url if the pool has one (nothing is loaded).
    func existing(for url: URL) -> SelectableWebView? { views[url.absoluteString] }

    /// Starts loading links that may be opened soon.
    func preload(_ urls: [URL]) {
        for u in urls.prefix(3) where views[u.absoluteString] == nil && FeishuLinks.route(u) == nil { _ = view(for: u) }
    }

    private func touch(_ key: String) {
        order.removeAll { $0 == key }
        order.append(key)
        while order.count > limit {
            let old = order.removeFirst()
            views[old]?.removeFromSuperview()
            views[old] = nil
        }
    }
}

#if os(iOS)
/// A WKWebView whose selection menu has AI 修改 and 作为上下文.
final class SelectableWebView: WKWebView {
    var onPick: ((String, String) -> Void)?

    override func buildMenu(with builder: any UIMenuBuilder) {
        super.buildMenu(with: builder)
        let actions = UIMenu(options: .displayInline, children: [
            UIAction(title: "AI 修改", image: UIImage(systemName: Theme.Icon.ai)) { [weak self] _ in self?.pickSelection("edit") },
            UIAction(title: "作为上下文", image: UIImage(systemName: Theme.Icon.addContext)) { [weak self] _ in self?.pickSelection("context") },
        ])
        builder.insertChild(actions, atStartOfMenu: .root)
    }

    private func pickSelection(_ kind: String) {
        evaluateJavaScript("window.getSelection().toString()") { [weak self] result, _ in
            let text = (result as? String ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            guard !text.isEmpty else { return }
            self?.onPick?(text, kind)
        }
    }
}

struct PooledWebView: UIViewRepresentable {
    var url: URL
    @Binding var title: String
    var onPick: (String, String) -> Void

    func makeUIView(context: Context) -> SelectableWebView {
        let v = WebViewPool.shared.view(for: url)
        v.removeFromSuperview()
        v.onPick = onPick
        context.coordinator.observe(v) { title = $0 }
        return v
    }

    func updateUIView(_ v: SelectableWebView, context: Context) { v.onPick = onPick }

    func makeCoordinator() -> Coordinator { Coordinator() }

    @MainActor
    final class Coordinator {
        private var token: NSKeyValueObservation?
        private var onTitle: ((String) -> Void)?
        func observe(_ v: WKWebView, title: @escaping (String) -> Void) {
            onTitle = title
            if let t = v.title, !t.isEmpty { title(t) }
            token = v.observe(\.title, options: [.new]) { [weak self] v, _ in
                let t = v.title ?? ""
                Task { @MainActor in if !t.isEmpty { self?.onTitle?(t) } }
            }
        }
    }
}
#endif

// MARK: - In messages

/// The contexts a message carries, as quote cards above it (the raw tag never shows).
struct ContextCards: View {
    var refs: [ContextRef]
    @Environment(\.openLink) private var openLink

    var body: some View {
        if AppStyle.current.usesBeautifulUI { cards } else { plain }
    }

    /// The BeautifulUI style: its context cards, one per quote — what it is (上下文 / 要改的内容) and its page's title on
    /// top, three lines of the text, the site as the source chip. A tap on the chip opens the page.
    private var cards: some View {
        BeautifulUI.ContextCards(title: nil, chunks: refs.map { r in
            ContextChunk(id: r.id.uuidString, title: r.title, size: r.kind == "edit" ? "要改的内容" : "上下文", body: r.text, source: r.host,
                         badge: "", badgeTint: r.kind == "edit" ? Theme.ai : Theme.accent, url: URL(string: r.url))
        }, maxWidth: nil, bodyLines: 3) { chunk in
            if let u = chunk.url { openLink?(u) }
        }
        .scaledFrame(maxWidth: Theme.Size.box300, alignment: .trailing)
        .frame(maxWidth: .infinity, alignment: .trailing)
    }

    private var plain: some View {
        VStack(alignment: .trailing, spacing: Theme.Space.sm) {
            ForEach(refs) { r in
                Button { if let u = URL(string: r.url) { openLink?(u) } } label: {
                    VStack(alignment: .leading, spacing: Theme.Space.xs) {
                        Label(r.kind == "edit" ? "要改的内容 · \(r.title)" : "上下文 · \(r.title)",
                              systemImage: r.kind == "edit" ? Theme.Icon.ai : "text.quote")
                            .font(Theme.Font.labelStrong).foregroundStyle(Theme.accent).lineLimit(1)
                        Text(r.text).font(Theme.Font.caption).foregroundStyle(.secondary).lineLimit(3).multilineTextAlignment(.leading)
                        Text(r.host).font(Theme.Font.label).foregroundStyle(.tertiary).lineLimit(1)
                    }
                    .padding(Theme.Space.m)
                    .scaledFrame(maxWidth: Theme.Size.box300, alignment: .leading)
                    .background(Theme.Fill.well, in: .rect(cornerRadius: Theme.Radius.card, style: .continuous))
                    .overlay(alignment: .leading) { Capsule().fill(Theme.accent.opacity(0.5)).frame(width: Theme.Size.bar).padding(.vertical, Theme.Space.s) }
                }
                .buttonStyle(.plain)
            }
        }
        .frame(maxWidth: .infinity, alignment: .trailing)
    }
}

/// Pending contexts in the composer: chips that go with the next message.
struct ContextChips: View {
    @Binding var refs: [ContextRef]

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: Theme.Space.sm) {
                ForEach(refs) { r in
                    HStack(spacing: Theme.Space.sm) {
                        Image(systemName: "text.quote").font(Theme.Font.label)
                        Text(r.text == "（整篇）" ? r.title : String(r.text.prefix(24))).font(Theme.Font.label).lineLimit(1)
                        Button { refs.removeAll { $0.id == r.id } } label: { Image(systemName: Theme.Icon.close).font(Theme.Font.labelHeavy) }
                            .buttonStyle(.plain)
                            .accessibilityLabel("移除这个上下文")
                    }
                    .padding(.horizontal, Theme.Space.m)
                    .padding(.vertical, Theme.Space.sm)
                    .background(Theme.accent.opacity(0.12), in: .capsule)
                    .foregroundStyle(Theme.accent)
                }
            }
        }
    }
}

// MARK: - Picking text in native views

/// What a long press on a paragraph offers inside the link sheet (SwiftUI's own selection menu cannot take items).
struct DocPickMenu: View {
    var text: String
    var pick: (String, String) -> Void
    @Binding var selecting: Bool

    var body: some View {
        Button { pick(text, "edit") } label: { Label("AI 修改这段", systemImage: Theme.Icon.ai) }
        Button { pick(text, "context") } label: { Label("这段作为上下文", systemImage: Theme.Icon.addContext) }
        Button { selecting = true } label: { Label("选择文字…", systemImage: Theme.Icon.select) }
        Button { UIPasteboard.general.string = text; Haptics.success() } label: { Label("拷贝", systemImage: Theme.Icon.copy) }
    }
}

/// The paragraph in a text view where any span can be selected; its selection menu has AI 修改 and 作为上下文.
struct PickTextSheet: View {
    @Environment(\.dismiss) private var dismiss
    var text: String
    var pick: (String, String) -> Void

    var body: some View {
        NavigationStack {
            PickTextView(text: text) { t, kind in
                dismiss()
                pick(t, kind)
            }
            .navigationTitle("选择文字")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("完成") { dismiss() } } }
        }
        .presentationDetents([.medium, .large])
    }
}

#if os(iOS)
struct PickTextView: UIViewRepresentable {
    var text: String
    var pick: (String, String) -> Void

    func makeUIView(context: Context) -> UITextView {
        let v = UITextView()
        v.isEditable = false
        v.isSelectable = true
        v.font = .preferredFont(forTextStyle: .body)
        v.adjustsFontForContentSizeCategory = true
        v.textContainerInset = UIEdgeInsets(top: 16, left: 12, bottom: 24, right: 12)
        v.backgroundColor = .clear
        v.delegate = context.coordinator
        v.text = text
        return v
    }

    func updateUIView(_ v: UITextView, context: Context) { context.coordinator.pick = pick }

    func makeCoordinator() -> Coordinator { Coordinator(pick: pick) }

    final class Coordinator: NSObject, UITextViewDelegate {
        var pick: (String, String) -> Void
        init(pick: @escaping (String, String) -> Void) { self.pick = pick }

        func textView(_ textView: UITextView, editMenuForTextIn range: NSRange, suggestedActions: [UIMenuElement]) -> UIMenu? {
            let selected = (textView.text as NSString).substring(with: range).trimmingCharacters(in: .whitespacesAndNewlines)
            guard !selected.isEmpty else { return UIMenu(children: suggestedActions) }
            let ours = UIMenu(options: .displayInline, children: [
                UIAction(title: "AI 修改", image: UIImage(systemName: Theme.Icon.ai)) { [weak self] _ in self?.pick(selected, "edit") },
                UIAction(title: "作为上下文", image: UIImage(systemName: Theme.Icon.addContext)) { [weak self] _ in self?.pick(selected, "context") },
            ])
            return UIMenu(children: [ours] + suggestedActions)
        }
    }
}
#endif
