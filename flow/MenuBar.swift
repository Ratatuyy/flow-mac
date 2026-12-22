import AppKit
import Combine
import SwiftUI

// The helper only receives presentation data through a private pipe.
struct GraphPoint: Decodable, Equatable {
    let age, value: Double
    let at: Double

    // Pair successive plots by observation time. The new end grows from
    // the previous end, while the old samples slide left with the clock.
    static func origins(from old: [Self], to next: [Self]) -> [Self] {
        guard let last = old.last else { return next }
        var i = 0
        return next.map { point in
            if point.at > last.at { return last }
            while i + 1 < old.count && old[i + 1].at <= point.at { i += 1 }
            let a = old[i]
            if a.at == point.at || i + 1 >= old.count { return a }
            let b = old[i + 1]
            if a.age - b.age > 6 { return point }
            return a.toward(b, fraction: max(0, (point.at - a.at) / max(0.000001, b.at - a.at)))
        }
    }

    func toward(_ end: Self, fraction t: Double) -> Self {
        Self(age: age + t * (end.age - age), value: value + t * (end.value - value), at: end.at)
    }
}

struct Sample: Decodable, Equatable {
    let age, value: Double
    let clock, rate: String
    var at: Double? = nil
    var point: GraphPoint { GraphPoint(age: age, value: value, at: at ?? -age) }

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
    let hub = Workspace()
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

struct GraphFrame: Equatable {
    let line: [GraphPoint]
    let top: Double
}

struct SpeedGraph: View {
    @ObservedObject var model: Model
    let job: Item
    let tint: Color
    var range: String? = nil
    var height: CGFloat = 60
    var trend: [GraphPoint]? = nil
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var previous: GraphFrame?
    @State private var target: GraphFrame?
    @State private var started: Date?
    @State private var appeared = false
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        let samples = job.graph
        let frame = GraphFrame(line: trend ?? samples.map(\.point), top: max(0.001, samples.map(\.value).max() ?? 0))
        let selected = Sample.nearest(to: model.chartAge, in: samples)
        VStack(spacing: 5) {
            HStack(spacing: 4) {
                Text(selected?.clock ?? range ?? model.tr("За минуту", "Last minute"))
                    .foregroundStyle(selected == nil ? Color.secondary : Color.primary)
                Spacer()
                Text(selected?.rate ?? (model.tr("Пик", "Peak") + "  " + job.peak))
                    .foregroundStyle(selected == nil ? Color.secondary : tint)
            }.font(.system(size: 11.5)).monospacedDigit()
            GeometryReader { geo in
                TimelineView(.animation(paused: started == nil || reduced || selected != nil)) { tick in
                    let phase = started.map { min(1, max(0, tick.date.timeIntervalSince($0) / 0.42)) } ?? 1
                    let t = reduced || selected != nil ? 1 : phase * phase * (3 - 2 * phase)
                    let plot = reduced || selected != nil ? frame : target ?? frame
                    Canvas { ctx, size in
                        let origin = previous?.line ?? []
                        let base = previous?.top ?? plot.top
                        let top = base + t * (plot.top - base)
                        func position(_ s: GraphPoint) -> CGPoint {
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
                        for (i, sample) in plot.line.enumerated() {
                            let start = origin.indices.contains(i) ? origin[i] : sample
                            let xy = position(t < 1 ? start.toward(sample, fraction: t) : sample)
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
                            let point = position(selected.point)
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
                }
                .task(id: frame) {
                    let old = target
                    target = frame
                    guard !reduced, let old, !old.line.isEmpty, !frame.line.isEmpty else {
                        started = nil
                        previous = nil
                        return
                    }
                    previous = GraphFrame(line: GraphPoint.origins(from: old.line, to: frame.line), top: old.top)
                    started = Date()
                    do { try await Task.sleep(nanoseconds: 440_000_000) } catch { return }
                    started = nil
                    previous = nil
                }
                .contentShape(Rectangle())
                .onContinuousHover { phase in
                    if case .active(let p) = phase {
                        model.chartAge = Sample.age(at: p.x, width: geo.size.width)
                    } else { model.chartAge = nil }
                }
                .onDisappear { model.chartAge = nil }
            }.frame(height: height)
        }
        .opacity(appeared || reduced ? 1 : 0)
        .onAppear { withAnimation(reduced ? nil : .easeOut(duration: 0.22)) { appeared = true } }
    }
}

struct TransferBar: View {
    let fraction: Double
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced
    var body: some View {
        GeometryReader { area in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.secondary.opacity(0.20))
                Capsule().fill(tint).frame(width: area.size.width * min(1, max(0, fraction)))
                    .animation(reduced ? nil : .easeOut(duration: 0.23), value: fraction)
            }
        }.accessibilityHidden(true)
    }
}

struct Press: ButtonStyle {
    @Environment(\.accessibilityReduceMotion) private var reduced
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .scaleEffect(configuration.isPressed && !reduced ? 0.985 : 1)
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
        .background(hovered ? Color.primary.opacity(0.105) : .clear, in: Capsule())
        .onHover { inside in withAnimation(.easeOut(duration: 0.12)) { hovered = inside } }
        .padding(.horizontal, -7)
    }
}

