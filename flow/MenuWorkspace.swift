import AppKit
import ImageIO
import SwiftUI
import UniformTypeIdentifiers

struct MenuTheme: Decodable, Equatable {
    let accentHex, foregroundHex, backgroundHex, surfaceHex: String
    let dark, followsSystem: Bool
    var scheme: ColorScheme { dark ? .dark : .light }
    var accent: Color { Self.swatch(accentHex) }
    func accent(for scheme: ColorScheme) -> Color {
        guard dark != (scheme == .dark) else { return accent }
        // Keep accent text legible on either system material.
        let base = NSColor(accent).usingColorSpace(.sRGB) ?? .controlAccentColor
        return Color(nsColor: base.blended(withFraction: dark ? 0.51 : 0.46, of: dark ? .black : .white) ?? base)
    }
    var foreground: Color { Self.swatch(foregroundHex) }
    var background: Color { Self.swatch(backgroundHex) }
    var surface: Color { Self.swatch(surfaceHex) }

    static func swatch(_ hex: String?) -> Color {
        guard let hex, let rgb = UInt32(hex.dropFirst(), radix: 16) else { return .secondary }
        return Color(red: Double(rgb >> 16) / 255, green: Double(rgb >> 8 & 255) / 255, blue: Double(rgb & 255) / 255)
    }
}

struct QueueSummary: Decodable, Equatable {
    let ready, count: Int
    let fraction: Double?
    let target, amount, rate, elapsed, scope, eta: String
}

struct TransferReading: Decodable, Equatable {
    let id, state: String
    let at: Double
    let fraction: Double?
    var problem: [String: String]? = nil
}

struct LibraryEntry: Decodable, Equatable {
    let name, caption: String
    let folder: Bool
    let position, kind: String?
    let fraction, duration: Double?

    // The panel is 334 pt wide with 17 pt side insets.
    // Size the sheet before presentation, so the action rows never jump after layout.
    var titleAllowance: CGFloat {
        let font = NSFont.systemFont(ofSize: 15, weight: .medium)
        let width = (name as NSString).size(withAttributes: [.font: font]).width
        return width > 288 || name.contains(where: \.isNewline) ? 24 : 0
    }
}

struct Field: Decodable, Equatable, Identifiable {
    let id, key, kind: String
    let text, style, value: String?
    let depth: Int
    let disabled: Bool
    let on: Bool?
    let palette: MenuTheme?
    let index: Int?
    let options: [String]?
    let rows: [[String]]?
    let facts: [String: String]?
    let media: [LibraryEntry]?
    let progress, buffered: Double?
    let summary: QueueSummary?
    let transfers: [TransferReading]?
    let rowIDs, removedIDs, finishedIDs: [String]?
    let average: String?
    let period: Int?
    let automatic: Bool?
    let paused: Bool?
    let pauses: [GraphPause]?
    let samples: [Sample]?
    let span: Double?
    let trend: [GraphPoint]?
    let viewport: HistoryViewport?
    var label: String { text ?? "" }
    func jobID(at row: Int? = nil) -> String? {
        guard key == "jobs", let position = row ?? index, let transfers,
              transfers.indices.contains(position) else { return nil }
        return transfers[position].id
    }
    var selectedTitle: String {
        if let index, let options, options.indices.contains(index) { return options[index] }
        return label
    }
}

struct WorkspacePage: Decodable {
    static let emptyQueueHeight: CGFloat = 324
    struct Picker: Decodable { let id, kind, path: String }
    let seq: Int
    let page, modal, screen, revision, choices, notice: String
    let warning: Bool
    let problem: [String: String]?
    let loading: String?
    let theme: MenuTheme?
    let fields: [Field]
    let picker: Picker?
    func field(_ key: String) -> Field? { fields.first { $0.key == key } }
    var previewItem: Field? { field("watch-item") ?? field("yt-video") }

    var installation: Field? {
        guard modal == "InstallDialog", let step = field("install-progress"), step.progress != nil else { return nil }
        return step
    }

    var sizeResult: String? {
        guard page == "new", modal.isEmpty, loading != "analysis", loading != "size",
              field("selection")?.on == true, let summary = field("size-summary"),
              !summary.label.isEmpty else { return nil }
        return summary.id
    }

    // Stable size classes keep a live progress update from moving the buttons.
    // Long names, notices and small displays still use the scrollable body.
    var preferredHeight: CGFloat {
        switch modal {
        case "InstallDialog" where installation != nil: return 70
        case "Confirm", "InstallDialog": return 262
        case "WatchActions":
            let item = field("watch-item")?.media?.first
            if field("watch-restriction") != nil { return 248 + (item?.titleAllowance ?? 0) }
            let base: CGFloat = item?.kind == "file" ? 178 : item?.duration != nil ? 256 : 214
            return (field("playback-status") == nil ? base : 434) + (item?.titleAllowance ?? 0) + 18
        case "WatchLink": return field("watch-link-error") == nil ? 200 : 248
        case "WatchDownload": return 252
        case "WatchPreparation": return 332
        case "DestinationPicker":
            if field("destination-cloud") == nil { return 216 }
            return field("destination-setup") == nil ? 350 : 419
        case "FilePreview": return 339
        case "TorrentPicker":
            let files = field("tp-files")?.rows?.count ?? 0
            let extra = (field("tp-size")?.label.count ?? 0) > 52 ? 64 : 0
            return min(558, CGFloat(364 + extra + min(5, files) * 47))
        case "Details":
            let history = page == "history"
            let graph: CGFloat = history ? 176 : 0
            let selector: CGFloat = history && field("detail-phase") != nil ? 40 : 0
            let torrent: CGFloat = field("torrent-info")?.disabled == false ? 35 : 0
            return min(558, 297 + graph + selector + torrent)
        case "AudioPicker":
            let rows = fields.filter { $0.key.hasPrefix("audio-track-") }.count
            return min(470, 177 + CGFloat(rows) * 32)
        case "YouTubeSetup": return field("setup-youtube-use") == nil ? 230 : 323
        case "QuickSetup":
            if let live = field("setup-live") { return min(500, 211 + PackageRows.reservedHeight(live.rows?.count ?? 0)) }
            if field("setup-step")?.index == 2, field("setup-drive-note")?.label.hasPrefix("✓") == true { return 428 }
            if let n = field("setup-step")?.index, n == 2 || n == 3 { return 368 }
            return 520
        case "":
            if page == "new", let kind = field("source-kind")?.index {
                let base: CGFloat = kind == 3 ? 479 : kind == 2 ? 544 : kind == 1 ? 542 : 501
                let draft = SourceDraft(field("sources")?.value ?? "", kind: kind, local: field("sources")?.options)
                return min(558, base + draft.height - 18 + CGFloat(draft.files.count * 39)
                           + (field("cloud-source-name") == nil ? 0 : 45)
                           + (field("analysis-status") == nil ? 0 : 29) + (notice.isEmpty && loading != "audio" ? 0 : 24))
            }
            if page == "library", let total = field("watch-status")?.facts?["total"], let count = Int(total) {
                // Filtering the current folder should never move the search field or resize the panel.
                return min(558, 220 + CGFloat(max(count, 2)) * 56)
            }
            if let jobs = field("jobs"), let rows = jobs.rows {
                if rows.isEmpty { return Self.emptyQueueHeight }
                return min(558, CGFloat(233 + 77 * min(rows.count, 5) + (jobs.period == nil ? 0 : 160)))
            }
            if let history = field("history-table")?.rows, history.count < 4 {
                return history.isEmpty ? 355 : 182 + CGFloat(history.count) * 76
            }
            return 558
        default: return 558
        }
    }
}

struct Playing: Decodable, Equatable {
    let id, title: String
    let paused: Bool
    let values: [String: String]

    var time: String? {
        guard let at = values["position"], let length = values["length"] else { return nil }
        return at + " / " + length
    }
}

enum WorkspaceEvent: Decodable {
    case page(WorkspacePage)
    case playback(Playing?)
    case thumbnail(String, CGImage?)

    private enum Keys: CodingKey { case playing, thumbnail, jpeg }
    init(from decoder: Decoder) throws {
        let record = try decoder.container(keyedBy: Keys.self)
        if record.contains(.thumbnail) {
            // Decode here on the pipe reader, never during a SwiftUI redraw.
            // A damaged thumbnail must not terminate the controller session.
            let id = (try? record.decode(String.self, forKey: .thumbnail)) ?? ""
            let jpeg = try? record.decode(String.self, forKey: .jpeg)
            self = .thumbnail(id, jpeg.flatMap(Self.decodeFrame))
        } else if record.contains(.playing) {
            self = .playback(try record.decodeIfPresent(Playing.self, forKey: .playing))
        } else {
            self = .page(try WorkspacePage(from: decoder))
        }
    }

    fileprivate static func decodeFrame(_ jpeg: String) -> CGImage? {
        guard !jpeg.isEmpty, jpeg.utf8.count <= 256 * 1024, let bytes = Data(base64Encoded: jpeg),
              let source = CGImageSourceCreateWithData(bytes as CFData, nil) else { return nil }
        return CGImageSourceCreateThumbnailAtIndex(source, 0, [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceThumbnailMaxPixelSize: 288,
            kCGImageSourceShouldCacheImmediately: true
        ] as CFDictionary)
    }
}

// A lazy local session. The session can disappear without taking down the
// compact monitor, the worker, playback, or the terminal.
@MainActor final class Workspace: ObservableObject {
    let effects = TransferEffects()
    @Published var page: WorkspacePage? {
        didSet {
            if let page, !route.isEmpty, page.page == route, panel?.presented == true {
                effects.update(page)
            } else if page == nil { effects.reset() }
        }
    }
    @Published var playing: Playing? {
        didSet { progressChanged() }
    }
    private var returnToSummary = false

    func returnToMovie(_ id: String) {
        guard playing?.id == id, page?.modal.isEmpty != false, child != nil else { return }
        if route.isEmpty {
            returnToSummary = true
            route = page?.page ?? "library"
            visible(true)
        }
        send("return-viewing", value: id)
    }
    @Published var failed = false
    @Published var route = "" {
        didSet { if oldValue != route { effects.reset() } }
    }
    @Published private(set) var openingSection: String?
    @Published private var drafts: [String: (Int, String)] = [:]
    @Published private var checks: [String: (Int, Bool)] = [:]
    @Published private var previewPalette: MenuTheme?
    var theme: MenuTheme? { previewPalette ?? page?.theme }
    weak var panel: MenuPanel?
    private var child: Process?
    private var input: FileHandle?
    private var seq = 0
    private var busy = 0
    @Published private(set) var pendingAction: String?
    private var pickerID: String?
    private var previousSections: [String] = []
    private var pendingFiles: [String]?
    @Published private(set) var fileTarget = false
    private var exitDrag: Task<Void, Never>?
    var progressChanged: () -> Void = {}
    private let writes = DispatchQueue(label: "flow.menu.actions")
    #if FLOW_SMOKE
    var frameFixture: ((String, String, Double?, Int) -> Void)?
    #endif
    // Frame requests are transient, independent of form edits and their acknowledgements.
    lazy var movieFrames = MovieFrames { [weak self] id, screen, seconds, lane in
        guard let self else { return }
        #if FLOW_SMOKE
        if let frameFixture = self.frameFixture {
            frameFixture(id, screen, seconds, lane)
            return
        }
        #endif
        guard let input = self.input else { return }
        let request: [String: Any] = ["op": "watch-frame", "id": id, "screen": screen, "lane": lane,
                                      "value": seconds.map { $0 as Any } ?? NSNull()]
        guard var line = try? JSONSerialization.data(withJSONObject: request) else { return }
        line.append(10)
        let bytes = line
        self.writes.async { try? input.write(contentsOf: bytes) }
    }

    func prepare() {
        if child == nil { start(preparing: true) }
    }

    var editInFlight: Bool { !drafts.isEmpty || !checks.isEmpty }

    func checked(_ field: Field) -> Bool { checks[field.id]?.1 ?? field.on ?? false }

    var hasParent: Bool { !previousSections.isEmpty }

    // Main tabs replace one another. Secondary pages return to their origin,
    // including when a user alternates between Help and History.
    func selectRoute(_ tab: String) {
        guard tab != route else { return }
        if ["settings", "help", "history"].contains(tab) {
            if let earlier = previousSections.firstIndex(of: tab) {
                previousSections.removeSubrange(earlier...)
            } else if !route.isEmpty { previousSections.append(route) }
        } else { previousSections.removeAll() }
        route = tab
    }

    func show(_ tab: String, section: String = "") {
        let first = route.isEmpty
        if first, let page, page.modal.isEmpty, page.page != tab { self.page = nil }
        if tab == "settings", !section.isEmpty {
            openingSection = section.hasPrefix("youtube-") ? "tools" : section == "release" ? "updates" : section
        }
        selectRoute(tab)
        if child == nil { start() }
        if first { visible(true) }
        if page?.modal.isEmpty != false || (tab == "settings" && page?.modal == "WatchActions") {
            returnToSummary = false
            send("tab", id: section, value: tab)
        }
    }

    func visible(_ yes: Bool) {
        if !yes {
            effects.reset()
            movieFrames.clear()
        }
        if child != nil { send("visible", value: yes) }
    }

    func goBack() {
        if let page, !page.modal.isEmpty {
            let exits = ["no", "close", "setup-back", "setup-cancel", "tp-cancel", "destination-cancel",
                         "audio-cancel", "watch-dismiss", "preview-close", "tools-close", "browser-cancel",
                         "download-dismiss", "prepare-hide", "cloud-dismiss", "install-no", "watch-link-cancel"]
            if let button = exits.compactMap({ page.field($0) }).first {
                if !button.disabled {
                    send("press", id: button.id)
                    if returnToSummary && button.key == "watch-dismiss" {
                        self.page = nil
                        back()
                    }
                }
                return
            }
        }
        if let previous = previousSections.popLast() {
            route = previous
            send("tab", value: previous)
        } else { back() }
    }

    func back() {
        returnToSummary = false
        previousSections = []
        pendingFiles = nil
        visible(false)
        route = ""
    }

    func stop() {
        movieFrames.clear()
        if let input { writes.async { try? input.close() } }
        input = nil
        child = nil
        playing = nil
        returnToSummary = false
        page = nil
        drafts = [:]
        checks = [:]
        previewPalette = nil
        pickerID = nil
        pendingFiles = nil
        previousSections = []
        openingSection = nil
        busy = 0
        pendingAction = nil
    }

    static var executable: URL {
        let bin = Bundle.main.executableURL!.deletingLastPathComponent()
        return bin.lastPathComponent == "MacOS" ? bin.appendingPathComponent("Flow")
            : bin.deletingLastPathComponent().appendingPathComponent("Flow.app/Contents/MacOS/Flow")
    }

    private func start(preparing: Bool = false) {
        failed = false
        let process = Process(), requests = Pipe(), updates = Pipe()
        let bin = Bundle.main.executableURL!.deletingLastPathComponent()
        let app = Self.executable
        if FileManager.default.isExecutableFile(atPath: app.path) {
            process.executableURL = app
            process.arguments = [preparing ? "--prepare" : "--workspace"]
        } else {
            process.executableURL = bin.appendingPathComponent("python")
            process.arguments = ["-I", "-m", "flow.menu_ui"] + (preparing ? ["--prepare"] : [])
        }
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
                    guard let event = try? decoder.decode(WorkspaceEvent.self, from: buffer[..<i]) else { break read }
                    buffer.removeSubrange(...i)
                    DispatchQueue.main.async { [weak self] in
                        guard let self, self.child === process else { return }
                        switch event {
                        case .playback(let movie): self.playing = movie
                        case .thumbnail(let id, let image): self.movieFrames.receive(id, image)
                        case .page(let view): self.receive(view)
                        }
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
        if busy > 0 && busy <= view.seq {
            busy = 0
            if pendingAction != nil { pendingAction = nil }
        }
        // A stale response cannot clear an optimistic edit. Its replacement
        // has not arrived yet, so doing so would briefly restore old text.
        guard view.seq >= seq else { return }
        if let old = page?.previewItem, page?.screen != view.screen ||
            old.facts?["frameScreen"] != view.previewItem?.facts?["frameScreen"] ||
            view.previewItem?.facts?["frameSource"] == nil {
            movieFrames.clear()
        }
        if previewPalette != nil { previewPalette = nil }
        if !drafts.isEmpty { drafts = drafts.filter { $0.value.0 > view.seq } }
        if !checks.isEmpty { checks = checks.filter { $0.value.0 > view.seq } }
        if !route.isEmpty { selectRoute(view.page) }
        page = view
        if openingSection != nil { openingSection = nil }
        if view.page == "queue" { progressChanged() }
        if let paths = pendingFiles {
            pendingFiles = nil
            if route == "new", view.page == route, view.modal.isEmpty {
                send("drop", value: paths, from: view)
            }
        }
        if let picker = view.picker, picker.id != pickerID { pick(picker) }
    }

    func dragTarget(_ inside: Bool) {
        // AppKit and SwiftUI momentarily hand off the drag over the editor.
        exitDrag?.cancel()
        if inside {
            if !fileTarget { fileTarget = true }
        } else {
            exitDrag = Task { @MainActor [weak self] in
                do { try await Task.sleep(nanoseconds: 95_000_000) } catch { return }
                self?.fileTarget = false
            }
        }
    }

    func offer(_ paths: [String]) {
        exitDrag?.cancel()
        if fileTarget { fileTarget = false }
        guard page?.modal.isEmpty != false, panel?.choosing != true else { return }
        guard !paths.isEmpty else { send("drop-error"); return }
        if route == "new", page?.page == route {
            send("drop", value: paths)
        } else {
            pendingFiles = (pendingFiles ?? []) + paths
            show("new")
        }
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
        dialog.allowsMultipleSelection = picker.kind == "torrent"
        if picker.kind == "torrent", let type = UTType(filenameExtension: "torrent") {
            dialog.allowedContentTypes = [type]
        }
        if picker.path.hasPrefix("/") { dialog.directoryURL = URL(fileURLWithPath: picker.path) }
        // A sheet would place a square dimming layer over the rounded glass.
        panel.choosing = true
        panel.makeFirstResponder(nil)
        panel.resignKey()
        if #available(macOS 14, *) { NSApp.activate() }
        else { NSApp.activate(ignoringOtherApps: true) }
        dialog.level = NSWindow.Level(rawValue: panel.level.rawValue + 1)
        dialog.begin { [weak self] result in
            panel.choosing = false
            guard let self, self.pickerID == picker.id else { return }
            if dialog.allowsMultipleSelection {
                self.send("picked", id: picker.id, value: result == .OK ? dialog.urls.map { $0.path } : [])
            } else {
                self.send("picked", id: picker.id, value: result == .OK ? (dialog.url?.path ?? "") : "")
            }
            if panel.presented { panel.makeKeyAndOrderFront(nil) }
        }
        dialog.makeKeyAndOrderFront(nil)
    }

    func send(_ op: String, id: String = "", value: Any = "", from source: WorkspacePage? = nil) {
        guard let input else { return }
        let origin = source ?? page
        if !id.isEmpty, op != "picked", op != "tab", origin?.page != route { return }
        let submit = op == "press" || op == "watch-link-open"
        if submit, busy > 0 { return }
        seq += 1
        var event: [String: Any] = ["op": op, "seq": seq, "id": id, "value": value,
                                    "screen": origin?.screen ?? "", "revision": origin?.revision ?? "",
                                    "choices": origin?.choices ?? ""]
        let jobs = origin?.field("jobs")
        let selectingJob = op == "choose" && jobs?.id == id
        if selectingJob || op == "press" {
            event["job"] = jobs?.jobID(at: selectingJob ? value as? Int : nil)
                ?? origin?.field("history-table").flatMap { $0.cardID(at: $0.index ?? -1) }
        }
        guard var line = try? JSONSerialization.data(withJSONObject: event) else { seq -= 1; return }
        if op == "edit", let text = value as? String { drafts[id] = (seq, text) }
        if op == "check", let state = value as? Bool { checks[id] = (seq, state) }
        // Preview locally, without blocking a second choice or Save. Writes
        // are serial, and receive ignores replies preceding the last edit.
        if op == "press", let palette = origin?.fields.first(where: { $0.id == id })?.palette {
            previewPalette = palette
        } else if submit || selectingJob {
            busy = seq
            if submit, let key = origin?.fields.first(where: { $0.id == id })?.key,
               ["youtube-check", "setup-youtube-check", "enqueue", "yt-play", "yt-save"].contains(key) {
                pendingAction = id
            }
        }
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

// The controller owns one newline-delimited draft. Local attachments are
// separate rows in the menu, never editable path fragments in the URL field.
struct SourceDraft {
    let text: String
    let files: [String]

    init(_ value: String, kind: Int?, local: [String]? = nil) {
        var lines = [String](), paths = [String]()
        let attached = Set(local ?? [])
        for line in value.components(separatedBy: "\n") {
            if line.hasPrefix("/") && (attached.contains(line) || (kind != 2 && line.lowercased().hasSuffix(".torrent"))) {
                paths.append(line)
            } else { lines.append(line) }
        }
        files = paths
        text = lines.joined(separator: "\n")
    }

    static func combined(_ text: String, _ files: [String]) -> String {
        ((text.isEmpty ? [] : [text]) + files).joined(separator: "\n")
    }

    static func accepts(_ value: String) -> Bool {
        guard value.utf8.count <= 32768 && !value.contains("\0") else { return false }
        return value.filter(\.isNewline).count + (value.last?.isNewline == true ? 0 : 1) <= 100
    }

    static func paste(_ incoming: String, into current: String, range: NSRange) -> String {
        let cleaned = incoming.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
        let start = cleaned.trimmingCharacters(in: .whitespacesAndNewlines)
        guard ["https://", "http://", "magnet:?"].contains(where: start.hasPrefix) else { return cleaned }
        // A query may itself contain https://. Split only at whitespace or
        // the boundary of a fresh paste, never inside a signed URL.
        let urls = start.components(separatedBy: .whitespacesAndNewlines).filter { !$0.isEmpty }.joined(separator: "\n")
        let original = current as NSString
        let before = original.substring(to: range.location)
        let after = original.substring(from: NSMaxRange(range))
        return (before.isEmpty || before.hasSuffix("\n") ? "" : "\n") + urls +
            (after.isEmpty || after.hasPrefix("\n") ? "" : "\n")
    }

    var height: CGFloat { height(for: 230) }

    func height(for width: CGFloat) -> CGFloat {
        guard !text.isEmpty else { return 18 }
        // Match NSTextView's line breaking, even when an overlay scrollbar
        // becomes a full-width scroller. Stop laying out after four lines.
        let storage = NSTextStorage(string: text + "\u{200B}", attributes: [.font: NSFont.systemFont(ofSize: 13)])
        let layout = NSLayoutManager()
        let container = NSTextContainer(size: NSSize(width: max(1, width), height: .greatestFiniteMagnitude))
        container.lineFragmentPadding = 0
        container.maximumNumberOfLines = 4
        layout.addTextContainer(container)
        storage.addLayoutManager(layout)
        layout.ensureLayout(for: container)
        return max(18, ceil(layout.usedRect(for: container).height) + 1)
    }
}

@MainActor final class SourceTextView: NSTextView {
    var changed: (String) -> Void = { _ in }
    var valid: (String) -> Bool = SourceDraft.accepts
    var rejected: () -> Void = {}
    var addFiles: ([String]) -> Void = { _ in }
    var dragTarget: (Bool) -> Void = { _ in }

    override func mouseDown(with event: NSEvent) {
        window?.makeKey()
        super.mouseDown(with: event)
    }

    override func shouldChangeText(in affectedCharRange: NSRange, replacementString: String?) -> Bool {
        if let replacementString, affectedCharRange.location != NSNotFound,
           (replacementString.utf8.count > 32768 ||
            !valid((string as NSString).replacingCharacters(in: affectedCharRange, with: replacementString))) {
            rejected()
            return false
        }
        return super.shouldChangeText(in: affectedCharRange, replacementString: replacementString)
    }

    // The editor scrolls independently after four lines. Use the same
    // line width here and when measuring the draft, including the caret.
    func fitTextWidth() {
        let width = max(1, bounds.width - MenuScroll.gutter)
        if let container = textContainer, container.size.width != width {
            container.size = NSSize(width: width, height: .greatestFiniteMagnitude)
        }
    }

    override func setFrameSize(_ newSize: NSSize) {
        super.setFrameSize(newSize)
        if textContainer?.widthTracksTextView == false { fitTextWidth() }
    }

    override func didChangeText() {
        super.didChangeText()
        changed(string)
    }

    override func paste(_ sender: Any?) { pasteBoard(.general) }
    override func pasteAsPlainText(_ sender: Any?) { pasteBoard(.general) }

    func pasteBoard(_ board: NSPasteboard) {
        if let files = LocalDrop.files(board) {
            addFiles(files)
            return
        }
        guard let raw = board.string(forType: .string) ?? board.string(forType: .URL) else { return }
        guard raw.utf8.count <= 32768 else { rejected(); return }
        let range = selectedRange()
        insertText(SourceDraft.paste(raw, into: string, range: range), replacementRange: range)
    }

    override func keyDown(with event: NSEvent) {
        if let action = MenuPanel.editAction(event), tryToPerform(action, with: nil) { return }
        super.keyDown(with: event)
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if let action = MenuPanel.editAction(event), tryToPerform(action, with: nil) { return true }
        return super.performKeyEquivalent(with: event)
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        if sender.draggingPasteboard.availableType(from: [.fileURL]) != nil {
            dragTarget(true)
            return .copy
        }
        return super.draggingEntered(sender)
    }

    override func draggingUpdated(_ sender: NSDraggingInfo) -> NSDragOperation {
        if sender.draggingPasteboard.availableType(from: [.fileURL]) != nil { return .copy }
        return super.draggingUpdated(sender)
    }

    override func draggingExited(_ sender: NSDraggingInfo?) {
        dragTarget(false)
        super.draggingExited(sender)
    }

    override func prepareForDragOperation(_ sender: NSDraggingInfo) -> Bool {
        sender.draggingPasteboard.availableType(from: [.fileURL]) != nil || super.prepareForDragOperation(sender)
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        if let files = LocalDrop.files(sender.draggingPasteboard) {
            addFiles(files)
            return true
        }
        return super.performDragOperation(sender)
    }
}

// AppKit tries to reveal the caret in the old one-line viewport before
// SwiftUI receives the new height. Keep short drafts anchored during that edit.
final class SourceClipView: NSClipView {
    private static let expandedHeight = SourceDraft("a\nb\nc\nd", kind: 0).height

    override func constrainBoundsRect(_ proposedBounds: NSRect) -> NSRect {
        var rect = super.constrainBoundsRect(proposedBounds)
        if let documentView, documentView.frame.height <= Self.expandedHeight {
            rect.origin.y = 0
        }
        return rect
    }
}

private struct SourceEditor: NSViewRepresentable {
    @Binding var text: String
    let prompt: String
    let tint: Color
    let ink: Color
    let valid: (String) -> Bool
    let rejected: () -> Void
    let drop: ([String]) -> Void
    let dragTarget: (Bool) -> Void

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.contentView = SourceClipView()
        scroll.drawsBackground = false
        MenuScroll.configure(scroll)
        let editor = SourceTextView(frame: NSRect(x: 0, y: 0, width: 246, height: 18))
        editor.isRichText = false
        editor.isAutomaticQuoteSubstitutionEnabled = false
        editor.isAutomaticDashSubstitutionEnabled = false
        editor.isAutomaticTextReplacementEnabled = false
        editor.isAutomaticSpellingCorrectionEnabled = false
        editor.isContinuousSpellCheckingEnabled = false
        editor.drawsBackground = false
        editor.font = .systemFont(ofSize: 13)
        editor.textContainerInset = .zero
        editor.textContainer?.lineFragmentPadding = 0
        editor.textContainer?.widthTracksTextView = false
        editor.fitTextWidth()
        editor.isHorizontallyResizable = false
        editor.isVerticallyResizable = true
        editor.autoresizingMask = [.width]
        editor.minSize = .zero
        editor.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)
        editor.allowsUndo = true
        scroll.documentView = editor
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        guard let editor = scroll.documentView as? SourceTextView else { return }
        editor.setAccessibilityLabel(prompt)
        editor.changed = { text = $0 }
        editor.valid = valid
        editor.rejected = rejected
        editor.addFiles = drop
        editor.dragTarget = dragTarget
        if editor.string != text && !editor.hasMarkedText() {
            editor.string = text
            editor.setSelectedRange(NSRange(location: (text as NSString).length, length: 0))
            editor.scrollRangeToVisible(editor.selectedRange())
        }
        editor.textColor = NSColor(ink)
        editor.insertionPointColor = NSColor(tint)
    }
}

private struct SourceFileRow: View {
    let path: String
    let removeLabel: String
    let remove: () -> Void
    @State private var hover = false
    var body: some View {
        let file = URL(fileURLWithPath: path)
        HStack(spacing: 7) {
            Image(systemName: file.pathExtension.lowercased() == "torrent" ? "arrow.down.doc" : "doc")
                .foregroundStyle(.secondary)
            Text(file.lastPathComponent).lineLimit(1).truncationMode(.middle).help(path)
            Spacer(minLength: 0)
            Button(action: remove) {
                Image(systemName: "xmark.circle.fill").frame(width: 20, height: 20)
                    .contentShape(Circle()).foregroundStyle(.secondary)
            }.buttonStyle(Press()).opacity(hover ? 1 : 0).help(removeLabel).accessibilityLabel(removeLabel)
        }.padding(.horizontal, 12).frame(height: 32)
            .background(WorkspaceControls.fill, in: Capsule()).contentShape(Capsule())
            .onHover { hover = $0 }.animation(.easeOut(duration: 0.12), value: hover)
    }
}

// A wheel event over the floating selector belongs to the list underneath.
@MainActor final class ScrollTarget: ObservableObject {
    weak var view: NSScrollView?
    let anchors = NSMapTable<NSString, NSView>.strongToWeakObjects()
    private var lookup: Task<Void, Never>?
    private let motion = MenuMotion()

