import AppKit
import Combine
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

private struct Press: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduced
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed && !reduced ? 0.966 : 1)
            .opacity(configuration.isPressed ? 0.66 : 1)
            .animation(reduced ? nil : .easeOut(duration: 0.13), value: configuration.isPressed)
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
        .buttonStyle(Press())
        .background(hovered ? Color.primary.opacity(0.105) : .clear, in: RoundedRectangle(cornerRadius: 6))
        .onHover { inside in withAnimation(.easeOut(duration: 0.12)) { hovered = inside } }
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

private struct Check: ToggleStyle {
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced
    func makeBody(configuration: Configuration) -> some View {
        Button { configuration.isOn.toggle() } label: {
            HStack(spacing: 9) {
                RoundedRectangle(cornerRadius: 4)
                    .fill(configuration.isOn ? tint : Color.secondary.opacity(0.1))
                    .overlay(RoundedRectangle(cornerRadius: 4).stroke(Color.primary.opacity(0.18)))
                    .overlay {
                        Image(systemName: "checkmark").font(.system(size: 9, weight: .bold))
                            .foregroundStyle(Color(nsColor: .windowBackgroundColor))
                            .opacity(configuration.isOn ? 1 : 0)
                            .scaleEffect(configuration.isOn || reduced ? 1 : 0.5)
                    }.frame(width: 14, height: 14)
                configuration.label
                Spacer()
            }.contentShape(Rectangle())
        }.buttonStyle(Press()).animation(reduced ? nil : .easeOut(duration: 0.16), value: configuration.isOn)
    }
}

// The row itself follows the mouse. Neighbours make room, then we persist a single move.
struct RowMove: Equatable {
    let from: Int, count: Int
    let dy: CGFloat
    static let height: CGFloat = 27
    var offset: CGFloat { min(max(dy, -CGFloat(from)*Self.height), CGFloat(count-1-from)*Self.height) }
    var to: Int { from + Int((offset/Self.height).rounded()) }
    func displacement(_ index: Int) -> CGFloat {
        if index == from { return offset }
        if index > from && index <= to { return -Self.height }
        if index < from && index >= to { return Self.height }
        return 0
    }
    func apply(_ values: inout [String]) {
        guard from != to, values.count == count else { return }
        let key = values.remove(at: from)
        values.insert(key, at: to)
    }
}

private struct Editor: View {
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced
    @GestureState private var dragging: (Bool, RowMove)?
    var motion: Animation? { reduced ? nil : .spring(response: 0.24, dampingFraction: 0.9) }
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
            HStack(spacing: 15) {
                Button(model.tr("Сбросить", "Reset")) {
                    model.prefs = Preferences()
                    model.persist()
                }
                Button(model.tr("Скрыть значок", "Hide icon")) { model.send("hide") }
                    .foregroundStyle(.secondary)
                    .help(model.tr("Вернуть в настройках Flow или командой flow menubar on", "Restore in Flow settings or run flow menubar on"))
                Spacer()
                Button { model.settings = false } label: {
                    Text(model.tr("Готово", "Done")).padding(.horizontal, 13).frame(height: 27)
                        .foregroundStyle(Color(nsColor: .windowBackgroundColor)).background(tint, in: Capsule())
                }.keyboardShortcut(.defaultAction)
            }.buttonStyle(Press())
        }
    }
    func rows(_ order: Binding<[String]>, top: Bool) -> some View {
        let keys = order.wrappedValue
        let active = dragging?.0 == top ? dragging?.1 : nil
        return VStack(spacing: 0) {
            ForEach(keys, id: \.self) { key in
                let index = keys.firstIndex(of: key) ?? 0
                let raised = active?.from == index
                HStack(spacing: 6) {
                    Image(systemName: "line.3.horizontal").foregroundStyle(raised ? tint : Color.secondary)
                        .frame(width: 18, height: RowMove.height).contentShape(Rectangle())
                    let visible = !model.prefs.hidden.contains(key)
                    let required = top && visible && keys.filter { !model.prefs.hidden.contains($0) }.count == 1
                    Toggle(model.label(key), isOn: Binding(get: { !model.prefs.hidden.contains(key) }, set: { on in
                        guard !required else { return }
                        if on { model.prefs.hidden.remove(key) } else { model.prefs.hidden.insert(key) }
                        model.persist()
                    })).toggleStyle(Check(tint: tint)).disabled(required)
                        .help(required ? model.tr("Сначала включите другой показатель", "Enable another indicator first") : model.label(key))
                    arrow(key, order, -1)
                    arrow(key, order, 1)
                }.frame(height: RowMove.height).padding(.horizontal, 5).contentShape(Rectangle())
                .background(raised ? tint.opacity(0.17) : .clear, in: RoundedRectangle(cornerRadius: 7))
                .offset(y: active?.displacement(index) ?? 0).zIndex(raised ? 1 : 0)
                .animation(raised ? nil : motion, value: active?.to)
                .highPriorityGesture(DragGesture(minimumDistance: 4, coordinateSpace: .named(top))
                    .updating($dragging) { value, state, _ in
                        state = (top, RowMove(from: index, count: keys.count, dy: value.translation.height))
                    }.onEnded { value in
                        let move = RowMove(from: index, count: keys.count, dy: value.translation.height)
                        guard move.from != move.to else { return }
                        withAnimation(motion) { move.apply(&order.wrappedValue) }
                        model.persist()
                    })
            }
        }.coordinateSpace(name: top).font(.system(size: 12.5)).animation(motion, value: keys)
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
        }.buttonStyle(Press()).foregroundStyle(order.wrappedValue.indices.contains(i+step) ? tint : Color.secondary.opacity(0.3)).accessibilityLabel(direction + " " + model.label(key))
            .disabled(!order.wrappedValue.indices.contains(i+step))
    }
}

