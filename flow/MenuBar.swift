import AppKit
import SwiftUI

// The helper only receives presentation data through a private pipe.
struct Sample: Decodable {
    let age, value: Double
    let clock, rate: String

    static func age(at x: CGFloat, width: CGFloat) -> Double {
        60 * (1 - min(1, max(0, (x-4) / max(1, width-8))))
    }
    static func nearest(to age: Double?, in samples: [Sample]) -> Sample? {
        guard let age, let sample = samples.min(by: { abs($0.age-age) < abs($1.age-age) }),
              abs(sample.age-age) <= 3 else { return nil }
        return sample
    }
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
    @Published var chartAge: Double?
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

// Optical-size version of mark.svg. Keep the four gaps on whole pixels at 22 × 16.
private enum FlowMark {
    static let size = CGSize(width: 22, height: 16)
    static let spine = Path(roundedRect: CGRect(x: 10, y: 0, width: 2, height: 16), cornerRadius: 1)
    static let front = pair(x: 13, inset: 1, fold: 2.2)
    static let rear = pair(x: 18, inset: 2.75, fold: 1.15)

    private static func pair(x: CGFloat, inset: CGFloat, fold: CGFloat) -> Path {
        let y = inset + fold
        var leaf = Path()
        leaf.move(to: CGPoint(x: x, y: y + 0.9))
        leaf.addQuadCurve(to: CGPoint(x: x+0.7, y: y-0.7*fold/4), control: CGPoint(x: x, y: y))
        leaf.addLine(to: CGPoint(x: x+3, y: inset+fold/4))
        leaf.addQuadCurve(to: CGPoint(x: x+4, y: inset+1.2), control: CGPoint(x: x+4, y: inset))
        leaf.addLine(to: CGPoint(x: x+4, y: 16-inset-1.2))
        leaf.addQuadCurve(to: CGPoint(x: x+3, y: 16-inset-fold/4), control: CGPoint(x: x+4, y: 16-inset))
        leaf.addLine(to: CGPoint(x: x+0.7, y: 16-y+0.7*fold/4))
        leaf.addQuadCurve(to: CGPoint(x: x, y: 16-y-0.9), control: CGPoint(x: x, y: 16-y))
        leaf.closeSubpath()
        var pair = leaf
        pair.addPath(leaf, transform: CGAffineTransform(translationX: 22, y: 0).scaledBy(x: -1, y: 1))
        return pair
    }

    static func template() -> NSImage {
        let image = NSImage(size: size, flipped: false) { _ in
            guard let context = NSGraphicsContext.current?.cgContext else { return false }
            context.setFillColor(NSColor.black.cgColor)
            for layer in [rear, front, spine] {
                context.addPath(layer.cgPath)
                context.fillPath()
            }
            return true
        }
        image.isTemplate = true
        return image
    }
}

private struct Mark: View {
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        let dark = scheme == .dark
        Canvas { context, size in
            context.scaleBy(x: size.width / FlowMark.size.width, y: size.height / FlowMark.size.height)
            context.fill(FlowMark.rear, with: .color(dark
                ? Color(red: 0.56, green: 0.67, blue: 0.47) : Color(red: 0.46, green: 0.58, blue: 0.38)))
            context.fill(FlowMark.front, with: .color(dark
                ? Color(red: 0.73, green: 0.855, blue: 0.596) : Color(red: 0.28, green: 0.43, blue: 0.22)))
            context.fill(FlowMark.spine, with: .color(dark
                ? Color(red: 0.82, green: 0.91, blue: 0.70) : Color(red: 0.20, green: 0.34, blue: 0.18)))
        }
        .accessibilityHidden(true)
    }
}