extension View {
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

struct Check: ToggleStyle {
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
        }.buttonStyle(.plain).animation(reduced ? nil : .easeOut(duration: 0.16), value: configuration.isOn)
    }
}

// Position a single copy of each row. Dragging is two-dimensional, but each
// group has a vertical set of valid drop slots. Only the drop edits preferences.
struct RowMove: Equatable {
    let from: Int, count: Int
    let translation: CGSize
    static let height: CGFloat = 27
    var to: Int {
        min(count - 1, max(0, from + Int((translation.height / Self.height).rounded())))
    }
    func position(_ index: Int) -> CGSize {
        let y = CGFloat(index) * Self.height
        if index == from { return CGSize(width: translation.width, height: y + translation.height) }
        if index > from && index <= to { return CGSize(width: 0, height: y - Self.height) }
        if index < from && index >= to { return CGSize(width: 0, height: y + Self.height) }
        return CGSize(width: 0, height: y)
    }
    func apply(_ values: inout [String]) {
        guard from != to, values.count == count else { return }
        let key = values.remove(at: from)
        values.insert(key, at: to)
    }
}

// Track in window coordinates. The row itself moves under the pointer,
// so its own coordinate system cannot measure the drag distance.
private struct RowTracking: NSViewRepresentable {
    let change: (CGSize) -> Void
    let finish: (CGSize) -> Void
    let toggle: () -> Void

    final class Surface: NSView {
        var actions: RowTracking?
        private var origin: NSPoint?
        private var moving = false
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
        override func mouseDown(with event: NSEvent) {
            origin = event.locationInWindow
            moving = false
        }
        private func distance(_ event: NSEvent) -> CGSize? {
            guard let origin else { return nil }
            return CGSize(width: event.locationInWindow.x - origin.x, height: origin.y - event.locationInWindow.y)
        }
        override func mouseDragged(with event: NSEvent) {
            guard let delta = distance(event), moving || hypot(delta.width, delta.height) >= 3 else { return }
            moving = true
            actions?.change(delta)
        }
        override func mouseUp(with event: NSEvent) {
            guard let delta = distance(event) else { return }
            origin = nil
            if moving {
                moving = false
                actions?.finish(delta)
            } else if bounds.contains(convert(event.locationInWindow, from: nil)),
                      convert(event.locationInWindow, from: nil).x >= 24 {
                actions?.toggle()
            }
        }
    }

    func makeNSView(context: Context) -> Surface {
        let view = Surface()
        view.setAccessibilityElement(false)
        return view
    }
    func updateNSView(_ view: Surface, context: Context) { view.actions = self }
}

