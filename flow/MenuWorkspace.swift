import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct QueueSummary: Decodable {
    let ready, count: Int
    let fraction: Double?
    let target, amount, rate, elapsed, scope, eta: String
}

struct Field: Decodable, Identifiable {
    let id, key, kind: String
    let text, style, value: String?
    let depth: Int
    let disabled: Bool
    let on: Bool?
    let index: Int?
    let options: [String]?
    let rows: [[String]]?
    let progress: Double?
    let summary: QueueSummary?
    let period: Int?
    let samples: [Sample]?
    var label: String { text ?? "" }
}

struct WorkspacePage: Decodable {
    static let emptyQueueHeight: CGFloat = 375
    struct Picker: Decodable { let id, kind, path: String }
    let seq: Int
    let page, modal, screen, revision, choices, notice: String
    let warning: Bool
    let fields: [Field]
    let picker: Picker?
    func field(_ key: String) -> Field? { fields.first { $0.key == key } }

    // Stable size classes keep a live progress update from moving the buttons.
    // Long names, notices and small displays still use the scrollable body.
    var preferredHeight: CGFloat {
        switch modal {
        case "Confirm", "InstallDialog": return 262
        case "WatchActions": return field("playback-status") == nil ? 267 : 558
        case "WatchDownload": return 327
        case "WatchPreparation": return 332
        case "DestinationPicker": return field("destination-cloud") == nil ? 243 : 370
        case "FilePreview": return 339
        case "AudioPicker": return 370
        case "":
            if field("jobs")?.rows?.isEmpty == true { return Self.emptyQueueHeight }
            if let history = field("history-table")?.rows, history.count < 4 {
                return history.isEmpty ? 355 : 182 + CGFloat(history.count) * 76
            }
            return 558
        default: return 558
        }
    }
}

// A lazy local session. The session can disappear without taking down the
// compact monitor, the worker, playback, or the terminal.
@MainActor final class Workspace: ObservableObject {
    @Published var page: WorkspacePage?
    @Published var failed = false
    @Published var route = ""
    @Published private var drafts: [String: (Int, String)] = [:]
    weak var panel: MenuPanel?
    private var child: Process?
    private var input: FileHandle?
    private var seq = 0
    private var busy = 0
    private var pickerID: String?
    private let writes = DispatchQueue(label: "flow.menu.actions")

    func show(_ tab: String) {
        let first = route.isEmpty
        if first, let page, page.modal.isEmpty, page.page != tab { self.page = nil }
        route = tab
        if child == nil { start() }
        if first { visible(true) }
        if page?.modal.isEmpty != false { send("tab", value: tab) }
    }

    func visible(_ yes: Bool) {
        if child != nil { send("visible", value: yes) }
    }

    func goBack() {
        if let page, !page.modal.isEmpty {
            let exits = ["no", "close", "setup-back", "setup-cancel", "tp-cancel", "destination-cancel",
                         "audio-cancel", "watch-dismiss", "preview-close", "tools-close", "browser-cancel",
                         "download-dismiss", "prepare-hide", "cloud-dismiss", "install-no"]
            if let button = exits.compactMap({ page.field($0) }).first {
                if !button.disabled { send("press", id: button.id) }
                return
            }
        }
        back()
    }

    func back() {
        visible(false)
        route = ""
    }

    func stop() {
        if let input { writes.async { try? input.close() } }
        input = nil
        child = nil
        page = nil
        drafts = [:]
        pickerID = nil
        busy = 0
    }