    func stop() {
        lookup?.cancel()
        motion.cancel()
    }

    func reveal(_ id: String, inset: CGFloat, reduced: Bool, minimal: Bool = false, canGrow: Bool = false) {
        stop()
        // Scroll against the growing document, not the old, clamped range
        // SwiftUI has when it receives the disclosure action.
        lookup = Task { @MainActor [weak self] in
            guard let self else { return }
            // During dismissal a short-lived picker and the restored form
            // can coexist. Resolve the actual header's own scroll view.
            for _ in 0..<(minimal ? 36 : 6) {
                if let anchor = anchors.object(forKey: id as NSString),
                   anchor.enclosingScrollView?.window != nil, !minimal || anchor.bounds.height > 0 { break }
                if Task.isCancelled { return }
                try? await Task.sleep(nanoseconds: 8_000_000)
            }
            guard !Task.isCancelled, let header = anchors.object(forKey: id as NSString),
                  let scroll = header.enclosingScrollView, let doc = scroll.documentView else { return }
            view = scroll
            let clip = scroll.contentView
            let origin = clip.bounds.origin
            let originalHeight = clip.bounds.height
            let rect = header.convert(header.bounds, to: doc)
            let end = doc.isFlipped ? rect.minY - inset : rect.maxY + inset - clip.bounds.height
            // Scroll only the overflow that will still exist after the
            // panel has grown. A short queue never needs to move its bar.
            let spare = canGrow ? max(0, (scroll.window as? MenuPanel)?.growthRoom ?? 0) : 0
            guard minimal || end > origin.y else { return }
            let advance: (CGFloat) -> Void = { [weak scroll] progress in
                guard let scroll, scroll.window != nil, scroll.documentView === doc else { return }
                var bounds = clip.bounds
                let goal: CGFloat
                if minimal {
                    // The result and its footer resize together. Move just enough
                    // to clear the bottom fade, keeping the heading above it.
                    guard header.enclosingScrollView === scroll else { return }
                    let frame = header.convert(header.bounds, to: doc)
                    let bottom = min(frame.maxY + 18 - bounds.height, frame.minY - inset)
                    let y = doc.isFlipped ? bottom : max(frame.minY - 18, frame.maxY + inset - bounds.height)
                    let growth = max(0, spare - (bounds.height - originalHeight))
                    goal = min(origin.y + (y - origin.y) * progress, doc.bounds.height - bounds.height - growth)
                } else {
                    let growth = max(0, spare - (bounds.height - originalHeight))
                    goal = min(origin.y + (end - origin.y) * progress, doc.bounds.height - bounds.height - growth)
                }
                guard goal > origin.y else { return }
                let scale = scroll.window?.backingScaleFactor ?? 1
                bounds.origin.y = (goal * scale).rounded() / scale
                let target = clip.constrainBoundsRect(bounds).origin
                if target != clip.bounds.origin {
                    clip.scroll(to: target)
                    scroll.reflectScrolledClipView(clip)
                }
            }
            if reduced { advance(1) }
            else { motion.run(in: scroll.window, duration: FoldMotion.duration, update: advance) }
        }
    }
}

private struct FoldAnchor: NSViewRepresentable {
    let id: String
    let target: ScrollTarget
    func makeNSView(context: Context) -> NSView { NSView() }
    func updateNSView(_ view: NSView, context: Context) {
        target.anchors.setObject(view, forKey: id as NSString)
        #if FLOW_SMOKE
        view.identifier = NSUserInterfaceItemIdentifier("anchor-" + id)
        #endif
    }
}

// Reserve AppKit's entire tracking width, including the expanded thumb.
// The track stays in the gutter when the pointer enters or leaves it.
@MainActor enum MenuScroll {
    static let gutter = ceil(NSScroller.scrollerWidth(for: .mini, scrollerStyle: .overlay)) + 2

    static func configure(_ scroll: NSScrollView, top: CGFloat = 0, bottom: CGFloat = 0) {
        if scroll.scrollerStyle != .overlay { scroll.scrollerStyle = .overlay }
        if !scroll.hasVerticalScroller { scroll.hasVerticalScroller = true }
        if !scroll.autohidesScrollers { scroll.autohidesScrollers = true }
        if scroll.verticalScroller?.controlSize != .mini {
            scroll.verticalScroller?.controlSize = .mini
        }
        if #unavailable(macOS 14), scroll.scrollerInsets.top != top || scroll.scrollerInsets.bottom != bottom {
            scroll.scrollerInsets = NSEdgeInsets(top: top, left: 0, bottom: bottom, right: 0)
        }
    }
}

private extension View {
    @ViewBuilder func indicatorMargins(top: CGFloat, bottom: CGFloat) -> some View {
        if #available(macOS 14, *) {
            contentMargins(.top, top, for: .scrollIndicators)
                .contentMargins(.bottom, bottom, for: .scrollIndicators)
        } else {
            self
        }
    }
}

private struct MenuScrollFade: View {
    let top: CGFloat
    let bottom: CGFloat
    var covered: CGFloat = 0

    private func fade(_ direction: UnitPoint) -> LinearGradient {
        LinearGradient(stops: [
            .init(color: .clear, location: 0),
            .init(color: .black.opacity(0.15), location: 0.25),
            .init(color: .black.opacity(0.85), location: 0.75),
            .init(color: .black, location: 1)
        ], startPoint: direction, endPoint: direction == .top ? .bottom : .top)
    }

    var body: some View {
        VStack(spacing: 0) {
            Color.clear.frame(height: covered)
            fade(.top).frame(height: max(0, top - covered))
            Color.black
            fade(.bottom).frame(height: bottom)
        }
    }
}

private struct ScrollAttachment: NSViewRepresentable {
    var target: ScrollTarget? = nil
    var top: CGFloat = 0
    var bottom: CGFloat = 0

    func makeNSView(context: Context) -> NSView { NSView() }
    func updateNSView(_ view: NSView, context: Context) {
        DispatchQueue.main.async { [weak view] in
            guard let scroll = view?.enclosingScrollView else { return }
            target?.view = scroll
            MenuScroll.configure(scroll, top: top, bottom: bottom)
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
        private var dragging = false
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
        override func scrollWheel(with event: NSEvent) {
            guard let list = tracking?.target?.view, list.window === window,
                  let doc = list.documentView else { super.scrollWheel(with: event); return }
            // A HostingScrollView can ignore a wheel event outside its hit
            // area. Apply the system's deltas (including momentum) only once.
            tracking?.target?.stop()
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
            dragging = false
        }

        override func mouseDragged(with event: NSEvent) {
            guard let start else { return }
            if !dragging && abs(convert(event.locationInWindow, from: nil).x - start.x) < 3 { return }
            dragging = true
            tracking?.track(index(event))
        }

        override func mouseUp(with event: NSEvent) {
            guard start != nil else { return }
            let end = Int(index(event).rounded())
            start = nil
            if dragging { tracking?.track(nil) }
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

enum WorkspaceControls {
    static let height: CGFloat = 35
    static func tabs(_ tr: (String, String) -> String) -> [(id: String, name: String)] {
        [("new", tr("Добавить", "Add")), ("queue", tr("Очередь", "Queue")),
         ("library", tr("Смотреть", "Watch")), ("youtube", "YouTube")]
    }
    static func hasTabs(_ page: String) -> Bool { ["new", "queue", "library", "youtube"].contains(page) }
    static let periods = [60, 600, 3600, 0]
    static let fill = Color.primary.opacity(0.105)
    static func periods(for span: Double?) -> [Int] {
        periods.filter { $0 <= 60 || Double($0) <= (span ?? 0) }
    }
}

struct FlowSegments: View {
    let labels: [String]
    let selected: Int?
    var icons: [String]? = nil
    var target: ScrollTarget? = nil
    var liftsOnDrag = true
    let select: (Int) -> Void
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.colorScheme) private var scheme
    @State private var held: CGFloat?
    @State private var pending: Int?
    private var motion: Animation? { reduced ? nil : .spring(response: 0.32, dampingFraction: 0.90) }

    // Keep the thumb at its destination while the controller acknowledges
    // the new period. Don't snap back for a frame after releasing a drag.
    private func choose(_ i: Int) {
        withAnimation(motion) { pending = i }
        select(i)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.65) {
            if pending == i { pending = nil }
        }
    }

    func label(_ i: Int) -> some View {
        VStack(spacing: 5) {
            if let icons { Image(systemName: icons[i]).font(.system(size: 16)).frame(height: 18) }
            Text(labels[i]).font(.system(size: labels.count == 5 && icons == nil ? 11 : icons == nil ? 12 : 11.5))
                .lineLimit(1).minimumScaleFactor(0.84)
                .padding(.horizontal, labels.count == 5 && icons == nil ? 3 : 0)
        }.frame(maxWidth: .infinity, maxHeight: .infinity).contentShape(Rectangle())
    }

    private var shape: RoundedRectangle {
        RoundedRectangle(cornerRadius: icons == nil ? 30 : 17, style: icons == nil ? .circular : .continuous)
    }

    private var lens: some View {
        shape.fill(Color.primary.opacity(scheme == .dark ? 0.145 : 0.095))
    }

    var body: some View {
        GeometryReader { geo in
            let w = max(1, (geo.size.width - 6) / CGFloat(labels.count))
            let offset = held ?? CGFloat(pending ?? selected ?? 0)
            let scale = liftsOnDrag && held != nil && !reduced ? CGSize(width: 1.035, height: 1.08) : CGSize(width: 1, height: 1)
            let visible = held != nil || pending != nil || selected != nil
            ZStack(alignment: .leading) {
                lens.frame(width: w).scaleEffect(scale).offset(x: w * offset)
                    .opacity(visible ? 1 : 0).allowsHitTesting(false)
                HStack(spacing: 0) {
                    ForEach(Array(labels.enumerated()), id: \.element) { i, _ in
                        Button { choose(i) } label: { label(i) }
                            .buttonStyle(Press()).foregroundStyle(.primary.opacity(icons == nil ? 0.8 : 0.92))
                            .accessibilityAddTraits(selected == i ? .isSelected : [])
                            .transition(.opacity)
                    }
                }
                HStack(spacing: 0) {
                    ForEach(Array(labels.enumerated()), id: \.element) { i, _ in label(i) }
                }.foregroundStyle(.primary).mask(alignment: .leading) {
                    shape.frame(width: w).scaleEffect(scale).offset(x: w * offset).opacity(visible ? 1 : 0)
                }.accessibilityHidden(true).allowsHitTesting(false)
            }.padding(3)
                .animation(held == nil ? motion : nil, value: offset)
                .animation(motion, value: labels)
                .overlay {
                    SegmentTracking(count: labels.count, target: target, track: { held = $0 }, select: choose)
                }
        }.frame(height: icons == nil ? WorkspaceControls.height : 54)
            .background(icons == nil ? WorkspaceControls.fill : .clear, in: Capsule())
            .onChange(of: selected) { value in
                if pending == value { pending = nil }
            }
            .onChange(of: labels) { _ in held = nil; pending = nil }
            .onDisappear { held = nil; pending = nil }
    }
}

// The outgoing view stays in the hierarchy until it has folded into its
// header. Measuring at full height keeps labels from re-wrapping mid-flight.
private struct RevealLayout: Layout {
    let fraction: CGFloat
    // Only the clip changes during a disclosure. SwiftUI rebuilds the cache
    // on subview changes. Remeasure as well if the proposed width changes.
    struct Cache {
        var width: CGFloat?
        var fullSize: CGSize?
    }
    func makeCache(subviews: Subviews) -> Cache { Cache() }
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout Cache) -> CGSize {
        guard let child = subviews.first else { return .zero }
        if cache.width != proposal.width || cache.fullSize == nil {
            cache.width = proposal.width
            cache.fullSize = child.sizeThatFits(ProposedViewSize(width: proposal.width, height: nil))
        }
        let size = cache.fullSize ?? .zero
        return CGSize(width: size.width, height: size.height * max(0, min(1, fraction)))
    }
    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout Cache) {
        subviews.first?.place(at: bounds.origin, anchor: .topLeading,
                              proposal: ProposedViewSize(width: bounds.width, height: nil))
    }
}

enum FoldMotion {
    static let duration = 0.255
    static let settle = UInt64((duration + 0.055) * 1e9)
}

// A new workspace snapshot no longer contains the closed rows or graph.
// Hold that last payload until the clip has closed, including on a fast
// reversal. A cancelled close can never remove a reopened chart.
private struct FlowFold<Value: Equatable, Content: View>: View {
    let value: Value?
    var motion: Animation = .easeInOut(duration: FoldMotion.duration)
    @ViewBuilder let content: (Value) -> Content
    @State private var retained: Value?
    @Environment(\.accessibilityReduceMotion) private var reduced

    var body: some View {
        let open = value != nil
        VStack(alignment: .leading, spacing: 0) {
            if let visible = value ?? retained {
                content(visible).fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .modifier(Reveal(fraction: open ? 1 : 0))
        .allowsHitTesting(open).accessibilityHidden(!open)
        .animation(reduced ? nil : motion, value: open)
        .onChange(of: value) { new in
            if let new { retained = new }
        }
        .task(id: open) {
            if open { retained = value; return }
            guard retained != nil else { return }
            if !reduced {
                do { try await Task.sleep(nanoseconds: FoldMotion.settle) } catch { return }
            }
            if !Task.isCancelled { retained = nil }
        }
    }
}

private struct Reveal: ViewModifier, Animatable {
    var fraction: CGFloat
    var animatableData: CGFloat {
        get { fraction }
        set { fraction = newValue }
    }
    func body(content: Content) -> some View {
        RevealLayout(fraction: fraction) { content }
            .clipped().opacity(min(1, max(0, fraction * 1.25)))
    }
}

extension AnyTransition {
    static var flowReveal: Self {
        .modifier(active: Reveal(fraction: 0), identity: Reveal(fraction: 1))
    }
}

// Measure only short forms. A long list, or a filtered library, keeps its
// viewport. The footer is outside the scroll view and counts exactly once.
private struct FormSize: PreferenceKey {
    static var defaultValue: [String: CGFloat] { [:] }
    static func reduce(value: inout [String: CGFloat], nextValue: () -> [String: CGFloat]) {
        value.merge(nextValue(), uniquingKeysWith: max)
    }
}

private extension View {
    func measured(for page: WorkspacePage, part: String) -> some View {
        // Keep the document mounted when the last job leaves the measured
        // queue and the empty page switches to its fixed height.
        background {
            if page.fitsContent {
                GeometryReader { geo in
                    Color.clear.preference(key: FormSize.self, value: [page.screen + part: ceil(geo.size.height)])
                }
            }
        }
    }
}

private extension WorkspacePage {
    var fitsContent: Bool {
        if modal.isEmpty {
            if page == "settings" || page == "youtube" { return true }
            if page == "queue", let rows = field("jobs")?.rows { return (1...4).contains(rows.count) }
            return page == "history" && (field("history-table")?.rows?.count ?? 0) < 5
        }
        // Regular disclosures scroll within a stable viewport. Only small
        // self-sizing dialogs and explicit queue controls resize the window.
        if modal == "YouTubeSetup" { return true }
        return !["QuickSetup", "CloudBrowser", "Details"].contains(modal)
            && !fields.contains { $0.kind == "fold" }
    }
}

private struct MovieArrival: ViewModifier {
    let enabled: Bool
    @State private var visible = false
    @Environment(\.accessibilityReduceMotion) private var reduced

    func body(content: Content) -> some View {
        let hidden = enabled && !reduced && !visible
        content.opacity(hidden ? 0 : 1).offset(y: hidden ? 5 : 0)
            .onAppear {
                if enabled && !reduced {
                    withAnimation(.easeOut(duration: 0.235)) { visible = true }
                }
            }
    }
}

struct WorkspaceView: View {
    @State private var sizes: [String: CGFloat] = [:]

    private var heightLimit: CGFloat {
        min(558, max(220, (hub.panel?.screen?.visibleFrame.height ?? 720) - 62))
    }
    private func height(document: CGFloat, footer: CGFloat) -> CGFloat {
        min(heightLimit, max(142, 37 + document + footer))
    }

    private var contentHeight: CGFloat {
        // The thumb can move immediately, but the outgoing page is still on
        // screen until the controller replies. Don't resize to an estimate
        // between two known tab heights, especially during rapid reversals.
        if let page = hub.page, page.page != hub.route, page.modal.isEmpty,
           WorkspaceControls.hasTabs(page.page), WorkspaceControls.hasTabs(hub.route),
           let panel = hub.panel, panel.presented {
            return panel.frame.height - 30
        }
        guard let page = hub.page, page.page == hub.route else { return loadingHeight }
        if page.installation != nil && !hub.failed { return page.preferredHeight }
        if page.fitsContent {
            if let doc = sizes[page.screen + ".doc"], let footer = sizes[page.screen + ".foot"] {
                return height(document: doc, footer: footer)
            }
            // Keep the presented height until both measurements for THIS
            // screen arrive. Never fit an estimated dialog en route.
            if page.page == "queue", page.modal.isEmpty { return page.preferredHeight }
            if let panel = hub.panel, panel.presented { return panel.frame.height - 30 }
        }
        return page.preferredHeight
    }
    @ObservedObject var model: Model
    @ObservedObject var hub: Workspace
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced
    @StateObject private var scrollTarget = ScrollTarget()
    var transition: Animation? { reduced ? nil : .easeInOut(duration: 0.23) }
    private var tabTransition: AnyTransition {
        guard !reduced else { return .identity }
        return .opacity.animation(.easeInOut(duration: 0.14))
    }
    func tr(_ ru: String, _ en: String) -> String { model.tr(ru, en) }
    private var modal: Bool { hub.page?.modal.isEmpty == false }
    private var preferences: Bool { !modal && hub.route == "settings" }
    private var loadingHeight: CGFloat {
        if hub.route == "queue" {
            return model.data.count == 0 ? WorkspacePage.emptyQueueHeight : min(558, 393 + CGFloat(model.data.count) * 77)
        }
        if preferences || hub.route == "youtube" || hub.route == "history" || model.data.count > 0,
           let panel = hub.panel, panel.presented { return panel.frame.height - 30 }
        // Without a first snapshot the idle queue would grow to full height
        // and immediately shrink again when the controller responds.
        return 558
    }
    private var title: String {
        switch hub.page?.modal ?? "" {
        case "Confirm": return tr("Подтверждение", "Confirm")
        case "DestinationPicker", "Browser": return tr("Папка загрузки", "Destination")
        case "QuickSetup": return tr("Быстрая настройка", "Quick setup")
        case "YouTubeSetup": return tr("YouTube через Chrome", "YouTube via Chrome")
        case "CloudSourcePicker": return tr("Google Диск", "Google Drive")
        case "TorrentPicker": return tr("Файлы торрента", "Torrent files")
        case "Details": return tr("Подробности", "Details")
        case "WatchActions":
            return hub.page?.field("watch-item")?.media?.first?.kind == "file" ? tr("Файл", "File") : tr("Смотреть", "Watch")
        case "WatchPreparation": return tr("Подготовка", "Prepare")
        case "WatchLink": return tr("Ссылка Google Диска", "Google Drive link")
        case "WatchDownload": return tr("Скачать", "Download")
        case "FilePreview": return tr("Сведения", "File information")
        case "AudioPicker": return tr("Звук", "Audio")
        case "" where hub.route == "history": return tr("История", "History")
        case "" where hub.route == "help": return tr("Помощь", "Help")
        default: return "Flow"
        }
    }
    private var workspace: some View {
        let pages = WorkspaceControls.tabs(tr)
        let selected = pages.firstIndex { $0.id == hub.route }
        let hasTabs = !modal && WorkspaceControls.hasTabs(hub.route)
        return VStack(alignment: .leading, spacing: 0) {
            if preferences {
                SettingsHeader(model: model, hub: hub).padding(.bottom, 9)
            } else {
                HStack(spacing: 9) {
                    Button { hub.goBack() } label: {
                        Image(systemName: "chevron.backward").foregroundStyle(Color(nsColor: .labelColor))
                            .frame(width: 26, height: 26).contentShape(Circle())
                    }.buttonStyle(Press()).glass()
                        .help(modal || hub.hasParent ? tr("Назад", "Back") : tr("К сводке", "Back to summary"))
                    let main = !modal && selected != nil
                    if !main || hub.playing == nil {
                        Text(title).font(.system(size: 15, weight: .medium)).lineLimit(1).layoutPriority(1)
                    }
                    if modal || hub.playing == nil { Spacer(minLength: 0) }
                    if !modal {
                        HeaderActions(model: model, hub: hub, tint: tint)
                    }
                }.padding(.bottom, 11)
            }
            if hub.failed {
                VStack(alignment: .leading, spacing: 12) {
                    Text(tr("Не удалось открыть раздел. Проверьте очередь перед повторным запуском загрузки.",
                            "Couldn’t open this section. Check the queue before trying a download again."))
                    Button(tr("Повторить", "Retry")) { hub.show(hub.route) }
                    Button(tr("Открыть терминал", "Open Terminal")) { model.send(hub.route == "queue" ? "queue" : "add") }
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ZStack(alignment: .top) {
                    if let page = hub.page, page.page == hub.route ||
                            (hasTabs && WorkspaceControls.hasTabs(page.page)) {
                        FormBody(hub: hub, model: model, page: page, tint: tint, scrollTarget: scrollTarget,
                                 documentHeight: sizes[page.screen + ".doc"], availableHeight: heightLimit - 37)
                            .modifier(MovieArrival(enabled: page.modal == "WatchActions"))
                            .id(page.screen).allowsHitTesting(page.page == hub.route)
                            .transition(hasTabs ? tabTransition : (reduced ? .identity : .opacity))
                    } else {
                        ProgressView().controlSize(.small).frame(maxWidth: .infinity, maxHeight: .infinity)
                            .transition(reduced ? .identity : .opacity)
                    }
                    if hasTabs {
                        FlowSegments(labels: pages.map(\.name), selected: selected,
                                     target: scrollTarget, liftsOnDrag: false) { index in
                            if pages[index].id != hub.route { hub.show(pages[index].id) }
                        }
                    }
                }
            }
        }
    }

    var body: some View {
        Group {
            if let page = hub.page, !hub.failed, let step = page.installation, let progress = step.progress {
                VStack(alignment: .leading, spacing: 10) {
                    Text(page.field("install-heading")?.label ?? "Flow")
                        .font(.system(size: 14, weight: .medium)).lineLimit(1).minimumScaleFactor(0.83)
                    ReleaseBar(progress: max(0, progress), tint: tint)
                        .id(step.id)
                    let label = step.facts?["stage"] != "download" ? step.label :
                        tr("Загружаем с GitHub", "Downloading from GitHub") + " · " + String(Int((progress * 100).rounded())) + "%"
                    RollingRate(value: label).font(.system(size: 12))
                        .foregroundStyle(.secondary).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .leading)
                .animation(transition, value: progress < 0)
            } else {
                workspace
            }
        }
        .animation(transition, value: hub.page?.screen)
        .onPreferenceChange(FormSize.self) { value in
            guard let page = hub.page, page.page == hub.route, page.fitsContent,
                  value[page.screen + ".doc"] != nil, value[page.screen + ".foot"] != nil else { return }
            // A longer title or expanded error belongs inside the scroll view.
            // Refit only on structural changes, including the queue disclosure.
            var current = value.filter { $0.key.hasPrefix(page.screen + ".") }
            let key = page.screen + ".layout"
            if current[page.screen + ".plotMotion"] == nil, hub.panel?.followingFold != true,
               let layout = current[key], layout == sizes[key], let previous = sizes[page.screen + ".doc"] {
                current[page.screen + ".doc"] = previous
            }
            if current[page.screen + ".moving"] != nil, let panel = hub.panel, panel.presented,
               page.page == hub.route, !model.settings,
               let doc = current[page.screen + ".doc"], let footer = current[page.screen + ".foot"] {
                panel.followFold(height: height(document: doc, footer: footer) + 30)
            } else {
                if page.page == "queue", hub.panel?.followingFold == true,
                   let doc = current[page.screen + ".doc"], let footer = current[page.screen + ".foot"],
                   height(document: doc, footer: footer) == contentHeight {
                    // A reversal can end at the old height. Likewise both
                    // states can hit the screen limit. No height change will
                    // request a final fit, so explicitly retire live tracking.
                    hub.panel?.followFold(height: contentHeight + 30)
                    model.requestFit.send()
                } else if sizes == current, hub.panel?.followingFold == true {
                    hub.panel?.followFold(height: contentHeight + 30)
                }
                if sizes != current { sizes = current }
            }
        }
        .onChange(of: contentHeight) { _ in model.requestFit.send() }
        .frame(minHeight: 0, idealHeight: min(contentHeight,
              max(220, (hub.panel?.screen?.visibleFrame.height ?? 720) - 62)), maxHeight: .infinity, alignment: .top)
    }
}

// A pointer crossing a library row should only update that row's background.
private struct RowHighlight: ViewModifier {
    let active: Bool
    var folder = false
    @State private var inside = false
    func body(content: Content) -> some View {
        let fill = Color.primary.opacity(active ? 0.105 : inside ? 0.065 : 0)
        content.background {
            if folder { Capsule().fill(fill) }
            else { RoundedRectangle(cornerRadius: 16, style: .continuous).fill(fill) }
        }.onHover { inside = $0 }
            .animation(.easeOut(duration: 0.12), value: inside)
    }
}

struct YouTubeVideo {
    static func url(_ id: String?) -> URL? {
        guard let id, id.utf8.count == 11,
              id.range(of: "^[a-zA-Z0-9_-]{11}$", options: .regularExpression) != nil else { return nil }
        return URL(string: "https://www.youtube.com/watch?v=" + id)
    }
}

private struct ProblemNote: View {
    let info: [String: String]
    let en: Bool
    let tint: Color
    let hub: Workspace
    private func diagnostics() {
        hub.show("settings", section: info["action"] == "updates" ? "updates" : "tools")
    }
    @State private var expanded = false
    @State private var browser = ""
    @Environment(\.accessibilityReduceMotion) private var reduced

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button { expanded.toggle() } label: {
                HStack(spacing: 7) {
                    Image(systemName: "exclamationmark.circle").foregroundStyle(.orange)
                    Text(info["title"] ?? "").multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 2)
                    Image(systemName: "chevron.right").font(.system(size: 10, weight: .medium))
                        .rotationEffect(.degrees(expanded ? 90 : 0))
                }.contentShape(Rectangle()).padding(.vertical, 6)
            }.buttonStyle(Press()).help(en ? "Show or hide advice" : "Как исправить")
            if let action = info["chromeAction"], let id = info["youtubeID"] {
                Button(action == "install" ? (en ? "Download Chrome ↗" : "Скачать Chrome ↗")
                       : (en ? "Sign in to YouTube with Chrome…" : "Войти в YouTube через Chrome…")) {
                    hub.show("settings", section: "youtube-login:" + id)
                }.buttonStyle(Press()).foregroundStyle(tint).padding(.bottom, 6)
                if action == "signin", info["recovery"] == "challenge", info["browser"] != "Safari" {
                    Button(en ? "Verify on the video page…" : "Пройти проверку на странице ролика…") {
                        hub.show("settings", section: "youtube-challenge:" + id)
                    }.buttonStyle(Press()).foregroundStyle(tint).padding(.bottom, 6)
                }
            }
            if info["recovery"] == "privacy" {
                Button(en ? "Show Flow and open Full Disk Access…" : "Показать Flow и открыть доступ к диску…") {
                    let app = Workspace.executable.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
                    if Bundle(url: app)?.bundleIdentifier == "com.flow.manager.queue" {
                        AccessGuide.present(app, en: en)
                        NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles")!)
                    } else { diagnostics() }
                }.buttonStyle(Press()).foregroundStyle(tint).padding(.bottom, 6)
            } else if info["recovery"] == "signin", info["browser"] == "Safari",
                      let url = URL(string: "https://www.youtube.com/signin") {
                Button(en ? "Sign in with Safari…" : "Войти через Safari…") {
                    if let safari = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.Safari") {
                        NSWorkspace.shared.open([url], withApplicationAt: safari, configuration: .init())
                    } else { NSWorkspace.shared.open(url) }
                }.buttonStyle(Press()).foregroundStyle(tint).padding(.bottom, 6)
            }
            if info["recovery"] == "chrome-folder", let id = info["youtubeID"] {
                Button(en ? "Allow Chrome profile access…" : "Разрешить доступ к профилю Chrome…") {
                    hub.show("settings", section: "youtube-folder:" + id)
                }.buttonStyle(Press()).foregroundStyle(tint)
            } else if info["browser"] == "Chrome", info["chromeAction"] == nil {
                Button(en ? "Open Chrome sign-in settings…" : "Открыть настройки входа Chrome…", action: diagnostics)
                    .buttonStyle(Press()).foregroundStyle(tint)
            } else if info["recovery"] != "privacy", info["chromeAction"] == nil || info["browser"] == "Safari",
                      let url = YouTubeVideo.url(info["youtubeID"]) {
                Button {
                    if info["browser"] == "Safari",
                       let safari = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.Safari") {
                        NSWorkspace.shared.open([url], withApplicationAt: safari, configuration: .init())
                    } else { NSWorkspace.shared.open(url) }
                } label: {
                    HStack(spacing: 4) {
                        Text(browser.isEmpty ? (en ? "Open video" : "Открыть ролик")
                             : (en ? "Open video in " : "Открыть ролик в ") + browser).lineLimit(1)
                        Image(systemName: "arrow.up.right").font(.system(size: 10))
                    }.padding(.bottom, 6)
                }.buttonStyle(Press()).foregroundStyle(tint)
                    .onAppear {
                        browser = info["browser"] == "Safari" ? "Safari" :
                            NSWorkspace.shared.urlForApplication(toOpen: url)?.deletingPathExtension().lastPathComponent ?? ""
                    }
            }
            if info["action"] == "updates" {
                Button(en ? "Check components…" : "Проверить компоненты…", action: diagnostics)
                    .buttonStyle(Press()).foregroundStyle(tint).padding(.bottom, 6)
            } else if info["action"] == "space" {
                Button(en ? "Disk space…" : "Место на диске…") { hub.show("settings", section: "space") }
                    .buttonStyle(Press()).foregroundStyle(tint).padding(.bottom, 6)
            }
            FlowFold(value: expanded ? info["steps"] : nil) { steps in
                VStack(alignment: .leading, spacing: 7) {
                    ViewThatFits(in: .vertical) {
                        Text(steps).fixedSize(horizontal: false, vertical: true)
                        ScrollView {
                            Text(steps).fixedSize(horizontal: false, vertical: true)
                                .padding(.trailing, MenuScroll.gutter)
                                .padding(.vertical, 10)
                                .background(ScrollAttachment(top: 10, bottom: 10).allowsHitTesting(false))
                        }.frame(height: 112)
                            .indicatorMargins(top: 10, bottom: 10)
                            .mask(MenuScrollFade(top: 10, bottom: 10))
                    }.frame(maxHeight: 112).textSelection(.enabled)
                    if info["action"] == "tools" {
                        Button(info["youtubeID"] == nil ? (en ? "Open Diagnostics…" : "Открыть диагностику…")
                               : (en ? "YouTube sign-in settings…" : "Настроить вход в YouTube…"), action: diagnostics)
                            .buttonStyle(Press()).foregroundStyle(tint)
                    }
                }.padding(.bottom, 5)
            }
        }.font(.system(size: 12)).animation(reduced ? nil : .easeInOut(duration: 0.19), value: expanded)
    }
}

