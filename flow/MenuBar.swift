import AppKit
import SwiftUI

// The helper only receives presentation data through a private pipe.
struct Sample: Decodable {
    let age, value: Double
}

struct Item: Decodable, Identifiable {
    let id, title, stage, state, amount, rate, eta, action: String
    let fraction: Double?
    let graph: [Sample]
    let peak: String
    var progress: String { fraction.map { "\(Int($0 * 100 + 1e-8))%" } ?? "…" }
}

struct Snapshot: Decodable {
    var en = false
    var items: [Item] = []
    var count = 0
    var problem = false
}

struct Preferences: Codable {
    static let indicators = ["percent", "speed", "time", "direction"]
    static let sections = ["progress", "chart", "details", "upcoming", "controls"]
    var indicators = Self.indicators
    var sections = Self.sections
    var hidden: Set<String> = ["speed", "time", "direction"]

    var valid: Bool {
        indicators.sorted() == Self.indicators.sorted() &&
        sections.sorted() == Self.sections.sorted() &&
        indicators.contains(where: { !hidden.contains($0) })
    }
}

@MainActor final class Model: ObservableObject {
    @Published var data = Snapshot()
    @Published var prefs = Preferences()
    @Published var settings = false
    @Published var selected: String?
    @Published var failure = false
    var onChange: () -> Void = {}
    let file: URL
    init(file: URL) {
        self.file = file
        if let raw = try? Data(contentsOf: file),
           let saved = try? JSONDecoder().decode(Preferences.self, from: raw), saved.valid {
            prefs = saved
        }
    }
    func tr(_ ru: String, _ en: String) -> String { data.en ? en : ru }
    var current: Item? {
        data.items.first { $0.id == selected } ?? data.items.first
    }
    func receive(_ value: Snapshot) {
        if let previous = current, let selected,
           value.items.first(where: { $0.id == selected })?.state != previous.state {
            self.selected = nil
        }
        data = value
        onChange()
    }
    func persist() {
        do {
            try JSONEncoder().encode(prefs).write(to: file, options: .atomic)
            failure = false
        } catch { failure = true }
        onChange()
    }
    func send(_ action: String, item: Item? = nil) {
        let request = ["action": action, "id": item?.id ?? "", "state": item?.state ?? ""]
        if var bytes = try? JSONEncoder().encode(request) {
            bytes.append(10)
            try? FileHandle.standardOutput.write(contentsOf: bytes)
        }
    }
    func label(_ key: String) -> String {
        switch key {
        case "percent": return tr("Процент", "Percent")
        case "speed": return tr("Скорость", "Speed")
        case "time": return tr("Осталось", "Time left")
        case "direction": return tr("Направление", "Direction")
        case "progress": return tr("Прогресс", "Progress")
        case "chart": return tr("График скорости", "Speed graph")
        case "details": return tr("Скорость и время", "Speed and time")
        case "upcoming": return tr("Другие файлы", "Other files")
        default: return tr("Управление", "Controls")
        }
    }
    func indicator(_ key: String, _ item: Item?) -> String {
        switch key {
        case "percent": return item?.progress ?? "74%"
        case "speed": return item?.rate ?? tr("12,4 МБ/с", "12.4 MB/s")
        case "time": return item?.eta ?? tr("18 мин", "18 min")
        default:
            switch item?.state {
            case "uploading": return "↑"
            case "paused": return "Ⅱ"
            case "error": return "!"
            case "verifying": return "✓"
            case "processing": return "↻"
            case "downloading", nil: return "↓"
            default: return "…"
            }
        }
    }
    func title(for item: Item?) -> String {
        prefs.indicators.filter { !prefs.hidden.contains($0) }
            .map { indicator($0, item) }.joined(separator: "  ")
    }
}

private struct Mark: Shape {
    func path(in rect: CGRect) -> Path {
        var p = Path()
        for x in [CGFloat(0), 0.41] {
            let w = rect.width
            p.move(to: CGPoint(x: x*w, y: rect.maxY))
            p.addLine(to: CGPoint(x: (x+0.33)*w, y: rect.minY))
            p.addLine(to: CGPoint(x: (x+0.59)*w, y: rect.minY))
            p.addLine(to: CGPoint(x: (x+0.26)*w, y: rect.maxY))
            p.closeSubpath()
        }
        return p
    }
}