    private func start() {
        failed = false
        let process = Process(), requests = Pipe(), updates = Pipe()
        let binary = Bundle.main.executableURL!.deletingLastPathComponent().appendingPathComponent("python")
        process.executableURL = binary
        process.arguments = ["-I", "-m", "flow.menu_ui"]
        process.standardInput = requests.fileHandleForReading
        process.standardOutput = updates.fileHandleForWriting
        process.standardError = FileHandle.nullDevice
        do {
            try process.run()
        } catch {
            failed = true
            return
        }
        try? requests.fileHandleForReading.close()
        try? updates.fileHandleForWriting.close()
        child = process
        input = requests.fileHandleForWriting
        let output = updates.fileHandleForReading
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            var buffer = Data()
            let decoder = JSONDecoder()
            read: while true {
                let bytes = output.availableData
                if bytes.isEmpty { break }
                buffer.append(bytes)
                while let i = buffer.firstIndex(of: 10) {
                    guard let view = try? decoder.decode(WorkspacePage.self, from: buffer[..<i]) else { break read }
                    buffer.removeSubrange(...i)
                    DispatchQueue.main.async { [weak self] in
                        guard let self, self.child === process else { return }
                        self.receive(view)
                    }
                }
            }
            try? output.close()
            DispatchQueue.main.async { [weak self] in
                guard let self, self.child === process else { return }
                self.stop()
                self.failed = true
            }
        }
    }

    private func receive(_ view: WorkspacePage) {
        if busy <= view.seq { busy = 0 }
        if !drafts.isEmpty { drafts = drafts.filter { $0.value.0 > view.seq } }
        guard view.seq >= seq else { return }
        if !route.isEmpty && route != view.page { route = view.page }
        page = view
        if let picker = view.picker, picker.id != pickerID { pick(picker) }
    }

    private func pick(_ picker: WorkspacePage.Picker) {
        guard let panel, panel.presented else {
            send("picked", id: picker.id)
            return
        }
        pickerID = picker.id
        let dialog = NSOpenPanel()
        let folders = picker.kind == "folder"
        dialog.canCreateDirectories = folders
        dialog.canChooseDirectories = folders
        dialog.canChooseFiles = !folders
        dialog.allowsMultipleSelection = false
        if picker.kind == "torrent", let type = UTType(filenameExtension: "torrent") {
            dialog.allowedContentTypes = [type]
        }
        if picker.path.hasPrefix("/") { dialog.directoryURL = URL(fileURLWithPath: picker.path) }
        dialog.beginSheetModal(for: panel) { [weak self] result in
            guard let self, self.pickerID == picker.id else { return }
            self.send("picked", id: picker.id, value: result == .OK ? (dialog.url?.path ?? "") : "")
            panel.makeKeyAndOrderFront(nil)
        }
    }

    func send(_ op: String, id: String = "", value: Any = "", from source: WorkspacePage? = nil) {
        guard let input else { return }
        let origin = source ?? page
        if !id.isEmpty, op != "picked", origin?.page != route { return }
        if op == "press", busy > 0 { return }
        seq += 1
        let event: [String: Any] = ["op": op, "seq": seq, "id": id, "value": value,
                                    "screen": origin?.screen ?? "", "revision": origin?.revision ?? "",
                                    "choices": origin?.choices ?? ""]
        guard var line = try? JSONSerialization.data(withJSONObject: event) else { return }
        if op == "edit", let text = value as? String { drafts[id] = (seq, text) }
        if op == "press" { busy = seq }
        line.append(10)
        let bytes = line
        writes.async { try? input.write(contentsOf: bytes) }
    }

    func edit(_ field: Field) -> Binding<String> {
        Binding(get: { self.drafts[field.id]?.1 ?? field.value ?? "" }, set: { value in
            // AppKit commits the old editor again when a sheet replaces its form.
            // Never write that late commit to a new screen or a cleared draft.
            guard let live = self.page?.fields.first(where: { $0.id == field.id }),
                  (self.drafts[field.id]?.1 ?? live.value) != value else { return }
            self.send("edit", id: field.id, value: value)
        })
    }
}

private struct MenuTab: Identifiable {
    let id, icon, name: String
    init(_ id: String, _ icon: String, _ name: String) {
        self.id = id
        self.icon = icon
        self.name = name
    }
}

// A wheel event over the floating selector belongs to the list underneath.
final class ScrollTarget: ObservableObject {
    weak var view: NSScrollView?
}

private struct ScrollAttachment: NSViewRepresentable {
    let target: ScrollTarget
    func makeNSView(context: Context) -> NSView { NSView() }
    func updateNSView(_ view: NSView, context: Context) {
        DispatchQueue.main.async { [weak view] in
            if let scroll = view?.enclosingScrollView { target.view = scroll }
        }
    }
}

// AppKit keeps delivering the drag to its starting view, even outside the
// capsule. Only mouse-up commits a tab, so crossing a tab never opens it.
private struct SegmentTracking: NSViewRepresentable {
    let count: Int
    let target: ScrollTarget?
    let track: (CGFloat?) -> Void
    let select: (Int) -> Void

    final class Surface: NSView {
        var tracking: SegmentTracking?
        private var start: (x: CGFloat, index: CGFloat)?
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
        override func scrollWheel(with event: NSEvent) {
            guard let list = tracking?.target?.view, list.window === window,
                  let doc = list.documentView else { super.scrollWheel(with: event); return }
            // A HostingScrollView can ignore a wheel event outside its hit
            // area. Apply the system's deltas (including momentum) only once.
            let clip = list.contentView
            var bounds = clip.bounds
            let unit: CGFloat = event.hasPreciseScrollingDeltas ? 1 : list.verticalLineScroll
            bounds.origin.y -= event.scrollingDeltaY * unit * (doc.isFlipped ? 1 : -1)
            clip.scroll(to: clip.constrainBoundsRect(bounds).origin)
            list.reflectScrolledClipView(clip)
        }

        private func index(_ event: NSEvent) -> CGFloat {
            let count = max(1, tracking?.count ?? 1)
            let x = convert(event.locationInWindow, from: nil).x
            let width = max(1, (bounds.width - 6) / CGFloat(count))
            let value = start.map { $0.index + (x - $0.x) / width } ?? floor((x - 3) / width)
            return min(CGFloat(count - 1), max(0, value))
        }

        override func mouseDown(with event: NSEvent) {
            start = nil
            let value = index(event)
            start = (convert(event.locationInWindow, from: nil).x, value)
            tracking?.track(value)
        }

        override func mouseDragged(with event: NSEvent) {
            if start != nil { tracking?.track(index(event)) }
        }

        override func mouseUp(with event: NSEvent) {
            guard start != nil else { return }
            let end = Int(index(event).rounded())
            start = nil
            tracking?.track(nil)
            if bounds.insetBy(dx: -36, dy: -28).contains(convert(event.locationInWindow, from: nil)) {
                tracking?.select(end)
            }
        }
    }

    func makeNSView(context: Context) -> Surface {
        let v = Surface()
        v.setAccessibilityElement(false)
        return v
    }
    func updateNSView(_ view: Surface, context: Context) { view.tracking = self }
}