// A small indicator with explicit contrast on both light and dark menu glass.
// Only the arc animates. Changes to the step text don't restart its motion.
private struct ActionSpinner: View {
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var spinning = false

    var body: some View {
        Circle().trim(from: 0, to: 0.72)
            .stroke(style: StrokeStyle(lineWidth: 1.8, lineCap: .round))
            .frame(width: 12, height: 12)
            .rotationEffect(.degrees(spinning && !reduced ? 360 : 0))
            .animation(reduced ? nil : .linear(duration: 0.86).repeatForever(autoreverses: false), value: spinning)
            .onAppear { spinning = true }
            .accessibilityHidden(true)
    }
}

private struct FormBody: View {
    @ObservedObject var hub: Workspace
    @ObservedObject var model: Model
    let page: WorkspacePage
    let tint: Color
    let scrollTarget: ScrollTarget
    let documentHeight: CGFloat?
    let availableHeight: CGFloat
    var underTabs: Bool { page.modal.isEmpty && WorkspaceControls.hasTabs(page.page) }
    private var queue: Bool { page.page == "queue" && page.modal.isEmpty }
    // Extend the fade into the header's existing padding. Leave the document
    // measurement and the position of the first control at rest unchanged.
    private var headerOverlap: CGFloat {
        if underTabs { return 0 }
        return page.modal.isEmpty && page.page == "settings" ? 9 : 11
    }
    var topInset: CGFloat {
        if underTabs { return WorkspaceControls.height + (page.page == "library" ? 9 : 16) }
        // The header already contributes 9–11 points above a sheet.
        return ["QuickSetup", "YouTubeSetup"].contains(page.modal) || page.modal.isEmpty ? 6 : 10
    }
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var showTotals = false
    @State private var startTime: Double?
    @State private var frameCutout: CGRect?
    // Keep links local to this sheet. Send only the submitted value, never
    // individual edits or a stale snapshot from the shared editor cache.
    @State private var watchLink = ""
    @FocusState private var linkFocused: Bool
    @State private var showPlaybackDetails = false
    @State private var showFile = false
    @State private var jumpToVersions = 0
    @State private var editorWidth: CGFloat = 230
    @State private var foldID: UUID?
    @State private var movingTotals = false

    private var queueProblem: Bool {
        page.field("jobs")?.transfers?.contains { $0.problem != nil } == true
    }

    private var folds: Set<String> {
        var result = expanded
        if showTotals { result.insert(".totals") }
        if showFile { result.insert(".file") }
        if showPlaybackDetails { result.insert(".playback") }
        if page.field("jobs")?.period != nil { result.insert(".plot") }
        // A warning is inserted with the same reveal as an ordinary fold.
        // Follow the whole reveal, not only its first (still empty) frame.
        if queue && page.field("queue-status") != nil { result.insert(".warning") }
        if queue && queueProblem { result.insert(".problem") }
        return result
    }
    private func reveal(_ id: String?) {
        if let id {
            scrollTarget.reveal(id, inset: underTabs ? WorkspaceControls.height + 14 : topInset + headerOverlap,
                                reduced: reduced, canGrow: page.fitsContent)
        } else { scrollTarget.stop() }
    }
    var unfold: Animation? { reduced ? nil : .easeInOut(duration: FoldMotion.duration) }
    @Environment(\.colorScheme) private var scheme
    var ink: Color {
        return Color(white: scheme == .dark ? 0.94 : 0.09)
    }
    var secondaryInk: Color { ink.opacity(scheme == .dark ? 0.80 : 0.76) }
    func tr(_ ru: String, _ en: String) -> String { model.tr(ru, en) }
    var footerKeys: [String] {
        if !page.modal.isEmpty {
            return ["no", "yes", "close", "install-no", "install-yes", "setup-cancel", "setup-back", "setup-next", "tp-cancel", "tp-accept",
                    "destination-cancel", "audio-cancel", "audio-apply", "watch-dismiss", "preview-close", "tools-close",
                    "browser-cancel", "browser-select", "cloud-dismiss", "cloud-select-folder",
                    "download-dismiss", "download-confirm", "watch-link-cancel", "watch-link-open"]
        }
        switch page.page {
        case "new": return ["analyze", "stop-analysis", "enqueue"]
        case "youtube": return ["yt-save", "yt-play"]
        case "settings": return ["prefs-undo", "save-settings"]
        case "queue": return ["details", "queue-later", "pause", "resume", "remove"]
        case "history": return ["history-details", "forget"]
        default: return []
        }
    }
    var movieSheet: Bool {
        page.modal == "WatchActions" && page.field("watch-restriction") == nil &&
            page.field("watch-item")?.media?.first?.kind != "file"
    }
    private var standaloneCache: Bool {
        page.field("cache-chart") != nil && page.field("prefs-undo")?.disabled == true
    }
    var footer: [Field] {
        if standaloneCache { return [] }
        if let table = page.field("history-table") ?? page.field("jobs"), table.rows?.isEmpty == true { return [] }
        return footerKeys.compactMap { page.field($0) }.filter {
            !$0.disabled || !["pause", "resume", "queue-later", "remove", "stop-analysis"].contains($0.key)
        }
    }
    var fields: [Field] {
        let footerKeys = self.footerKeys
        let pairedKeys = self.pairedKeys
        var result = page.fields.filter { field in
            if footerKeys.contains(field.key) { return false }
            if field.key.hasPrefix("cache-") { return field.key == "cache-chart" }
            if page.modal == "WatchActions" { return ["watch-item", "playback-status"].contains(field.key) }
            if page.modal == "WatchLink" { return ["watch-link", "watch-link-tip", "watch-link-error"].contains(field.key) }
            if page.modal == "WatchDownload" { return field.key == "watch-download-path" }
            if ["AudioPicker", "FilePreview", "YouTubeSetup"].contains(page.modal) && field.kind == "heading" { return false }
            if field.key.hasPrefix("palette-") { return field.key == "palette-flow-dark" }
            if page.modal == "DestinationPicker", field.id == page.fields.first?.id { return false }
            switch field.key {
            case "setup-youtube-result", "youtube-check-result":
                // During a check its button shows the live step, even at the scroll edge.
                return field.facts?["checkState"] != "busy" ||
                    page.field(field.key == "setup-youtube-result" ? "setup-youtube-check" : "youtube-check") == nil
            case "queue-status" where queue: return false
            case "yt-history": return false
            case "yt-folder": return page.field("yt-destination") == nil
            case "prefs-picker", "prefs-state": return false
            case "version-plan", "watch-home", "detail-stats", "detail-chart-note", "detail-current-speed",
                    "setup-language": return false
            case "setup-tools-note": return page.field("setup-live") == nil
            case "setup-recheck": return !field.disabled && page.field("setup-brew") == nil
            case "cloud-retry", "cloud-list-status": return page.loading != "folder" && page.field("directories")?.rows?.isEmpty == true
            case "cloud-up": return false
            case "download-summary": return [1, 3].contains(page.field("source-kind")?.index ?? 0)
            case "variants-intro": return page.field("variant-dest-original")?.disabled != true
            case "watch-status": return field.facts == nil && page.loading != "folder"
            case "detail-period": return page.page == "history" && page.field("detail-graph") == nil
            case "detail-graph", "detail-phase": return page.page == "history"
            case "tp-policy": return (field.options?.count ?? 0) > 1
            case "torrent-info": return !field.disabled
            case "source-hint":
                let value = page.field("sources")?.value ?? ""
                return page.field("source-kind")?.index == 1 &&
                    !(value.hasPrefix("/") && value.lowercased().hasSuffix(".torrent"))
            case "watch-strip", "watch-iina", "watch-web", "analysis-status", "queue-totals": return false
            case "browse", "watch-tools", "watch-up", "watch-refresh", "native-source-folder",
                 "play-web", "download-video", "tp-none", "help-more", "cloud-source-picker":
                return !pairedKeys.contains(field.key)
            case "job-summary": return false
            default: return !field.key.hasPrefix("variant-local-") && !field.key.hasPrefix("variant-dest-")
            }
        }
        // Move the whole subtree, including expanded rows, with its heading.
        if let start = result.firstIndex(where: { $0.key == "viewing-options" }),
           let before = result.firstIndex(where: { ["choose-audio-tracks", "download-options"].contains($0.key) }),
           before < start {
            let end = result[(start+1)...].firstIndex { $0.depth <= result[start].depth } ?? result.endIndex
            let versions = Array(result[start..<end])
            result.removeSubrange(start..<end)
            result.insert(contentsOf: versions, at: before)
        }
        if let audio = result.firstIndex(where: { $0.key == "choose-audio-tracks" }),
           let video = result.firstIndex(where: { $0.key == "download-options" }), audio < video {
            let end = result[(video+1)...].firstIndex { $0.depth <= result[video].depth } ?? result.endIndex
            let row = result.remove(at: audio)
            result.insert(row, at: end - 1)
        }
        return result
    }
    var pairs: [String: String] {
        ["destination-summary":"browse", "library-summary":"watch-tools",
         "native-file":"native-source-folder",
         "tp-all":"tp-none", "help-setup":"help-more"]
    }
    var pairedKeys: Set<String> {
        Set(pairs.compactMap { page.field($0.key) != nil ? $0.value : nil } +
            (page.field("watch-home") != nil ? ["watch-up", "watch-refresh"] : []))
    }
    private struct Section: Identifiable {
        let header: Field
        var children: [Field] = []
        var id: String { header.id }
    }