private struct SpeedGraph: View {
    let samples: [Sample]
    let tint: Color
    var body: some View {
        Canvas { ctx, size in
            let top = max(1, samples.map(\.value).max() ?? 0)
            for fraction in [0.0,0.5,1.0] {
                let y = fraction * size.height
                var rule = Path()
                rule.move(to: CGPoint(x: 0, y: y))
                rule.addLine(to: CGPoint(x: size.width, y: y))
                ctx.stroke(rule, with: .color(.secondary.opacity(0.23)), style: .init(lineWidth: 0.7, dash: [3,4]))
            }
            var line = Path()
            var first: CGPoint?
            var last: CGPoint?
            func finish() {
                guard let start = first, let end = last else { return }
                var fill = line
                fill.addLine(to: CGPoint(x: end.x, y: size.height))
                fill.addLine(to: CGPoint(x: start.x, y: size.height))
                fill.closeSubpath()
                ctx.fill(fill, with: .linearGradient(Gradient(colors: [tint.opacity(0.3), tint.opacity(0.01)]),
                    startPoint: .zero, endPoint: CGPoint(x: 0, y: size.height)))
                ctx.stroke(line, with: .color(tint), style: .init(lineWidth: 1.9, lineCap: .round, lineJoin: .round))
            }
            var prev: Double?
            for sample in samples {
                let xy = CGPoint(x: 3+(1-sample.age/60)*(size.width-6), y: 3+(1-sample.value/top)*(size.height-6))
                if let before = prev, before-sample.age > 6 {
                    finish()
                    first = nil
                    last = nil
                    line = Path()
                }
                if let from = last {
                    let mid = (from.x+xy.x)/2
                    line.addCurve(to: xy, control1: CGPoint(x: mid, y: from.y), control2: CGPoint(x: mid, y: xy.y))
                } else {
                    first = xy
                    line.move(to: xy)
                }
                last = xy
                prev = sample.age
            }
            finish()
            if let last {
                ctx.fill(Path(ellipseIn: CGRect(x: last.x-3, y: last.y-3, width: 6, height: 6)), with: .color(tint))
            }
        }
        .frame(height: 68)
    }
}

private extension View {
    @ViewBuilder func glass() -> some View {
        #if compiler(>=6.2)
        if #available(macOS 26, *) {
            self.background(Color.primary.opacity(0.08), in: Capsule())
                .glassEffect(.regular.interactive(), in: .capsule)
        } else {
            self.background(.thinMaterial, in: Capsule())
        }
        #else
        self.background(.thinMaterial, in: Capsule())
        #endif
    }
}

private struct Editor: View {
    @ObservedObject var model: Model
    var body: some View {
        VStack(alignment: .leading, spacing: 11) {
            Text(model.tr("Строка меню", "Menu bar")).font(.headline)
            HStack {
                Text(model.tr("При загрузке", "During transfer")).foregroundStyle(.secondary)
                Spacer()
                Text(model.title(for: nil)).monospacedDigit().fontWeight(.medium)
            }.font(.callout)
            rows($model.prefs.indicators, top: true)
            Text(model.tr("В окне Flow", "In the popover")).font(.headline)
            rows($model.prefs.sections, top: false)
            Text(model.tr("Перетащите строки или используйте стрелки.", "Drag rows or use the arrows."))
                .foregroundStyle(.secondary).font(.caption)
            if model.failure { Text(model.tr("Не удалось сохранить", "Could not save")).foregroundStyle(.red) }
            HStack {
                Button(model.tr("Сбросить", "Reset")) {
                    model.prefs = Preferences()
                    model.persist()
                }
                Spacer()
                Button(model.tr("Готово", "Done")) { model.settings = false }
                    .buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
            }
        }
    }
    func rows(_ order: Binding<[String]>, top: Bool) -> some View {
        List {
            ForEach(order.wrappedValue, id: \.self) { key in
                HStack(spacing: 9) {
                    Image(systemName: "line.3.horizontal").foregroundStyle(.secondary)
                    let visible = !model.prefs.hidden.contains(key)
                    Toggle(isOn: Binding(get: { !model.prefs.hidden.contains(key) }, set: { on in
                        if on { model.prefs.hidden.remove(key) } else { model.prefs.hidden.insert(key) }
                        model.persist()
                    })) { Text(model.label(key)).foregroundStyle(.primary) }.toggleStyle(.checkbox)
                    .disabled(top && visible && order.wrappedValue.filter { !model.prefs.hidden.contains($0) }.count == 1)
                    Spacer()
                    arrow(key, order, -1)
                    arrow(key, order, 1)
                }.frame(height: 22)
            }.onMove { offsets, target in
                order.wrappedValue.move(fromOffsets: offsets, toOffset: target)
                model.persist()
            }
        }.listStyle(.plain).scrollContentBackground(.hidden)
        .environment(\.defaultMinListRowHeight, 22)
        .frame(height: CGFloat(order.wrappedValue.count * 29 + 2))
    }
    func arrow(_ key: String, _ order: Binding<[String]>, _ step: Int) -> some View {
        let i = order.wrappedValue.firstIndex(of: key) ?? 0
        let direction = step < 0 ? model.tr("Выше", "Up") : model.tr("Ниже", "Down")
        return Button {
            guard let index = order.wrappedValue.firstIndex(of: key), order.wrappedValue.indices.contains(index+step) else { return }
            order.wrappedValue.swapAt(index, index+step)
            model.persist()
        } label: {
            Image(systemName: step < 0 ? "chevron.up" : "chevron.down")
                .font(.caption.bold()).frame(width: 20, height: 20).contentShape(Rectangle())
        }.buttonStyle(.borderless).accessibilityLabel(direction + " " + model.label(key))
            .disabled(!order.wrappedValue.indices.contains(i+step))
    }
}