private struct Dashboard: View {
    @ObservedObject var model: Model
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduced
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
                }.buttonStyle(Press()).glass()
                    .help(model.settings ? model.tr("Назад", "Back") : model.tr("Настройки", "Settings"))
            }
            if model.settings {
                Editor(tint: tint, model: model).transition(.opacity)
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
                    }.buttonStyle(Press()).glass()
                    Spacer()
                    Button { model.send("queue") } label: {
                        HStack(spacing: 6) {
                            Text(model.tr("Открыть очередь", "Open queue"))
                            Image(systemName: "arrow.up.forward").font(.system(size: 11))
                        }.frame(height: 29).contentShape(Rectangle())
                    }.buttonStyle(Press()).foregroundStyle(tint)
                }
            }
        }
        .font(.system(size: 13)).padding(.horizontal, 17).padding(.vertical, 15)
        .frame(width: 334).fixedSize(horizontal: false, vertical: true)
        .tint(tint)
        .animation(reduced ? nil : .easeInOut(duration: 0.18), value: model.settings)
        .animation(reduced ? nil : .easeInOut(duration: 0.17), value: model.current?.id)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).strokeBorder(Color.primary.opacity(0.11)))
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
                                .animation(reduced ? nil : .easeOut(duration: 0.23), value: fraction)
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
                }.buttonStyle(Press()).glass()
            }
        default: EmptyView()
        }
    }
}

@MainActor final class MenuPanel: NSPanel {
    var onDismiss: () -> Void = {}
    override func orderOut(_ sender: Any?) {
        super.orderOut(sender)
        onDismiss()
    }
    override func animationResizeTime(_ newFrame: NSRect) -> TimeInterval { 0.18 }
    override var canBecomeKey: Bool { true }
    override func cancelOperation(_ sender: Any?) { orderOut(nil) }
}

@MainActor final class Delegate: NSObject, NSApplicationDelegate {
    let model = Model(file: URL(fileURLWithPath: FileManager.default.currentDirectoryPath).appendingPathComponent("menu.json"))
    let panel = MenuPanel(contentRect: NSRect(x: 0, y: 0, width: 334, height: 180),
                          styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
    private var target = NSRect.zero
    private var outside: Any?
    private var local: Any?
    private var changes: AnyCancellable?
    lazy var status = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    lazy var mark = FlowMark.template()

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        let hosting = NSHostingController(rootView: Dashboard(model: model))
        hosting.sizingOptions = [.intrinsicContentSize]
        panel.isReleasedWhenClosed = false
        panel.isMovable = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.level = .popUpMenu
        panel.collectionBehavior = [.transient, .moveToActiveSpace, .fullScreenAuxiliary]
        panel.contentViewController = hosting
        // Hovering the chart never needs a window resize. Coalesce structural changes
        // and read the new height after SwiftUI has laid out the content.
        changes = Publishers.MergeMany([
            model.$data.map { _ in () }.eraseToAnyPublisher(),
            model.$settings.map { _ in () }.eraseToAnyPublisher(),
            model.$selected.map { _ in () }.eraseToAnyPublisher(),
            model.$prefs.map { _ in () }.eraseToAnyPublisher(),
            model.$failure.map { _ in () }.eraseToAnyPublisher()
        ]).debounce(for: .milliseconds(18), scheduler: DispatchQueue.main)
            .sink { [weak self] in
                guard let self, self.panel.isVisible, let view = self.panel.contentView else { return }
                view.layoutSubtreeIfNeeded()
                self.resize(view.intrinsicContentSize)
            }
        #if !FLOW_SMOKE
        let events: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
        if let monitor = NSEvent.addLocalMonitorForEvents(matching: events, handler: { [weak self] event in
            if let self, event.window !== self.panel && event.window !== self.status.button?.window {
                self.panel.orderOut(nil)
            }
            return event
        }) { local = monitor }
        #endif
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
        if panel.isVisible {
            if settings { model.settings = true } else { panel.orderOut(nil) }
            return
        }
        model.settings = settings
        model.selected = nil
        model.chartAge = nil
        guard let view = panel.contentView else { return }
        view.layoutSubtreeIfNeeded()
        resize(view.intrinsicContentSize, opening: true)
        let reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        panel.alphaValue = reduced ? 1 : 0
        panel.makeKeyAndOrderFront(button)
        if !reduced {
            NSAnimationContext.runAnimationGroup { context in
                context.duration = 0.14
                panel.animator().alphaValue = 1
            }
        }
        #if !FLOW_SMOKE
        if let monitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown],
                handler: { [weak self] _ in self?.panel.orderOut(nil) }) {
            outside = monitor
            panel.onDismiss = { [weak self] in
                if let monitor = self?.outside { NSEvent.removeMonitor(monitor) }
                self?.outside = nil
            }
        }
        #endif
    }
    func resize(_ size: CGSize, opening: Bool = false) {
        guard opening || panel.isVisible, let button = status.button, let window = button.window,
              let screen = window.screen, size.width > 0, size.height > 0 else { return }
        let anchor = window.convertToScreen(button.convert(button.bounds, to: nil))
        let visible = screen.visibleFrame.insetBy(dx: 6, dy: 6)
        let height = ceil(size.height)
        let x = min(max(visible.minX, (anchor.midX - size.width/2).rounded()), visible.maxX - size.width)
        let y = max(visible.minY, min(visible.maxY, anchor.minY - 5) - height)
        let frame = NSRect(x: x, y: y, width: size.width, height: height)
        guard opening || target != frame else { return }
        target = frame
        if opening || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            panel.setFrame(frame, display: true)
        } else {
            panel.setFrame(frame, display: true, animate: true)
        }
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