private struct Editor: View {
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var dragging: (Bool, RowMove)?
    var motion: Animation? { reduced ? nil : .spring(response: 0.26, dampingFraction: 1) }
    @ObservedObject var model: Model
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(model.tr("Строка меню", "Menu bar")).font(.system(size: 12, weight: .medium))
            HStack {
                Text(model.tr("При загрузке", "During transfer")).foregroundStyle(.secondary)
                Spacer()
                Text(model.title(for: nil)).monospacedDigit().fontWeight(.medium)
            }.font(.callout).lineLimit(1).minimumScaleFactor(0.75)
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
                    Text(model.tr("Готово", "Done")).padding(.horizontal, 14).frame(height: 27)
                        .contentShape(Capsule())
                }.glass().keyboardShortcut(.defaultAction)
            }.buttonStyle(Press())
        }
    }
    func rows(_ order: Binding<[String]>, top: Bool) -> some View {
        let keys = order.wrappedValue
        let active = dragging?.0 == top ? dragging?.1 : nil
        return ZStack(alignment: .topLeading) {
            ForEach(keys, id: \.self) { key in
                let index = keys.firstIndex(of: key) ?? 0
                let raised = active?.from == index
                let position = active?.position(index) ?? CGSize(width: 0, height: CGFloat(index) * RowMove.height)
                HStack(spacing: 6) {
                    let visible = !model.prefs.hidden.contains(key)
                    let required = top && visible && keys.filter { !model.prefs.hidden.contains($0) }.count == 1
                    let check = Binding(get: { !model.prefs.hidden.contains(key) }, set: { on in
                        guard !required else { return }
                        if on { model.prefs.hidden.remove(key) } else { model.prefs.hidden.insert(key) }
                        model.persist()
                    })
                    HStack(spacing: 6) {
                        Image(systemName: "line.3.horizontal").foregroundStyle(raised ? tint : Color.secondary)
                            .frame(width: 18, height: RowMove.height)
                        Toggle(model.label(key), isOn: check).toggleStyle(Check(tint: tint)).disabled(required)
                    }
                    .overlay {
                        RowTracking { delta in
                            dragging = (top, RowMove(from: index, count: keys.count, translation: delta))
                        } finish: { delta in
                            dragging = nil
                            let move = RowMove(from: index, count: keys.count, translation: delta)
                            guard move.from != move.to else { return }
                            move.apply(&order.wrappedValue)
                            model.persist()
                        } toggle: { check.wrappedValue.toggle() }
                    }
                    .help(required ? model.tr("Сначала включите другой показатель", "Enable another indicator first") : model.label(key))
                    arrow(key, order, -1)
                    arrow(key, order, 1)
                }.frame(height: RowMove.height).padding(.horizontal, 5).contentShape(Rectangle())
                .background {
                    if raised {
                        Capsule()
                            .fill(.thickMaterial)
                            .shadow(color: .black.opacity(0.2), radius: 5, y: 2)
                            .transition(.opacity)
                    }
                }
                .animation(reduced ? nil : .easeOut(duration: 0.11), value: raised)
                .offset(position).zIndex(raised ? 1 : 0)
                .animation(raised ? nil : motion, value: position)
                .accessibilitySortPriority(Double(keys.count-index))
            }
        }
        .frame(height: CGFloat(keys.count) * RowMove.height, alignment: .top)
        .font(.system(size: 12.5))
        .onDisappear { dragging = nil }
        .zIndex(active == nil ? 0 : 1)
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
        }.buttonStyle(Press()).foregroundStyle(order.wrappedValue.indices.contains(i+step) ? Color.primary.opacity(0.75) : Color.secondary.opacity(0.3)).accessibilityLabel(direction + " " + model.label(key))
            .disabled(!order.wrappedValue.indices.contains(i+step))
    }
}

private struct Dashboard: View {
    @ObservedObject var hub: Workspace
    @ObservedObject var model: Model
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduced
    var tint: Color {
        scheme == .dark ? Color(red: 0.76, green: 0.87, blue: 0.63) : Color(red: 0.18, green: 0.44, blue: 0.25)
    }
    // Fade the outgoing text first so the two pages don't read through one another.
    var pageTransition: AnyTransition {
        if reduced { return .identity }
        return .asymmetric(insertion: .opacity.animation(.easeOut(duration: 0.145).delay(0.085)),
                           removal: .opacity.animation(.easeIn(duration: 0.10)))
    }

    var body: some View {
        ZStack(alignment: .topLeading) {
            if hub.route.isEmpty || model.settings {
                compact.transition(pageTransition)
            } else {
                WorkspaceView(model: model, hub: hub, tint: tint).transition(pageTransition)
            }
        }
        .animation(reduced ? nil : .easeInOut(duration: 0.18), value: hub.route.isEmpty)
        .font(.system(size: 13)).padding(.horizontal, 17).padding(.vertical, 15)
        .frame(width: 334).fixedSize(horizontal: false, vertical: true)
        .frame(minHeight: 0, maxHeight: .infinity, alignment: .top)
    }