private struct SpeedGraph: View {
    @ObservedObject var model: Model
    let job: Item
    let tint: Color
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        let samples = job.graph
        let selected = Sample.nearest(to: model.chartAge, in: samples)
        VStack(spacing: 5) {
            HStack(spacing: 4) {
                Text(selected?.clock ?? model.tr("За минуту", "Last minute"))
                    .foregroundStyle(selected == nil ? Color.secondary : Color.primary)
                Spacer()
                Text(selected?.rate ?? (model.tr("Пик", "Peak") + "  " + job.peak))
                    .foregroundStyle(selected == nil ? Color.secondary : tint)
            }.font(.system(size: 11.5)).monospacedDigit()
            GeometryReader { geo in
                Canvas { ctx, size in
                    let top = max(0.001, samples.map(\.value).max() ?? 0)
                    func position(_ s: Sample) -> CGPoint {
                        CGPoint(x: 4+(1-s.age/60)*(size.width-8), y: 5+(1-s.value/top)*(size.height-7))
                    }
                    for fraction in [0.5, 1.0] {
                        let y = (size.height-1) * fraction
                        var rule = Path()
                        rule.move(to: CGPoint(x: 0, y: y))
                        rule.addLine(to: CGPoint(x: size.width, y: y))
                        ctx.stroke(rule, with: .color(.secondary.opacity(0.18)), style: .init(lineWidth: 0.6, dash: [2,4]))
                    }
                    var line = Path()
                    var first: CGPoint?
                    var last: CGPoint?
                    let stroke = GraphicsContext.Shading.color(tint)
                    func finish() {
                        guard let start = first, let end = last else { return }
                        var fill = line
                        fill.addLine(to: CGPoint(x: end.x, y: size.height))
                        fill.addLine(to: CGPoint(x: start.x, y: size.height))
                        fill.closeSubpath()
                        ctx.fill(fill, with: .linearGradient(Gradient(stops: [
                            .init(color: tint.opacity(0.28), location: 0),
                            .init(color: tint.opacity(0.14), location: 0.42),
                            .init(color: tint.opacity(0.035), location: 0.82),
                            .init(color: tint.opacity(0), location: 1)]),
                            startPoint: .zero, endPoint: CGPoint(x: 0, y: size.height)))
                        // A narrow wash follows the curve, fading into the area below it.
                        ctx.drawLayer { layer in
                            layer.clip(to: fill)
                            layer.opacity = 0.13
                            layer.addFilter(.blur(radius: 4.5))
                            layer.stroke(line, with: stroke, lineWidth: 10)
                        }
                        ctx.stroke(line, with: stroke, style: .init(lineWidth: 1.65, lineCap: .round, lineJoin: .round))
                    }
                    var prev: Double?
                    for sample in samples {
                        let xy = position(sample)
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
                    if let selected {
                        let point = position(selected)
                        var marker = Path()
                        marker.move(to: CGPoint(x: point.x, y: 0))
                        marker.addLine(to: CGPoint(x: point.x, y: size.height))
                        ctx.stroke(marker, with: .color(.primary.opacity(0.5)), lineWidth: 0.8)
                        func dot(_ r: CGFloat) -> Path {
                            Path(ellipseIn: CGRect(x: point.x-r, y: point.y-r, width: r*2, height: r*2))
                        }
                        ctx.fill(dot(4), with: .color(scheme == .dark ? .white : .black))
                        ctx.fill(dot(2.5), with: .color(scheme == .dark ? Color(white: 0.18) : .white))
                    } else if let last {
                        ctx.fill(Path(ellipseIn: CGRect(x: last.x-2, y: last.y-2, width: 4, height: 4)), with: .color(tint))
                    }
                }
                .contentShape(Rectangle())
                .onContinuousHover { phase in
                    if case .active(let p) = phase {
                        model.chartAge = Sample.age(at: p.x, width: geo.size.width)
                    } else { model.chartAge = nil }
                }
                .onDisappear { model.chartAge = nil }
            }.frame(height: 60)
        }
    }
}