    // Keep the two actions together when they fit. A single clip drives the
    // whole disclosure, with no separate transitions on the buttons or note.
    @ViewBuilder private func queueOrder(_ children: [Field]) -> some View {
        if children.map(\.key) == ["up", "cancel", "queue-note"] {
            VStack(alignment: .leading, spacing: 6) {
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: 18) {
                        action(children[0])
                        action(children[1])
                    }.fixedSize()
                    VStack(alignment: .leading, spacing: 6) {
                        action(children[0])
                        action(children[1])
                    }
                }
                line(children[2])
            }.padding(.leading, 7).padding(.bottom, 9)
        } else {
            AnyView(rows(children))
        }
    }

    // Reveal one sheet of content below a heading. Collapsing each row
    // independently would squeeze text together and make it disappear early.
    private func rows(_ fields: [Field]) -> some View {
        var sections = [Section]()
        for field in fields {
            if let last = sections.last, last.header.kind == "fold", field.depth > last.header.depth {
                sections[sections.count - 1].children.append(field)
            } else { sections.append(Section(header: field)) }
        }
        return VStack(alignment: .leading, spacing: 0) {
            if queue, fields.first?.depth == 0 {
                // Keep the slot alive while a warning disappears. Removing
                // the entire row would report its final height on frame one.
                FlowFold(value: page.field("queue-status")) { status in
                    AnyView(line(status)).padding(.bottom, 9)
                }
            }
            ForEach(sections) { section in
                let field = section.header
                VStack(alignment: .leading, spacing: 0) {
                    // Keep SwiftUI from instantiating the entire tree of
                    // possible controls inside every scroll/layout modifier.
                    // The controller's field id above owns row identity.
                    VStack(alignment: .leading, spacing: 8) {
                        if page.page == "settings", page.modal.isEmpty, let heading = preferenceGroup(field.key) {
                            if field.id != fields.first?.id { Divider().padding(.vertical, 2) }
                            Text(heading).font(.system(size: 12, weight: .medium))
                                .accessibilityAddTraits(.isHeader)
                        }
                        AnyView(line(field))
                    }
                        .padding(.leading, field.depth > 0 ? 7 : 0)
                        .padding(.bottom, field.key == "library-summary" ? 12 : 9)
                        .fixedSize(horizontal: false, vertical: true)
                        .background {
                            if field.kind == "fold" || field.key == "detail-file" || field.key == "size-summary" {
                                FoldAnchor(id: field.id, target: scrollTarget).allowsHitTesting(false)
                            }
                        }
                    if field.kind == "fold", queue {
                        let open = hub.checked(field) && !section.children.isEmpty
                        FlowFold(value: open ? section.children : nil,
                                 motion: .easeOut(duration: FoldMotion.duration)) { children in
                            queueOrder(children)
                        }
                    } else if field.kind == "fold" {
                        FlowFold(value: section.children.isEmpty ? nil : section.children) { children in
                            AnyView(rows(children))
                        }
                    }
                }.transition(reduced ? .identity : .flowReveal)
            }
        }
    }

    var body: some View {
        let fields = self.fields
        // While totals move, size the list against the available screen, not
        // the previous frame's window. Its bottom stays fixed until the list
        // and footer together reach the panel limit.
        let pinList = movingTotals && foldID != nil && documentHeight != nil
        // Each row already has a 9 pt bottom inset. Fit the fade inside it
        // on the queue and under playback metrics, without an extra blank row.
        let compactEnd = queue || (movieSheet && page.field("playback-status") != nil)
        let bottomFade: CGFloat = compactEnd ? 8 : 16
        let topFade = topInset + headerOverlap
        return VStack(spacing: 0) {
            ScrollViewReader { reader in
                ScrollView {
                    rows(fields)
                        .padding(.top, topInset).padding(.bottom, compactEnd ? 0 : 8)
                        .padding(.trailing, MenuScroll.gutter)
                        .animation(unfold, value: fields.filter { $0.depth == 0 }.map(\.id))
                        .measured(for: page, part: ".doc")
                        .padding(.top, headerOverlap)
                        .background(ScrollAttachment(target: scrollTarget, top: topFade, bottom: bottomFade).allowsHitTesting(false))
                        .id("form-start")
                }
                .indicatorMargins(top: topFade, bottom: bottomFade)
                .mask {
                    // The segmented control is translucent. Keep all of the
                    // underlying rows clear until its lower edge.
                    let edges = MenuScrollFade(top: topFade, bottom: bottomFade,
                                               covered: underTabs ? WorkspaceControls.height : 0)
                    // Clear the full row behind the moving preview, so bits of a title,
                    // time or action never stick out from under the thumbnail.
                    if movieSheet || page.field("yt-video") != nil {
                        edges.overlay(alignment: .topLeading) {
                            if let cutout = frameCutout {
                                Rectangle().frame(height: cutout.height)
                                    .offset(y: cutout.minY)
                                    .blendMode(.destinationOut)
                                    .transition(.opacity)
                            }
                        }
                        .compositingGroup()
                        .animation(reduced ? nil : .easeOut(duration: 0.12), value: frameCutout != nil)
                    } else { edges }
                }
                .padding(.trailing, -14)
                .onChange(of: page.field("playback-status") != nil) { _ in
                    startTime = nil
                    showPlaybackDetails = false
                }
                .onChange(of: page.page) { _ in reader.scrollTo("form-start", anchor: .top) }
                .onChange(of: page.field("yt-video")?.facts?["videoID"]) { _ in
                    startTime = nil
                    reader.scrollTo("form-start", anchor: .top)
                }
                .onChange(of: page.field("library-summary")?.label) { _ in reader.scrollTo("form-start", anchor: .top) }
                .onChange(of: page.field("cloud-path")?.label) { _ in reader.scrollTo("form-start", anchor: .top) }
                .onChange(of: page.field("setup-step")?.index) { _ in reader.scrollTo("form-start", anchor: .top) }
                .onChange(of: showFile) { opened in
                    reveal(opened ? page.field("detail-file")?.id : nil)
                }
                .onChange(of: page.field("jobs")?.jobID()) { id in
                    if let id {
                        withAnimation(unfold) { reader.scrollTo(id, anchor: .center) }
                    }
                }
                .onChange(of: page.field("jobs")?.period != nil) { [previous = page.field("jobs")?.jobID()] shown in
                    if shown && previous == page.field("jobs")?.jobID() && (page.field("jobs")?.index ?? 0) > 0 {
                        withAnimation(unfold) { reader.scrollTo("queue-chart", anchor: .bottom) }
                    }
                }.onChange(of: jumpToVersions) { _ in
                    reveal(page.field("viewing-options")?.id)
                }.onChange(of: expanded) { [before = expanded] ids in
                    let added = ids.subtracting(before)
                    if let selection = page.field("selection"), added.contains(selection.id),
                       page.field("size-summary") != nil { return }
                    reveal(added.first)
                }.onChange(of: page.sizeResult) { id in
                    if let id {
                        scrollTarget.reveal(id, inset: WorkspaceControls.height + 14, reduced: reduced, minimal: true)
                    }
                }.onDisappear { scrollTarget.stop() }
            }.frame(maxHeight: pinList ? documentHeight : nil)
                .overlayPreferenceValue(MovieFrameAnchor.self) { target in
                    ZStack {
                        if let target, let item = page.previewItem, let source = item.facts?["frameSource"] {
                            MovieFrameBubble(frames: hub.movieFrames, screen: item.facts?["frameScreen"] ?? page.screen,
                                             source: source, prepared: item.facts?["strip"] == "1", point: target,
                                             playing: page.field("playback-status") != nil,
                                             topInset: underTabs ? WorkspaceControls.height : headerOverlap,
                                             cutout: $frameCutout)
                                .id(item.facts?["frameScreen"] ?? page.screen)
                                .transition(reduced ? .identity : .opacity)
                        }
                    }.animation(reduced ? nil : .easeOut(duration: 0.12), value: target != nil)
                }
                .padding(.top, -headerOverlap)
            AnyView(bottomBar).fixedSize(horizontal: false, vertical: true).measured(for: page, part: ".foot")
        }
        .frame(height: pinList ? availableHeight : nil, alignment: .top)
        .frame(minHeight: 0, maxHeight: .infinity, alignment: .top)
        .animation(reduced ? nil : .easeInOut(duration: 0.19), value: page.notice)
        // The scroll view can coalesce a child's preferences while clipping it.
        // Track the whole fold on the outer form, including rapid reversals.
        .onChange(of: folds) { [before = folds] after in
            if page.fitsContent && !reduced {
                movingTotals = before.symmetricDifference(after) == [".totals"]
                foldID = UUID()
            }
        }
        .transformPreference(FormSize.self) { sizes in
            if page.modal.isEmpty, let jobs = page.field("jobs"), let rows = jobs.rows, page.fitsContent {
                let chart = jobs.period == nil ? 0 : 1
                let warning = page.field("queue-status") == nil ? 0 : 2
                let order = expanded.isEmpty ? 0 : 4
                let problem = queueProblem ? 8 : 0
                sizes[page.screen + ".layout"] = CGFloat(rows.count * 16 + chart + warning + order + problem)
            }
            if foldID != nil {
                sizes[page.screen + ".moving"] = 1
                if !movingTotals { sizes[page.screen + ".plotMotion"] = 1 }
            }
        }
        .task(id: foldID) {
            guard foldID != nil else { return }
            do { try await Task.sleep(nanoseconds: FoldMotion.settle) } catch { return }
            if !Task.isCancelled { foldID = nil }
        }
    }

    private var bottomBar: some View {
        let footer = self.footer
        // Waiting jobs can offer both actions. Two full-width pills would
        // widen the entire workspace, including its header and scroll view.
        let dual = footer.contains { $0.key == "pause" } && footer.contains { $0.key == "resume" }
        return VStack(spacing: 0) {
            if let state = page.loading, ["folder", "audio", "info", "size"].contains(state) {
                HStack(spacing: 7) {
                    ProgressView().controlSize(.small)
                    Text(state == "size" ? tr("Уточняем размер…", "Checking size…") :
                         state == "audio" ? tr("Получаем аудиодорожки…", "Loading tracks…") :
                         state == "folder" ? tr("Открываем папку…", "Opening folder…") : tr("Получаем сведения…", "Loading…"))
                }.font(.system(size: 12)).foregroundStyle(secondaryInk).padding(.vertical, 5)
            } else if let problem = page.problem {
                HStack(alignment: .top, spacing: 8) {
                    ProblemNote(info: problem, en: model.data.en, tint: tint, hub: hub)
                        .id(problem["steps"])
                    Button { hub.send("dismiss-error") } label: {
                        Image(systemName: "xmark.circle.fill").foregroundStyle(secondaryInk).frame(width: 23, height: 26)
                    }.buttonStyle(Press()).accessibilityLabel(tr("Закрыть", "Close"))
                }
            } else if !page.notice.isEmpty {
                Text(page.notice).font(.system(size: 12)).foregroundStyle(page.warning ? .orange : tint)
                    .lineLimit(4).help(page.notice).padding(.vertical, 5)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .transition(.opacity)
            }
            if let status = page.field("watch-status"), let facts = status.facts {
                Divider().padding(.vertical, 7)
                librarySummary(facts).help(status.label)
            }
            if let info = page.field("analysis-status")?.facts, info["steps"] != nil {
                ProblemNote(info: info, en: model.data.en, tint: tint, hub: hub)
                    .id(info["title"])
            } else if let status = page.field("analysis-status") {
                HStack(spacing: 6) {
                    if page.loading == "analysis" { ProgressView().controlSize(.small) }
                    Text(status.label).font(.system(size: 12)).foregroundStyle(tint).lineLimit(3).help(status.label)
                }.padding(.top, 4)
            }
            if let totals = page.field("queue-totals")?.summary {
                Divider().padding(.top, 3)
                summary(totals).padding(.top, 5).padding(.bottom, 7)
            }
            if page.page == "settings", page.modal.isEmpty, !standaloneCache,
               let undo = page.field("prefs-undo"), let save = page.field("save-settings") {
                Divider().padding(.top, 3).padding(.bottom, 10)
                HStack {
                    if undo.disabled {
                        Label(tr("Сохранено", "Saved"), systemImage: "checkmark").foregroundStyle(.secondary)
                    } else {
                        Button(tr("Отменить изменения", "Discard changes")) {
                            hub.send("press", id: undo.id, from: page)
                        }.buttonStyle(Press())
                    }
                    Spacer()
                    Button {
                        if undo.disabled { hub.goBack() }
                        else { hub.send("press", id: save.id, from: page) }
                    } label: {
                        Text(undo.disabled ? tr("Готово", "Done") : save.label)
                            .padding(.horizontal, 14).frame(height: 27).contentShape(Capsule())
                    }.buttonStyle(Press()).glass().disabled(save.disabled || hub.editInFlight)
                        .keyboardShortcut(.defaultAction)
                }.frame(height: 28)
            } else if !footer.isEmpty || (movieSheet && page.field("yt-monitor-save") != nil) {
                if page.field("queue-totals") == nil {
                    Divider().padding(.top, 3).padding(.bottom, 11)
                }
                HStack(spacing: 7) {
                    if movieSheet {
                        if page.field("playback-status") != nil && !model.prefs.viewing.hidden.contains("extra") {
                            Button {
                                withAnimation(unfold) { showPlaybackDetails.toggle() }
                            } label: {
                                HStack(spacing: 5) {
                                    Text(showPlaybackDetails ? tr("Свернуть", "Show less") : tr("Подробнее", "Details"))
                                    Image(systemName: "chevron.down").font(.system(size: 10, weight: .medium))
                                        .rotationEffect(.degrees(showPlaybackDetails ? 180 : 0))
                                }.font(.system(size: 12)).foregroundStyle(tint).frame(height: 28).contentShape(Rectangle())
                            }.buttonStyle(Press())
                        }
                        Spacer(minLength: 0)
                        if let save = page.field("yt-monitor-save") {
                            action(save, compact: true)
                            Spacer(minLength: 0)
                        }
                        Button {
                            withAnimation(reduced ? nil : .easeInOut(duration: 0.18)) {
                                model.editingViewing = true
                                model.settings = true
                            }
                        } label: {
                            Text(tr("Настройки", "Settings")).font(.system(size: 12)).foregroundStyle(tint)
                                .frame(minWidth: 78, minHeight: 28, alignment: .trailing).contentShape(Rectangle())
                        }.buttonStyle(Press())
                    }
                    ForEach(footer.filter { !movieSheet || $0.key != "watch-dismiss" }) { f in
                        let queue = page.page == "queue" && page.modal.isEmpty
                        if !queue && f.id == footer.last?.id && footer.count > 1 { Spacer(minLength: 0) }
                        if f.key == "analyze", let sources = page.field("sources"),
                           let raw = sources.value, raw.split(whereSeparator: \.isNewline).count > 1 {
                            inspectMenu(f, source: sources, entries: raw.components(separatedBy: .newlines)
                                .map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty })
                        } else {
                            action(f, main: ["pause", "resume", "yt-play"].contains(f.key) ||
                               (f.style == "primary" && f.key != "details"), compact: true,
                               symbolOnly: dual && (f.key == "pause" || f.key == "details"))
                            .transition(reduced ? .identity : .opacity.combined(with: .scale(scale: 0.96)))
                            .layoutPriority(f.key == "enqueue" ? 1 : 0)
                            .frame(maxWidth: footer.count == 1 && page.field("playback-status") == nil ? .infinity : nil)
                        }
                        if queue && f.key == "details" { Spacer(minLength: 0) }
                    }
                }.animation(unfold, value: footer.map(\.key))
            }
        }
    }
    var expanded: Set<String> {
        Set(page.fields.filter {
            $0.kind == "fold" && $0.on == true && (!queue || hub.checked($0))
        }.map(\.id))
    }

    func summary(_ totals: QueueSummary) -> some View {
        let percent = Item.percent(totals.fraction, en: model.data.en)
        let count = "\(totals.ready) " + tr("из", "of") + " \(totals.count)"
        let remaining = totals.scope + " " + totals.eta
        return VStack(spacing: 0) {
            Button {
                showTotals.toggle()
            } label: {
                HStack(spacing: 7) {
                    Text(tr("Итого", "Total")).foregroundStyle(secondaryInk)
                    RollingRate(value: percent, fraction: totals.fraction).foregroundStyle(tint).fontWeight(.medium)
                    RollingRate(value: totals.amount)
                    Spacer(minLength: 0)
                    if totals.eta != "—" {
                        HStack(spacing: 4) {
                            Image(systemName: "clock").font(.system(size: 11))
                            RollingRate(value: totals.eta)
                        }.foregroundStyle(secondaryInk).help(remaining).opacity(showTotals ? 0 : 1)
                    }
                    Image(systemName: "chevron.down").font(.system(size: 10, weight: .medium))
                        .rotationEffect(.degrees(showTotals ? 180 : 0)).foregroundStyle(secondaryInk)
                }.frame(minHeight: 24).contentShape(Rectangle())
            }.buttonStyle(Press())
                .accessibilityLabel(tr("Итоги очереди", "Queue totals"))
                .accessibilityValue([percent, totals.target, totals.amount, count, remaining].joined(separator: ", "))
                .help(showTotals ? tr("Свернуть итоги", "Collapse totals") : tr("Все показатели очереди", "Show all totals"))
            // Totals never leave the snapshot while the queue is running.
            // Keep the two rows mounted so neither edge needs a first layout.
            VStack(spacing: 6) {
                HStack(spacing: 10) {
                    Text(totals.target).help(totals.target)
                    Spacer(minLength: 0)
                    RollingRate(value: tr("Готово ", "Completed ") + count)
                }
                HStack(spacing: 5) {
                    metric(tr("Средняя", "Average"), totals.rate, .leading)
                    metric(tr("Прошло", "Elapsed"), totals.elapsed, .center)
                    metric(totals.scope, totals.eta, .trailing)
                }.padding(.bottom, 3)
            }
            .padding(.top, 6).fixedSize(horizontal: false, vertical: true)
            .modifier(Reveal(fraction: showTotals ? 1 : 0))
            .allowsHitTesting(showTotals).accessibilityHidden(!showTotals)
        }.font(.system(size: 12)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.8)
            .animation(unfold, value: showTotals)
    }

    func metric(_ label: String, _ value: String, _ alignment: HorizontalAlignment) -> some View {
        VStack(alignment: alignment, spacing: 2) {
            Text(label).font(.system(size: 11)).foregroundStyle(secondaryInk)
            RollingRate(value: value).font(.system(size: 12))
        }.frame(maxWidth: .infinity, alignment: Alignment(horizontal: alignment, vertical: .center))
            .accessibilityElement(children: .combine)
    }

    private func sourceInput(_ field: Field) -> some View {
        let value = hub.edit(field)
        let kind = page.field("source-kind")?.index
        let draft = SourceDraft(value.wrappedValue, kind: kind, local: field.options)
        let height = draft.height(for: editorWidth - MenuScroll.gutter)
        let text = Binding<String>(get: { draft.text }, set: { value.wrappedValue = SourceDraft.combined($0, draft.files) })
        let prompt = placeholders["sources"] ?? ""
        let valid: (String) -> Bool = { SourceDraft.accepts(SourceDraft.combined($0, draft.files)) }
        let reject = { hub.send("draft-limit") }
        return VStack(spacing: 7) {
            HStack(alignment: .top, spacing: 6) {
                ZStack(alignment: .topLeading) {
                    if draft.text.isEmpty {
                        Text(prompt).lineLimit(1).font(.system(size: 12.5))
                            .frame(height: 18)
                            .foregroundStyle(Color.primary.opacity(scheme == .dark ? 0.48 : 0.54))
                            .allowsHitTesting(false).accessibilityHidden(true)
                    }
                    SourceEditor(text: text, prompt: prompt, tint: tint, ink: ink,
                                 valid: valid, rejected: reject, drop: hub.offer, dragTarget: hub.dragTarget)
                        .frame(height: height).clipped()
                        .background(GeometryReader { geo in
                            Color.clear.onAppear { editorWidth = geo.size.width }
                                .onChange(of: geo.size.width) { editorWidth = $0 }
                        })
                }
                Button {
                    if let files = LocalDrop.files(.general) { hub.offer(files); return }
                    guard let raw = NSPasteboard.general.string(forType: .string) ?? NSPasteboard.general.string(forType: .URL) else { return }
                    guard raw.utf8.count <= 32768 else { reject(); return }
                    let end = NSRange(location: (draft.text as NSString).length, length: 0)
                    let next = draft.text + SourceDraft.paste(raw, into: draft.text, range: end)
                    if valid(next) { text.wrappedValue = next } else { reject() }
                } label: {
                    Image(systemName: "doc.on.clipboard").frame(width: 22, height: 18).contentShape(Rectangle())
                }.buttonStyle(Press()).help(tr("Вставить", "Paste"))
            }.padding(.horizontal, 12).padding(.vertical, (WorkspaceControls.height - 18) / 2)
                .background(WorkspaceControls.fill, in: RoundedRectangle(cornerRadius: WorkspaceControls.height / 2, style: .circular))
                .transaction { $0.animation = nil }
            ForEach(Array(draft.files.enumerated()), id: \.offset) { index, path in
                SourceFileRow(path: path, removeLabel: tr("Убрать из списка", "Remove from list")) {
                    var files = draft.files
                    files.remove(at: index)
                    value.wrappedValue = SourceDraft.combined(draft.text, files)
                }
            }
        }.animation(unfold, value: draft.files)
    }

    @ViewBuilder private func inspectMenu(_ field: Field, source: Field, entries: [String]) -> some View {
        Menu {
            Button(tr("Все источники", "All sources") + " (\(entries.count))") {
                hub.send("press", id: field.id, from: page)
            }
            Divider()
            ForEach(entries.indices, id: \.self) { i in
                let item = entries[i]
                let name = item.hasPrefix("/") ? URL(fileURLWithPath: item).lastPathComponent : item
                Button("\(i + 1). " + String(name.prefix(72))) {
                    hub.send("inspect-one", id: source.id,
                             value: ["index": i, "draft": source.value ?? ""], from: page)
                }
            }
        } label: {
            HStack(spacing: 3) {
                Text(tr("Размер и сведения", "Size and details")).lineLimit(1).minimumScaleFactor(0.85)
                Image(systemName: "chevron.down").font(.system(size: 9))
            }.font(.system(size: 12)).foregroundStyle(tint)
        }.menuStyle(.button).buttonStyle(Press()).menuIndicator(.hidden).disabled(field.disabled)
    }

    private var linkValue: String { watchLink.trimmingCharacters(in: .whitespacesAndNewlines) }
    // Match the Drive parser and keep oversized pastes out of the line-based menu protocol.
    private var linkTooLong: Bool { linkValue.unicodeScalars.count > 8192 }
    private var linkReady: Bool { !linkValue.isEmpty && !linkTooLong }

    private func openLink() {
        guard let button = page.field("watch-link-open"), !button.disabled, linkReady else { return }
        hub.send("watch-link-open", id: button.id, value: linkValue, from: page)
    }

    private func linkEditor(_ field: Field) -> some View {
        let paste = tr("Вставить", "Paste")
        let busy = page.field("watch-link-open")?.disabled == true
        return HStack(spacing: 7) {
            Image(systemName: "link").foregroundStyle(secondaryInk)
            TextField("", text: $watchLink, prompt: Text(verbatim: "https://drive.google.com/…"))
                .textFieldStyle(.plain).lineLimit(1).disableAutocorrection(true)
                .accessibilityLabel(tr("Ссылка Google Диска", "Google Drive link"))
                .focused($linkFocused).onAppear { linkFocused = true }
                .onSubmit { openLink() }
                .onExitCommand { hub.goBack() }
            Button {
                if let text = NSPasteboard.general.string(forType: .string) ?? NSPasteboard.general.string(forType: .URL) {
                    watchLink = text.trimmingCharacters(in: .whitespacesAndNewlines)
                    linkFocused = true
                }
            } label: {
                Image(systemName: "doc.on.clipboard").foregroundStyle(tint)
                    .frame(width: 22, height: 18).contentShape(Rectangle())
            }.buttonStyle(Press()).help(paste).accessibilityLabel(paste)
        }.padding(.horizontal, 12).padding(.vertical, 7)
            .background(WorkspaceControls.fill, in: Capsule()).disabled(field.disabled || busy)
            .onChange(of: busy) { if !$0 { linkFocused = true } }
    }

    private func verificationLine(_ state: String, _ message: String) -> some View {
        HStack(alignment: .top, spacing: 8) {
            if state == "busy" {
                ActionSpinner().foregroundStyle(tint).frame(width: 16, height: 17)
            } else {
                Image(systemName: state == "success" ? "checkmark.circle.fill" :
                        state == "error" ? "exclamationmark.circle" : "info.circle")
                    .foregroundStyle(state == "error" ? Color.orange : tint)
                    .frame(width: 16, height: 17)
            }
            Text(message).foregroundStyle(ink).fixedSize(horizontal: false, vertical: true)
        }.font(.system(size: 12.5)).frame(maxWidth: .infinity, minHeight: 30, alignment: .leading)
            .accessibilityElement(children: .combine)
    }

    @ViewBuilder func line(_ f: Field) -> some View {
        if f.key == "sources" {
            AnyView(sourceInput(f)).disabled(f.disabled)
        } else if f.key == "cache-chart" {
            CacheSummary(hub: hub, page: page, info: f.facts ?? [:], tint: tint, en: model.data.en)
        } else if f.key == "youtube-open" {
            Button { hub.send("press", id: f.id, from: page) } label: {
                Label(f.label, systemImage: "play.rectangle")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(tint).frame(minHeight: 24).contentShape(Rectangle())
            }.buttonStyle(Press()).disabled(f.disabled || hub.editInFlight)
        } else if f.key.hasPrefix("yt-") {
            AnyView(youtubeRow(f))
        } else if f.key == "watch-link" {
            linkEditor(f)
        } else if f.key == "watch-link-tip" && linkTooLong {
            Text(tr("Слишком длинная ссылка. Скопируйте только адрес файла или папки.",
                    "This link is too long. Copy only the file or folder URL.")).font(.system(size: 12))
        } else if f.key == "watch-link-tip" || f.key == "watch-link-error" {
            Text(verbatim: f.label).font(.system(size: 12)).fixedSize(horizontal: false, vertical: true)
                .foregroundStyle(f.key == "watch-link-error" ? Color.orange : secondaryInk)
        } else if f.key == "tp-name" || (page.modal == "Details" && f.kind == "heading") {
            FileTitle(text: f.label).font(.system(size: 14))
        } else if f.key == "library-summary" {
            libraryPath(f)
        } else if f.kind == "source" {
            Label(f.label, systemImage: f.style == "folder" ? "folder" : "doc")
                .lineLimit(2).truncationMode(.middle).help(f.label)
                .padding(.horizontal, 12).padding(.vertical, 7)
                .frame(maxWidth: .infinity, minHeight: WorkspaceControls.height, alignment: .leading)
                .background(WorkspaceControls.fill, in: RoundedRectangle(cornerRadius: WorkspaceControls.height / 2, style: .circular))
        } else if f.kind == "versions-shortcut", let versions = page.field("viewing-options") {
            Button {
                if versions.on == true { jumpToVersions += 1 }
                else { hub.send("check", id: versions.id, value: true, from: page) }
            } label: {
                Label(tr("Выбрать сжатие…", "Choose compression…"), systemImage: "slider.horizontal.3")
                    .foregroundStyle(tint).frame(minHeight: 24)
            }.buttonStyle(Press()).disabled(f.disabled)
        } else if f.key == "cloud-path" {
            HStack(spacing: 10) {
                if let up = page.field("cloud-up"), !up.disabled { action(up, compact: true) }
                Text(f.label).lineLimit(2).truncationMode(.middle).help(f.label)
            }
        } else if f.key == "watch-item", let entry = f.media?.first {
            playerPicker(entry, field: f)
        } else if f.key == "watch-download-path" {
            Label(f.label, systemImage: "folder").lineLimit(4).truncationMode(.middle).help(f.label)
            if let entry = f.media?.first {
                Text(entry.caption).font(.system(size: 12)).foregroundStyle(tint)
            }
            Text(tr("Сохраним без сжатия. Оригинал останется на Диске.", "Full quality. The original stays on Drive."))
                .foregroundStyle(secondaryInk).font(.system(size: 12))
        } else if f.kind == "viewing" {
            playback(f)
        } else if f.key == "destination-summary" {
            HStack(spacing: 8) {
                Image(systemName: "folder").foregroundStyle(tint).font(.system(size: 15))
                VStack(alignment: .leading, spacing: 3) {
                    Text(f.label).lineLimit(3).truncationMode(.middle).help(f.label)
                    if let note = page.field("save-heading")?.facts?["folder"], !note.isEmpty {
                        Text(note).font(.system(size: 11)).foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 0)
                if let change = page.field("browse") { action(change, compact: true) }
            }.frame(minHeight: 30)
        } else if ["skip-summary", "skip-report"].contains(f.key), let info = f.facts,
                  let rows = f.rows, let duration = Double(info["duration"] ?? ""), duration > 0 {
            SkipTimeline(info: info, rows: rows, duration: duration, tint: tint)
        } else if ["skip-options", "download-options", "choose-audio-tracks", "viewing-options"].contains(f.key) {
            optionRow(f)
        } else if ["quality", "container", "mode", "detail-phase"].contains(f.key) {
            let titles = ["quality": tr("Качество", "Quality"), "container": tr("Формат", "Format"),
                          "mode": tr("Загрузка", "Download"), "detail-phase": tr("Этап", "Stage")]
            labeled(f, titles[f.key] ?? "")
        } else if f.key.hasPrefix("detail-") {
            details(f)
        } else if f.key == "palette-flow-dark" {
            palettes
        } else if f.key == "preview-info" || f.kind == "torrent-stats", let rows = f.rows {
            ForEach(rows.indices, id: \.self) { i in
                HStack(alignment: .firstTextBaseline) {
                    Text(rows[i].first ?? "").foregroundStyle(secondaryInk)
                    if rows[i].count == 2 {
                        Spacer()
                        if f.kind == "torrent-stats" {
                            RollingRate(value: rows[i][1])
                        } else {
                            Text(rows[i][1]).multilineTextAlignment(.trailing)
                        }
                    }
                }.font(.system(size: 12)).padding(.vertical, 2)
            }
        } else if f.key == "setup-title", page.field("setup-live") != nil {
            Text(tr("Установка программ", "Installing apps")).font(.system(size: 15, weight: .medium))
        } else if f.key == "setup-title" || f.key == "preview-title" {
            Text(f.label).font(.system(size: 15, weight: .medium)).padding(.bottom, 2)
        } else if f.key == "setup-location" {
            Label(f.label, systemImage: "folder").lineLimit(3).truncationMode(.middle).help(f.label)
        } else if f.key == "setup-ready" {
            Text(f.label).font(.system(size: 12)).foregroundStyle(secondaryInk).padding(.bottom, 4)
        } else if f.key == "prefs-language" {
            HStack {
                Text(tr("Язык", "Language"))
                Spacer()
                Menu {
                    ForEach(["Русский", "English"], id: \.self) { option in
                        let current = option == tr("Русский", "English")
                        Button {
                            if !current { hub.send("press", id: f.id, from: page) }
                        } label: {
                            if current { Label(option, systemImage: "checkmark") } else { Text(option) }
                        }
                    }
                } label: {
                    MenuChoiceLabel(title: tr("Русский", "English"))
                }.menuStyle(.button).buttonStyle(Press()).menuIndicator(.hidden).fixedSize()
            }
        } else if f.key == "setup-drive-note" && f.label.hasPrefix("✓") {
            HStack(spacing: 10) {
                Image(systemName: "checkmark.circle.fill").font(.system(size: 23)).foregroundStyle(tint)
                VStack(alignment: .leading, spacing: 3) {
                    Text(tr("Google Диск подключён", "Google Drive connected")).fontWeight(.medium)
                    if let email = f.label.split(separator: "\n").dropFirst().first {
                        Text(String(email)).font(.system(size: 12)).foregroundStyle(secondaryInk).lineLimit(1)
                            .truncationMode(.middle).help(String(email))
                    }
                }
                Spacer(minLength: 0)
            }.padding(12).background(tint.opacity(0.095), in: RoundedRectangle(cornerRadius: 15))
        } else if f.key == "setup-live" {
            PackageRows(rows: f.rows ?? [], tint: tint, ink: ink, fraction: f.progress)
        } else if f.key == "setup-brew", let check = page.field("setup-recheck") {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 8) { action(f, main: true).fixedSize(); action(check, main: true).fixedSize() }
                VStack(alignment: .leading, spacing: 8) { action(f, main: true); action(check, main: true) }
            }
        } else if ["setup-youtube-check", "youtube-check"].contains(f.key) {
            let result = page.field(f.key == "setup-youtube-check" ? "setup-youtube-result" : "youtube-check-result")
            if let result, result.facts?["checkState"] == "busy" {
                verificationLine("busy", result.label)
            } else if hub.pendingAction == f.id {
                verificationLine("busy", tr("Проверяем способ входа…", "Checking the sign-in method…"))
            } else {
                action(f, main: true)
            }
        } else if let state = f.facts?["checkState"] {
            verificationLine(state, f.label)
        } else if ["setup-login", "setup-recheck", "setup-brew", "setup-youtube-login",
                   "setup-youtube-folder", "youtube-login",
                   "youtube-folder", "prefs-access-privacy"].contains(f.key) {
            action(f, main: true)
        } else if f.key == "setup-step" {
            setupStep(f)
        } else if f.facts?["task"] != nil {
            toolLine(f)
        } else if f.key == "prefs-layout" {
            labeled(f, tr("Вид терминала", "Terminal layout"))
        } else if let name = f.facts?["preference"] {
            preference(f, name)
        } else if let key = pairs[f.key], let partner = page.field(key) {
            HStack(spacing: 8) {
                action(f)
                Spacer(minLength: 0)
                action(partner)
            }
        } else if f.key == "setting-cookie_file" {
            HStack {
                Text(tr("Файл cookies · необязательно", "Cookies file · optional")).foregroundStyle(secondaryInk)
                Spacer()
                Button(tr("Выбрать…", "Choose…")) { hub.send("cookies-picker", id: f.id, from: page) }
                    .buttonStyle(Press()).foregroundStyle(tint)
            }
            control(f)
            Text(tr("Для ручного входа используйте только свой файл Netscape. Не отправляйте его другим людям.",
                    "For manual sign-in, use your own Netscape file. Never share it."))
                .font(.system(size: 11.5)).foregroundStyle(secondaryInk).fixedSize(horizontal: false, vertical: true)
        } else if f.key == "source-kind" {
            FlowSegments(labels: [tr("Ссылка", "Link"), tr("Торрент", "Torrent"), tr("Файл", "File"), tr("Диск", "Drive")],
                         selected: f.index, icons: ["link", "arrow.down.to.line", "folder", "icloud"]) { i in
                if f.index != i { hub.send("choose", id: f.id, value: i, from: page) }
            }.disabled(f.disabled)
        } else {
            AnyView(control(f)).disabled(f.disabled).opacity(f.disabled ? 0.52 : 1)
        }
    }

    private func youtubeInput(_ field: Field) -> some View {
        let text = hub.edit(field)
        let empty = text.wrappedValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        let inspect = page.field("yt-inspect")
        let prompt = tr("Ссылка на видео YouTube", "YouTube video link")
        let tool = empty ? tr("Вставить", "Paste") : tr("Очистить ссылку", "Clear link")
        func submit() {
            guard let inspect, !empty, !inspect.disabled else { return }
            hub.send("press", id: inspect.id, from: page)
        }
        return HStack(spacing: 7) {
            HStack(spacing: 7) {
                if page.loading == "youtube" {
                    ProgressView().controlSize(.small).frame(width: 16)
                } else {
                    Image(systemName: "link").foregroundStyle(secondaryInk).frame(width: 16)
                }
                TextField("", text: text, prompt: Text(prompt).foregroundColor(secondaryInk))
                    .textFieldStyle(.plain).lineLimit(1).disableAutocorrection(true)
                    .foregroundStyle(ink).tint(tint)
                    .accessibilityLabel(prompt).onSubmit(submit)
                Button {
                    if empty {
                        if let link = NSPasteboard.general.string(forType: .string) ?? NSPasteboard.general.string(forType: .URL) {
                            text.wrappedValue = link.trimmingCharacters(in: .whitespacesAndNewlines)
                        }
                    } else { text.wrappedValue = "" }
                } label: {
                    Image(systemName: empty ? "doc.on.clipboard" : "xmark.circle.fill")
                        .foregroundStyle(empty ? tint : secondaryInk)
                        .frame(width: 20, height: 22).contentShape(Rectangle())
                }.buttonStyle(Press()).help(tool).accessibilityLabel(tool)
            }.padding(.horizontal, 12).frame(height: WorkspaceControls.height)
                .background(WorkspaceControls.fill, in: Capsule()).disabled(field.disabled)
            if let history = page.field("yt-history") {
                let opened = page.field("yt-history-title") != nil
                Button { hub.send("press", id: history.id, from: page) } label: {
                    Image(systemName: opened ? "chevron.left" : "clock.arrow.circlepath")
                        .font(.system(size: 14, weight: .medium)).foregroundStyle(opened ? tint : ink)
                        .frame(width: WorkspaceControls.height, height: WorkspaceControls.height)
                        .background(WorkspaceControls.fill, in: Circle()).contentShape(Circle())
                }.buttonStyle(Press()).disabled(history.disabled).help(history.label)
                    .accessibilityLabel(history.label)
            }
        }.font(.system(size: 12.5))
    }

    @ViewBuilder private func youtubeRow(_ field: Field) -> some View {
        let choices = ["yt-quality": (tr("Качество", "Quality"), "film"),
                       "yt-audio": (tr("Звук", "Audio"), "waveform"),
                       "yt-subtitle": (tr("Субтитры", "Subtitles"), "captions.bubble"),
                       "yt-skip": (tr("Интеграции", "Sponsor segments"), "forward.end"),
                       "yt-buffer": (tr("Буфер", "Buffer"), "memorychip"),
                       "yt-policy-minimum": (tr("Минимум", "Minimum"), "arrow.down.to.line"),
                       "yt-policy-maximum": (tr("Вперёд", "Ahead"), "arrow.right.to.line"),
                       "yt-policy-disk_mb": (tr("На диске", "Disk limit"), "internaldrive"),
                       "yt-when": (tr("Автостарт", "Auto-start"), "timer"),
                       "yt-file-quality": (tr("Качество файла", "File quality"), "film"),
                       "yt-file-skip": (tr("Интеграции", "Sponsor segments"), "forward.end")]
        if field.key == "yt-source" {
            youtubeInput(field)
        } else if field.key.hasPrefix("yt-recent-") {
            YouTubeHistoryItem(field: field, tint: tint, secondary: secondaryInk) {
                hub.send("press", id: field.id, from: page)
            }.id(field.facts?["videoID"] ?? field.id)
        } else if field.key == "yt-summary", let info = field.facts, let rows = field.rows,
                  let seconds = Double(info["duration"] ?? ""), seconds > 0 {
            SkipTimeline(info: info, rows: rows, duration: seconds, tint: tint)
        } else if field.key == "yt-history-title" {
            Text(verbatim: field.label).font(.system(size: 13, weight: .medium))
        } else if field.key == "yt-note", let info = field.facts, info["steps"] != nil {
            ProblemNote(info: info, en: model.data.en, tint: tint, hub: hub)
                .id(info["title"])
        } else if field.key == "yt-poster" {
            HStack(spacing: 11) {
                YouTubeCover(encoded: field.facts?["cover"] ?? "")
                Text(verbatim: field.label).font(.system(size: 12)).foregroundStyle(secondaryInk)
                    .fixedSize(horizontal: false, vertical: true)
            }
        } else if ["yt-intro", "yt-note", "yt-help", "yt-buffer-help", "yt-file-note"].contains(field.key) {
            Text(verbatim: field.label).font(.system(size: 12))
                .foregroundStyle(field.key == "yt-note" ? tint : secondaryInk)
                .fixedSize(horizontal: false, vertical: true)
        } else if field.key == "yt-video", let entry = field.media?.first {
            VStack(alignment: .leading, spacing: 8) {
                HStack(spacing: 11) {
                    YouTubeCover(encoded: field.facts?["cover"] ?? "")
                    VStack(alignment: .leading, spacing: 4) {
                        Text(verbatim: entry.name).font(.system(size: 13.5, weight: .medium))
                            .lineLimit(2).truncationMode(.tail).help(entry.name)
                        if !entry.caption.isEmpty {
                            Text(verbatim: entry.caption).font(.system(size: 11.5))
                                .foregroundStyle(secondaryInk).lineLimit(1)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }
                if let duration = entry.duration, duration.isFinite, duration > 0 {
                    MovieTimeline(duration: duration, progress: entry.fraction ?? 0,
                                  tint: tint, ink: ink, english: model.data.en, selection: $startTime) { seconds in
                        hub.send("youtube-position", id: field.id, value: seconds, from: page)
                    }
                }
            }.transformAnchorPreference(key: MovieFrameAnchor.self, value: .bounds) { preview, bounds in
                preview?.heading = bounds
            }.id(field.facts?["videoID"] ?? field.id)
        } else if let (name, icon) = choices[field.key] {
            HStack(spacing: 7) {
                Image(systemName: icon).font(.system(size: 13)).foregroundStyle(tint)
                    .frame(width: 20).accessibilityHidden(true)
                Text(name).font(.system(size: 12)).lineLimit(1).layoutPriority(1)
                Spacer(minLength: 0)
                AnyView(control(field)).disabled(field.disabled).opacity(field.disabled ? 0.52 : 1)
                    .accessibilityLabel(name).help(field.selectedTitle)
            }.frame(minHeight: 28)
        } else if field.key == "yt-destination" {
            HStack(spacing: 7) {
                Image(systemName: "folder").foregroundStyle(tint).frame(width: 20)
                Text(verbatim: field.label).lineLimit(1).truncationMode(.middle).help(field.label)
                Spacer(minLength: 0)
                if let picker = page.field("yt-folder") { action(picker, compact: true).fixedSize() }
            }.font(.system(size: 12))
        } else {
            AnyView(control(field)).disabled(field.disabled).opacity(field.disabled ? 0.52 : 1)
        }
    }

    var placeholders: [String: String] {
        let prompt: String
        switch page.field("source-kind")?.index {
        case 1: prompt = tr("Вставьте magnet-ссылку", "Paste a magnet link")
        case 2: prompt = tr("Путь к файлу или папке", "File or folder path")
        default: prompt = tr("Вставьте одну или несколько ссылок", "Paste one or more links")
        }
        return ["sources": prompt, "browser-path": tr("Путь", "Path"), "setting-rate_limit": tr("Без лимита", "Unlimited")]
    }

    @ViewBuilder func control(_ f: Field) -> some View {
        switch f.kind {
        case "heading":
            if page.fields.first?.id != f.id { Divider().padding(.vertical, 2) }
            Text(f.key == "save-heading" ? tr("3. Параметры", "3. Options") : f.label)
                .font(.system(size: 13, weight: .medium))
        case "button": action(f, main: f.style == "primary")
        case "text" where f.key == "help-map":
            Label(tr("1. Выберите файл или ссылку", "1. Choose a file or link"), systemImage: "link")
            Label(tr("2. Укажите папку", "2. Pick a folder"), systemImage: "folder")
            Label(tr("3. Нажмите «Начать загрузку»", "3. Start the download"), systemImage: "arrow.down.circle")
        case "fold":
            Button { hub.send("check", id: f.id, value: !hub.checked(f)) } label: {
                HStack(spacing: 8) {
                    Image(systemName: "chevron.right").font(.system(size: 10, weight: .medium))
                        .rotationEffect(.degrees(hub.checked(f) ? 90 : 0))
                        .frame(width: 19, height: 19)
                        .background(.primary.opacity(hub.checked(f) ? 0.1 : 0.06), in: Circle())
                        .animation(reduced ? nil : .easeInOut(duration: 0.18), value: hub.checked(f))
                    Text(f.label).multilineTextAlignment(.leading)
                    Spacer(minLength: 0)
                }.frame(minHeight: 25).contentShape(Capsule())
            }.buttonStyle(Press()).foregroundStyle(hub.checked(f) ? tint : ink)
        case "select":
            let options = f.options ?? []
            Menu {
                ForEach(options.indices, id: \.self) { i in
                    Button { hub.send("choose", id: f.id, value: i, from: page) } label: {
                        if f.index == i { Label(options[i], systemImage: "checkmark") }
                        else { Text(options[i]) }
                    }
                }
            } label: {
                MenuChoiceLabel(title: menuTitle(f), lines: 2)
            }.menuStyle(.button).buttonStyle(Press()).menuIndicator(.hidden).fixedSize(horizontal: false, vertical: true)
        case "input":
            let prompt = placeholders[f.key] ?? (f.key == "help-search" ? tr("Поиск по вопросам", "Search questions") : f.label)
            let value = hub.edit(f)
            HStack(spacing: 6) {
                if f.key.contains("search") { Image(systemName: "magnifyingglass").foregroundStyle(secondaryInk) }
                ZStack(alignment: .leading) {
                    if value.wrappedValue.isEmpty {
                        Text(prompt).lineLimit(1).font(.system(size: 12.5))
                            .foregroundStyle(Color.primary.opacity(scheme == .dark ? 0.48 : 0.54))
                            .allowsHitTesting(false).accessibilityHidden(true)
                    }
                    TextField("", text: value)
                        .textFieldStyle(.plain).lineLimit(1...(f.key.hasPrefix("setting-") ? 1 : 4)).accessibilityLabel(prompt)
                }
                if f.key.contains("search"), !value.wrappedValue.isEmpty {
                    let clear = tr("Очистить поиск", "Clear search")
                    Button { value.wrappedValue = "" } label: {
                        Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                            .frame(width: 20, height: 20).contentShape(Circle())
                    }.buttonStyle(Press()).help(clear).accessibilityLabel(clear)
                }
            }.padding(.horizontal, 12).padding(.vertical, 7).frame(minHeight: WorkspaceControls.height)
                .background(WorkspaceControls.fill, in: RoundedRectangle(cornerRadius: WorkspaceControls.height / 2, style: .circular))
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
        case "table" where f.key == "watch-files":
            let location = page.field("library-summary")?.label ?? ""
            AnyView(table(f)).disabled(page.loading == "folder")
                .id(location).transition(.opacity)
                .animation(reduced ? nil : .easeInOut(duration: 0.2), value: location)
        case "table": AnyView(table(f)).disabled(page.loading == "folder")
        case "progress": TransferBar(fraction: f.progress, tint: tint, task: f.id)
        case "manual":
            ForEach(Array(f.label.components(separatedBy: "\n\n").enumerated()), id: \.offset) { _, paragraph in
                Text(paragraph.trimmingCharacters(in: CharacterSet(charactersIn: "# ")))
                    .font(.system(size: paragraph.hasPrefix("#") ? 14 : 12, weight: paragraph.hasPrefix("#") ? .medium : .regular))
                    .textSelection(.enabled)
            }
        case "graph": plot(f, title: tr("Скорость", "Speed"), height: 100)
        case "version": versionLine(f)
        default: Text(f.label).textSelection(.enabled)
        }
    }

    func toggle(_ field: Field, label: String) -> some View {
        Toggle(label, isOn: Binding(get: { hub.checked(field) },
                                    set: { hub.send("check", id: field.id, value: $0) }))
            .toggleStyle(Check(tint: tint)).disabled(field.disabled)
            .fixedSize(horizontal: field.key.hasPrefix("variant-"), vertical: true)
    }

    func action(_ field: Field, main: Bool = false, compact: Bool = false, symbolOnly: Bool = false) -> some View {
        let destructive = field.style == "error" || ["remove", "forget"].contains(field.key)
        let icon = ["remove":"trash", "forget":"trash", "queue-later":"clock.arrow.circlepath", "watch-tools":"ellipsis", "watch-refresh":"arrow.clockwise",
                    "watch-home":"house", "watch-up":"chevron.backward", "prefs-undo":"arrow.uturn.backward"][field.key]
        let playback = !symbolOnly && ["pause", "resume"].contains(field.key)
        let controlHeight: CGFloat = 32
        let diameter: CGFloat = field.key == "remove" ? controlHeight : field.key.hasPrefix("watch-") ? 29 : 26
        let label = ["pause": tr("Приостановить", "Pause"),
                     "queue-later": tr("В последовательную очередь", "Return to sequential queue"),
                     "browse": tr("Изменить…", "Change…"),
                     "help-more": tr("Ещё инструкции", "More guides"),
                     "watch-tools": tr("Ещё", "More")][field.key] ?? field.label
        let disabled = field.disabled || (field.key == "watch-link-open" && !linkReady) ||
            (["yt-play", "yt-save", "yt-open-site"].contains(field.key) && hub.editInFlight)
        let starting = hub.pendingAction == field.id || (field.key == "yt-play" && page.loading == "player")
            || (field.key == "yt-save" && page.loading == "saving")
        return Button {
            if field.key == "watch-link-open" { openLink() }
            else { hub.send("press", id: field.id, from: page) }
        } label: {
            Group {
                if starting {
                    HStack(spacing: 6) {
                        ActionSpinner()
                        Text(field.key == "yt-play" ? tr("Открываем…", "Opening…") :
                                tr("В очередь…", "Queuing…")).font(.system(size: 12)).lineLimit(1)
                    }
                } else if symbolOnly {
                    Image(systemName: field.key == "pause" ? "pause.fill" : "info.circle")
                        .font(.system(size: field.key == "pause" ? 10 : 15))
                        .frame(width: controlHeight, height: controlHeight)
                } else if playback {
                    HStack(spacing: 6) {
                        Image(systemName: field.key == "pause" ? "pause.fill" : "play.fill")
                            .font(.system(size: 10))
                        Text(label).font(.system(size: 12, weight: .medium)).lineLimit(1).minimumScaleFactor(0.85)
                    }.frame(minWidth: model.data.en ? 69 : 109)
                } else if let icon {
                    Image(systemName: icon).frame(width: diameter, height: diameter)
                        .background(.primary.opacity(0.07), in: Circle())
                } else {
                    Text(label).font(.system(size: compact ? 12 : 13, weight: main ? .medium : .regular))
                        .lineLimit(field.key == "enqueue" ? 1 : 2).minimumScaleFactor(0.84)
                }
            }.foregroundStyle(destructive ? MenuTheme.swatch(scheme == .dark ? "#FF8F87" : "#AD251E") : main ? ink : tint)
                .padding(.horizontal, symbolOnly ? 0 : playback ? 15 : main ? 11 : 0).frame(minHeight: playback ? controlHeight : main ? 30 : 23).contentShape(Rectangle())
                .background { if main { Color.clear.glass() } }
        }.buttonStyle(Press()).help(label).accessibilityLabel(label)
            .disabled(disabled || starting).opacity(disabled && !starting ? 0.45 : 1)
    }

    // A lazy stack estimates heights while its neighbours move. For the
    // handful of rows whose exact size drives the window, lay them out now.
    @ViewBuilder private func tableStack<Rows: View>(measured: Bool, @ViewBuilder rows: () -> Rows) -> some View {
        if measured {
            VStack(alignment: .leading, spacing: 9, content: rows)
        } else {
            LazyVStack(alignment: .leading, spacing: 9, content: rows)
        }
    }

    @ViewBuilder func table(_ field: Field) -> some View {
        let items = field.rows ?? []
        if items.isEmpty && field.key == "watch-files" && page.field("watch-status")?.facts != nil {
            let filtered = page.field("watch-search")?.value?.isEmpty == false
            VStack(spacing: 8) {
                Image(systemName: filtered ? "magnifyingglass" : "folder").font(.system(size: 22))
                Text(filtered ? tr("Ничего не найдено", "No matches") : tr("Папка пуста", "Empty folder"))
            }.foregroundStyle(secondaryInk).frame(maxWidth: .infinity).padding(.vertical, 28)
        } else if field.key == "jobs" || field.key == "history-table" {
            TransferFeedback(effects: hub.effects) { dust, finish in
                let removed = dust?.removed?.key == field.key ? dust : nil
                let completed = field.key == "jobs" ? finish : nil
                if items.isEmpty {
                    if let removed {
                        removedRow(removed).frame(maxWidth: .infinity, minHeight: 210, alignment: .top)
                    } else if let completed {
                        FinishNotice(title: completed.title, tint: tint, en: model.data.en)
                            .frame(minHeight: 190).id(completed.id).transition(reduced ? .identity : .opacity)
                    } else {
                        VStack(spacing: 12) {
                            Image(systemName: field.key == "jobs" ? "tray" : "clock").font(.system(size: 30)).foregroundStyle(secondaryInk)
                            Text(field.key == "jobs" ? tr("Очередь пуста", "Queue is empty") : tr("История пуста", "No history yet"))
                            Button(tr("Добавить загрузку", "Add download")) { hub.show("new") }
                                .buttonStyle(.plain).foregroundStyle(tint)
                        }.frame(maxWidth: .infinity, minHeight: field.key == "jobs" ? 190 : nil)
                            .padding(.vertical, field.key == "jobs" ? 0 : 74)
                            .transition(reduced ? .identity : (field.key == "jobs" ? .queueEmpty : .opacity))
                    }
                } else {
                    tableStack(measured: page.fitsContent && items.count <= 5) {
                        if let completed, field.transfers?.contains(where: { $0.id == completed.job }) != true {
                            FinishNotice(title: completed.title, tint: tint, en: model.data.en).id(completed.id)
                        }
                        ForEach(items.indices.map { CardIndex(id: field.cardID(at: $0) ?? "#\($0)", position: $0) }) { card in
                            let i = card.position
                            if let removed, removed.removed?.index == i { removedRow(removed) }
                            if field.key == "jobs", items[i].count >= 7 {
                                let reading = field.transfers.flatMap { $0.indices.contains(i) ? $0[i] : nil }
                                transferRow(field, items[i], reading, index: i, active: field.index == i,
                                            finished: completed?.job == card.id)
                            } else {
                                selectableRow(field, items[i], i, active: removed == nil && field.index == i)
                            }
                        }
                        if let removed, (removed.removed?.index ?? -1) >= items.count { removedRow(removed) }
                    }.transition(reduced ? .identity : .opacity)
                }
            }
        } else {
            tableStack(measured: page.fitsContent && items.count <= 5) {
                ForEach(items.indices, id: \.self) { i in
                    if let rows = field.media, i > 0, rows.indices.contains(i), rows[i - 1].folder, !rows[i].folder {
                        Divider().padding(.horizontal, 5).accessibilityHidden(true)
                    }
                    selectableRow(field, items[i], i, active: false)
                }
            }
        }
    }

    private struct CardIndex: Identifiable {
        let id: String
        let position: Int
    }

    private func selectableRow(_ field: Field, _ row: [String], _ i: Int, active: Bool) -> some View {
        Button { hub.send("choose", id: field.id, value: i, from: page) } label: {
            Group {
                if let rows = field.media, rows.indices.contains(i) {
                    libraryItem(rows[i]).padding(.horizontal, 10).padding(.vertical, 6)
                } else {
                    record(field.key, row).padding(8)
                }
            }.frame(maxWidth: .infinity, alignment: .leading).contentShape(Rectangle())
        }.buttonStyle(Press())
        .modifier(RowHighlight(active: active, folder: field.media.flatMap {
            $0.indices.contains(i) ? $0[i].folder : false
        } ?? false))
        .animation(reduced ? nil : .easeOut(duration: 0.14), value: active)
    }

    @ViewBuilder private func removedRow(_ event: TransferEffect) -> some View {
        if let card = event.removed {
            DissolvingRow {
                if card.key == "jobs", card.row.count >= 7 {
                    VStack(alignment: .leading, spacing: 7) {
                        if card.index > 0 { Divider().padding(.vertical, 3) }
                        HStack(spacing: 6) {
                            if card.active, page.field("jobs")?.rows?.isEmpty == false {
                                Capsule().fill(tint).frame(width: 3, height: 14)
                            }
                            Text(event.title).lineLimit(1)
                        }
                        RetiringProgress(fraction: card.fraction ?? 0, tint: tint, height: model.prefs.barHeight)
                        HStack(spacing: 6) {
                            Text(card.row[3]).foregroundStyle(secondaryInk)
                            Spacer(minLength: 0)
                            if ![tr("Скачивается", "Downloading"), tr("Скачивание", "Downloading")].contains(card.row[1]) {
                                Text(card.row[1]).foregroundStyle(.secondary)
                            }
                            Text(card.row[2]).layoutPriority(1)
                        }.font(.system(size: 12)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.82)
                        if card.active {
                            HStack(spacing: 6) {
                                chartLabel(expanded: false)
                                Spacer(minLength: 0)
                                Text(card.row[4])
                                Image(systemName: "clock").foregroundStyle(secondaryInk).padding(.leading, 4)
                                Text(card.row[5])
                            }.font(.system(size: 11.5)).monospacedDigit().lineLimit(1)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading).foregroundStyle(ink)
                } else {
                    record(card.key, card.row).padding(8).frame(maxWidth: .infinity, alignment: .leading)
                        .foregroundStyle(ink)
                        .background(Color.primary.opacity(0.105), in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                }
            }.id(event.id).transition(.identity)
        }
    }

    func transferRow(_ field: Field, _ row: [String], _ reading: TransferReading?, index: Int, active: Bool, finished: Bool) -> some View {
        let number = row[2].replacingOccurrences(of: ",", with: ".").filter { $0.isNumber || $0 == "." }
        let fraction = reading.flatMap { model.progress($0) } ?? (Double(number) ?? 0) / 100
        let percentage = (row[2].hasPrefix("≈") ? "≈ " : "") + Item.percent(fraction, en: model.data.en)
        let plain = [tr("Скачивается", "Downloading"), tr("Скачивание", "Downloading")].contains(row[1])
        let select = { if !active { hub.send("choose", id: field.id, value: index, from: page) } }
        return VStack(alignment: .leading, spacing: 7) {
            if index > 0 { Divider().padding(.vertical, 3) }
            HStack(spacing: 6) {
                if active && (field.transfers?.count ?? 0) > 1 {
                    Capsule().fill(tint).frame(width: 3, height: 14)
                        .accessibilityHidden(true).transition(.opacity)
                }
                FileTitle(text: row[0], select: active ? nil : select)
                    .id("title." + (reading?.id ?? row[0])).foregroundStyle(active ? ink : secondaryInk)
                if finished {
                    CompletionMark(tint: tint).frame(width: 16, height: 16)
                        .accessibilityLabel(tr("Загрузка завершена", "Download complete"))
                }
            }
            VStack(alignment: .leading, spacing: 0) {
                Button(action: select) {
                    VStack(spacing: 7) {
                        TransferBar(fraction: fraction, tint: active ? tint : tint.opacity(0.58),
                                    running: TransferBar.isLive(reading?.state), task: reading.map { $0.id + $0.state })
                        HStack(spacing: 6) {
                            RollingRate(value: row[3]).foregroundStyle(secondaryInk)
                            Spacer(minLength: 0)
                            if !plain { Text(row[1]).lineLimit(1).foregroundStyle(.secondary).help(row[1]) }
                            RollingRate(value: percentage, fraction: fraction).layoutPriority(1)
                        }.font(.system(size: 12)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.82)
                    }.frame(maxWidth: .infinity).contentShape(Rectangle())
                }.buttonStyle(Press()).accessibilityAddTraits(active ? .isSelected : [])
                FlowFold(value: reading?.problem) { info in
                    ProblemNote(info: info, en: model.data.en, tint: tint, hub: hub).padding(.top, 7)
                }
            }
            if active {
                queuePlot(field, row).transition(reduced ? .identity : .flowReveal)
            } else if row[4] != "—" || row[5] != "—" {
                HStack {
                    RollingRate(value: row[4])
                    Spacer()
                    if row[5] != "—" { RollingRate(value: tr("Осталось ", "Left ") + row[5]) }
                }.font(.system(size: 11.5)).monospacedDigit().onTapGesture(perform: select)
            }
        }
        .contentShape(Rectangle())
        .background {
            if !active { Color.clear.contentShape(Rectangle()).onTapGesture(perform: select) }
        }
        .animation(unfold, value: active)
        .animation(unfold, value: row[1])
    }

    private func chartLabel(expanded: Bool) -> some View {
        HStack(spacing: 5) {
            Image(systemName: "chart.xyaxis.line")
            Text(tr("График", "Chart"))
            Image(systemName: "chevron.down").font(.system(size: 9, weight: .medium))
                .rotationEffect(.degrees(expanded ? 180 : 0))
        }.foregroundStyle(secondaryInk).frame(minHeight: 21).contentShape(Rectangle())
    }

    func queuePlot(_ field: Field, _ row: [String]) -> some View {
        let expanded = field.period != nil
        let caption = tr("График скорости", "Speed chart")
        return VStack(spacing: 0) {
            HStack(spacing: 6) {
                Button {
                    hub.send("queue-plot", id: field.id, value: expanded ? -1 : -2, from: page)
                } label: {
                    chartLabel(expanded: expanded)
                }.buttonStyle(Press()).accessibilityLabel(caption)
                    .accessibilityValue(expanded ? tr("Открыт", "Expanded") : tr("Свёрнут", "Collapsed"))
                Spacer(minLength: 0)
                RollingRate(value: row[4])
                Image(systemName: "clock").foregroundStyle(secondaryInk).padding(.leading, 4)
                RollingRate(value: row[5]).help(tr("Осталось ", "Left ") + row[5])
            }.font(.system(size: 11.5)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.8)
            FlowFold(value: expanded ? field : nil) { field in
                let period = field.period ?? 0
                VStack(spacing: 8) {
                    ZStack {
                        plot(field, title: phaseName(field.style), height: 86)
                            // Keep the same live trace through the automatic minute switch.
                            .id((field.automatic == true ? "auto" : String(period)) + (field.style ?? ""))
                            .transition(.opacity)
                    }.animation(unfold, value: period)
                    periodPicker(field)
                }.padding(.top, 7).padding(.bottom, 2).id("queue-chart")
            }
        }.animation(unfold, value: expanded)
    }

    func phaseName(_ phase: String?) -> String {
        switch phase {
        case "uploading": return tr("Отправка", "Upload")
        case "processing": return tr("Обработка", "Processing")
        case "encoding": return tr("Сжатие", "Encoding")
        default: return tr("Скачивание", "Download")
        }
    }

    func periodPicker(_ field: Field) -> some View {
        let periods = WorkspaceControls.periods(for: field.span)
        let period = field.period ?? 0
        return FlowSegments(labels: periods.map(periodLabel), selected: periods.firstIndex(of: period) ?? periods.count - 1) { i in
            if period != periods[i] {
                hub.send(field.kind == "viewing" ? "playback-plot" : "queue-plot",
                         id: field.id, value: periods[i], from: page)
            }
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

    @ViewBuilder func record(_ key: String, _ row: [String]) -> some View {
        if let first = row.first {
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

// Compact rows keep the actual selection visible when the editors are folded.
private extension FormBody {
    private func preferenceGroup(_ key: String) -> String? {
        switch key {
        case "setting-watch_show_progress": return tr("Вкладка «Смотреть»", "Watch tab")
        case "setting-mode": return tr("Новые загрузки", "New downloads")
        case "setting-rate_limit": return tr("Скорость и очистка", "Speed and cleanup")
        case "setting-skip_mode": return "YouTube · SponsorBlock"
        case "setting-quality": return tr("Видео", "Video")
        case "setting-audio_only": return tr("Звук и субтитры", "Audio and subtitles")
        case "setting-metadata": return tr("Сведения о файле", "File details")
        case "setting-destination": return tr("Расположение файлов", "File locations")
        case "setting-movie_folders": return tr("Организация медиатеки", "Library organization")
        case "setting-background": return tr("Работа приложения", "App behavior")
        case "setting-notifications": return tr("Уведомления", "Notifications")
        case "youtube-note": return tr("Вход в YouTube", "YouTube sign-in")
        case "doctor": return tr("Состояние Flow", "Flow health")
        case "setting-temp_dir": return tr("Временные файлы", "Temporary files")
        case "video-versions": return tr("Компоненты", "Components")
        default: return nil
        }
    }

    @ViewBuilder private func preference(_ f: Field, _ label: String) -> some View {
        let numeric = ["setting-parallelism", "setting-retries", "setting-min_free_gib", "setting-temp_limit_gib"].contains(f.key)
        if f.kind == "input" && !numeric {
            VStack(alignment: .leading, spacing: 5) {
                Text(label).font(.system(size: 12)).foregroundStyle(secondaryInk)
                control(f).disabled(f.disabled).accessibilityLabel(label)
            }
        } else {
            let title = f.key == "setting-background" ? tr("Продолжать загрузки после выхода из Flow", "Keep downloading after quitting Flow") : label
            labeled(f, title)
        }
        if f.key == "setting-parallelism" {
            Text(tr("Максимум одновременных загрузок.", "Maximum simultaneous downloads."))
                .foregroundStyle(secondaryInk).font(.caption)
        } else if f.key == "setting-rate_limit" {
            Text(tr("Без лимита — пустое поле. 5M ≈ 5 МБ/с.", "Leave blank for full speed. 5M ≈ 5 MB/s."))
                .foregroundStyle(secondaryInk).font(.caption)
        } else if f.key == "setting-menu_bar" && !hub.checked(f) {
            Text(tr("После сохранения вернуть значок можно через Терминал.", "After saving, use Terminal to restore the icon."))
                .foregroundStyle(secondaryInk).font(.caption)
        }
    }

    func menuTitle(_ f: Field) -> String {
        switch f.key {
        case "container", "mode":
            return f.selectedTitle.components(separatedBy: " · ").first ?? f.selectedTitle
        default: return f.selectedTitle
        }
    }

    @ViewBuilder func labeled(_ f: Field, _ name: String) -> some View {
        if f.kind == "toggle" {
            toggle(f, label: name).padding(.vertical, 3)
        } else {
            HStack(spacing: 5) {
                Text(name).foregroundStyle(secondaryInk).font(.system(size: 12))
                Spacer(minLength: 2)
                AnyView(control(f)).frame(maxWidth: f.kind == "input" ? (f.key.hasSuffix("_gib") ? 118 : 62) : nil, alignment: .trailing)
                    .accessibilityLabel(name)
                    .fixedSize(horizontal: false, vertical: true)
                    .disabled(f.disabled).opacity(f.disabled ? 0.52 : 1)
            }
        }
    }

    func optionRow(_ f: Field) -> some View {
        let video = f.key == "download-options", audio = f.key == "choose-audio-tracks"
        let skip = f.key == "skip-options"
        let title = skip ? tr("Интеграции", "Integrations") : video ? tr("Качество видео", "Video quality") : audio ? tr("Аудиодорожки", "Audio tracks") : tr("Сжатие и копии", "Compression & copies")
        let value = f.facts?["mode"] ?? page.field("save-heading")?.facts?[video ? "video" : audio ? "audio" : "versions"] ?? ""
        let icon = skip ? "forward.end" : video ? "film" : audio ? "waveform" : "square.stack"
        return Button {
            if audio { hub.send("press", id: f.id, from: page) }
            else { hub.send("check", id: f.id, value: !hub.checked(f), from: page) }
        } label: {
            HStack(spacing: 8) {
                Image(systemName: icon).font(.system(size: 13)).foregroundStyle(tint)
                    .frame(width: 28, height: 28).background(tint.opacity(0.09), in: Circle())
                Text(title).layoutPriority(1)
                Spacer(minLength: 0)
                Text(value).font(.system(size: 12)).multilineTextAlignment(.trailing)
                    .foregroundStyle(secondaryInk).lineLimit(4).minimumScaleFactor(0.91)
                Image(systemName: "chevron.right").font(.system(size: 10, weight: .medium))
                    .foregroundStyle(.secondary).rotationEffect(.degrees(hub.checked(f) ? 90 : 0))
                    .animation(reduced ? nil : .easeInOut(duration: 0.18), value: hub.checked(f))
            }.padding(.trailing, 5).frame(minHeight: 31).contentShape(Capsule())
        }.buttonStyle(Press()).disabled(f.disabled || (f.key == "choose-audio-tracks" && page.loading == "audio"))
            .opacity(f.disabled ? 0.5 : 1)
            .help(f.label + " · " + value)
    }

    @ViewBuilder func versionLine(_ f: Field) -> some View {
        let target = page.field("save-heading")?.facts?["target"] ?? tr("Папка", "Folder")
        if f.key == "original" {
            if page.field("variant-dest-original")?.disabled == true {
                Text(tr("Версии недоступны для аудио и потокового режима.", "Versions are unavailable in audio-only and streaming modes."))
                    .font(.system(size: 12)).foregroundStyle(secondaryInk)
            }
            HStack(spacing: 4) {
                Text(tr("Версия", "Version"))
                Spacer()
                Text(target).frame(width: 62)
                Text("Mac").frame(width: 45)
            }.font(.system(size: 11)).foregroundStyle(.secondary)
        }
        HStack(spacing: 4) {
            Text(f.label).font(.system(size: 12)).lineLimit(2)
            Spacer()
            ForEach(["dest", "local"], id: \.self) { kind in
                if let field = page.field("variant-" + kind + "-" + f.key) {
                    let selected = hub.checked(field)
                    let last = selected && !page.fields.contains {
                        $0.id != field.id && ($0.key.hasPrefix("variant-dest-") || $0.key.hasPrefix("variant-local-")) && hub.checked($0)
                    }
                    Button {
                        hub.send("check", id: field.id, value: !selected, from: page)
                    } label: {
                        ZStack {
                            Image(systemName: "circle").foregroundStyle(.primary.opacity(0.34))
                            Image(systemName: "checkmark.circle.fill").foregroundStyle(tint.opacity(last ? 0.64 : 1))
                                .scaleEffect(selected || reduced ? 1 : 0.65).opacity(selected ? 1 : 0)
                        }.font(.system(size: 16))
                            .animation(reduced ? nil : .easeOut(duration: 0.13), value: selected)
                            .animation(reduced ? nil : .easeOut(duration: 0.13), value: last)
                            .frame(width: kind == "dest" ? 62 : 45, height: 21).contentShape(Capsule())
                    }.buttonStyle(Press()).disabled(field.disabled || last).opacity(field.disabled ? 0.45 : 1)
                        .help(last ? tr("Сначала выберите другую копию", "Choose another copy first") : f.label)
                        .accessibilityLabel(f.label + " · " + (kind == "dest" ? target : "Mac"))
                        .accessibilityAddTraits(selected ? .isSelected : [])
                }
            }
        }
    }

    private var palettes: some View {
        LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible())], spacing: 7) {
            ForEach(page.fields.filter { $0.palette != nil }) { theme in
                let selected = theme.palette == hub.theme
                Button { hub.send("press", id: theme.id, from: page) } label: {
                    HStack(spacing: 7) {
                        Circle().fill(theme.palette?.surface ?? .secondary).frame(width: 18, height: 18)
                            .overlay(Circle().fill(theme.palette?.accent ?? .secondary).frame(width: 10, height: 10))
                            .overlay(Circle().stroke(.primary.opacity(0.16)))
                        Text(theme.label).lineLimit(1).font(.system(size: 12))
                        Spacer(minLength: 0)
                        Image(systemName: "checkmark").foregroundStyle(tint).font(.system(size: 11))
                            .opacity(selected ? 1 : 0).transaction { $0.animation = nil }
                    }.padding(.horizontal, 10).frame(height: 31).contentShape(Capsule())
                        .background(selected ? tint.opacity(0.13) : .primary.opacity(0.065), in: Capsule())
                }.buttonStyle(Press()).disabled(theme.disabled).accessibilityAddTraits(selected ? .isSelected : [])
            }
        }
    }

    func setupStep(_ f: Field) -> some View {
        HStack(spacing: 10) {
            Text(f.selectedTitle).font(.system(size: 12)).foregroundStyle(secondaryInk)
            HStack(spacing: 4) {
                ForEach((f.options ?? []).indices, id: \.self) { i in
                    Capsule().fill(i <= (f.index ?? 0) ? tint : .primary.opacity(0.12))
                }
            }.frame(width: 74, height: 4).accessibilityLabel(f.label)
            Spacer()
            if let language = page.field("setup-language") { action(language, compact: true) }
        }.frame(minHeight: 23)
    }

    func toolLine(_ f: Field) -> some View {
        let name = f.facts?["task"] ?? ""
        let ready = f.facts?["state"] == "ok"
        let broken = f.facts?["state"] == "broken"
        return HStack(spacing: 8) {
            if f.kind == "toggle" { toggle(f, label: name) }
            else {
                Image(systemName: ready ? "checkmark.circle.fill" : "arrow.down.circle")
                    .foregroundStyle(ready ? tint : Color.secondary)
                Text(name)
            }
            Spacer(minLength: 0)
            if broken { Image(systemName: "exclamationmark.triangle").foregroundStyle(.orange) }
            Text(f.facts?["tool"] ?? "").foregroundStyle(secondaryInk).font(.system(size: 12))
        }.frame(minHeight: 22).help(f.label)
    }
}

// The selection lives only for this movie sheet. Hover previews a time;
// only the two player buttons can issue a launch request.
// One interpolated position drives both shapes. A newly visible thumb
// must never appear at its destination before the fill arrives.
private struct TimelineFill: View, Animatable {
    var x: CGFloat
    let width: CGFloat
    let tint: Color
    var tipOpacity: CGFloat
    var animatableData: AnimatablePair<CGFloat, CGFloat> {
        get { .init(x, tipOpacity) }
        set { x = newValue.first; tipOpacity = newValue.second }
    }

    var body: some View {
        ZStack(alignment: .leading) {
            Capsule().fill(Color.secondary.opacity(0.20)).frame(height: 5)
            Capsule().fill(tint).frame(width: max(0, x), height: 5)
            Circle().fill(tint).frame(width: 10, height: 10)
                .shadow(color: .black.opacity(0.16), radius: 2, y: 1)
                .offset(x: max(0, min(width - 10, x - 5)))
                .opacity(tipOpacity)
        }
    }
}

// Lane 0 always belongs to the requested position. While moving over a video
// on the user's Drive, two extra lanes can sample keyframes along the gesture.
@MainActor final class MovieFrames: ObservableObject {
    private struct Sample {
        let time: Double
        let image: CGImage
        let approximate: Bool
    }
    private struct Request {
        let id = UUID().uuidString
        let time: Double
    }
    private struct Sweep {
        var start = 0.0
        var previous = -Double.infinity
        var speed = 0.0
        var lastProbe = -Double.infinity
        var count = 0

        mutating func track(_ seconds: Double, from previousTime: Double?, duration: Double, now: Double) -> Double? {
            let dt = now - previous
            previous = now
            guard let previousTime, dt < 0.10 else {
                start = now
                speed = 0
                count = 0
                return nil
            }
            let velocity = (seconds - previousTime) / max(dt, 1.0 / 120)
            // Stop predicting in the old direction as soon as the pointer turns.
            let weight = speed * velocity <= 0 ? 1 : min(1, dt / 0.09)
            speed += (velocity - speed) * weight
            guard now - start >= 0.095, now - lastProbe >= 0.23, count < 20 else { return nil }
            // Aim ahead by roughly one warm Drive read. Taper the lead near
            // either end so the targets don't all pile up at the same frame.
            let room = speed > 0 ? duration - 0.1 - seconds : seconds
            let lead = min(abs(speed) * 0.78, duration * 0.36, room * 0.65)
            guard lead > duration * 0.01 else { return nil }
            return seconds + (speed > 0 ? lead : -lead)
        }
    }
    @Published private var sample: Sample?
    var image: CGImage? { sample?.image }
    private let send: (String, String, Double?, Int) -> Void
    private var screen = ""
    private var target: Double?
    private var pending: [Int: Request] = [:]
    private var sweep = Sweep()
    private var timer: Task<Void, Never>?
    private var source = ""
    private var local: Bool { source == "local" }
    // A YouTube storyboard supplies several thumbnails in the same sheet.
    // Coalesce pointer moves into a single lane while that sheet is loading.
    private var singleFlight: Bool { local || source == "youtube" }
    private var recent: [Sample] = []
    private var lastStart = -Double.infinity
    private var neighborhood: Double = 0
    private var failed = false
    private var duration = 0.0
    private var neighbors: Task<Void, Never>?
    private var firstStop = true
    // At most one local strip lookup is pending. Never queue every intermediate
    // mouse event behind a slow first read or an image decode.
    private var prepared = false
    private var stripMiss: Double?
    private var lastStripSlot: Int?
    private func stripSlot(_ time: Double) -> Int {
        // Do not repeatedly decode the same JPEG on a high-refresh display.
        let step = max(duration <= 60 ? 0.25 : 0.5, duration / 600)
        return Int((time / step).rounded())
    }

    private func requestStrip(_ time: Double) {
        let slot = stripSlot(time)
        guard pending[3] == nil, slot != lastStripSlot else { return }
        lastStripSlot = slot
        start(time, lane: 3)
    }

    init(send: @escaping (String, String, Double?, Int) -> Void) { self.send = send }

    func distant(from seconds: Double) -> Bool {
        guard let sample else { return false }
        return abs(sample.time - seconds) > neighborhood
    }

    func aim(at seconds: Double, screen: String, source: String, duration: Double, prepared: Bool = false,
             now: Double = ProcessInfo.processInfo.systemUptime) {
        guard seconds.isFinite, seconds >= 0, duration.isFinite, seconds <= duration, duration <= 7 * 86400 else { return }
        if screen != self.screen || source != self.source {
            clear()
            self.screen = screen
            self.source = source
        }
        // A sparse movie may have a gap, then a usable frame a few seconds later.
        if let miss = stripMiss, abs(seconds - miss) >= max(0.5, duration / 600) { stripMiss = nil }
        self.prepared = prepared && source != "shared" && stripMiss == nil
        // Allow for pointer travel during one local decode. A jump across the movie must
        // never publish a late thumbnail from a distant part of the file.
        neighborhood = max(0.25, duration * (local ? 1.0 / 12 : source == "drive" ? 0.06 : 0.04))
        let matches: (Double) -> Bool = { abs($0 - seconds) < 1.0 / 60 }
        if let target, matches(target) { return }
        let previous = target
        neighbors?.cancel()
        neighbors = nil
        self.duration = duration
        target = seconds
        failed = false
        if !singleFlight || self.prepared {
            timer?.cancel()
            timer = nil
        }
        if self.prepared {
            showNearest(to: seconds)
            requestStrip(seconds)
        } else if source == "drive" {
            if let ahead = sweep.track(seconds, from: previous, duration: duration, now: now) {
                probe(ahead, duration: duration)
            }
            showNearest(to: seconds)
        } else if source == "youtube" {
            showNearest(to: seconds)
        }
        if let request = pending[0], matches(request.time) { return }
        if let sample, !sample.approximate, matches(sample.time) {
            cancelExact()
            return
        }
        if let index = recent.lastIndex(where: { !$0.approximate && matches($0.time) }) {
            cancelExact()
            let hit = recent.remove(at: index)
            recent.append(hit)
            sample = hit
            return
        }
        schedule()
    }

    private func probe(_ time: Double, duration: Double) {
        guard let target, let lane = (1...2).first(where: { pending[$0] == nil }) else { return }
        // Sample distinct parts of a fast sweep. As the pointer slows at an
        // edge, fill a gap on the path instead of refetching the same scene.
        let spacing = max(0.05, min(duration * 0.055, abs(sweep.speed) * 0.22))
        let candidates = [time, (time + target) / 2, target]
        guard let point = candidates.first(where: { point in
            !pending.values.contains { abs($0.time - point) < spacing } &&
            !recent.contains { abs($0.time - point) < spacing }
        }) else { return }
        firstStop = false
        sweep.lastProbe = sweep.previous
        sweep.count += 1
        start(point, lane: lane)
    }

    // Only after the first successful still and a deliberate hold. At the
    // edges, both neighbors can be on the longer side of the timeline.
    private func warmNeighbors(at time: Double) {
        guard firstStop, duration >= 30 else { return }
        firstStop = false
        neighbors = Task { [weak self] in
            do { try await Task.sleep(nanoseconds: 350_000_000) } catch { return }
            guard let self, !Task.isCancelled, self.target == time else { return }
            let step = self.duration * 0.105
            let positions = time < 2 * step ? [time + step, time + 2 * step] :
                time > self.duration - 2 * step ? [time - step, time - 2 * step] : [time - step, time + step]
            for (offset, position) in positions.enumerated() {
                self.start(position, lane: offset + 1)
            }
        }
    }

    // Prefer the closest frame, not the most recently delivered one. If the
    // pointer has stopped, a late keyframe must never replace an exact hit.
    private func showNearest(to seconds: Double) {
        if failed { return }
        if let sample, !sample.approximate, abs(sample.time - seconds) < 1.0 / 60 { return }
        guard let nearest = recent.min(by: { abs($0.time - seconds) < abs($1.time - seconds) }),
              abs(nearest.time - seconds) <= neighborhood else { return }
        if let sample, abs(sample.time - seconds) <= abs(nearest.time - seconds) { return }
        sample = nearest
    }

    private func start(_ time: Double, lane: Int) {
        let request = Request(time: time)
        pending[lane] = request
        send(request.id, screen, time, lane)
    }

    private func schedule() {
        guard timer == nil, !singleFlight || pending[0] == nil else { return }
        let elapsed = ProcessInfo.processInfo.systemUptime - lastStart
        let delay = prepared ? (local ? 0.06 : 0.13) : singleFlight ? max(lastStart.isFinite ? 0 : 0.012, 1.0 / 18 - elapsed) : (source == "drive" ? 0.1 : 0.165)
        timer = Task { [weak self] in
            do { try await Task.sleep(nanoseconds: UInt64(delay * 1e9)) } catch { return }
            guard let self, let time = self.target, !Task.isCancelled else { return }
            self.timer = nil
            // During the dwell, moving back to the in-flight Drive frame can
            // reuse it. Only cancel when the replacement is actually needed.
            if let old = self.pending[0] { self.send(old.id, self.screen, nil, 0) }
            self.lastStart = ProcessInfo.processInfo.systemUptime
            self.start(time, lane: 0)
        }
    }

    func receive(_ id: String, _ result: CGImage?) {
        guard let (lane, request) = pending.first(where: { $0.value.id == id }), let target else { return }
        pending[lane] = nil
        let distance = abs(target - request.time)
        let exact = lane == 0 && distance < 1.0 / 60
        if lane == 3 {
            if let result, prepared {
                if distance <= neighborhood {
                    if recent.count >= 24 { recent.removeFirst() }
                    recent.append(Sample(time: request.time, image: result, approximate: true))
                    showNearest(to: target)
                }
                requestStrip(target)
            } else {
                // Cleared, partial or invalid strips use normal live probes.
                lastStripSlot = nil
                if distance >= max(0.5, duration / 600) && prepared {
                    requestStrip(target)
                } else {
                    stripMiss = request.time
                    prepared = false
                }
            }
            return
        }
        if let result {
            let frame = Sample(time: request.time, image: result, approximate: lane != 0)
            if singleFlight || source == "drive" {
                if recent.count >= 24 { recent.removeFirst() }
                recent.append(frame)
            }
            if exact && !prepared && source == "drive" { warmNeighbors(at: target) }
            if exact || (singleFlight && distance <= neighborhood) { sample = frame }
            else if source == "drive" { showNearest(to: target) }
        } else if exact {
            // If the exact frame is unavailable, an old keyframe must not
            // suddenly appear to be the final result for this timestamp.
            failed = true
            sample = nil
        }
        if !exact && singleFlight && !prepared { schedule() }
    }

    private func cancelExact() {
        timer?.cancel()
        timer = nil
        if let request = pending.removeValue(forKey: 0) { send(request.id, screen, nil, 0) }
    }

    func leave(_ screen: String) {
        guard self.screen == screen else { return }
        cancelExact()
        for (lane, request) in pending { send(request.id, screen, nil, lane) }
        pending.removeAll()
        neighbors?.cancel()
        neighbors = nil
        firstStop = true
        stripMiss = nil
        lastStripSlot = nil
        prepared = false
        sweep = Sweep()
        target = nil
        if !local { recent.removeAll() }
        if sample != nil { sample = nil }
    }

    func clear() {
        leave(screen)
        screen = ""
        lastStart = -Double.infinity
        recent.removeAll()
    }
}

// Resolve the bar's position outside the scrolling/masked document. The preview
// contributes no height to the sheet and cannot intercept the pointer or a click.
private struct MovieFrameAnchor: PreferenceKey {
    struct Point {
        let bar: Anchor<CGRect>
        let seconds, duration: Double
        var heading: Anchor<CGRect>?
    }
    static var defaultValue: Point? { nil }
    static func reduce(value: inout Point?, nextValue: () -> Point?) {
        value = nextValue() ?? value
    }
}

private struct YouTubeHistoryItem: View {
    let field: Field
    let tint, secondary: Color
    let action: () -> Void
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var hovered = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                YouTubeCover(encoded: field.facts?["cover"] ?? "")
                    .overlay {
                        if hovered {
                            Image(systemName: "play.fill").font(.system(size: 13)).foregroundStyle(.white)
                                .frame(width: 29, height: 29).background(.black.opacity(0.55), in: Circle())
                                .transition(.opacity)
                        }
                    }
                VStack(alignment: .leading, spacing: 5) {
                    Text(verbatim: field.label).font(.system(size: 12.5, weight: .medium))
                        .multilineTextAlignment(.leading).lineLimit(2)
                    Text(verbatim: field.facts?["time"] ?? "").font(.system(size: 11))
                        .monospacedDigit().foregroundStyle(secondary)
                    GeometryReader { bounds in
                        Capsule().fill(secondary.opacity(0.22))
                            .overlay(alignment: .leading) {
                                Capsule().fill(tint).frame(width: bounds.size.width * CGFloat(field.progress ?? 0))
                            }
                    }.frame(height: 3)
                }
            }.padding(6).background(WorkspaceControls.fill.opacity(hovered ? 1 : 0),
                                    in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .contentShape(Rectangle())
        }.buttonStyle(Press()).onHover { hovered = $0 }
            .animation(reduced ? nil : .easeOut(duration: 0.16), value: hovered)
    }
}

private struct YouTubeCover: View {
    let encoded: String
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var image: CGImage?
    var body: some View {
        ZStack {
            WorkspaceControls.fill
            if let image {
                Image(decorative: image, scale: 1)
                    .resizable().scaledToFill().frame(width: 96, height: 54)
                    .transition(.opacity)
            } else {
                Image(systemName: "play.rectangle").font(.system(size: 19)).opacity(0.55)
            }
        }.frame(width: 96, height: 54)
            .clipShape(RoundedRectangle(cornerRadius: 9, style: .continuous))
            .accessibilityHidden(true)
            .task(id: encoded) {
                let cover = await Task.detached(priority: .userInitiated) { [encoded] in
                    WorkspaceEvent.decodeFrame(encoded)
                }.value
                guard !Task.isCancelled else { return }
                withAnimation(reduced ? nil : .easeOut(duration: 0.14)) { image = cover }
            }
    }
}

private struct MovieFrameBubble: View {
    @ObservedObject var frames: MovieFrames
    let screen: String
    let source: String
    let prepared: Bool
    let point: MovieFrameAnchor.Point
    let playing: Bool
    let topInset: CGFloat
    @Binding var cutout: CGRect?
    @Environment(\.accessibilityReduceMotion) private var reduced

    var body: some View {
        GeometryReader { box in
            let bar = box[point.bar]
            // Inline previews replace only the video's heading and time.
            // In particular a short title must not clip the link field above it.
            let ceiling = max(topInset, point.heading.map { box[$0].minY - 7 } ?? 0)
            let above = bar.midY - ceiling >= 56
            let space = (above ? bar.midY - ceiling : box.size.height - bar.midY) - 12
            let height = min(playing && above ? 88 : 68, space)
            let width = min(bar.width, (height * 16 / 9).rounded())
            let cursor = bar.minX + bar.width * point.seconds / point.duration
            let x = min(bar.maxX - width / 2, max(bar.minX + width / 2, cursor))
            let shape = RoundedRectangle(cornerRadius: 10, style: .continuous)
            if height >= 44, bar.midY >= topInset, bar.midY <= box.size.height {
                // Leave the complete movie heading above the preview if there is
                // space for it. Never expose just the top of a line of text.
                let headroom = bar.midY - height - 22
                let top = above ? (playing && headroom >= 54 ? headroom : ceiling) : bar.midY + 7
                let bottom = above ? bar.midY - 7 : bar.midY + height + 22
                let hiddenRows = CGRect(x: 0, y: top, width: box.size.width, height: bottom - top)
                ZStack(alignment: .bottom) {
                    if let image = frames.image {
                        let distant = frames.distant(from: point.seconds)
                        Image(decorative: image, scale: 2)
                            .resizable().scaledToFit().frame(width: width, height: height)
                            .background(Color.black)
                            .blur(radius: distant ? 6 : 0, opaque: true)
                            .opacity(distant ? 0.43 : 1)
                            .animation(reduced ? nil : .easeOut(duration: 0.12), value: distant)
                            .overlay {
                                LinearGradient(colors: [.clear, .black.opacity(0.78)],
                                               startPoint: .center, endPoint: .bottom)
                            }
                            .clipShape(shape)
                            .overlay(shape.strokeBorder(.white.opacity(0.18), lineWidth: 0.75))
                            .shadow(color: .black.opacity(0.27), radius: 5, y: 2)
                            .transition(reduced ? .identity : .opacity.combined(with: .scale(scale: 0.96, anchor: .bottom)))
                    }
                    Text(MovieTimeline.clock(point.seconds))
                        .font(.system(size: 11, weight: .semibold, design: .rounded)).monospacedDigit()
                        .transaction { $0.animation = nil }
                        .foregroundStyle(.white).padding(.horizontal, 7).padding(.vertical, 3)
                        .background(.black.opacity(frames.image == nil ? 0.76 : 0), in: Capsule())
                        .padding(.bottom, frames.image == nil ? 0 : 2)
                        .opacity(playing || frames.image != nil ? 1 : 0)
                }
                .frame(width: width, height: height, alignment: frames.image == nil && !above ? .top : .bottom)
                .animation(reduced ? nil : .easeOut(duration: 0.13), value: frames.image != nil)
                .position(x: x, y: bar.midY + (above ? -1 : 1) * (height / 2 + 11))
                .animation(reduced ? nil : .easeOut(duration: 0.065), value: x)
                .onChange(of: frames.image != nil ? hiddenRows : nil) { cutout = $0 }
                .onAppear { if frames.image != nil { cutout = hiddenRows } }
                .onDisappear { cutout = nil }
            }
        }
        .allowsHitTesting(false).accessibilityHidden(true)
        .onAppear { frames.aim(at: point.seconds, screen: screen, source: source, duration: point.duration, prepared: prepared) }
        .onChange(of: point.seconds) { frames.aim(at: $0, screen: screen, source: source, duration: point.duration, prepared: prepared) }
        .onDisappear { frames.leave(screen) }
    }
}

private struct PlaybackFramePointer: View {
    let duration: Double
    @State private var hover: Double?

    var body: some View {
        GeometryReader { bar in
            Color.clear.contentShape(Rectangle())
                .onContinuousHover { phase in
                    switch phase {
                    case .active(let p): hover = MovieTimeline.seconds(p.x, width: bar.size.width, duration: duration)
                    case .ended: hover = nil
                    }
                }
                .anchorPreference(key: MovieFrameAnchor.self, value: .bounds) { anchor in
                    hover.map { .init(bar: anchor, seconds: $0, duration: duration) }
                }
        }.frame(height: 18)
    }
}

// Like the history brush, accept a first click while another app is key.
// Let SwiftUI continue to own hover and let the scroll view receive the wheel.
private struct TimelinePointer: NSViewRepresentable {
    let seek: (CGFloat, CGFloat, Bool) -> Void

    final class Surface: NSView {
        var seek: ((CGFloat, CGFloat, Bool) -> Void)?
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
        override func hitTest(_ point: NSPoint) -> NSView? {
            switch NSApp.currentEvent?.type {
            case .mouseMoved, .mouseEntered, .mouseExited, .cursorUpdate, .scrollWheel: return nil
            default: return super.hitTest(point)
            }
        }
        override func mouseDown(with event: NSEvent) { track(event, false) }
        override func mouseDragged(with event: NSEvent) { track(event, false) }
        override func mouseUp(with event: NSEvent) { track(event, true) }
        private func track(_ event: NSEvent, _ finished: Bool) {
            seek?(convert(event.locationInWindow, from: nil).x, bounds.width, finished)
        }
    }
    func makeNSView(context: Context) -> Surface {
        let view = Surface()
        #if FLOW_SMOKE
        view.identifier = NSUserInterfaceItemIdentifier("movie-frame-preview")
        #endif
        return view
    }
    func updateNSView(_ view: Surface, context: Context) { view.seek = seek }
}

struct MovieTimeline: View {
    let duration, progress: Double
    let tint, ink: Color
    let english: Bool
    @Binding var selection: Double?
    var onCommit: ((Double) -> Void)? = nil
    @State private var hover: Double?
    @Environment(\.accessibilityReduceMotion) private var reduced

    static func seconds(_ x: CGFloat, width: CGFloat, duration: Double) -> Double {
        guard width > 0, duration > 0 else { return 0 }
        return max(0, min(duration - 0.1, duration * Double(x / width)))
    }

    static func clock(_ seconds: Double) -> String {
        let n = Int(max(0, seconds))
        return (n >= 3600 ? String(format: "%d:%02d", n / 3600, n / 60 % 60) : String(n / 60))
            + String(format: ":%02d", n % 60)
    }

    var body: some View {
        let at = hover ?? selection ?? duration * progress
        VStack(spacing: 0) {
            HStack(spacing: 5) {
                RollingRate(value: Self.clock(at)).foregroundStyle(hover == nil && selection == nil ? ink : tint)
                Text("/ " + Self.clock(duration)).monospacedDigit().foregroundStyle(ink.opacity(0.78))
                Spacer(minLength: 4)
                if selection != nil {
                    Text(english ? "Start here" : "Начать отсюда").foregroundStyle(tint).transition(.opacity)
                }
            }.font(.system(size: 12)).frame(height: 20)
            GeometryReader { area in
                let width = area.size.width
                let x = min(width, max(0, width * at / duration))
                TimelineFill(x: x, width: width, tint: tint, tipOpacity: hover != nil || selection != nil ? 1 : 0)
                    .frame(height: 20).contentShape(Rectangle())
                    .onContinuousHover { phase in
                        switch phase {
                        case .active(let point):
                            hover = Self.seconds(point.x, width: width, duration: duration)
                        case .ended: hover = nil
                        }
                    }
                    .overlay {
                        TimelinePointer { x, width, finished in
                            let point = Self.seconds(x, width: width, duration: duration)
                            selection = point
                            hover = finished ? nil : point
                            if finished { onCommit?(point) }
                        }
                    }
                    .anchorPreference(key: MovieFrameAnchor.self, value: .bounds) { anchor in
                        hover.map { .init(bar: anchor, seconds: $0, duration: duration) }
                    }
                    .animation(reduced ? nil : .easeOut(duration: 0.14), value: hover != nil)
                    .animation(reduced ? nil : .easeOut(duration: 0.065), value: at)
            }.frame(height: 20)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(english ? "Start time" : "Время начала")
                .accessibilityValue(Self.clock(at))
                .accessibilityAdjustableAction { direction in
                    hover = nil
                    let value = max(0, min(duration - 0.1, at + (direction == .increment ? 10 : -10)))
                    selection = value
                    onCommit?(value)
                }
        }
    }
}

private extension FormBody {
    func libraryPath(_ f: Field) -> some View {
        let up = page.field("watch-up")
        let refresh = page.field("watch-refresh")
        let mode = refresh?.facts?["mode"] ?? "drive"
        let ownDrive = mode == "drive"
        let drive = tr("Google Диск", "Google Drive")
        let downloads = tr("Папка загрузок", "Downloads folder")
        let folder = refresh?.facts?["folder"] ?? ""
        let root = refresh?.facts?["root"] ?? ""
        let base = ownDrive ? drive : mode == "shared" ? tr("По ссылке", "Shared") :
            mode == "downloads" ? downloads : tr("Папка на Mac", "Mac folder")
        let title = root.isEmpty ? base : mode == "custom" ? root : base + " · " + root
        let start = root.isEmpty ? tr("Мой диск", "My Drive") : root
        let path = [start] + folder.components(separatedBy: "/")
        return VStack(alignment: .leading, spacing: 9) {
            HStack(spacing: 7) {
                if let refresh {
                    Menu {
                        Button { hub.send("watch-source", id: refresh.id, value: "drive", from: page) } label: {
                            Label(drive, systemImage: ownDrive ? "checkmark" : "icloud")
                        }
                        Button { hub.send("watch-source", id: refresh.id, value: "downloads", from: page) } label: {
                            Label(downloads + " · " + (refresh.facts?["downloads"] ?? ""),
                                  systemImage: mode == "downloads" ? "checkmark" : "arrow.down.circle")
                        }
                        Divider()
                        Button { hub.send("watch-source", id: refresh.id, value: "custom", from: page) } label: {
                            Label(tr("Выбрать папку…", "Choose folder…"), systemImage: "folder")
                        }
                        Button { hub.send("watch-source", id: refresh.id, value: "shared", from: page) } label: {
                            Label(tr("Открыть по ссылке Google Диска…", "Open Google Drive link…"), systemImage: "link")
                        }
                        if let strip = page.field("watch-strip") {
                            Divider()
                            Button { hub.send("press", id: strip.id, from: page) } label: {
                                Label(strip.label, systemImage: "film.stack")
                            }.disabled(strip.disabled)
                        }
                    } label: {
                        MenuChoiceLabel(title: title)
                    }.menuStyle(.button).buttonStyle(Press()).menuIndicator(.hidden)
                        .fixedSize(horizontal: false, vertical: true).help(title)
                    Spacer(minLength: 0)
                    if !folder.isEmpty, let home = page.field("watch-home") { action(home) }
                    action(refresh)
                    if ownDrive, let more = page.field("watch-tools") { action(more) }
                }
            }
            if !folder.isEmpty {
                Divider()
                HStack(spacing: 7) {
                    if let up { action(up) }
                    HStack(spacing: 6) {
                        Text(path.dropLast().joined(separator: "  ›  "))
                            .foregroundStyle(secondaryInk).truncationMode(.middle)
                        Image(systemName: "chevron.right").font(.system(size: 9, weight: .medium))
                            .foregroundStyle(secondaryInk)
                        Image(systemName: "folder").foregroundStyle(tint)
                        Text(path.last ?? "").fontWeight(.medium).truncationMode(.middle).layoutPriority(1)
                    }.font(.system(size: 12)).lineLimit(1).help(path.joined(separator: " / "))
                        .id(path).transition(.opacity)
                    Spacer(minLength: 0)
                }.transition(.opacity)
            }
        }.animation(reduced ? nil : .easeInOut(duration: 0.19), value: path)
    }

    func librarySummary(_ facts: [String: String]) -> some View {
        let count = facts["count"] ?? "", total = facts["total"] ?? ""
        return HStack {
            Text(count == total ? tr("Объектов  ", "Items  ") + count :
                    tr("Показано  ", "Showing  ") + count + " / " + total)
            Spacer()
            let local = facts["mode"] != nil && facts["mode"] != "drive"
            Text((local ? tr("Файлы здесь  ", "Files here  ") : tr("Вся папка  ", "Folder  ")) + (facts["size"] ?? ""))
        }.font(.system(size: 11.5)).foregroundStyle(secondaryInk).monospacedDigit()
    }

    func libraryItem(_ entry: LibraryEntry) -> some View {
        HStack(spacing: 10) {
            if entry.folder {
                Image(systemName: "folder.fill").font(.system(size: 18)).foregroundStyle(tint)
                    .frame(width: 26, height: 24).accessibilityLabel(tr("Папка", "Folder"))
            } else if entry.kind == "file" {
                Image(systemName: "doc").font(.system(size: 18)).foregroundStyle(secondaryInk)
                    .frame(width: 26, height: 24).accessibilityLabel(tr("Файл", "File"))
            } else {
                ZStack {
                    Circle().fill(tint.opacity(0.12))
                    if let progress = entry.fraction {
                        Circle().trim(from: 0, to: min(1, max(0, progress)))
                            .stroke(tint, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                            .rotationEffect(.degrees(-90))
                    }
                    Image(systemName: entry.kind == "audio" ? "music.note" : "play.fill").font(.system(size: 10)).frame(width: 26, height: 26)
                }.frame(width: 26, height: 26).foregroundStyle(tint).accessibilityHidden(true)
            }
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    Text(entry.name).lineLimit(entry.folder ? 1 : 2).truncationMode(.middle).help(entry.name)
                    Spacer(minLength: 0)
                    if entry.folder {
                        Image(systemName: "chevron.right").font(.system(size: 10)).foregroundStyle(.secondary)
                            .accessibilityHidden(true)
                    } else if let position = entry.position, !position.isEmpty {
                        let resume = tr("Продолжить с ", "Resume at ") + position
                        HStack(spacing: 4) {
                            Image(systemName: "clock.arrow.circlepath")
                            Text(position).monospacedDigit()
                        }.font(.system(size: 11)).foregroundStyle(tint).fixedSize()
                            .accessibilityElement(children: .ignore).accessibilityLabel(resume).help(resume)
                    }
                }
                if !entry.caption.isEmpty {
                    Text(entry.caption).foregroundStyle(secondaryInk).font(.system(size: 11.5)).lineLimit(2)
                }
            }.multilineTextAlignment(.leading)
        }
    }

    func playerPicker(_ entry: LibraryEntry, field: Field) -> some View {
        let monitor = page.field("playback-status")
        let restriction = page.field("watch-restriction")
        return VStack(alignment: .leading, spacing: 12) {
            VStack(alignment: .leading, spacing: 5) {
                Text(entry.name).font(.system(size: 15, weight: .medium)).lineLimit(2)
                    .truncationMode(.middle).help(field.label)
                let caption = restriction == nil && entry.duration != nil && (monitor == nil || monitor?.progress != nil)
                    ? entry.caption.components(separatedBy: "  ·  ").dropFirst().joined(separator: "  ·  ") : entry.caption
                if !caption.isEmpty { Text(caption).font(.system(size: 12)).foregroundStyle(secondaryInk) }
                if let restriction {
                    Text(verbatim: restriction.label).font(.system(size: 12)).fixedSize(horizontal: false, vertical: true)
                } else if monitor == nil, let duration = entry.duration, duration > 0 {
                    MovieTimeline(duration: duration, progress: entry.fraction ?? 0, tint: tint, ink: ink,
                                  english: model.data.en, selection: $startTime)
                } else if monitor == nil, let time = entry.position, !time.isEmpty {
                    Text(tr("Продолжить с ", "Resume at ") + time).font(.system(size: 12)).foregroundStyle(tint)
                }
            }
            if restriction != nil {
                playerAction("watch-drive-open", "arrow.up.right.square", tr("Открыть на Google Диске", "Open in Google Drive"))
            } else if entry.kind != "file", monitor == nil {
                HStack(spacing: 9) {
                    playerAction("play-iina", "play.fill", "IINA")
                    playerAction("play-web", "safari", tr("Браузер", "Browser"))
                }
            } else if monitor?.style == "iina", page.field("play-web") != nil {
                playerAction("play-web", "safari", tr("Открыть в браузере", "Open in browser"), minor: true)
            } else if monitor?.style == "browser", page.field("play-iina") != nil {
                playerAction("play-iina", "play.fill", tr("Открыть в IINA", "Open in IINA"), minor: true)
            }
            if restriction == nil {
                HStack(spacing: 9) {
                    playerAction("prepare-video", "externaldrive", tr("Подготовить", "Prepare"), minor: true)
                    playerAction("download-video", "arrow.down.to.line", tr("Скачать…", "Download…"), minor: entry.kind != "file")
                    playerAction("show-in-finder", "folder", tr("Показать в Finder", "Show in Finder"), minor: entry.kind != "file")
                }
            }
        }
    }

    @ViewBuilder func playerAction(_ key: String, _ icon: String, _ label: String,
                                   minor: Bool = false) -> some View {
        if let f = page.field(key) {
            Button {
                if key.hasPrefix("play-"), page.field("playback-status") == nil, let startTime {
                    hub.send("press", id: f.id, value: startTime, from: page)
                } else {
                    hub.send("press", id: f.id, from: page)
                }
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: icon)
                    Text(label)
                }.font(.system(size: minor ? 12 : 13, weight: minor ? .regular : .medium))
                    .foregroundStyle(minor ? tint : ink)
                    .frame(maxWidth: .infinity, minHeight: minor ? 24 : 34)
                    .contentShape(Capsule())
                    .background { if !minor { Color.clear.glass() } }
            }.buttonStyle(Press()).disabled(f.disabled)
                .help(f.label)
        }
    }

    @ViewBuilder func plot(_ f: Field, title: String, height: CGFloat) -> some View {
        let empty = f.samples?.isEmpty != false
        // Without samples the controller may send a multi-line terminal note instead of a peak.
        let item = Item(id: f.id, title: "", stage: "", state: f.paused == true ? "paused" : "", amount: "", rate: "", eta: "",
                        action: "", fraction: nil, graph: f.samples ?? [], peak: empty ? "" : f.label,
                        encoding: f.style == "encoding", pauses: f.pauses)
        // Reserve the chart's own height so the selector stays under the pointer
        // when switching to a range with no measurements, or awaiting the first one.
        SpeedGraph(model: model, job: item, tint: tint, range: title, height: height, trend: f.trend,
                   // The viewing axis excludes pauses but preserves the actual observation clocks.
                   average: f.average, allowedGap: f.kind == "viewing" ? 60 : f.viewport?.allowedGap ?? 6, history: f.viewport,
                   queueTrace: f.key == "jobs" || f.kind == "viewing",
                   allTime: (f.key == "jobs" || f.kind == "viewing") && f.period == 0)
            .lineLimit(1).minimumScaleFactor(0.85)
            .opacity(empty ? 0 : 1).accessibilityHidden(empty).allowsHitTesting(!empty)
            .overlay {
                if empty && f.key == "jobs" && f.transfers?.contains(where: {
                    ["analyzing", "downloading"].contains($0.state)
                }) == true {
                    PreparingTransfer(en: model.data.en)
                } else if empty {
                    VStack(spacing: 8) {
                        Image(systemName: "chart.xyaxis.line").font(.system(size: 19)).accessibilityHidden(true)
                        Text(tr("За этот период нет замеров", "No readings for this period")).font(.system(size: 12))
                    }.foregroundStyle(.secondary)
                }
            }
            .animation(reduced ? nil : .easeOut(duration: 0.22), value: empty)
    }

    @ViewBuilder func playback(_ f: Field) -> some View {
        let info = f.facts ?? [:]
        Divider().padding(.vertical, 3)
        let layout = model.prefs.viewing
        let source = info["origin"] == "youtube" ? "YouTube" : info["source"]
        ForEach(layout.sections.filter { !layout.hidden.contains($0) }, id: \.self) { key in
            switch key {
            case "playhead":
                HStack {
                    if page.loading == "player" || info["waiting"] == "1" { ProgressView().controlSize(.small) }
                    Text(info["status"] ?? "").foregroundStyle(tint)
                    Spacer()
                    RollingRate(value: info["time"] ?? "").foregroundStyle(secondaryInk)
                }.font(.system(size: 12))
                if let fraction = f.progress {
                    ClassicBar(fraction: fraction, tint: tint).frame(height: 5)
                        .background {
                            if info["origin"] == "youtube", let ranges = info["ranges"] {
                                PlaybackCacheRanges(payload: ranges).equatable()
                            } else if let buffered = f.buffered {
                                GeometryReader { area in
                                    Capsule().fill(Color.primary.opacity(0.38))
                                        .frame(width: area.size.width * min(1, max(fraction, buffered)))
                                        .animation(reduced ? nil : .easeOut(duration: 0.23), value: buffered)
                                }
                            }
                        }
                        .overlay {
                            if let item = page.field("watch-item"), item.facts?["frameSource"] != nil,
                               let duration = info["duration"].flatMap(Double.init) ?? item.media?.first?.duration,
                               duration > 0 {
                                PlaybackFramePointer(duration: duration)
                            }
                        }
                }
            case "readGraph":
                if let source {
                    if f.samples?.isEmpty == false {
                        VStack(spacing: 8) {
                            ZStack {
                                plot(f, title: tr("Чтение · ", "Reading · ") + source, height: 87)
                                    .id(f.automatic == true ? "auto" : String(f.period ?? 0))
                                    .transition(.opacity)
                            }.animation(unfold, value: f.period)
                            periodPicker(f)
                        }
                    } else {
                        Text(source == "Mac" ? tr("Плеер не сообщил скорость чтения", "No read speed reported") :
                                tr("Ждём замеры скорости…", "Waiting for speed samples…"))
                            .font(.system(size: 12)).foregroundStyle(.secondary).frame(height: 64)
                    }
                }
            case "measurements":
                if source != nil {
                    HStack(spacing: 6) {
                        metric(tr("Сейчас", "Now"), info["speed"] ?? "—", .leading)
                        metric(tr("Запас", "Buffered"), info["reserve"] ?? "—", .center)
                        let quality = info["quality"] ?? ""
                        metric(tr("В плеере", "Resolution"), quality.isEmpty ? "—" : quality, .trailing)
                    }.lineLimit(1).minimumScaleFactor(0.84).monospacedDigit()
                }
            default:
                FlowFold(value: showPlaybackDetails ? info : nil) { facts in
                    playbackDetails(facts).padding(.bottom, 8)
                }.background(FoldAnchor(id: f.id, target: scrollTarget).allowsHitTesting(false))
                    .onChange(of: showPlaybackDetails) { open in
                        if open { scrollTarget.reveal(f.id, inset: topInset + headerOverlap, reduced: reduced, minimal: true, canGrow: true) }
                        else { scrollTarget.stop() }
                    }
            }
        }
    }

    private func playbackDetails(_ facts: [String: String]) -> some View {
        // File size is already in the title and peak speed is on the chart.
        // Keep the extra readings under it without scrolling away the player.
        let labels = [("received", facts["origin"] == "youtube" ? tr("Из YouTube", "From YouTube") : tr("Из облака", "Cloud read")),
                      ("delivered", tr("В плеер", "To player")),
                      ("bufferBytes", tr("В буфере", "In buffer")),
                      ("average", tr("Средняя", "Average")),
                      ("reservePeak", tr("Макс. запас", "Max buffer")),
                      ("stalls", tr("Буферизаций", "Rebuffers")),
                      ("dropped", tr("Пропущено кадров", "Dropped frames")),
                      ("decoder_dropped", tr("При декодировании", "Decoder drops"))]
        let readings = labels.filter { facts[$0.0] != nil }
        let cache = [("diskCache", tr("Кэш на диске", "Disk cache")),
                     ("targetReserve", tr("Целевой запас", "Target buffer"))]
            .filter { facts[$0.0]?.isEmpty == false }
        return VStack(alignment: .leading, spacing: 9) {
            Divider().padding(.top, 3)
            if !cache.isEmpty {
                HStack(spacing: 8) {
                    ForEach(cache, id: \.0) { key, label in
                        metric(label, facts[key] ?? "—", key == cache.first?.0 ? .leading : .trailing)
                    }
                }.lineLimit(1).minimumScaleFactor(0.84)
            }
            if readings.isEmpty && cache.isEmpty {
                if let size = facts["size"] {
                    metric(tr("Размер файла", "File size"), size, .leading)
                } else {
                    Text(facts["status"] ?? "").foregroundStyle(secondaryInk)
                }
            } else {
                ForEach(0..<((readings.count + 2) / 3), id: \.self) { row in
                    let cells = Array(readings.dropFirst(row * 3).prefix(3))
                    HStack(spacing: 6) {
                        ForEach(cells, id: \.0) { key, label in
                            let align: HorizontalAlignment = key == cells.first?.0 ? .leading :
                                key == cells.last?.0 ? .trailing : .center
                            metric(label, facts[key] ?? "—", align)
                        }
                    }.lineLimit(1).minimumScaleFactor(0.84)
                }
            }
        }.font(.system(size: 12))
    }
}