struct FlowSegments: View {
    let labels: [String]
    let selected: Int?
    var target: ScrollTarget? = nil
    var compact = false
    let select: (Int) -> Void
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.colorScheme) private var scheme
    @State private var held: CGFloat?
    @State private var pending: Int?
    @State private var hovering: Int?
    private var motion: Animation? { reduced ? nil : .spring(response: 0.26, dampingFraction: 0.91) }

    // Keep the thumb at its destination while the controller acknowledges
    // the new period. Don't snap back for a frame after releasing a drag.
    private func choose(_ i: Int) {
        pending = i
        select(i)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.65) {
            if pending == i { pending = nil }
        }
    }

    func label(_ i: Int) -> some View {
        Text(labels[i]).font(.system(size: compact ? 11.5 : 12))
            .lineLimit(1).minimumScaleFactor(0.84)
            .frame(maxWidth: .infinity, maxHeight: .infinity).contentShape(Capsule())
    }

    var body: some View {
        GeometryReader { geo in
            let w = max(1, (geo.size.width - 6) / CGFloat(labels.count))
            let offset = held ?? CGFloat(pending ?? selected ?? 0)
            let thumb = Capsule().frame(width: w)
                .scaleEffect(held != nil && !reduced ? CGSize(width: 1.035, height: 1.075) : CGSize(width: 1, height: 1))
                .offset(x: w * offset)
                .opacity(held != nil || pending != nil || selected != nil ? 1 : 0)
            ZStack(alignment: .leading) {
                thumb.foregroundStyle(Color.primary.opacity(scheme == .dark ? 0.16 : 0.09))
                HStack(spacing: 0) {
                    ForEach(labels.indices, id: \.self) { i in
                        Button { choose(i) } label: { label(i) }
                            .buttonStyle(Press()).foregroundStyle(.primary.opacity(0.8))
                            .background(Color.primary.opacity(hovering == i && selected != i && held == nil ? 0.06 : 0), in: Capsule())
                            .accessibilityAddTraits(selected == i ? .isSelected : [])
                    }
                }
                // Only the text inside the moving capsule gets the stronger ink.
                HStack(spacing: 0) {
                    ForEach(labels.indices, id: \.self) { i in label(i) }
                }.foregroundStyle(.primary).mask(alignment: .leading) { thumb }
                    .accessibilityHidden(true).allowsHitTesting(false)
            }.padding(3)
                .animation(held == nil ? motion : nil, value: offset)
                .animation(motion, value: held != nil)
                .overlay {
                    SegmentTracking(count: labels.count, target: target, track: { held = $0 }, select: choose)
                }
                .onContinuousHover { event in
                    if case let .active(point) = event {
                        hovering = Int(max(0, point.x - 3) / w)
                    } else { hovering = nil }
                }
        }.frame(height: compact ? 28 : 32)
            .background(Color.primary.opacity(0.065), in: Capsule())
            .onChange(of: selected) { _ in pending = nil }
            .onDisappear { held = nil; pending = nil }
    }
}