private struct MenuRow<Content: View>: View {
    let action: () -> Void
    @ViewBuilder let content: () -> Content
    @State private var hovered = false
    var body: some View {
        Button(action: action) {
            HStack(spacing: 7) { content() }
                .lineLimit(1).frame(maxWidth: .infinity, minHeight: 25, alignment: .leading)
                .padding(.horizontal, 7).contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .background(hovered ? Color.primary.opacity(0.105) : .clear, in: RoundedRectangle(cornerRadius: 6))
        .onHover { hovered = $0 }
        .padding(.horizontal, -7)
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
        VStack(alignment: .leading, spacing: 8) {
            Text(model.tr("Строка меню", "Menu bar")).font(.system(size: 12, weight: .medium))
            HStack {
                Text(model.tr("При загрузке", "During transfer")).foregroundStyle(.secondary)
                Spacer()
                Text(model.title(for: nil)).monospacedDigit().fontWeight(.medium)
            }.font(.callout)
            rows($model.prefs.indicators, top: true)
            Text(model.tr("В окне Flow", "In the popover")).font(.system(size: 12, weight: .medium))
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
                    let required = top && visible && order.wrappedValue.filter { !model.prefs.hidden.contains($0) }.count == 1
                    let choice = Binding(get: { !model.prefs.hidden.contains(key) }, set: { on in
                        guard !required else { return }
                        if on { model.prefs.hidden.remove(key) } else { model.prefs.hidden.insert(key) }
                        model.persist()
                    })
                    Toggle(model.label(key), isOn: choice).toggleStyle(.checkbox).labelsHidden().disabled(required)
                    Text(model.label(key)).onTapGesture { choice.wrappedValue.toggle() }
                        .help(required ? model.tr("Сначала включите другой показатель", "Enable another indicator first") : model.label(key))
                    Spacer()
                    arrow(key, order, -1)
                    arrow(key, order, 1)
                }.frame(height: 20)
            }.onMove { offsets, target in
                order.wrappedValue.move(fromOffsets: offsets, toOffset: target)
                model.persist()
            }
        }.listStyle(.plain).scrollContentBackground(.hidden)
        .font(.system(size: 12.5))
        .environment(\.defaultMinListRowHeight, 20)
        .frame(height: CGFloat(order.wrappedValue.count * 27 + 3))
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
        scheme == .dark ? Color(red: 0.76, green: 0.87, blue: 0.63) : Color(red: 0.18, green: 0.44, blue: 0.25)
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Mark().frame(width: 26, height: 19)
                Text("Flow").font(.system(size: 14, weight: .medium))
                Spacer()
                if model.settings {
                    Text(model.tr("Настройки", "Settings")).foregroundStyle(.secondary)
                } else if let job = model.current {
                    Text(job.stage).foregroundStyle(.secondary).lineLimit(1).font(.system(size: 12))
                }
                Button { model.settings.toggle() } label: {
                    Image(systemName: model.settings ? "chevron.backward" : "gearshape")
                        .font(.system(size: 13)).frame(width: 26, height: 26).contentShape(Circle())
                }.buttonStyle(.plain).glass()
                    .help(model.settings ? model.tr("Назад", "Back") : model.tr("Настройки", "Settings"))
            }
            if model.settings {
                Editor(model: model)
            } else {
                if model.data.problem || model.failure {
                    Text(model.tr("Проверьте состояние очереди в Flow.", "Check the queue in Flow.")).foregroundStyle(.orange)
                }
                if let job = model.current {
                    Text(job.title).font(.system(size: 14, weight: .regular)).lineLimit(2)
                        .truncationMode(.middle).help(job.title)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    ForEach(model.prefs.sections, id: \.self) { key in
                        if !model.prefs.hidden.contains(key) { section(key, job) }
                    }
                } else if !model.data.problem {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(model.tr("Очередь пуста", "The queue is empty")).font(.system(size: 14, weight: .medium))
                        Text(model.tr("Здесь появятся скорость и прогресс загрузки.", "Speed and progress will appear here."))
                            .font(.system(size: 12)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }.padding(.vertical, 5)
                }
                Divider()
                HStack(spacing: 10) {
                    Button { model.send("add") } label: {
                        Label(model.tr("Добавить", "Add"), systemImage: "plus")
                            .foregroundStyle(ink)
                            .padding(.horizontal, 13).frame(height: 29).contentShape(Capsule())
                    }.buttonStyle(.plain).glass()
                    Spacer()
                    Button { model.send("queue") } label: {
                        HStack(spacing: 6) {
                            Text(model.tr("Открыть очередь", "Open queue"))
                            Image(systemName: "arrow.up.forward").font(.system(size: 11))
                        }.frame(height: 29).contentShape(Rectangle())
                    }.buttonStyle(.plain).foregroundStyle(tint)
                }
            }
        }
        .font(.system(size: 13)).padding(.horizontal, 17).padding(.vertical, 15)
        .frame(width: 334).fixedSize(horizontal: false, vertical: true)
    }
    var ink: Color { scheme == .dark ? Color(white: 0.94) : Color(white: 0.09) }

    @ViewBuilder func section(_ key: String, _ job: Item) -> some View {
        switch key {
        case "progress":
            VStack(spacing: 7) {
                if let fraction = job.fraction {
                    GeometryReader { area in
                        ZStack(alignment: .leading) {
                            Capsule().fill(Color.secondary.opacity(0.20))
                            Capsule().fill(tint).frame(width: area.size.width * fraction)
                        }
                    }.frame(height: 5)
                }
                HStack {
                    Text(job.amount).foregroundStyle(.secondary)
                    Spacer()
                    Text(job.progress)
                }.monospacedDigit().font(.system(size: 12))
            }
        case "details":
            HStack(spacing: 4) {
                Image(systemName: job.state == "uploading" ? "arrow.up" : job.state == "processing" ? "gearshape" : "arrow.down")
                    .font(.system(size: 11)).foregroundStyle(.secondary)
                Text(job.rate)
                Spacer()
                Image(systemName: "clock").font(.system(size: 11)).foregroundStyle(.secondary)
                Text(job.eta).help(model.label("time"))
            }.monospacedDigit().lineLimit(1).minimumScaleFactor(0.86)
        case "chart":
            if !job.graph.isEmpty { SpeedGraph(model: model, job: job, tint: tint).id(job.id) }
        case "upcoming":
            if model.data.items.count > 1 {
                VStack(alignment: .leading, spacing: 0) {
                    Divider().padding(.bottom, 9)
                    Text(model.label("upcoming") + " · " + String(model.data.count - 1)).font(.system(size: 12)).foregroundStyle(.secondary).padding(.bottom, 3)
                    ForEach(Array(model.data.items.filter { $0.id != job.id }.prefix(3))) { other in
                        MenuRow { model.selected = other.id } content: {
                            Text(other.title).truncationMode(.middle)
                            Spacer()
                            Text(other.stage).font(.system(size: 11.5)).foregroundStyle(.secondary).layoutPriority(1)
                            Image(systemName: "chevron.right").font(.system(size: 10)).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        case "controls":
            if !job.action.isEmpty {
                Button { model.send(job.action, item: job) } label: {
                    HStack(spacing: 7) {
                        Image(systemName: job.action == "pause" ? "pause.fill" : "play.fill").font(.system(size: 11))
                        Text(job.action == "pause" ? model.tr("Приостановить", "Pause") : model.tr("Продолжить", "Resume"))
                    }.foregroundStyle(ink).frame(maxWidth: .infinity).frame(height: 31).contentShape(Capsule())
                }.buttonStyle(.plain).glass()
            }
        default: EmptyView()
        }
    }
}

@MainActor final class Delegate: NSObject, NSApplicationDelegate, NSPopoverDelegate {
    let model = Model(file: URL(fileURLWithPath: FileManager.default.currentDirectoryPath).appendingPathComponent("menu.json"))
    let popover = NSPopover()
    lazy var status = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    lazy var mark = FlowMark.template()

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
        model.chartAge = nil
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