// mpv can retain islands of media across a seek. Keep the holes transparent
// and avoid decoding an unchanged payload on every playhead update.
struct PlaybackCacheRanges: View, Equatable {
    let payload: String
    @Environment(\.accessibilityReduceMotion) private var reduced

    static func == (lhs: Self, rhs: Self) -> Bool { lhs.payload == rhs.payload }

    static func spans(_ payload: String) -> [Range<Double>] {
        guard let values = try? JSONDecoder().decode([[Double]].self, from: Data(payload.utf8)) else { return [] }
        let spans = values.compactMap { pair -> Range<Double>? in
            guard pair.count == 2 else { return nil }
            let lower = max(0, pair[0]), upper = min(1, pair[1])
            return lower < upper ? lower..<upper : nil
        }.sorted { $0.lowerBound < $1.lowerBound }
        var merged = [Range<Double>]()
        for span in spans {
            if let last = merged.last, last.upperBound >= span.lowerBound {
                merged[merged.count - 1] = last.lowerBound..<max(last.upperBound, span.upperBound)
            } else {
                merged.append(span)
            }
        }
        return merged
    }

    var body: some View {
        let ranges = Self.spans(payload)
        GeometryReader { area in
            ForEach(ranges, id: \.lowerBound) { span in
                Capsule().fill(Color.primary.opacity(0.38))
                    .frame(width: area.size.width * (span.upperBound - span.lowerBound))
                    .offset(x: area.size.width * span.lowerBound)
                    .animation(reduced ? nil : .easeOut(duration: 0.23), value: span.upperBound)
            }
        }.clipShape(Capsule()).allowsHitTesting(false).accessibilityHidden(true)
    }
}