private struct Dashboard: View {
    @ObservedObject var model: Model
    @Environment(\.colorScheme) private var scheme
    var tint: Color {
        scheme == .dark ? Color(red: 0.75, green: 0.89, blue: 0.6) : Color(red: 0.23, green: 0.45, blue: 0.2)
    }
    var ink: Color { scheme == .dark ? .white : .black }
    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            HStack(spacing: 8) {
                Mark().fill(tint).frame(width: 25, height: 10)
                Text("Flow").font(.system(size: 16, weight: .semibold, design: .rounded))
                if model.settings {
                    Text(model.tr("Настройки", "Settings")).foregroundStyle(.secondary)
                } else if model.data.count > 0 {
                    Text(model.tr("В очереди", "In queue") + " · \(model.data.count)").foregroundStyle(.secondary)
                }
                Spacer()
                Button { model.settings.toggle() } label: {
                    Image(systemName: model.settings ? "chevron.backward" : "gearshape")
                        .frame(width: 28, height: 28).contentShape(Circle())
                }.buttonStyle(.plain).glass().help(model.settings ? model.tr("Назад", "Back") : model.tr("Настройки", "Settings"))
            }
            if model.settings {
                Editor(model: model)
            } else {
                if model.data.problem || model.failure {
                    Text(model.tr("Проверьте состояние очереди в Flow.", "Check the queue in Flow.")).foregroundStyle(.orange)
                }
                if let job = model.current {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(job.stage).font(.callout.weight(.medium)).foregroundStyle(tint)
                        Text(job.title).font(.system(size: 17, weight: .semibold)).lineLimit(2)
                            .truncationMode(.middle).textSelection(.enabled)
                    }.frame(maxWidth: .infinity, alignment: .leading)
                    ForEach(model.prefs.sections, id: \.self) { key in
                        if !model.prefs.hidden.contains(key) { section(key, job) }
                    }
                } else if !model.data.problem {
                    VStack(alignment: .leading, spacing: 7) {
                        Text(model.tr("Очередь пуста", "The queue is empty")).font(.title3.weight(.semibold))
                        Text(model.tr("Добавьте файл или ссылку в Flow. Здесь появятся скорость и прогресс.", "Add a file or link in Flow to see progress and speed here."))
                            .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }.padding(.vertical, 7)
                }
                Divider()
                HStack(spacing: 12) {
                    Button { model.send("add") } label: {
                        Label(model.tr("Добавить", "Add"), systemImage: "plus").fontWeight(.medium).foregroundStyle(ink)
                            .padding(.horizontal, 14).padding(.vertical, 8).contentShape(Capsule())
                    }.buttonStyle(.plain).glass()
                    Spacer()
                    Button { model.send("queue") } label: {
                        Label(model.tr("Открыть очередь", "Open queue"), systemImage: "arrow.up.forward")
                    }.buttonStyle(.plain).foregroundStyle(tint)
                }
            }
        }.padding(18).frame(width: 364).fixedSize(horizontal: false, vertical: true)
            .background(LinearGradient(colors: [tint.opacity(0.08), .clear], startPoint: .topLeading, endPoint: .bottomTrailing))
            .tint(tint)
    }

    @ViewBuilder func section(_ key: String, _ job: Item) -> some View {
        switch key {
        case "progress":
            VStack(spacing: 7) {
                if let fraction = job.fraction {
                    GeometryReader { area in
                        ZStack(alignment: .leading) {
                            Capsule().fill(Color.secondary.opacity(0.18))
                            Capsule().fill(tint.gradient).frame(width: area.size.width * fraction)
                        }
                    }.frame(height: 6)
                }
                HStack {
                    Text(job.amount).foregroundStyle(.secondary)
                    Spacer()
                    Text(job.progress).fontWeight(.semibold)
                }.monospacedDigit()
            }
        case "details":
            HStack {
                metric(job.state == "uploading" ? model.tr("Отправка", "Upload") : model.label("speed"), job.rate)
                Spacer()
                metric(model.label("time"), job.eta)
            }
        case "chart":
            if !job.graph.isEmpty {
                VStack(spacing: 7) {
                    SpeedGraph(samples: job.graph, tint: tint)
                    HStack {
                        Text(model.tr("60 с", "60 s"))
                        Spacer()
                        Text(model.tr("Пик", "Peak") + "  " + job.peak).monospacedDigit()
                    }.font(.caption).foregroundStyle(.secondary)
                }
            }
        case "upcoming":
            if model.data.items.count > 1 {
                VStack(alignment: .leading, spacing: 9) {
                    Text(model.label("upcoming")).font(.callout).foregroundStyle(.secondary)
                    ForEach(Array(model.data.items.filter { $0.id != job.id }.prefix(3))) { other in
                        Button { model.selected = other.id } label: {
                            HStack(spacing: 6) {
                                Text(other.title).lineLimit(1).truncationMode(.middle)
                                Spacer()
                                Text(other.stage).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                                Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.secondary)
                            }.contentShape(Rectangle())
                        }.buttonStyle(.plain)
                    }
                }
            }
        case "controls":
            if !job.action.isEmpty {
                Button { model.send(job.action, item: job) } label: {
                    Label(job.action == "pause" ? model.tr("Приостановить", "Pause") : model.tr("Продолжить", "Resume"),
                          systemImage: job.action == "pause" ? "pause.fill" : "play.fill")
                        .foregroundStyle(ink).frame(maxWidth: .infinity).padding(.vertical, 8).contentShape(Capsule())
                }.buttonStyle(.plain).glass()
            }
        default: EmptyView()
        }
    }
    func metric(_ label: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(label).font(.callout).foregroundStyle(.secondary)
            Text(value).font(.system(size: 16, weight: .medium, design: .rounded)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.78)
        }
    }
}