    var compact: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                Mark().frame(width: 26, height: 19)
                Text("Flow").font(.system(size: 14, weight: .medium))
                Spacer()
                if model.settings {
                    Button(model.tr("Настройки Flow…", "Flow settings…")) {
                        hub.show("settings")
                        model.settings = false
                    }.buttonStyle(Press()).foregroundStyle(tint).lineLimit(1)
                } else if let job = model.current {
                    Text(job.stage).foregroundStyle(.secondary).lineLimit(1).font(.system(size: 12))
                }
                if !model.settings {
                    Button { hub.show("help") } label: {
                        Image(systemName: "questionmark.circle").font(.system(size: 15))
                            .frame(width: 24, height: 26).contentShape(Circle())
                    }.buttonStyle(Press()).help(model.tr("Помощь и первая настройка", "Help and setup"))
                }
                Button { model.settings.toggle() } label: {
                    ZStack {
                        Image(systemName: "gearshape").opacity(model.settings ? 0 : 1)
                        Image(systemName: "chevron.backward").opacity(model.settings ? 1 : 0)
                    }
                    .animation(reduced ? nil : .easeInOut(duration: 0.15), value: model.settings)
                    .font(.system(size: 13)).frame(width: 26, height: 26).contentShape(Circle())
                }.buttonStyle(Press()).glass()
                    .help(model.settings ? model.tr("Назад", "Back") : model.tr("Настройки", "Settings"))
            }
            ZStack(alignment: .topLeading) {
                if model.settings {
                    Editor(tint: tint, model: model).transition(pageTransition)
                } else {
                    monitor.transition(pageTransition)
                }
            }
            .animation(reduced ? nil : .easeInOut(duration: 0.18), value: model.settings)
        }
    }

    var monitor: some View {
        VStack(alignment: .leading, spacing: 12) {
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
            HStack(spacing: 7) {
                shortcut("new", "plus", model.tr("Добавить", "Add"))
                shortcut("queue", "list.bullet", model.tr("Очередь", "Queue"))
                shortcut("library", "play", model.tr("Смотреть", "Watch"))
            }.font(.system(size: 12)).lineLimit(1).minimumScaleFactor(0.88)
        }
    }
    func shortcut(_ tab: String, _ icon: String, _ title: String) -> some View {
        Button { hub.show(tab) } label: {
            HStack(spacing: 5) {
                Image(systemName: icon)
                Text(title)
            }.foregroundStyle(ink).frame(maxWidth: .infinity, minHeight: 29).contentShape(Capsule())
        }.buttonStyle(Press()).glass().accessibilityLabel(title)
    }
    var ink: Color { scheme == .dark ? Color(white: 0.94) : Color(white: 0.09) }

    @ViewBuilder func section(_ key: String, _ job: Item) -> some View {
        switch key {
        case "progress":
            VStack(spacing: 7) {
                if let fraction = job.fraction {
                    TransferBar(fraction: fraction, tint: tint).frame(height: 5)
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
    private var closing: UUID?
    var presented: Bool { isVisible && closing == nil }
    private var stopResize: (() -> Void)?
    private var startHeight: CGFloat = 0
    private var endHeight: CGFloat = 0
    private var started: CFTimeInterval = 0
    private var reduced: Bool {
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion { return true }
        // Window fades and frame callbacks can stall until the display wakes.
        let number = screen?.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? CGDirectDisplayID
        return CGDisplayIsAsleep(number ?? CGMainDisplayID()) != 0
    }
    override var canBecomeKey: Bool { true }
    override func cancelOperation(_ sender: Any?) { orderOut(nil) }

    // Accessory apps have no Edit menu to forward standard field-editor commands.
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if event.modifierFlags.intersection(.deviceIndependentFlagsMask) == .command,
           let editor = firstResponder as? NSTextView,
           let action = ["a": #selector(NSText.selectAll(_:)), "v": #selector(NSText.paste(_:)),
                         "c": #selector(NSText.copy(_:)), "x": #selector(NSText.cut(_:))][event.charactersIgnoringModifiers ?? ""] {
            return editor.tryToPerform(action, with: nil)
        }
        return super.performKeyEquivalent(with: event)
    }
    override func orderOut(_ sender: Any?) {
        let notify = presented
        freezeHeight()
        super.orderOut(sender)
        closing = nil
        if notify { onDismiss() }
    }

    func dismiss(animated: Bool = true) {
        guard presented else { return }
        guard animated && !reduced else { orderOut(nil); return }
        let id = UUID()
        closing = id
        ignoresMouseEvents = true
        freezeHeight()
        onDismiss()
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.11
            context.timingFunction = CAMediaTimingFunction(name: .easeIn)
            animator().alphaValue = 0
        } completionHandler: { [weak self] in
            // A fast second click may already have opened a new panel.
            Task { @MainActor [weak self] in
                if self?.closing == id { self?.orderOut(nil) }
            }
        }
    }

    func freezeHeight() {
        stopResize?()
        stopResize = nil
        endHeight = frame.height
    }

    // Only the lower edge moves. Never let a new width of the status text
    // move an open panel out from under the user's mouse.
    func fit(height: CGFloat) {
        guard presented, height > 0, height != endHeight else { return }
        freezeHeight()
        startHeight = frame.height
        endHeight = height
        guard startHeight != endHeight else { return }
        if #available(macOS 14, *), !reduced {
            started = CACurrentMediaTime()
            let link = displayLink(target: self, selector: #selector(step(_:)))
            stopResize = { link.invalidate() }
            link.add(to: .main, forMode: .common)
            // A sleeping display can stop sending ticks in the middle of a
            // resize. Finish only this transition, never a newer one.
            let stamp = started
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.28) { [weak self] in
                guard let self, self.stopResize != nil, self.started == stamp else { return }
                self.freezeHeight()
                self.endHeight = height
                self.setHeight(height)
            }
        } else {
            setHeight(height)
        }
    }

    @available(macOS 14, *)
    @objc private func step(_ link: CADisplayLink) {
        let t = max(0, min(1, (link.targetTimestamp - started) / 0.235))
        let eased = t*t*(3 - 2*t)
        setHeight(startHeight + (endHeight-startHeight)*eased)
        if t >= 1 {
            link.invalidate()
            stopResize = nil
        }
    }

    private func setHeight(_ height: CGFloat) {
        let h = height.rounded()
        guard frame.height != h else { return }
        setFrame(NSRect(x: frame.minX, y: frame.maxY-h, width: frame.width, height: h), display: true)
    }

    func present(_ size: CGSize, below button: NSStatusBarButton) {
        guard let window = button.window, let screen = window.screen, size.height > 0 else { return }
        let anchor = window.convertToScreen(button.convert(button.bounds, to: nil))
        let visible = screen.visibleFrame.insetBy(dx: 6, dy: 6)
        let x = min(max(visible.minX, (anchor.midX - size.width/2).rounded()), visible.maxX - size.width)
        endHeight = ceil(size.height)
        let y = max(visible.minY, min(visible.maxY, anchor.minY - 5) - endHeight)
        setFrame(NSRect(x: x, y: y, width: size.width, height: endHeight), display: true)
        closing = nil
        ignoresMouseEvents = false
        let animate = !reduced
        alphaValue = animate ? 0 : 1
        makeKeyAndOrderFront(button)
        if animate {
            NSAnimationContext.runAnimationGroup { context in
                context.duration = 0.14
                context.timingFunction = CAMediaTimingFunction(name: .easeOut)
                animator().alphaValue = 1
            }
        }
    }

    // One continuous, untinted surface for both pages. Clip the window shadow
    // to the same curve as the glass, including during intermediate frames.
    func install(_ content: NSView) {
        let radius: CGFloat = 26
        let surface: NSView
        #if compiler(>=6.2)
        if #available(macOS 26, *) {
            let glass = NSGlassEffectView(frame: contentView!.bounds)
            glass.cornerRadius = radius
            glass.style = .regular
            glass.contentView = content
            surface = glass
        } else {
            surface = legacySurface(content)
        }
        #else
        surface = legacySurface(content)
        #endif
        surface.wantsLayer = true
        surface.layer?.cornerCurve = .continuous
        surface.layer?.cornerRadius = radius
        surface.layer?.masksToBounds = true
        contentView = surface
    }

    private func legacySurface(_ content: NSView) -> NSView {
        let effect = NSVisualEffectView(frame: contentView!.bounds)
        effect.material = .popover
        effect.blendingMode = .behindWindow
        effect.state = .active
        content.frame = effect.bounds
        content.autoresizingMask = [.width, .height]
        effect.addSubview(content)
        return effect
    }
}