struct HistoryViewport: Decodable, Equatable {
    let source: String
    let start, end: Double
    let page, pages: Int
    let zoomed: Bool

    // A few seconds between real measurements can cover most of the
    // normalized 60-unit plot after zooming in.
    var allowedGap: Double {
        guard pages != 1, end > start else { return 6 }
        return min(60, max(6, 4 * 60 / (end - start)))
    }

    // Match SpeedGraph's four-point insets, including drags beyond an edge.
    func time(at x: CGFloat, width: CGFloat) -> Double {
        let fraction = 1 - Sample.age(at: x, width: width) / 60
        return min(end, start + (end - start) * fraction)
    }
}

// Keep hover and clicks with the chart. Only a deliberate horizontal swipe
// should turn a page, and its momentum must not turn a second one.
struct HistorySwipe: NSViewRepresentable {
    let turn: (Bool) -> Void

    final class Surface: NSView {
        var turn: ((Bool) -> Void)?
        private var distance: CGFloat = 0
        private var turned = false

        override func hitTest(_ point: NSPoint) -> NSView? {
            NSApp.currentEvent?.type == .scrollWheel ? super.hitTest(point) : nil
        }
        override func scrollWheel(with event: NSEvent) {
            if event.phase == .began || event.phase == .mayBegin || event.phase.isEmpty {
                distance = 0
                turned = false
            }
            guard abs(event.scrollingDeltaX) > abs(event.scrollingDeltaY) else {
                super.scrollWheel(with: event)
                return
            }
            guard !turned, event.momentumPhase.isEmpty else { return }
            distance += event.scrollingDeltaX
            if abs(distance) >= 28 || event.phase.isEmpty {
                turned = true
                turn?(distance > 0)
            }
        }
    }