struct WorkspaceView: View {
    @ObservedObject var model: Model
    @ObservedObject var hub: Workspace
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced
    @StateObject private var scrollTarget = ScrollTarget()
    var transition: Animation? { reduced ? nil : .easeInOut(duration: 0.17) }
    func tr(_ ru: String, _ en: String) -> String { model.tr(ru, en) }
    private var tabs: [MenuTab] {
        [MenuTab("new", "plus", tr("Добавить", "Add")),
         MenuTab("queue", "arrow.down.circle", tr("Очередь", "Queue")),
         MenuTab("library", "play.rectangle", tr("Смотреть", "Watch")),
         MenuTab("history", "clock", tr("История", "History")),
         MenuTab("settings", "gearshape", tr("Настройки", "Settings")),
         MenuTab("help", "questionmark.circle", tr("Помощь", "Help"))]
    }
    private var modal: Bool { hub.page?.modal.isEmpty == false }
    private var loadingHeight: CGFloat {
        // Without a first snapshot the idle queue would grow to full height
        // and immediately shrink again when the controller responds.
        hub.route == "queue" && model.data.count == 0 ? WorkspacePage.emptyQueueHeight : 558
    }
    private var title: String {
        switch hub.page?.modal ?? "" {
        case "Confirm": return tr("Подтверждение", "Confirm")
        case "DestinationPicker", "Browser": return tr("Папка загрузки", "Destination")
        case "QuickSetup": return tr("Быстрая настройка", "Quick setup")
        case "CloudSourcePicker": return tr("Google Диск", "Google Drive")
        case "TorrentPicker": return tr("Файлы торрента", "Torrent files")
        case "Details": return tr("Подробности", "Details")
        case "WatchActions": return tr("Смотреть", "Watch")
        case "WatchPreparation": return tr("Подготовка", "Prepare")
        case "WatchDownload": return tr("Скачать", "Download")
        case "FilePreview": return tr("Сведения", "File information")
        case "AudioPicker": return tr("Звук", "Audio")
        case "": return tabs.first { $0.id == hub.route }?.name ?? "Flow"
        default: return "Flow"
        }
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 9) {
                Button { hub.goBack() } label: {
                    Image(systemName: "chevron.backward").frame(width: 26, height: 26).contentShape(Circle())
                }.buttonStyle(Press()).glass().help(modal ? tr("Назад", "Back") : tr("К сводке", "Back to summary"))
                Text(!modal && ["queue", "new", "library", "history"].contains(hub.route) ? "Flow" : title).font(.system(size: 15, weight: .medium)).lineLimit(1)
                Spacer()
                if !modal {
                    ForEach(tabs.suffix(2)) { tab in
                        Button { hub.show(tab.id) } label: {
                            Image(systemName: tab.icon).font(.system(size: 15)).foregroundStyle(hub.route == tab.id ? tint : .primary)
                                .frame(width: 25, height: 26).contentShape(Circle())
                        }.buttonStyle(Press()).help(tab.name).accessibilityLabel(tab.name)
                    }
                }
            }.padding(.bottom, 11)
            if hub.failed {
                VStack(alignment: .leading, spacing: 12) {
                    Text(tr("Не удалось открыть раздел. Проверьте очередь перед повторным запуском загрузки.",
                            "Couldn’t open this section. Check the queue before trying a download again."))
                    Button(tr("Повторить", "Retry")) { hub.show(hub.route) }
                    Button(tr("Открыть терминал", "Open Terminal")) { model.send(hub.route == "queue" ? "queue" : "add") }
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let page = hub.page {
                ZStack(alignment: .top) {
                    FormBody(hub: hub, model: model, page: page, tint: tint, scrollTarget: scrollTarget)
                        .id(page.screen).allowsHitTesting(page.page == hub.route).transition(.opacity)
                    if !modal {
                        let pages = Array(tabs.prefix(4))
                        FlowSegments(labels: pages.map(\.name), selected: pages.firstIndex { $0.id == hub.route },
                                     target: scrollTarget) { index in
                            if pages[index].id != hub.route { hub.show(pages[index].id) }
                        }
                    }
                }
            } else {
                ProgressView().controlSize(.small).frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .animation(transition, value: hub.page?.screen)
        .animation(transition, value: hub.page?.fields.map(\.id))
        .frame(height: min(hub.page?.preferredHeight ?? loadingHeight,
                           max(220, (hub.panel?.screen?.visibleFrame.height ?? 720) - 62)))
    }
}

private struct FormBody: View {
    @ObservedObject var hub: Workspace
    @ObservedObject var model: Model
    let page: WorkspacePage
    let tint: Color
    let scrollTarget: ScrollTarget
    var underTabs: Bool { page.modal.isEmpty }
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var pointer = ""
    @State private var showTotals = false
    @Environment(\.colorScheme) private var scheme
    var secondaryInk: Color { Color.primary.opacity(scheme == .dark ? 0.80 : 0.76) }
    func tr(_ ru: String, _ en: String) -> String { model.tr(ru, en) }
    var footerKeys: [String] {
        if !page.modal.isEmpty {
            return ["no", "yes", "close", "setup-cancel", "setup-back", "setup-next", "tp-cancel", "tp-accept",
                    "destination-cancel", "audio-cancel", "audio-apply", "watch-dismiss", "preview-close", "tools-close",
                    "browser-cancel", "browser-select", "download-dismiss", "download-confirm"]
        }
        switch page.page {
        case "new": return ["analyze", "stop-analysis", "enqueue"]
        case "settings": return ["prefs-undo", "save-settings"]
        case "queue": return ["pause", "resume", "queue-later", "details", "remove"]
        case "history": return ["history-details", "forget"]
        default: return []
        }
    }
    var footer: [Field] {
        if let table = page.field("history-table") ?? page.field("jobs"), table.rows?.isEmpty == true { return [] }
        return footerKeys.compactMap { page.field($0) }.filter {
            !$0.disabled || !["pause", "resume", "queue-later", "remove", "stop-analysis"].contains($0.key)
        }
    }
    var fields: [Field] {
        page.fields.filter { field in
            if footerKeys.contains(field.key) { return false }
            switch field.key {
            case "source-hint": return page.field("source-kind")?.index != 0
            case "watch-iina", "watch-web", "analysis-status", "queue-totals": return false
            case "browse", "watch-tools", "watch-up", "watch-refresh", "prefs-language", "native-source-folder",
                 "play-web", "download-video", "tp-none", "help-more", "cloud-source-picker":
                return !pairedKeys.contains(field.key)
            case "job-summary": return page.field("jobs")?.rows?.isEmpty != true
            case "prefs-state": return field.label != tr("Сохранено", "Saved")
            default: return !field.key.hasPrefix("variant-local-") && !field.key.hasPrefix("variant-dest-")
            }
        }
    }
    var pairs: [String: String] {
        ["destination-summary":"browse", "library-summary":"watch-tools", "setup-open":"prefs-language",
         "native-file":"native-source-folder", "play-iina":"play-web", "prepare-video":"download-video",
         "tp-all":"tp-none", "help-setup":"help-more"]
    }
    var pairedKeys: Set<String> {
        Set(pairs.compactMap { page.field($0.key) != nil ? $0.value : nil } +
            (page.field("watch-home") != nil ? ["watch-up", "watch-refresh"] : []))
    }
    var body: some View {
        VStack(spacing: 0) {
            ScrollViewReader { reader in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 9) {
                        ForEach(fields) { field in
                            line(field).id(field.id)
                                .padding(.leading, field.depth > 0 ? 7 : 0)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }.padding(.top, underTabs ? 48 : 6).padding(.bottom, 12).padding(.trailing, 3)
                        .background(ScrollAttachment(target: scrollTarget).allowsHitTesting(false))
                        .id("form-start")
                }
                .mask {
                    VStack(spacing: 0) {
                        LinearGradient(stops: [
                            .init(color: .clear, location: 0),
                            .init(color: .black.opacity(0.09), location: 0.56),
                            .init(color: .black.opacity(0.24), location: 0.71),
                            .init(color: .black, location: 1)
                        ], startPoint: .top, endPoint: .bottom).frame(height: underTabs ? 45 : 6)
                        Color.black
                        LinearGradient(colors: [.black, .clear], startPoint: .top, endPoint: .bottom).frame(height: 11)
                    }
                }
                .onChange(of: page.page) { _ in reader.scrollTo("form-start", anchor: .top) }
                .onChange(of: page.field("jobs")?.period != nil) { shown in
                    if shown {
                        withAnimation(reduced ? nil : .easeInOut(duration: 0.21)) {
                            reader.scrollTo("queue-chart", anchor: .bottom)
                        }
                    }
                }.onChange(of: page.field("selection")?.on) { opened in
                    if opened == true, let id = page.field("selection")?.id {
                        withAnimation(reduced ? nil : .easeOut(duration: 0.22)) { reader.scrollTo(id, anchor: .center) }
                    }
                }
            }
            if !page.notice.isEmpty {
                Text(page.notice).font(.system(size: 12)).foregroundStyle(page.warning ? .orange : tint)
                    .lineLimit(4).help(page.notice).padding(.vertical, 5)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            if let status = page.field("analysis-status") {
                Text(status.label).font(.system(size: 12)).foregroundStyle(tint).lineLimit(3)
                    .help(status.label).padding(.top, 4)
            }
            if let totals = page.field("queue-totals")?.summary {
                Divider().padding(.top, 5)
                summary(totals).padding(.top, 5).padding(.bottom, 7)
            }
            if !footer.isEmpty {
                if page.field("queue-totals") == nil {
                    Divider().padding(.top, 6).padding(.bottom, 11)
                }
                HStack(spacing: 7) {
                    ForEach(footer) { f in
                        if f.id == footer.last?.id && footer.count > 1 { Spacer(minLength: 0) }
                        action(f, main: f.style == "primary" || f.key == "details", compact: true)
                    }
                }
            }
        }
    }
    func summary(_ totals: QueueSummary) -> some View {
        let percent = totals.fraction.map { "\(Int($0 * 100 + 1e-8))%" } ?? "…"
        let count = "\(totals.ready) " + tr("из", "of") + " \(totals.count)"
        let remaining = totals.scope + " " + totals.eta
        return VStack(spacing: 6) {
            Button {
                withAnimation(reduced ? nil : .easeInOut(duration: 0.19)) { showTotals.toggle() }
            } label: {
                HStack(spacing: 7) {
                    Text(tr("Итого", "Total")).foregroundStyle(secondaryInk)
                    Text(percent).foregroundStyle(tint).fontWeight(.medium)
                    Text(totals.amount)
                    Spacer(minLength: 0)
                    if !showTotals && totals.eta != "—" {
                        HStack(spacing: 4) {
                            Image(systemName: "clock").font(.system(size: 11))
                            Text(totals.eta)
                        }.foregroundStyle(secondaryInk).help(remaining)
                    }
                    Image(systemName: "chevron.down").font(.system(size: 10, weight: .medium))
                        .rotationEffect(.degrees(showTotals ? 180 : 0)).foregroundStyle(secondaryInk)
                }.frame(minHeight: 24).contentShape(Rectangle())
            }.buttonStyle(Press())
                .accessibilityLabel(tr("Итоги очереди", "Queue totals"))
                .accessibilityValue([percent, totals.target, totals.amount, count, remaining].joined(separator: ", "))
                .help(showTotals ? tr("Свернуть итоги", "Collapse totals") : tr("Все показатели очереди", "Show all totals"))
            if showTotals {
                HStack(spacing: 10) {
                    Text(totals.target).help(totals.target)
                    Spacer(minLength: 0)
                    Text(tr("Готово ", "Completed ") + count)
                }
                HStack(spacing: 5) {
                    metric(tr("Средняя", "Average"), totals.rate, .leading)
                    metric(tr("Прошло", "Elapsed"), totals.elapsed, .center)
                    metric(totals.scope, totals.eta, .trailing)
                }.padding(.bottom, 3)
            }
        }.font(.system(size: 12)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.8)
    }

    func metric(_ label: String, _ value: String, _ alignment: HorizontalAlignment) -> some View {
        VStack(alignment: alignment, spacing: 2) {
            Text(label).font(.system(size: 11)).foregroundStyle(secondaryInk)
            Text(value).font(.system(size: 12))
        }.frame(maxWidth: .infinity, alignment: Alignment(horizontal: alignment, vertical: .center))
            .accessibilityElement(children: .combine)
    }

    @ViewBuilder func line(_ f: Field) -> some View {
        if f.key == "destination-summary" || f.key == "library-summary" {
            HStack(spacing: 8) {
                Image(systemName: f.key == "library-summary" ? "icloud" : "folder")
                    .foregroundStyle(tint).font(.system(size: 15))
                Text(f.label).lineLimit(3).truncationMode(.middle).help(f.label)
                Spacer(minLength: 0)
                if let key = pairs[f.key], let partner = page.field(key) { action(partner, compact: true) }
            }.frame(minHeight: 27)
        } else if f.key == "watch-home" {
            HStack(spacing: 16) {
                ForEach(["watch-home", "watch-up", "watch-refresh"], id: \.self) { key in
                    if let button = page.field(key) { action(button) }
                }
            }
        } else if let key = pairs[f.key], let partner = page.field(key) {
            HStack(spacing: 8) {
                action(f, main: f.key == "play-iina")
                Spacer(minLength: 0)
                action(partner, main: f.key == "play-iina")
            }
        } else if f.key == "source-kind" {
            HStack(spacing: 5) {
                ForEach(0..<4, id: \.self) { i in
                    source(f, i, ["link", "arrow.down.to.line", "folder", "icloud"][i],
                           [tr("Ссылка", "Link"), tr("Торрент", "Torrent"), tr("Файл", "File"), tr("Диск", "Drive")][i])
                }
            }
        } else {
            control(f).disabled(f.disabled).opacity(f.disabled ? 0.52 : 1)
        }
    }

    func source(_ field: Field, _ index: Int, _ icon: String, _ name: String) -> some View {
        let selected = field.index == index
        return Button { hub.send("choose", id: field.id, value: index, from: page) } label: {
            VStack(spacing: 5) {
                Image(systemName: icon).font(.system(size: 16)).frame(height: 18)
                Text(name).font(.system(size: 11.5))
            }.frame(maxWidth: .infinity, minHeight: 48).contentShape(Rectangle())
                .foregroundStyle(selected ? tint : .primary)
                .background(tint.opacity(selected ? 0.12 : 0), in: RoundedRectangle(cornerRadius: 17, style: .continuous))
        }.buttonStyle(Press()).disabled(field.disabled).accessibilityAddTraits(selected ? .isSelected : [])
            .animation(reduced ? nil : .easeInOut(duration: 0.16), value: selected)
    }

    var placeholders: [String: String] {
        ["sources": page.field("source-kind")?.index == 0 ? tr("Вставьте одну или несколько ссылок", "Paste one or more links") :
            tr("Ссылка или путь к файлу", "Link or file path"), "browser-path": tr("Путь", "Path")]
    }

    @ViewBuilder func control(_ f: Field) -> some View {
        switch f.kind {
        case "heading":
            if page.fields.first?.id != f.id { Divider().padding(.vertical, 2) }
            Text(f.label).font(.system(size: 13, weight: .medium))
        case "button": action(f, main: f.style == "primary")
        case "text" where f.key == "help-map":
            Label(tr("1. Выберите файл или ссылку", "1. Choose a file or link"), systemImage: "link")
            Label(tr("2. Укажите папку", "2. Pick a folder"), systemImage: "folder")
            Label(tr("3. Нажмите «Начать загрузку»", "3. Start the download"), systemImage: "arrow.down.circle")
        case "fold":
            Button { hub.send("check", id: f.id, value: f.on != true) } label: {
                HStack(spacing: 8) {
                    Image(systemName: "chevron.right").font(.system(size: 10, weight: .medium))
                        .rotationEffect(.degrees(f.on == true ? 90 : 0))
                        .frame(width: 19, height: 19)
                        .background(.primary.opacity(f.on == true ? 0.1 : 0.06), in: Circle())
                        .animation(reduced ? nil : .easeInOut(duration: 0.18), value: f.on)
                    Text(f.label).multilineTextAlignment(.leading)
                    Spacer(minLength: 0)
                }.frame(minHeight: 25).contentShape(Capsule())
            }.buttonStyle(Press()).foregroundStyle(f.on == true ? tint : .primary)
        case "select":
            let options = f.options ?? []
            let index = f.index ?? -1
            Menu {
                ForEach(options.indices, id: \.self) { i in
                    Button { hub.send("choose", id: f.id, value: i, from: page) } label: {
                        if f.index == i { Label(options[i], systemImage: "checkmark") }
                        else { Text(options[i]) }
                    }
                }
            } label: {
                HStack(spacing: 7) {
                    Text(options.indices.contains(index) ? options[index] : f.label)
                        .lineLimit(2).truncationMode(.middle).multilineTextAlignment(.leading)
                    Image(systemName: "chevron.up.chevron.down")
                        .font(.system(size: 10, weight: .medium)).foregroundStyle(secondaryInk)
                }.padding(.horizontal, 11).frame(minHeight: 28).contentShape(Capsule())
                    .background(.primary.opacity(0.085), in: Capsule())
            }.menuStyle(.button).buttonStyle(Press()).menuIndicator(.hidden).fixedSize(horizontal: false, vertical: true)
        case "input":
            HStack(spacing: 6) {
                if f.key.contains("search") { Image(systemName: "magnifyingglass").foregroundStyle(secondaryInk) }
                TextField(placeholders[f.key] ?? (f.key == "help-search" ? tr("Поиск по вопросам", "Search questions") : f.label), text: hub.edit(f), axis: f.key == "sources" ? .vertical : .horizontal)
                    .textFieldStyle(.plain).lineLimit(1...4)
                if f.key == "sources" {
                    Button {
                        if let value = NSPasteboard.general.string(forType: .string) { hub.edit(f).wrappedValue = value }
                    } label: {
                        Image(systemName: "doc.on.clipboard").frame(width: 22, height: 20).contentShape(Rectangle())
                    }.buttonStyle(Press()).help(tr("Вставить", "Paste"))
                }
            }.padding(.horizontal, 10).frame(minHeight: 33).padding(.vertical, 1)
                .background(.primary.opacity(0.075), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        case "toggle": toggle(f, label: f.label)
        case "label": Text(f.label).foregroundStyle(secondaryInk).font(.system(size: 12))
        case "capacity":
            VStack(alignment: .leading, spacing: 8) {
                Text(tr("Свободное место", "Available space")).fontWeight(.medium)
                let disks = f.rows ?? []
                ForEach(disks.indices, id: \.self) { i in
                    HStack {
                        Text(disks[i].first ?? "").foregroundStyle(secondaryInk)
                        Spacer()
                        Text(disks[i].last ?? "").monospacedDigit()
                    }.accessibilityElement(children: .combine)
                }
                Divider()
            }.padding(.top, 3)
        case "note": Text(f.label).font(.system(size: 12)).foregroundStyle(secondaryInk)
        case "table": table(f)
        case "progress": ProgressView(value: f.progress).tint(tint)
        case "manual":
            ForEach(Array(f.label.components(separatedBy: "\n\n").enumerated()), id: \.offset) { _, paragraph in
                Text(paragraph.trimmingCharacters(in: CharacterSet(charactersIn: "# ")))
                    .font(.system(size: paragraph.hasPrefix("#") ? 14 : 12, weight: paragraph.hasPrefix("#") ? .medium : .regular))
                    .textSelection(.enabled)
            }
        case "graph":
            let item = Item(id: f.id, title: "", stage: "", state: "", amount: "", rate: "", eta: "", action: "",
                            fraction: nil, graph: f.samples ?? [], peak: f.label)
            SpeedGraph(model: model, job: item, tint: tint, range: tr("Скорость", "Speed"), height: 100)
        case "version":
            HStack {
                Text(f.label).font(.system(size: 12)).lineLimit(2)
                Spacer()
                if let dest = page.field("variant-dest-" + f.key) {
                    toggle(dest, label: tr("Папка", "Folder")).accessibilityLabel(f.label + tr(" в выбранной папке", " in destination"))
                }
                if let local = page.field("variant-local-" + f.key) {
                    toggle(local, label: "Mac").accessibilityLabel(f.label + tr(" на Mac", " on Mac"))
                }
            }
        default: Text(f.label).textSelection(.enabled)
        }
    }

    func toggle(_ field: Field, label: String) -> some View {
        Toggle(label, isOn: Binding(get: { field.on ?? false },
                                    set: { hub.send("check", id: field.id, value: $0) }))
            .toggleStyle(Check(tint: tint)).disabled(field.disabled)
            .fixedSize(horizontal: field.key.hasPrefix("variant-"), vertical: true)
    }

    func action(_ field: Field, main: Bool = false, compact: Bool = false) -> some View {
        let destructive = field.style == "error" || ["remove", "forget"].contains(field.key)
        let icon = ["remove":"trash", "forget":"trash", "watch-tools":"ellipsis", "watch-refresh":"arrow.clockwise",
                    "watch-home":"house", "watch-up":"chevron.backward", "prefs-undo":"arrow.uturn.backward"][field.key]
        let label = ["browse": tr("Изменить…", "Change…"),
                     "help-more": tr("Ещё инструкции", "More guides"),
                     "watch-tools": tr("Ещё", "More")][field.key] ?? field.label
        return Button { hub.send("press", id: field.id, from: page) } label: {
            Group {
                if let icon {
                    Image(systemName: icon).frame(width: 26, height: 26)
                        .background(.primary.opacity(0.07), in: Circle())
                } else {
                    Text(label).font(.system(size: compact ? 12 : 13, weight: main ? .medium : .regular))
                        .lineLimit(2).minimumScaleFactor(0.86)
                }
            }.foregroundStyle(destructive ? Color.red : main ? Color.primary : tint)
                .padding(.horizontal, main ? 11 : 0).frame(minHeight: main ? 30 : 23).contentShape(Rectangle())
                .background { if main { Color.clear.glass() } }
        }.buttonStyle(Press()).help(field.key == "watch-tools" ? label : field.label).accessibilityLabel(field.label)
            .disabled(field.disabled).opacity(field.disabled ? 0.45 : 1)
    }

    @ViewBuilder func table(_ field: Field) -> some View {
        let items = field.rows ?? []
        if items.isEmpty && ["jobs", "history-table"].contains(field.key) {
            VStack(spacing: 12) {
                Image(systemName: field.key == "jobs" ? "tray" : "clock").font(.system(size: 30)).foregroundStyle(secondaryInk)
                Text(field.key == "jobs" ? tr("Очередь пуста", "Queue is empty") : tr("История пуста", "No history yet"))
                Button(tr("Добавить загрузку", "Add download")) { hub.show("new") }
                    .buttonStyle(.plain).foregroundStyle(tint)
            }.frame(maxWidth: .infinity).padding(.vertical, 74)
        } else {
            ForEach(items.indices, id: \.self) { i in
                let key = field.id + "." + String(i)
                let active = ["jobs", "history-table"].contains(field.key) && field.index == i
                let selectedJob = field.key == "jobs" && active && items[i].count >= 7
                VStack(spacing: 0) {
                    Button { hub.send("choose", id: field.id, value: i, from: page) } label: {
                        record(field.key, items[i], selectedJob: selectedJob).padding(8)
                            .frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
                    }.buttonStyle(Press())
                    if selectedJob {
                        queuePlot(field, items[i]).padding(.horizontal, 8).padding(.bottom, 7)
                    }
                }
                .background(Color.primary.opacity(active ? 0.105 : pointer == key ? 0.06 : 0), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                .onHover { pointer = $0 ? key : "" }
                .animation(reduced ? nil : .easeOut(duration: 0.14), value: active)
            }
        }
    }

    func queuePlot(_ field: Field, _ row: [String]) -> some View {
        let expanded = field.period != nil
        let caption = tr("График скорости", "Speed chart")
        return VStack(spacing: 7) {
            HStack(spacing: 6) {
                Button {
                    hub.send("queue-plot", id: field.id, value: expanded ? -1 : 60, from: page)
                } label: {
                    HStack(spacing: 5) {
                        Image(systemName: "chart.xyaxis.line")
                        Text(tr("График", "Chart"))
                        Image(systemName: "chevron.down").font(.system(size: 9, weight: .medium))
                            .rotationEffect(.degrees(expanded ? 180 : 0))
                    }.foregroundStyle(tint).frame(minHeight: 21).contentShape(Rectangle())
                }.buttonStyle(Press()).accessibilityLabel(caption)
                    .accessibilityValue(expanded ? tr("Открыт", "Expanded") : tr("Свёрнут", "Collapsed"))
                Spacer(minLength: 0)
                if row[4] != "—" { Text(row[4]) }
                if row[5] != "—" {
                    Image(systemName: "clock").foregroundStyle(secondaryInk).padding(.leading, 4)
                    Text(row[5]).help(tr("Осталось ", "Left ") + row[5])
                }
            }.font(.system(size: 11.5)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.8)
            if let period = field.period {
                VStack(spacing: 8) {
                    if let samples = field.samples, !samples.isEmpty {
                        let item = Item(id: field.id, title: "", stage: "", state: "", amount: "", rate: "", eta: "",
                                        action: "", fraction: nil, graph: samples, peak: field.label)
                        SpeedGraph(model: model, job: item, tint: tint, range: phaseName(field.style), height: 82)
                            .id(String(period) + (field.style ?? ""))
                    } else {
                        Text(tr("Пока нет замеров за этот период", "No readings for this period yet"))
                            .font(.system(size: 12)).foregroundStyle(secondaryInk).frame(height: 46)
                    }
                    let periods = [60, 600, 3600, 0]
                    FlowSegments(labels: periods.map(periodLabel), selected: periods.firstIndex(of: period), compact: true) { i in
                        if period != periods[i] { hub.send("queue-plot", id: field.id, value: periods[i], from: page) }
                    }
                }.padding(.bottom, 2).id("queue-chart").transition(.opacity)
            }
        }.animation(reduced ? nil : .easeInOut(duration: 0.2), value: field.period)
    }

    func phaseName(_ phase: String?) -> String {
        switch phase {
        case "uploading": return tr("Отправка", "Upload")
        case "processing": return tr("Обработка", "Processing")
        case "encoding": return tr("Сжатие", "Encoding")
        default: return tr("Скачивание", "Download")
        }
    }

    func periodLabel(_ seconds: Int) -> String {
        switch seconds {
        case 60: return tr("1 мин", "1 min")
        case 600: return tr("10 мин", "10 min")
        case 3600: return tr("1 час", "1 hour")
        default: return tr("Всё время", "All time")
        }
    }

    @ViewBuilder func record(_ key: String, _ row: [String], selectedJob: Bool) -> some View {
        if key == "jobs", row.count >= 7 {
            let percent = row[2].replacingOccurrences(of: ",", with: ".")
            let value = Double(percent.filter { $0.isNumber || $0 == "." }) ?? 0
            VStack(alignment: .leading, spacing: 7) {
                HStack {
                    Text(row[0]).lineLimit(2).truncationMode(.middle)
                    Spacer()
                    Text(row[2]).foregroundStyle(tint)
                }
                TransferBar(fraction: value / 100, tint: tint).frame(height: 4).id(row[0])
                HStack {
                    Text(row[1])
                    Spacer()
                    Text(row[3])
                }.font(.system(size: 11.5)).foregroundStyle(secondaryInk)
                if !selectedJob && (row[4] != "—" || row[5] != "—") {
                    HStack {
                        Text(row[4])
                        Spacer()
                        if row[5] != "—" { Text(tr("Осталось ", "Left ") + row[5]) }
                    }.font(.system(size: 11.5))
                }
            }.monospacedDigit()
        } else if let first = row.first {
            let check = key == "analysis" || key == "tp-files"
            let title = check && row.count > 1 ? row[1] : first
            let parts = title.components(separatedBy: "\n")
            let folder = title.hasPrefix("▱")
            let detail = (Array(parts.dropFirst()) + Array(row.dropFirst(check ? 2 : 1)))
                .map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }.joined(separator: " · ")
            HStack(spacing: 10) {
                if check {
                    Image(systemName: ["✓", "●"].contains(first) ? "checkmark.circle.fill" : "circle").foregroundStyle(tint)
                } else if ["directories", "watch-files"].contains(key) {
                    Image(systemName: folder ? "folder.fill" : "play.circle").foregroundStyle(tint).font(.system(size: 17))
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text((parts.first ?? "").trimmingCharacters(in: CharacterSet(charactersIn: "▱▷ ")))
                        .multilineTextAlignment(.leading).lineLimit(3).truncationMode(.middle)
                    if !detail.isEmpty {
                        Text(detail).font(.system(size: 11.5)).foregroundStyle(secondaryInk)
                            .lineLimit(3).truncationMode(.middle).multilineTextAlignment(.leading)
                    }
                }
            }
        }
    }
}