@MainActor final class Delegate: NSObject, NSApplicationDelegate {
    let model = Model(file: URL(fileURLWithPath: FileManager.default.currentDirectoryPath).appendingPathComponent("menu.json"))
    let panel = MenuPanel(contentRect: NSRect(x: 0, y: 0, width: 334, height: 180),
                          styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
    private(set) lazy var host: NSViewController = {
        let controller = NSHostingController(rootView: Dashboard(hub: model.hub, model: model))
        controller.sizingOptions = [.intrinsicContentSize]
        return controller
    }()
    private var outside: Any?
    private var local: Any?
    private var changes: AnyCancellable?
    lazy var status = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    lazy var mark = FlowMark.template()

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        panel.isReleasedWhenClosed = false
        panel.isMovable = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.level = .popUpMenu
        panel.collectionBehavior = [.transient, .moveToActiveSpace, .fullScreenAuxiliary]
        model.hub.panel = panel
        panel.install(host.view)
        panel.onDismiss = { [weak self] in self?.didClose() }
        // Hovering the chart never needs a window resize. Coalesce structural changes
        // and read the new height after SwiftUI has laid out the content.
        changes = Publishers.MergeMany([
            model.hub.$page.map { $0?.preferredHeight }.removeDuplicates()
                .map { _ in () }.eraseToAnyPublisher(),
            model.hub.$route.removeDuplicates().handleEvents(receiveOutput: { [weak self] _ in
                self?.panel.freezeHeight()
            }).map { _ in () }.eraseToAnyPublisher(),
            model.$data.map { _ in () }.eraseToAnyPublisher(),
            model.$settings.removeDuplicates().handleEvents(receiveOutput: { [weak self] _ in
                self?.panel.freezeHeight()
            }).map { _ in () }.eraseToAnyPublisher(),
            model.$selected.map { _ in () }.eraseToAnyPublisher(),
            model.$prefs.map { _ in () }.eraseToAnyPublisher(),
            model.$failure.map { _ in () }.eraseToAnyPublisher()
        ]).debounce(for: .milliseconds(1), scheduler: DispatchQueue.main)
            .sink { [weak self] in
                guard let self, self.panel.presented else { return }
                self.panel.fit(height: ceil(self.measuredSize().height))
            }
        #if !FLOW_SMOKE
        let events: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
        if let monitor = NSEvent.addLocalMonitorForEvents(matching: events, handler: { [weak self] event in
            if let self, self.panel.presented, self.panel.attachedSheet == nil,
               event.window !== self.panel && event.window !== self.status.button?.window && event.window?.level == .normal {
                self.panel.dismiss()
            }
            return event
        }) { local = monitor }
        #endif
        if let button = status.button {
            button.target = self
            button.action = #selector(tapped)
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
            #if compiler(>=6.4)
            if #available(macOS 27, *) {
                status.expandedInterfaceDelegate = self
                button.sendAction(on: [.rightMouseUp])
            }
            #endif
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

    private var secondaryTracking = false
    private var selectedTitle: String?

    // Right-click opens settings without a system menu-tracking session.
    // On remote status bars highlight(_:) alone won't paint a selected state.
    private func selectedIcon(_ title: String, font: NSFont) -> NSImage {
        let text = NSAttributedString(string: title, attributes: [.font: font, .foregroundColor: NSColor.black])
        let size = title.isEmpty ? mark.size : text.size()
        // Match AppKit's different text and template-image insets to keep the
        // item's width stable when clicking on the percentage or on the mark.
        let width = title.isEmpty ? size.width : ceil(size.width) + 4
        let image = NSImage(size: NSSize(width: width, height: 20), flipped: false) { [mark] rect in
            NSColor.black.withAlphaComponent(0.18).setFill()
            NSBezierPath(roundedRect: rect, xRadius: 6, yRadius: 6).fill()
            if title.isEmpty {
                mark.draw(in: rect.insetBy(dx: 2, dy: 3.5))
            } else {
                text.draw(at: NSPoint(x: 2, y: ((rect.height-size.height)/2).rounded()))
            }
            return true
        }
        image.isTemplate = true
        return image
    }

    func update() {
        guard let button = status.button else { return }
        let first = model.data.items.first
        let title = first.map { model.title(for: $0) } ?? ""
        if secondaryTracking, let font = button.font {
            if selectedTitle != title {
                selectedTitle = title
                button.title = ""
                button.image = selectedIcon(title, font: font)
            }
        } else {
            selectedTitle = nil
            if button.title != title { button.title = title }
            if first == nil && button.image !== mark { button.image = mark }
            if first != nil && button.image != nil { button.image = nil }
        }
        button.toolTip = first.map { "Flow · " + $0.stage + " · " + $0.progress } ?? "Flow"
        button.setAccessibilityLabel(button.toolTip ?? "Flow")
    }
    @objc func tapped() {
        let event = NSApp.currentEvent
        let right = event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true
        if right && !panel.presented { secondaryTracking = true }
        show(settings: right)
    }
    func show(settings: Bool) {
        guard let button = status.button else { return }
        guard panel.attachedSheet == nil else { return }
        if panel.presented {
            if settings && !model.settings {
                model.hub.back()
                model.settings = true
                highlightButton()
            } else { panel.dismiss() }
            return
        }
        if settings { model.hub.back() }
        if !model.hub.route.isEmpty { model.hub.visible(true) }
        model.settings = settings
        model.selected = nil
        model.chartAge = nil
        panel.present(measuredSize(), below: button)
        guard panel.presented else { secondaryTracking = false; return }
        #if !FLOW_SMOKE
        if !settings && model.hub.route.isEmpty { model.hub.prepare() }
        #endif
        highlightButton()
        #if !FLOW_SMOKE
        outside = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown]) {
            [weak self] event in self?.outsideClick(at: event.locationInWindow, type: event.type)
        }
        #endif
    }

    private func highlightButton() {
        // AppKit clears a momentary button after action delivery. On older
        // systems, keep the button selected for the lifetime of the panel.
        DispatchQueue.main.async { [weak self] in
            guard let self, self.panel.presented else { return }
            self.status.button?.highlight(true)
            self.update()
        }
    }

    private func measuredSize() -> CGSize {
        host.view.layoutSubtreeIfNeeded()
        return host.view.intrinsicContentSize
    }

    func outsideClick(at point: NSPoint, type: NSEvent.EventType) {
        guard panel.presented, panel.attachedSheet == nil else { return }
        // The menu bar is hosted by another process. Its mouse-down can be
        // observed globally *before* our button receives the matching mouse-up.
        if status.button?.window?.frame.contains(point) == true {
            #if compiler(>=6.4)
            if #available(macOS 27, *), type == .leftMouseDown {
                status.expandedInterfaceSession?.cancel()
            }
            #endif
            return
        }
        panel.dismiss()
    }

    func applicationWillTerminate(_ notification: Notification) { model.hub.stop() }

    private func didClose() {
        model.hub.visible(false)
        if let outside { NSEvent.removeMonitor(outside) }
        outside = nil
        status.button?.highlight(false)
        secondaryTracking = false
        status.button?.state = .off
        update()
        #if compiler(>=6.4)
        if #available(macOS 27, *) { status.expandedInterfaceSession?.cancel() }
        #endif
    }
}

#if compiler(>=6.4)
@available(macOS 27, *)
extension Delegate: @MainActor NSStatusItemExpandedInterfaceDelegate {
    func statusItem(_ item: NSStatusItem, didBegin session: NSStatusItemExpandedInterfaceSession) {
        show(settings: NSEvent.modifierFlags.contains(.control))
    }
    func statusItemDidEndExpandedInterfaceSession(_ item: NSStatusItem, animated: Bool) {
        if panel.attachedSheet == nil { panel.dismiss(animated: animated) }
    }
}
#endif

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