    func makeNSView(context: Context) -> Surface { Surface() }
    func updateNSView(_ view: Surface, context: Context) { view.turn = turn }
}

struct HistoryNavigation: ViewModifier {
    let view: HistoryViewport
    let height: CGFloat
    let tint: Color
    let model: Model
    let send: ([String: Any]) -> Void
    @State private var selection: ClosedRange<CGFloat>?
    @State private var width: CGFloat = 0

    private var canZoom: Bool { view.pages == 0 && view.end - view.start > 0.001 }
    private func turn(older: Bool) {
        guard older ? view.page > 1 : view.page < view.pages else { return }
        send(["source": view.source, "action": older ? "older" : "newer"])
    }

    private func arrow(older: Bool) -> some View {
        let title = older ? model.tr("Предыдущая минута", "Previous minute") : model.tr("Следующая минута", "Next minute")
        let enabled = older ? view.page > 1 : view.page < view.pages
        return Button { turn(older: older) } label: {
            Image(systemName: older ? "chevron.left" : "chevron.right")
                .font(.system(size: 11, weight: .medium))
                .frame(width: 28, height: 23).contentShape(Capsule())
        }.buttonStyle(Press()).disabled(!enabled).opacity(enabled ? 1 : 0.35)
            .keyboardShortcut(older ? .leftArrow : .rightArrow, modifiers: [])
            .accessibilityLabel(title).help(title)
    }

    // A nonactivating menu panel must accept the start of the drag even
    // when another app has focus. Leave hover and scrolling to the chart.
    private struct Brush: NSViewRepresentable {
        let change: (ClosedRange<CGFloat>?, CGFloat, Bool) -> Void

        final class Surface: NSView {
            var brush: Brush?
            private var start: CGFloat?
            override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
            override func hitTest(_ point: NSPoint) -> NSView? {
                switch NSApp.currentEvent?.type {
                case .mouseMoved, .mouseEntered, .mouseExited, .cursorUpdate, .scrollWheel: return nil
                default: return super.hitTest(point)
                }
            }
            private func x(_ event: NSEvent) -> CGFloat {
                max(4, min(bounds.width - 4, convert(event.locationInWindow, from: nil).x))
            }
            private func track(_ event: NSEvent, finished: Bool) {
                guard let start else { return }
                let end = x(event)
                let area = abs(start - end) >= (finished ? 2 : 0) ? min(start, end)...max(start, end) : nil
                brush?.change(area, bounds.width, finished)
            }
            override func mouseDown(with event: NSEvent) { start = x(event) }
            override func mouseDragged(with event: NSEvent) { track(event, finished: false) }
            override func mouseUp(with event: NSEvent) {
                track(event, finished: true)
                start = nil
            }
        }
        func makeNSView(context: Context) -> Surface { Surface() }
        func updateNSView(_ view: Surface, context: Context) { view.brush = self }
    }

    private func brush(_ area: ClosedRange<CGFloat>?, width: CGFloat, finished: Bool) {
        self.width = width
        selection = finished ? nil : area
        guard finished, let area else { return }
        let start = view.time(at: area.lowerBound, width: width)
        let end = view.time(at: area.upperBound, width: width)
        guard end - start >= 0.001, start > view.start || end < view.end else { return }
        send(["source": view.source, "action": "zoom", "start": start, "end": end])
    }