@MainActor final class Delegate: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    let model = Model(file: URL(fileURLWithPath: FileManager.default.currentDirectoryPath).appendingPathComponent("menu.json"))
    let popover = NSPopover()
    lazy var status = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    lazy var mark: NSImage = {
        let image = NSImage(size: NSSize(width: 22, height: 10), flipped: false) { _ in
            NSColor.black.setFill()
            for x in [0.0,9.0] {
                let p = NSBezierPath()
                p.move(to: NSPoint(x: x,y: 1))
                p.line(to: NSPoint(x: x+7,y: 9))
                p.line(to: NSPoint(x: x+13,y: 9))
                p.line(to: NSPoint(x: x+6,y: 1))
                p.close()
                p.fill()
            }
            return true
        }
        image.isTemplate = true
        return image
    }()

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        let hosting = NSHostingController(rootView: Dashboard(model: model))
        hosting.sizingOptions = [.preferredContentSize, .intrinsicContentSize]
        popover.contentViewController = hosting
        popover.behavior = .transient
        popover.delegate = self
        if let button = status.button {
            button.target = self
            button.action = #selector(tapped)
            button.sendAction(on: [.leftMouseUp,.rightMouseUp])
            button.font = .monospacedDigitSystemFont(ofSize: 13, weight: .medium)
        }
        model.onChange = { [weak self] in self?.update() }
        update()
        #if FLOW_SMOKE
        smoke(self)
        #else
        DispatchQueue.global(qos: .utility).async { [weak self] in
            while let line = readLine() {
                guard let value = try? JSONDecoder().decode(Snapshot.self, from: Data(line.utf8)) else { continue }
                DispatchQueue.main.async { [weak self] in self?.model.receive(value) }
            }
            DispatchQueue.main.async { NSApp.terminate(nil) }
        }
        #endif
    }

    func update() {
        guard let button = status.button else { return }
        let first = model.data.items.first
        let title = first.map { model.title(for: $0) } ?? ""
        if button.title != title { button.title = title }
        button.image = first == nil ? mark : nil
        button.toolTip = first.map { "Flow · " + $0.stage + " · " + $0.progress } ?? "Flow"
        button.setAccessibilityLabel(button.toolTip ?? "Flow")
    }
    @objc func tapped() {
        let event = NSApp.currentEvent
        let right = event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true
        show(settings: right)
    }
    func show(settings: Bool) {
        guard let button = status.button else { return }
        if popover.isShown {
            if settings { model.settings = true } else { popover.performClose(nil) }
            return
        }
        model.settings = settings
        model.selected = nil
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
        NSApp.activate(ignoringOtherApps: true)
    }
}

@main struct FlowMenu {
    @MainActor static func main() {
        #if FLOW_SMOKE
        // Do not read preferences or write screenshots inside a real profile.
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent("FlowTest-" + UUID().uuidString)
        try! FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
        precondition(FileManager.default.changeCurrentDirectoryPath(folder.path))
        print(folder.path)
        #endif
        let app = NSApplication.shared
        let delegate = Delegate()
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }
}