    private var interval: String {
        let start = selection.map { view.time(at: $0.lowerBound, width: width) } ?? view.start
        let end = selection.map { view.time(at: $0.upperBound, width: width) } ?? view.end
        let a = Date(timeIntervalSince1970: start), b = Date(timeIntervalSince1970: end)
        var format = Date.FormatStyle().hour(.twoDigits(amPM: .omitted)).minute().second()
        if end - start < 10 { format = format.secondFraction(.fractional(3)) }
        if !Calendar.current.isDate(a, inSameDayAs: b) { format = format.day(.twoDigits).month(.twoDigits) }
        return a.formatted(format) + " – " + b.formatted(format)
    }

    func body(content: Content) -> some View {
        VStack(spacing: 4) {
            content
                .overlay(alignment: .bottomLeading) {
                    if canZoom {
                        Brush(change: brush).frame(height: height).id(view.source)
                            .onDisappear { selection = nil }
                    } else if view.pages > 1 {
                        HistorySwipe(turn: turn).frame(height: height)
                    }
                    if let area = selection {
                        Rectangle().fill(tint.opacity(0.16))
                            .overlay(Rectangle().strokeBorder(tint.opacity(0.68), lineWidth: 1))
                            .frame(width: area.upperBound - area.lowerBound, height: height)
                            .offset(x: area.lowerBound)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .transaction { $0.animation = nil }
                            .allowsHitTesting(false)
                    }
                }
            HStack(spacing: 5) {
                if view.pages > 1 {
                    arrow(older: true)
                    Spacer(minLength: 0)
                    Text(interval)
                    Text("\(view.page) / \(view.pages)").foregroundStyle(.secondary)
                    Spacer(minLength: 0)
                    arrow(older: false)
                } else if view.zoomed {
                    Text(interval)
                    Spacer(minLength: 0)
                    Button {
                        send(["source": view.source, "action": "reset"])
                    } label: {
                        Label(model.tr("Сбросить", "Reset zoom"), systemImage: "arrow.counterclockwise")
                            .foregroundStyle(tint).frame(height: 23).contentShape(Rectangle())
                    }.buttonStyle(Press())
                } else if canZoom && selection == nil {
                    Label(model.tr("Выделите участок для увеличения", "Drag across the chart to zoom in"),
                          systemImage: "plus.magnifyingglass").foregroundStyle(.secondary)
                } else {
                    Text(interval)
                }
            }.font(.system(size: 11.5)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.8)
                .frame(maxWidth: .infinity, minHeight: 23)
        }
    }
}

private extension FormBody {
    func detailPeriod(_ f: Field) -> some View {
        let ranges = WorkspaceControls.periods(for: page.field("detail-graph")?.span)
        let all = WorkspaceControls.periods
        let period = f.index.flatMap { all.indices.contains($0) ? all[$0] : nil } ?? 0
        return FlowSegments(labels: ranges.map(periodLabel), selected: ranges.firstIndex(of: period) ?? ranges.count - 1) { i in
            if let index = all.firstIndex(of: ranges[i]), f.index != index {
                hub.send("choose", id: f.id, value: index, from: page)
            }
        }
    }

    @ViewBuilder func details(_ f: Field) -> some View {
        let info = page.field("detail-status")?.facts ?? [:]
        switch f.key {
        case "detail-status" where !info.isEmpty:
            HStack(spacing: 8) {
                Text(info["state"] ?? "").foregroundStyle(tint)
                Spacer(minLength: 1)
                let prefix = (info["percent"] ?? "").hasPrefix("≈") ? "≈ " : ""
                RollingRate(value: prefix + Item.percent(f.progress, en: model.data.en), fraction: f.progress)
            }
            if let fraction = f.progress {
                TransferBar(fraction: fraction, tint: tint, running: page.page != "history" && TransferBar.isLive(info["transferState"]),
                            task: info["transferID"])
            }
            Text(info["amount"] ?? "").font(.system(size: 12)).foregroundStyle(secondaryInk)
            if page.page != "history" {
                Divider().padding(.vertical, 2)
                HStack(spacing: 6) {
                    metric(tr("Средняя", "Average"), info["average"] ?? "—", .leading)
                    metric(tr("Пик", "Peak"), info["peak"] ?? "—", .center)
                    metric(tr("Прошло", "Elapsed"), info["elapsed"] ?? "—", .trailing)
                }.monospacedDigit().lineLimit(1).minimumScaleFactor(0.82)
                if let eta = info["eta"], eta != "—" {
                    HStack {
                        Text(tr("Осталось", "Time left")).foregroundStyle(secondaryInk)
                        Spacer()
                        Text(eta).monospacedDigit()
                    }.font(.system(size: 12))
                }
            }
            if let error = info["error"], !error.isEmpty {
                Text(error).foregroundStyle(.orange).font(.system(size: 12)).textSelection(.enabled)
            }
        case "detail-period":
            detailPeriod(f)
        case "detail-events":
            HStack {
                metric(tr("Попыток", "Attempts"), info["attempts"] ?? "—", .leading)
                metric(tr("Замеров скорости", "Speed readings"), info["measurements"] ?? "—", .trailing)
            }
            let events = f.rows ?? []
            ForEach(events.indices, id: \.self) { index in
                let event = events[index]
                HStack(spacing: 8) {
                    Text(event.first ?? "").monospacedDigit().foregroundStyle(secondaryInk)
                    Spacer(minLength: 0)
                    Text(event.last ?? "").multilineTextAlignment(.trailing)
                }.font(.system(size: 11.5))
            }
        case "detail-graph":
            let speed = page.field("detail-current-speed")?.label ?? ""
            let height: CGFloat = 108
            let chart = plot(f, title: speed.hasSuffix("—") ? tr("Скорость", "Speed") : speed, height: height)
            if let viewport = f.viewport {
                chart.modifier(HistoryNavigation(view: viewport, height: height, tint: tint, model: model) {
                    hub.send("history-graph", id: f.id, value: $0, from: page)
                })
            } else {
                chart
            }
            if let period = page.field("detail-period") { detailPeriod(period) }
            HStack {
                Text(tr("Время работы", "Active time")).foregroundStyle(secondaryInk)
                Spacer()
                Text(info["elapsed"] ?? "—").monospacedDigit()
            }.font(.system(size: 12))
        case "detail-file":
            Divider().padding(.vertical, 3)
            Button {
                withAnimation(unfold) { showFile.toggle() }
            } label: {
                HStack(spacing: 8) {
                    Image(systemName: "chevron.right").font(.system(size: 10, weight: .medium))
                        .rotationEffect(.degrees(showFile ? 90 : 0))
                        .frame(width: 19, height: 19).background(.primary.opacity(0.06), in: Circle())
                    Text(tr("Файл и место сохранения", "File and destination"))
                    Spacer()
                }.frame(minHeight: 25).contentShape(Capsule())
            }.buttonStyle(Press()).foregroundStyle(showFile ? tint : ink)
            FlowFold(value: showFile ? f.label : nil) { text in
                Text(text).font(.system(size: 12)).foregroundStyle(secondaryInk).textSelection(.enabled)
            }
        default: AnyView(control(f))
        }
    }
}

private struct ViewingPill: View {
    let movie: Playing
    let tint: Color
    let open: () -> Void
    @State private var start = Date()
    @Environment(\.accessibilityReduceMotion) private var reduced

    var body: some View {
        Button(action: open) {
            HStack(spacing: 6) {
                Image(systemName: movie.paused ? "pause.fill" : "play.fill")
                    .font(.system(size: 10)).frame(width: 10).id(movie.paused).transition(.opacity)
                movingTitle
                if let time = movie.values["position"] {
                    RollingRate(value: time).monospacedDigit().font(.system(size: 11))
                        .lineLimit(1).fixedSize().opacity(0.9)
                }
            }.foregroundStyle(tint).padding(.horizontal, 9).frame(height: 26)
                .background(tint.opacity(0.14), in: Capsule()).contentShape(Capsule())
        }.buttonStyle(Press()).help(movie.title)
            .accessibilityLabel(movie.title).accessibilityValue(movie.time ?? "")
            .animation(reduced ? nil : .easeInOut(duration: 0.18), value: movie.paused)
    }

    private var movingTitle: some View {
        let title = Text(movie.title).lineLimit(1).font(.system(size: 12, weight: .medium))
        let w = ceil((movie.title as NSString).size(withAttributes:
            [.font: NSFont.systemFont(ofSize: 12, weight: .medium)]).width)
        return GeometryReader { area in
            // At long play times with an update pending only the icon and time
            // fit. Avoid drawing a sliver of a title or running a hidden ticker.
            if area.size.width < 26 {
                Color.clear
            } else if reduced || w <= area.size.width {
                title.frame(width: area.size.width, alignment: .leading)
            } else {
                TimelineView(.animation(minimumInterval: 1/60)) { clock in
                    let cycle = (w + 20) / 24
                    let t = clock.date.timeIntervalSince(start).truncatingRemainder(dividingBy: cycle + 1.5)
                    HStack(spacing: 20) { title.frame(width: w); title.frame(width: w) }
                        .fixedSize().offset(x: area.size.width * 0.1 - max(0, t - 1.5) * 24)
                }.frame(width: area.size.width, alignment: .leading)
                    .mask(LinearGradient(stops: [.init(color: .clear, location: 0),
                                                .init(color: .black, location: 0.10),
                                                .init(color: .black, location: 0.90),
                                                .init(color: .clear, location: 1)], startPoint: .leading, endPoint: .trailing))
            }
        }.frame(height: 16)
    }
}

private struct CacheSummary: View {
    @ObservedObject var hub: Workspace
    let page: WorkspacePage
    let info: [String: String]
    let tint: Color
    let en: Bool
    @Environment(\.accessibilityReduceMotion) private var reduced
    @Environment(\.colorScheme) private var scheme

    private let keys = ["strips", "browser", "offline", "protected"]
    private var motion: Animation? { reduced ? nil : .easeInOut(duration: 0.23) }
    private var busy: Bool { !(info["phase"] ?? "").isEmpty }
    private func color(_ key: String) -> Color {
        switch key {
        case "strips": return tint
        case "browser": return MenuTheme.swatch(scheme == .dark ? "#E9AE79" : "#AF5D21")
        case "offline": return MenuTheme.swatch(scheme == .dark ? "#86B9EB" : "#2765A5")
        default: return MenuTheme.swatch(scheme == .dark ? "#94969F" : "#777A84")
        }
    }

    private var chart: some View {
        let values = keys.map { max(0, Double(info[$0] ?? "") ?? 0) }
        let total = max(1, values.reduce(0, +))
        return ZStack {
            Circle().stroke(.primary.opacity(0.08), lineWidth: 10)
            ForEach(keys.indices, id: \.self) { i in
                let start = values.prefix(i).reduce(0, +) / total
                let fraction = values[i] / total
                let gap = min(fraction * 0.10, 0.003)
                Circle().trim(from: start + gap, to: start + fraction - gap)
                    .stroke(color(keys[i]), lineWidth: 10)
                    .rotationEffect(.degrees(-90))
            }
            VStack(spacing: 2) {
                Text(en ? "Total" : "Всего").font(.system(size: 11)).foregroundStyle(.secondary)
                RollingRate(value: info["total"] ?? "—").font(.system(size: 14, weight: .medium))
                    .minimumScaleFactor(0.75).frame(width: 76)
            }
        }.frame(width: 94, height: 94).padding(6)
            .animation(motion, value: values)
            .accessibilityElement(children: .combine)
    }

    private var overview: some View {
        HStack(spacing: 18) {
            chart
            VStack(alignment: .leading, spacing: 4) {
                HStack {
                    Text(en ? "Available to clear" : "Можно очистить").font(.system(size: 12))
                    Spacer(minLength: 4)
                    if let refresh = page.field("cache-refresh") {
                        Button { hub.send("press", id: refresh.id, from: page) } label: {
                            if busy { ProgressView().controlSize(.small).frame(width: 26, height: 26) }
                            else { Image(systemName: "arrow.clockwise").frame(width: 26, height: 26) }
                        }.buttonStyle(Press()).glass().disabled(refresh.disabled)
                            .help(refresh.label).accessibilityLabel(refresh.label)
                    }
                }
                RollingRate(value: info["available"] ?? "—").font(.system(size: 21, weight: .medium))
                    .minimumScaleFactor(0.8)
                if let all = page.field("cache-all") {
                    Button { hub.send("press", id: all.id, from: page) } label: {
                        Text(all.label).font(.system(size: 12, weight: .medium))
                            .foregroundStyle(tint).frame(minHeight: 26).contentShape(Rectangle())
                    }.buttonStyle(Press()).disabled(all.disabled).opacity(all.disabled ? 0.45 : 1)
                }
            }
        }
    }

    private func legend(_ key: String, _ row: Field) -> some View {
        let locked = key == "protected"
        let selected = hub.checked(row)
        return HStack(alignment: .top, spacing: 9) {
            Circle().fill(color(key)).frame(width: 9, height: 9).padding(.top, 4)
            VStack(alignment: .leading, spacing: 3) {
                HStack(spacing: 4) {
                    Text(row.facts?["title"] ?? "").lineLimit(1).minimumScaleFactor(0.85)
                    Spacer(minLength: 3)
                    RollingRate(value: row.facts?["size"] ?? "—").layoutPriority(1)
                }.font(.system(size: 13, weight: .medium))
                Text(row.facts?["hint"] ?? "").font(.system(size: 11.5)).foregroundStyle(.secondary)
                    .multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
            }
            Image(systemName: locked ? "lock" : selected ? "checkmark.circle.fill" : "circle")
                .font(.system(size: locked ? 13 : 16))
                .foregroundStyle(selected ? tint : MenuTheme.swatch(scheme == .dark ? "#A8ABB4" : "#646670"))
                .frame(width: 20, height: 18).accessibilityHidden(true)
                .animation(motion, value: selected)
        }.contentShape(Rectangle())
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 13) {
            overview
            Divider()
            ForEach(keys, id: \.self) { key in
                if let row = page.field("cache-" + key) {
                    if key == "protected" {
                        legend(key, row).accessibilityElement(children: .combine)
                    } else {
                        Button { hub.send("check", id: row.id, value: !hub.checked(row), from: page) } label: {
                            legend(key, row)
                        }.buttonStyle(Press()).disabled(row.disabled)
                            .opacity(row.disabled && !busy ? 0.55 : 1)
                            .accessibilityAddTraits(hub.checked(row) ? .isSelected : [])
                    }
                }
            }
            if let note = page.field("cache-notice") {
                Text(note.label).font(.system(size: 12)).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let clear = page.field("cache-clear") {
                Button { hub.send("press", id: clear.id, from: page) } label: {
                    RollingRate(value: clear.label).font(.system(size: 13, weight: .medium))
                        .foregroundStyle(tint).frame(maxWidth: .infinity).frame(height: 34)
                        .background(tint.opacity(0.13), in: Capsule()).contentShape(Capsule())
                }.buttonStyle(Press()).disabled(clear.disabled).opacity(clear.disabled && !busy ? 0.45 : 1)
            }
        }
    }
}

struct YouTubeShortcut: View {
    @ObservedObject var model: Model
    @ObservedObject var hub: Workspace

    var body: some View {
        Button { hub.show("youtube") } label: {
            Text(verbatim: "YouTube")
                .font(.system(size: 12))
                .foregroundStyle(.primary.opacity(0.8))
                .padding(.horizontal, 12)
                .frame(height: WorkspaceControls.height - 6)
                .background(WorkspaceControls.fill, in: Capsule())
                .contentShape(Capsule()).fixedSize()
        }.buttonStyle(Press())
            .help(model.tr("Смотреть YouTube в IINA", "Watch YouTube in IINA"))
    }
}

struct HeaderActions: View {
    @ObservedObject var model: Model
    @ObservedObject var hub: Workspace
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced

    var body: some View {
        HStack(spacing: 8) {
            if let movie = hub.playing {
                ViewingPill(movie: movie, tint: tint) { hub.returnToMovie(movie.id) }
                    .frame(maxWidth: .infinity).id(movie.id).transition(.opacity)
            }
            if let tag = model.data.release, !tag.isEmpty {
                button("arrow.down.circle", model.tr("Установить и перезапустить Flow ", "Install and relaunch Flow ") + tag, true) {
                    hub.show("settings", section: "release")
                }.transition(.scale.combined(with: .opacity))
            } else if model.data.releaseUnknown == true {
                button("arrow.clockwise", model.tr("Версия не проверена. Открыть обновления", "Version not verified. Open Updates"), false) {
                    hub.show("settings", section: "updates")
                }.foregroundStyle(.secondary)
            }
            button("clock", model.tr("История", "History"), hub.route == "history") {
                if hub.route == "history" { hub.goBack() } else { hub.show("history") }
            }
            button("gearshape", model.tr("Настройки", "Settings"), hub.route == "settings") {
                withAnimation(reduced ? nil : .easeInOut(duration: 0.18)) { model.settings = true }
            }
            button("questionmark.circle", model.tr("Помощь", "Help"), hub.route == "help") {
                hub.show("help")
            }
        }.animation(reduced ? nil : .easeInOut(duration: 0.2), value: model.data.release)
            .animation(reduced ? nil : .easeInOut(duration: 0.18), value: hub.playing?.id)
    }

    func button(_ icon: String, _ title: String, _ selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: icon).font(.system(size: 15)).foregroundStyle(selected ? tint : Color(nsColor: .labelColor))
                .frame(width: 25, height: 26).contentShape(Circle())
        }.buttonStyle(Press()).help(title).accessibilityLabel(title)
    }
}

struct ActivityLine: View {
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced
    var body: some View {
        TimelineView(.animation(paused: reduced)) { clock in
            GeometryReader { geo in
                let phase = reduced ? 0.5 : 0.5 - 0.5 * cos(clock.date.timeIntervalSinceReferenceDate * 4.4)
                Capsule().fill(tint.opacity(0.17))
                Capsule().fill(LinearGradient(colors: [tint.opacity(0.52), tint, tint.opacity(0.52)],
                                              startPoint: .leading, endPoint: .trailing))
                    .frame(width: geo.size.width * 0.38).offset(x: geo.size.width * 0.62 * phase)
            }
        }.frame(height: 5).accessibilityHidden(true)
    }
}

struct PackageRows: View {
    @Environment(\.progressHeight) private var height
    let rows: [[String]]
    let tint, ink: Color
    let fraction: Double?
    @Environment(\.accessibilityReduceMotion) private var reduced

    static let row: CGFloat = 21, gap: CGFloat = 7, extra: CGFloat = 15
    static func reservedHeight(_ count: Int) -> CGFloat {
        // One progress slot travels through the list without resizing the window.
        CGFloat(count) * (row + gap) + extra
    }

    var body: some View {
        VStack(spacing: Self.gap) {
            ForEach(rows.indices, id: \.self) { i in
                if rows[i].count == 2 {
                    let state = rows[i][1]
                    let active = state == "active"
                    VStack(alignment: .leading, spacing: 0) {
                        HStack {
                            // Keep each symbol anchored to the moving label during the handoff.
                            ZStack {
                                Image(systemName: "circle").foregroundStyle(ink.opacity(0.42))
                                    .opacity(state == "pending" ? 1 : 0)
                                Image(systemName: "arrow.down.circle.fill").opacity(active ? 1 : 0)
                                Image(systemName: "checkmark.circle.fill").opacity(state == "ok" ? 1 : 0)
                                Image(systemName: "exclamationmark.circle").foregroundStyle(.orange)
                                    .opacity(state == "failed" ? 1 : 0)
                            }.foregroundStyle(tint)
                            Text(rows[i][0]).foregroundStyle(state == "pending" ? ink.opacity(0.68) : ink)
                            Spacer()
                        }.frame(height: Self.row)
                        Group {
                            if active, height != 5, !reduced, #available(macOS 14.0, *) {
                                TransferBar(fraction: fraction, tint: tint, task: rows[i][0])
                            } else {
                                ZStack {
                                    let filled = active ? min(1, max(0, fraction ?? 0)) : (state == "ok" ? 1.0 : 0.0)
                                    GeometryReader { box in
                                        Capsule().fill(tint.opacity(0.17))
                                        Capsule().fill(tint).frame(width: box.size.width * filled)
                                    }.animation(reduced ? nil : .easeInOut(duration: 0.22), value: filled)
                                    if active && fraction == nil {
                                        ActivityLine(tint: tint).transition(.opacity)
                                    }
                                }
                                .animation(reduced ? nil : .easeInOut(duration: 0.2), value: active && fraction == nil)
                                .frame(height: 5)
                            }
                        }
                        .frame(height: active ? CGFloat(reduced ? 5 : height) + 3 : 0, alignment: .bottom)
                        .clipped().opacity(active ? 1 : 0)
                        .accessibilityHidden(true)
                    }
                }
            }
        }
        .animation(reduced ? nil : .easeInOut(duration: 0.24), value: rows)
    }
}

// A SwiftUI file drag may stage a second Flow.app under com.apple.SwiftUI.Drag-*.
// System Settings needs the installed URL, even if a stale copy has the same bundle ID.
@MainActor final class FlowAccessIcon: NSImageView, NSDraggingSource {
    var application: URL?

    static func reference(to application: URL) -> NSPasteboardItem {
        let item = NSPasteboardItem()
        item.setString(application.resolvingSymlinksInPath().absoluteString, forType: .fileURL)
        return item
    }

    override var mouseDownCanMoveWindow: Bool { false }
    override func mouseDown(with event: NSEvent) {}
    override func mouseDragged(with event: NSEvent) {
        guard let application, let image else { return }
        let item = NSDraggingItem(pasteboardWriter: Self.reference(to: application))
        item.setDraggingFrame(bounds, contents: image)
        beginDraggingSession(with: [item], event: event, source: self)
    }

    func draggingSession(_ session: NSDraggingSession,
                         sourceOperationMaskFor context: NSDraggingContext) -> NSDragOperation {
        [.copy, .link, .generic]
    }
}

private struct FlowAccessDrag: NSViewRepresentable {
    let application: URL

    func makeNSView(context: Context) -> FlowAccessIcon {
        let icon = FlowAccessIcon()
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.setAccessibilityLabel("Flow.app")
        return icon
    }

    func updateNSView(_ view: FlowAccessIcon, context: Context) {
        view.application = application
        view.image = NSWorkspace.shared.icon(forFile: application.path)
    }
}

@MainActor struct AccessGuide: View {
    let bundle: URL
    let en: Bool
    private static var window: NSPanel?

    static func present(_ url: URL, en: Bool, standalone: Bool = false) {
        if let window { window.orderFrontRegardless(); return }
        let panel = NSPanel(contentRect: .zero, styleMask: [.titled, .closable, .fullSizeContentView],
                            backing: .buffered, defer: false)
        panel.title = "Flow"
        panel.titleVisibility = .hidden
        panel.titlebarAppearsTransparent = true
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.isMovableByWindowBackground = true
        panel.level = .floating
        panel.collectionBehavior = [.moveToActiveSpace, .fullScreenAuxiliary]
        let host = NSHostingView(rootView: AccessGuide(bundle: url, en: en))
        panel.contentView = host
        panel.setContentSize(host.fittingSize)
        if let screen = NSScreen.main?.visibleFrame {
            panel.setFrameOrigin(NSPoint(x: screen.minX + 14, y: screen.midY - panel.frame.height / 2))
        } else { panel.center() }
        window = panel
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: panel,
                                               queue: .main) { _ in
            Task { @MainActor in
                window = nil
                if standalone { NSApp.terminate(nil) }
            }
        }
        panel.orderFrontRegardless()
    }

    var body: some View {
        VStack(spacing: 12) {
            Text(en ? "Sign in with Safari" : "Вход через Safari").font(.headline)
            if let version = Bundle(url: bundle)?.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String {
                Text("Flow " + version).font(.callout).foregroundStyle(.secondary)
            }
            HStack(spacing: 10) {
                FlowAccessDrag(application: bundle).frame(width: 72, height: 72)
                Image(systemName: "chevron.right.2").font(.title2).foregroundStyle(.secondary)
                Image(systemName: "lock.shield").font(.system(size: 39, weight: .light))
                    .foregroundStyle(.secondary).frame(width: 72)
            }
            Text(en ? "Drag only the Flow icon shown here into Full Disk Access, then enable Flow."
                    : "Перетащите именно этот значок в «Полный доступ к диску» и включите Flow.")
            Text(en ? "If an old Flow entry keeps switching off, remove that entry first."
                    : "Если старая запись Flow выключается, сначала уберите её из списка кнопкой «−».")
                .font(.callout)
            Text(en ? "This grants access beyond Safari. This step is optional."
                    : "Это даёт доступ и к другим данным Mac. Шаг необязательный.")
                .font(.callout).foregroundStyle(.secondary)
            Button(en ? "Show Flow in Finder" : "Показать Flow в Finder") {
                NSWorkspace.shared.activateFileViewerSelecting([bundle])
            }
        }.multilineTextAlignment(.center).fixedSize(horizontal: false, vertical: true)
            .frame(width: 232).padding(20).padding(.top, 10)
    }
}

private struct SkipTimeline: View {
    let info: [String: String]
    let rows: [[String]]
    let duration: Double
    let tint: Color
    @State private var hover: CGFloat?
    @Environment(\.accessibilityReduceMotion) private var reduced

    private func readout(_ fraction: CGFloat) -> String {
        let s = Double(fraction) * duration
        if let row = rows.first(where: { $0.count >= 7 && s >= (Double($0[0]) ?? duration) && s < (Double($0[1]) ?? 0) }) {
            return "\(row[2]) · \(row[3])  \(row[4])–\(row[5])"
        }
        let t = Int(s.rounded())
        return String(format: "%d:%02d:%02d", t / 3600, t / 60 % 60, t % 60)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            RollingRate(value: info["caption"] ?? "").font(.system(size: 13, weight: .medium))
            RollingRate(value: hover.map(readout) ?? info["lengths"] ?? "")
                .font(.system(size: 11.5)).foregroundStyle(.secondary).minimumScaleFactor(0.75)
            GeometryReader { box in
                let width = max(1, box.size.width)
                ZStack(alignment: .leading) {
                    Capsule().fill(tint.opacity(0.24)).frame(height: 7)
                    ForEach(rows.indices, id: \.self) { i in
                        let row = rows[i]
                        if row.count >= 7, let a = Double(row[0]), let b = Double(row[1]) {
                            Capsule().fill(row[6] == "on" ? Color.orange : Color.secondary.opacity(0.55))
                                .frame(width: max(2, width * (b-a)/duration), height: 7)
                                .offset(x: min(max(0, width-2), width*a/duration))
                        }
                    }
                    if let point = hover {
                        Capsule().fill(.primary).frame(width: 1.5, height: 16).offset(x: point * width)
                    }
                }.frame(height: 22).contentShape(Rectangle())
                .onContinuousHover { phase in
                    if case let .active(p) = phase { hover = min(1, max(0, p.x / width)) }
                    else { hover = nil }
                }
            }.frame(height: 22)
            Text("SponsorBlock · CC BY-NC-SA 4.0").font(.system(size: 10)).foregroundStyle(.secondary)
        }.animation(reduced ? nil : .easeInOut(duration: 0.18), value: rows)
    }
}
