import AppKit
import Combine
import SwiftUI
import UniformTypeIdentifiers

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
        Self(age: age + t * (end.age - age), value: value + t * (end.value - value), at: at + t * (end.at - at))
    }
}

struct GraphPause: Decodable, Equatable {
    let at, age: Double
}

struct Sample: Decodable, Equatable {
    let age, value: Double
    let clock, rate: String
    var at: Double? = nil
    var wall: Double? = nil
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
    var at: Double? = nil
    var encoding: Bool? = nil
    var pauses: [GraphPause]? = nil

    static func percent(_ fraction: Double?, en: Bool) -> String {
        guard let fraction else { return "…" }
        if fraction >= 1 { return "100%" }
        let value = min(999, max(0, Int((fraction * 1000).rounded())))
        return "\(value / 10)" + (en ? "." : ",") + "\(value % 10)%"
    }
}

struct PackageActivity: Decodable {
    let done, total: Int
    let name: String
    var fraction: Double? = nil
    var percentage: String {
        let value = 100 * (Double(done) + (fraction ?? 0)) / Double(max(total, 1))
        return "\(min(done >= total ? 100 : 99, Int(value)))%"
    }
}

struct Snapshot: Decodable {
    var packages: PackageActivity? = nil
    var release: String? = nil
    var releaseUnknown: Bool? = nil
    var en = false
    var items: [Item] = []
    var finishedIDs: [String]? = nil
    var count = 0
    var problem = false
    var theme: MenuTheme? = nil
}

struct PlaybackLayout: Codable {
    var indicators = ["readRate", "position", "remaining", "watched", "reserve"]
    var sections = ["playhead", "readGraph", "measurements", "extra"]
    var hidden: Set<String> = ["position", "remaining", "watched", "reserve"]

    var valid: Bool {
        let standard = Self()
        return indicators.sorted() == standard.indicators.sorted()
            && sections.sorted() == standard.sections.sorted()
            && indicators.contains { !hidden.contains($0) }
    }

    var active: [String] { indicators.filter { !hidden.contains($0) } }
    func title(_ values: [String: String]) -> String {
        let text = active.compactMap { values[$0] }.joined(separator: "  ")
        return text.isEmpty ? "▶" : text
    }
}

struct Preferences: Codable {
    // Older settings omit this field. A thin track selects the classic renderer.
    var progressHeight: Int?
    static let heights = [5, 8, 9, 10, 11, 12]
    var barHeight: Int {
        guard let progressHeight, Self.heights.contains(progressHeight) else { return 9 }
        return progressHeight
    }
    var playback: PlaybackLayout?
    var viewing: PlaybackLayout {
        get {
            if let playback, playback.valid { return playback }
            return PlaybackLayout()
        }
        set { playback = newValue }
    }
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
    let requestFit = PassthroughSubject<Void, Never>()
    @Published var data = Snapshot()
    var panelTheme: MenuTheme? {
        let palette = (!hub.route.isEmpty && !settings ? hub.theme : nil) ?? data.theme
        return palette?.followsSystem == true ? nil : palette
    }
    @Published var prefs = Preferences()
    @Published var settings = false {
        didSet { if !settings && editingViewing { editingViewing = false } }
    }
    @Published var editingViewing = false
    var layout: PlaybackLayout {
        get {
            editingViewing ? prefs.viewing : PlaybackLayout(indicators: prefs.indicators, sections: prefs.sections,
                                                            hidden: prefs.hidden)
        }
        set {
            if editingViewing { prefs.viewing = newValue }
            else {
                prefs = Preferences(progressHeight: prefs.progressHeight, playback: prefs.playback, indicators: newValue.indicators,
                                    sections: newValue.sections, hidden: newValue.hidden)
            }
        }
    }
    var example: String {
        if !editingViewing { return title(for: nil) }
        return prefs.viewing.title(["readRate": indicator("speed", nil), "position": "24:32",
                                    "remaining": "56:13", "watched": "30%", "reserve": "3:12"])
    }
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
    // The queue and compact monitor poll independently. Use the same newest
    // reading in both places, never crossing a job or stage boundary.
    func progress(_ item: Item) -> Double? {
        if hub.route == "queue", let row = hub.page?.field("jobs")?.transfers?.first(where: { $0.id == item.id }),
           row.state == item.state, row.at > (item.at ?? 0) { return row.fraction }
        return item.fraction
    }
    func progress(_ row: TransferReading) -> Double? {
        if let item = data.items.first(where: { $0.id == row.id }), item.state == row.state,
           (item.at ?? 0) >= row.at { return item.fraction }
        return row.fraction
    }
    func receive(_ value: Snapshot) {
        if hub.route.isEmpty, !settings, hub.panel?.presented == true {
            hub.effects.summary(data, value)
        }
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
        case "readRate": return tr("Скорость чтения", "Read speed")
        case "position": return tr("Время просмотра", "Position")
        case "remaining": return tr("До конца", "Time left")
        case "watched": return tr("Просмотрено, %", "Watched, %")
        case "reserve": return tr("Запас видео", "Buffered time")
        case "playhead": return tr("Время и шкала", "Time and timeline")
        case "readGraph": return tr("График чтения", "Read speed graph")
        case "measurements": return tr("Скорость, запас и качество", "Speed, buffer and resolution")
        case "extra": return tr("Подробные сведения", "Playback details")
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
        case "percent": return Item.percent(item.map { progress($0) } ?? 0.74, en: data.en)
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
    let theme: MenuTheme?

    private var leaves: (rear: Color, front: Color, spine: Color) {
        let dark = scheme == .dark
        if let theme {
            let tint = theme.accent(for: scheme)
            let rgb = NSColor(tint).usingColorSpace(.sRGB) ?? .controlAccentColor
            let rear = rgb.blended(withFraction: 0.22, of: dark ? .black : .white) ?? rgb
            let spine = rgb.blended(withFraction: 0.21, of: dark ? .white : .black) ?? rgb
            return (Color(nsColor: rear), tint, Color(nsColor: spine))
        }
        return (dark ? Color(red: 0.56, green: 0.67, blue: 0.47) : Color(red: 0.46, green: 0.58, blue: 0.38),
                dark ? Color(red: 0.73, green: 0.855, blue: 0.596) : Color(red: 0.28, green: 0.43, blue: 0.22),
                dark ? Color(red: 0.82, green: 0.91, blue: 0.70) : Color(red: 0.20, green: 0.34, blue: 0.18))
    }

    var body: some View {
        let colors = leaves
        // SwiftUI interpolates the three fills with the panel accent.
        ZStack {
            FlowMark.rear.fill(colors.rear)
            FlowMark.front.fill(colors.front)
            FlowMark.spine.fill(colors.spine)
        }
        .frame(width: FlowMark.size.width, height: FlowMark.size.height)
        .scaleEffect(x: 26 / FlowMark.size.width, y: 19 / FlowMark.size.height)
        .accessibilityHidden(true)
    }
}

struct GraphFrame: Equatable {
    let line: [GraphPoint]
    let top: Double
    var pauses: [GraphPause] = []

    // A single report can evict several points. Animate all the outgoing
    // segments past the 4 pt drawing inset, including one point beyond the
    // clipping edge. Use the current time scale, never the expired peak.
    func extendingEdge(from old: Self) -> Self {
        guard let first = line.first, first.age >= 54, let last = line.last,
              last.at > first.at, last.age < first.age else { return self }
        let scale = (first.age - last.age) / (last.at - first.at)
        var prefix = [GraphPoint]()
        var age = first.age
        for point in old.line.reversed() where point.at < first.at {
            let shifted = first.age + (first.at - point.at) * scale
            guard shifted - age <= 6 else { break } // Never fill a real pause.
            prefix.append(GraphPoint(age: shifted, value: point.value, at: point.at))
            age = shifted
            if point.age > 62 { break }
        }
        return prefix.isEmpty ? self : Self(line: prefix.reversed() + line, top: top, pauses: pauses)
    }

    // Keep this short stop on the display side: it is a state marker,
    // never a speed sample or a made-up timestamp in the saved history.
    func stopped() -> Self {
        guard let end = line.last else { return self }
        var points = line.map { GraphPoint(age: 6 + ($0.age - end.age) * 0.9, value: $0.value, at: $0.at) }
        points.append(GraphPoint(age: 3.8, value: 0, at: end.at))
        points.append(GraphPoint(age: 1.2, value: 0, at: end.at))
        let marks = pauses.map { GraphPause(at: $0.at, age: $0.at >= end.at ? 1.2 : 6 + ($0.age - end.age) * 0.9) }
        return Self(line: points, top: top, pauses: marks)
    }

    // Early all-time plots stretch a few real seconds across 60 drawing units.
    // Keep adjacent measurements connected even between animation frames.
    var queueGap: Double {
        guard let a = line.first, let b = line.last, b.at > a.at else { return 6 }
        return max(6, min(60, 6 * (a.age - b.age) / (b.at - a.at)))
    }

    // The drawn cubic has both control points at the midpoint in X. Invert
    // its X coordinate before evaluating Y, so the marker sits on that path.
    func reading(_ age: Double?, allowedGap: Double = 6) -> GraphPoint? {
        guard let age, let first = line.first, let last = line.last,
              age <= first.age + 0.001, age >= last.age - 0.001 else { return nil }
        if age >= first.age { return first }
        guard let i = line.firstIndex(where: { $0.age <= age }) else { return last }
        let b = line[i]
        if b.age == age || i == 0 { return b }
        let a = line[i-1], gap = a.age - b.age
        guard gap > 0, gap <= allowedGap else { return nil }
        let x = (a.age - age) / gap
        var lo = 0.0, hi = 1.0
        for _ in 0..<17 {
            let t = (lo + hi) * 0.5
            if t * (1.5 - 1.5*t + t*t) < x { lo = t } else { hi = t }
        }
        let t = (hi + lo) * 0.5
        return GraphPoint(age: age, value: a.value + (b.value-a.value)*t*t*(3-2*t), at: a.at + (b.at-a.at)*x)
    }

    // A growing all-time window rebuckets the entire series on every tick.
    // Use the same screen coordinates on both sides of the animation. This
    // runs once per reading, never in the display link or hover path.
    func fittedTimeline(minimumGap: Double = 0) -> Self {
        guard line.count >= 2, let first = line.first, let last = line.last,
              first.age > last.age else { return self }
        let gap = max(minimumGap, queueGap)
        var points = [GraphPoint]()
        for i in 0...240 {
            let age = first.age + (last.age - first.age) * Double(i) / 240
            guard let p = reading(age, allowedGap: gap) else { return self }
            points.append(p)
        }
        return Self(line: points, top: top, pauses: pauses)
    }

    // Both pages use the same 60-unit time axis. Move the entire trace,
    // including the boundary sample, through the clipped viewport.
    func sliding(from old: Self, direction: Double, fraction t: Double) -> Self {
        if t >= 1 { return self }
        if t <= 0 { return old }
        func shift(_ points: [GraphPoint], by delta: Double) -> [GraphPoint] {
            points.map { GraphPoint(age: $0.age + delta, value: $0.value, at: $0.at) }
        }
        let outgoing = shift(old.line, by: direction * t * 60)
        let incoming = shift(line, by: direction * (t - 1) * 60)
        let left = direction > 0 ? outgoing : incoming
        let right = direction > 0 ? incoming : outgoing
        let edge = left.last?.age ?? .infinity
        let marks = old.pauses.map { GraphPause(at: $0.at, age: $0.age + direction * t * 60) }
            + pauses.map { GraphPause(at: $0.at, age: $0.age + direction * (t-1) * 60) }
        return Self(line: left + right.drop(while: { $0.age >= edge }),
                    top: old.top + (top - old.top) * t, pauses: marks.sorted { $0.age > $1.age })
    }

    // Match the same pause across rebucketing, a viewport change or a
    // resumed session. Observation time is stable even on a compressed axis.
    func pauseOrigins(from old: Self, zoom: HistoryViewport?) -> [GraphPause] {
        guard !pauses.isEmpty else { return [] }
        let ages = Dictionary(old.pauses.map { ($0.at, $0.age) }, uniquingKeysWith: min)
        return pauses.map { mark in
            if let zoom, zoom.end > zoom.start {
                return GraphPause(at: mark.at, age: 60 * (zoom.end - mark.at) / (zoom.end - zoom.start))
            }
            return GraphPause(at: mark.at, age: ages[mark.at] ?? mark.age)
        }
    }

    func moving(from old: Self?, fraction t: Double) -> Self {
        guard t < 1, let old, old.line.count == line.count else { return self }
        let marks = zip(old.pauses, pauses).map { a, b in
            GraphPause(at: b.at, age: a.age + (b.age - a.age) * t)
        }
        return Self(line: zip(old.line, line).map { $0.toward($1, fraction: t) },
                    top: old.top + (top - old.top)*t, pauses: marks)
    }
}

extension GraphFrame {
    fileprivate func position(_ sample: GraphPoint, in size: CGSize) -> CGPoint {
        CGPoint(x: 4 + (1 - sample.age/60) * (size.width-8),
                y: 5 + (1 - sample.value/top) * (size.height-10))
    }

    // The cursor follows the selected sample. The pause symbol always belongs
    // to the latest point, even while the pointer crosses the symbol itself.
    func markers(selected: GraphPoint?, paused: Bool, in size: CGSize) -> (point: CGPoint, pause: CGPoint?)? {
        guard let end = line.last else { return nil }
        let last = position(end, in: size)
        let pause = paused ? CGPoint(x: min(last.x, size.width - 7), y: min(last.y, size.height - 7)) : nil
        return (selected.map { position($0, in: size) } ?? last, pause)
    }

    // Keep the most recent badge when several pauses share a few pixels.
    // Zooming in reveals the individual events again.
    func pauseCenters(current: CGPoint?, in size: CGSize) -> [CGPoint] {
        var result = current.map { [$0] } ?? []
        for mark in pauses.reversed() where (0...60).contains(mark.age) {
            let x = max(7, min(size.width - 7, 4 + (1 - mark.age/60) * (size.width-8)))
            if let last = result.last, last.x - x < 13 { continue }
            result.append(CGPoint(x: x, y: size.height - 7))
        }
        return result
    }
}

// A moving cursor only needs the marker, not a new path, gradient and glow.
private struct GraphTrace: View, Equatable {
    let plot: GraphFrame
    let allowedGap: Double
    let tint: Color

    var body: some View {
        Canvas { ctx, size in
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
                if start == end {
                    ctx.fill(Path(ellipseIn: CGRect(x: end.x - 1.6, y: end.y - 1.6,
                                                   width: 3.2, height: 3.2)), with: stroke)
                    return
                }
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
                // Clip a soft shoulder to the fill. Avoid an offscreen
                // blur surface for each path on every display tick.
                var wash = ctx
                wash.clip(to: fill)
                for w: CGFloat in [15, 10, 5] {
                    wash.stroke(line, with: .color(tint.opacity(0.035)), lineWidth: w)
                }
                ctx.stroke(line, with: stroke, style: .init(lineWidth: 1.65, lineCap: .round, lineJoin: .round))
            }
            var prev: Double?
            for sample in plot.line {
                let xy = plot.position(sample, in: size)
                if let before = prev, before-sample.age > allowedGap {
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
        }
    }
}

struct SpeedGraph: View {
    @ObservedObject var model: Model
    let job: Item
    let tint: Color
    var range: String? = nil
    var height: CGFloat = 60
    var trend: [GraphPoint]? = nil
    var average: String? = nil
    var allowedGap: Double = 6
    var history: HistoryViewport? = nil
    var queueTrace = false
    var allTime = false
    @State private var viewport: HistoryViewport?
    @State private var slide: Double = 0
    private var duration: Double { queueTrace ? 0.9 : history == nil ? 0.6 : 0.24 }
    private struct TraceKey: Equatable {
        let frame: GraphFrame
        let viewport: HistoryViewport?
    }
    private func draw(_ frame: GraphFrame, _ fraction: Double) -> GraphFrame {
        if slide != 0, let previous {
            return frame.sliding(from: previous, direction: slide, fraction: fraction)
        }
        return frame.moving(from: previous, fraction: fraction)
    }
    @State private var hover: Double?
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var previous: GraphFrame?
    @State private var target: GraphFrame?
    @State private var started: Date?
    @State private var appeared = false
    @Environment(\.colorScheme) private var scheme

    private static let clock: DateFormatter = {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.timeZone = .autoupdatingCurrent
        format.dateFormat = "HH:mm:ss"
        return format
    }()

    private func rate(_ value: Double) -> String {
        let scale: Double = job.encoding == true ? 1 : value >= 1e9 ? 1e9 : value >= 1e6 ? 1e6 : value >= 1e3 ? 1e3 : 1
        let unit: String
        if job.encoding == true { unit = model.tr("с/с", "s/s") }
        else if scale == 1e9 { unit = model.tr("ГБ/с", "GB/s") }
        else if scale == 1e6 { unit = model.tr("МБ/с", "MB/s") }
        else if scale == 1e3 { unit = model.tr("КБ/с", "KB/s") }
        else { unit = model.tr("Б/с", "B/s") }
        let n = String(format: scale == 1 && job.encoding != true ? "%.0f" : "%.2f", value / scale)
        return (model.data.en ? n : n.replacingOccurrences(of: ".", with: ",")) + " " + unit
    }

    var body: some View {
        let samples = job.graph
        let raw = GraphFrame(line: trend ?? samples.map(\.point), top: max(0.001, samples.map(\.value).max() ?? 0),
                             pauses: job.pauses ?? [])
        let paused = job.state == "paused"
        let frame = paused ? raw.stopped() : raw
        let wallOffset = (samples.first?.wall ?? samples.first?.at ?? 0) - (samples.first?.at ?? 0)
        let mean = (average ?? localMean).map { model.tr("Средняя  ", "Average  ") + $0 }
        TimelineView(.animation(paused: started == nil || reduced)) { tick in
            let phase = started.map { min(1, max(0, tick.date.timeIntervalSince($0) / duration)) } ?? 1
            let t = reduced ? 1 : phase * phase * (3 - 2 * phase)
            let plot = draw(target ?? frame, t)
            let gap = queueTrace ? max(allowedGap, plot.queueGap) : allowedGap
            let selected = plot.reading(hover ?? model.chartAge, allowedGap: gap)
            let time = selected.map { Self.clock.string(from: Date(timeIntervalSince1970: $0.at + wallOffset)) }
            let estimate = selected.map { p in
                let measured = trend == nil && samples.contains { $0.at == p.at && $0.value == p.value }
                return (measured ? "" : "≈ ") + rate(p.value)
            }
            let ink = Color(white: scheme == .dark ? 0.94 : 0.09)
            let muted = ink.opacity(scheme == .dark ? 0.80 : 0.76)
            VStack(spacing: 5) {
                HStack(spacing: 4) {
                    RollingRate(value: time ?? mean ?? range ?? model.tr("За минуту", "Last minute"))
                        .foregroundStyle(selected == nil ? muted : ink)
                    Spacer()
                    RollingRate(value: estimate ?? (model.tr("Пик", "Peak") + "  " + (job.peak.isEmpty ? "—" : job.peak)))
                        .foregroundStyle(selected == nil ? muted : tint)
                }.font(.system(size: 11.5)).monospacedDigit()
                GeometryReader { geo in
                    GraphTrace(plot: plot, allowedGap: gap, tint: tint)
                    .equatable()
                    .mask(LinearGradient(stops: [
                        .init(color: .black.opacity(0.02), location: 0),
                        .init(color: .black, location: 0.07)
                    ], startPoint: .leading, endPoint: .trailing))
                    .overlay {
                        Canvas { ctx, size in
                            guard let markers = plot.markers(selected: selected, paused: paused, in: size) else { return }
                            let point = markers.point
                            func dot(_ r: CGFloat) -> Path {
                                Path(ellipseIn: CGRect(x: point.x-r, y: point.y-r, width: r*2, height: r*2))
                            }
                            if selected != nil {
                                var marker = Path()
                                marker.move(to: CGPoint(x: point.x, y: 0))
                                marker.addLine(to: CGPoint(x: point.x, y: size.height))
                                ctx.stroke(marker, with: .color(.primary.opacity(0.5)), lineWidth: 0.8)
                                ctx.fill(dot(4), with: .color(scheme == .dark ? .white : .black))
                                ctx.fill(dot(2.5), with: .color(scheme == .dark ? Color(white: 0.18) : .white))
                            } else if !paused {
                                ctx.fill(dot(2), with: .color(tint))
                            }
                            for center in plot.pauseCenters(current: markers.pause, in: size) {
                                ctx.fill(Path(ellipseIn: CGRect(x: center.x-6, y: center.y-6, width: 12, height: 12)),
                                         with: .color(tint))
                                for dx: CGFloat in [-2.5, 0.75] {
                                    ctx.fill(Path(roundedRect: CGRect(x: center.x+dx, y: center.y-2.8,
                                                                      width: 1.75, height: 5.6), cornerRadius: 0.6),
                                             with: .color(scheme == .dark ? .black : .white))
                                }
                            }
                        }
                    }
                    .clipped()
                    .contentShape(Rectangle())
                    .onContinuousHover { phase in
                        if case .active(let p) = phase {
                            hover = Sample.age(at: p.x, width: geo.size.width)
                        } else { hover = nil }
                    }
                    .onDisappear { hover = nil }
                }.frame(height: height)
            }
        }
        .task(id: TraceKey(frame: frame, viewport: history)) {
            let frame = allTime ? frame.fittedTimeline(minimumGap: allowedGap) : frame
            let prior = viewport
            viewport = history
            guard !reduced, let old = target, !old.line.isEmpty, !frame.line.isEmpty else {
                target = frame
                started = nil
                previous = nil
                return
            }
            let t = started.map { min(1, max(0, Date().timeIntervalSince($0)/duration)) } ?? 1
            let displayed = draw(old, t*t*(3-2*t))
            slide = 0
            if let history, let prior, history.source == prior.source,
               history.pages > 1, abs(history.page - prior.page) == 1 {
                slide = history.page > prior.page ? 1 : -1
                previous = displayed
                target = frame
            } else {
                let next = history == nil && !allTime ? frame.extendingEdge(from: displayed) : frame
                var origins = allTime && displayed.line.count == next.line.count
                    ? displayed.line : GraphPoint.origins(from: displayed.line, to: next.line)
                if let history, let prior, prior.end > prior.start, history.zoomed {
                    origins = next.line.map {
                        GraphPoint(age: 60 * (prior.end - $0.at) / (prior.end - prior.start),
                                   value: $0.value, at: $0.at)
                    }
                }
                previous = GraphFrame(line: origins, top: displayed.top,
                                      pauses: next.pauseOrigins(from: displayed, zoom: history?.zoomed == true ? prior : nil))
                target = next
            }
            started = Date()
            do { try await Task.sleep(nanoseconds: UInt64(duration * 1e9) + 10_000_000) } catch { return }
            started = nil
            previous = nil
        }
        .opacity(appeared || reduced ? 1 : 0)
        .onAppear { withAnimation(reduced ? nil : .easeOut(duration: 0.22)) { appeared = true } }
    }

    private var localMean: String? {
        // The compact monitor has no database rollup. Weight its last
        // minute by elapsed time and skip holes, as the plot does.
        guard range == nil, let first = job.graph.first else { return nil }
        var duration = 0.0, total = 0.0
        for (a, b) in zip(job.graph, job.graph.dropFirst()) {
            let span = a.age - b.age
            guard span > 0, span <= 6 else { continue }
            duration += span
            total += span * (a.value + b.value) / 2
        }
        return rate(duration == 0 ? first.value : total / duration)
    }
}

// Animate glyphs only. The displayed string, accessibility label and graph
// always refer to a real report from the worker.
struct PreparingTransfer: View {
    let en: Bool
    var body: some View {
        HStack(spacing: 8) {
            ProgressView().controlSize(.small)
            Text(en ? "Preparing download…" : "Готовим загрузку…")
        }.foregroundStyle(.secondary).font(.system(size: 12))
    }
}

struct RollingRate: View {
    let value: String
    var fraction: Double? = nil
    @Environment(\.accessibilityReduceMotion) private var reduced

    private var transition: ContentTransition {
        if reduced { return .identity }
        if #available(macOS 14, *), let fraction { return .numericText(value: fraction * 100) }
        return .numericText()
    }

    var body: some View {
        Text(value).monospacedDigit().lineLimit(1)
            .contentTransition(transition)
            .animation(reduced ? nil : .easeInOut(duration: 0.22), value: value)
    }
}

struct FileTitle: View {
    let text: String
    var select: (() -> Void)? = nil
    var onResize: () -> Void = {}
    @State private var expanded = false
    @Environment(\.accessibilityReduceMotion) private var reduced

    var body: some View {
        Button {
            if let select { select(); return }
            withAnimation(reduced ? nil : .easeInOut(duration: 0.23)) { expanded.toggle() }
            onResize()
        } label: {
            VStack(alignment: .leading, spacing: 0) {
                if expanded {
                    Text(text).fixedSize(horizontal: false, vertical: true).transition(.opacity)
                } else {
                    let title = Text(text.replacingOccurrences(of: "\n", with: " ")).lineLimit(1).fixedSize(horizontal: false, vertical: true)
                    ViewThatFits(in: .horizontal) {
                        title.fixedSize()
                        title.hidden().frame(maxWidth: .infinity).overlay(alignment: .leading) {
                            title.fixedSize()
                        }.mask(LinearGradient(stops: [.init(color: .black, location: 0.85),
                                                      .init(color: .clear, location: 1)],
                                              startPoint: .leading, endPoint: .trailing))
                    }.transition(.opacity)
                }
            }.multilineTextAlignment(.leading).frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
        }.buttonStyle(Press()).help(text).accessibilityLabel(text)
            .onChange(of: text) { _ in expanded = false }
            .onChange(of: select != nil) { choosing in if choosing { expanded = false } }
            .onDisappear { expanded = false }
    }
}

struct ClassicBar: View {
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
                Text(model.editingViewing ? model.tr("При просмотре", "While watching") : model.tr("При загрузке", "During transfer")).foregroundStyle(.secondary)
                Spacer()
                Text(model.example).monospacedDigit().fontWeight(.medium)
            }.font(.callout).lineLimit(1).minimumScaleFactor(0.75)
            rows($model.layout.indicators, top: true)
            Text(model.tr("В окне Flow", "In the popover")).font(.system(size: 12, weight: .medium))
            rows($model.layout.sections, top: false)
            Text(model.tr("Перетащите строки или используйте стрелки.", "Drag rows or use the arrows."))
                .foregroundStyle(.secondary).font(.caption)
            if !model.editingViewing, #available(macOS 14.0, *) {
                HStack {
                    Text(model.tr("Индикатор загрузки", "Progress bar"))
                    Spacer()
                    Menu {
                        ForEach(Preferences.heights, id: \.self) { height in
                            Button {
                                model.prefs.progressHeight = height
                                model.persist()
                            } label: {
                                if model.prefs.barHeight == height { Label(barTitle(height), systemImage: "checkmark") }
                                else { Text(barTitle(height)) }
                            }
                        }
                    } label: {
                        MenuChoiceLabel(title: barTitle(model.prefs.barHeight))
                    }.menuStyle(.button).buttonStyle(Press()).menuIndicator(.hidden)
                }.font(.callout)
            }
            if model.failure { Text(model.tr("Не удалось сохранить", "Could not save")).foregroundStyle(.red) }
            HStack(spacing: 15) {
                Button(model.tr("Сбросить", "Reset")) {
                    if model.editingViewing { model.prefs.viewing = PlaybackLayout() }
                    else { model.prefs = Preferences(playback: model.prefs.playback) }
                    model.persist()
                }
                Button(model.tr("Закрыть Flow", "Quit Flow")) { model.send("quit") }
                    .disabled(model.hub.page?.installation != nil)
                    .help(model.tr("Чтобы вернуться, откройте Flow из «Программ»", "Reopen Flow from Applications"))
                Spacer()
                Button { model.settings = false } label: {
                    Text(model.tr("Готово", "Done")).padding(.horizontal, 14).frame(height: 27)
                        .contentShape(Capsule())
                }.glass().keyboardShortcut(.defaultAction)
            }.buttonStyle(Press())
        }
    }
    private func barTitle(_ height: Int) -> String {
        let style = height == 5 ? model.tr("Полоска", "Classic") : model.tr("Частицы", "Particles")
        return style + " · \(height) " + model.tr("пт", "pt")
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
                    let visible = !model.layout.hidden.contains(key)
                    let required = top && visible && keys.filter { !model.layout.hidden.contains($0) }.count == 1
                    let check = Binding(get: { !model.layout.hidden.contains(key) }, set: { on in
                        guard !required else { return }
                        if on { model.layout.hidden.remove(key) } else { model.layout.hidden.insert(key) }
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

enum LocalDrop {
    private static func local(_ url: URL) -> String? {
        guard url.isFileURL, ["", "localhost"].contains(url.host ?? ""),
              url.path.hasPrefix("/"), url.path.rangeOfCharacter(from: .newlines) == nil else { return nil }
        return url.path
    }

    static func files(_ board: NSPasteboard) -> [String]? {
        guard board.availableType(from: [.fileURL]) != nil,
              let items = board.pasteboardItems, !items.isEmpty else { return nil }
        guard items.count <= 100 else { return [] }
        let paths = items.compactMap { $0.string(forType: .fileURL).flatMap(URL.init(string:)).flatMap(local) }
        return paths.count == items.count ? paths : []
    }

    // Finder grants access during the drop callback. Start ALL loads before
    // returning to AppKit and restore the original order on completion.
    @MainActor static func load(_ providers: [NSItemProvider], finish: @escaping ([String]) -> Void) {
        guard (1...100).contains(providers.count) else { finish([]); return }
        var paths = [String?](repeating: nil, count: providers.count)
        var remaining = paths.count
        for (index, provider) in providers.enumerated() {
            provider.loadDataRepresentation(forTypeIdentifier: UTType.fileURL.identifier) { data, _ in
                let path = data.flatMap { URL(dataRepresentation: $0, relativeTo: nil) }.flatMap(local)
                DispatchQueue.main.async {
                    paths[index] = path
                    remaining -= 1
                    if remaining == 0 { finish(paths.contains(nil) ? [] : paths.compactMap { $0 }) }
                }
            }
        }
    }
}

private struct FlowBrand: View {
    let theme: MenuTheme?
    var body: some View {
        HStack(spacing: 8) {
            Mark(theme: theme).frame(width: 26, height: 19)
            Text("Flow").font(.system(size: 14, weight: .medium))
        }.fixedSize()
    }
}

struct MenuChoiceLabel: View {
    let title: String
    var lines = 1

    var body: some View {
        HStack(spacing: 7) {
            Text(title).lineLimit(lines).minimumScaleFactor(lines == 1 ? 0.9 : 1)
                .truncationMode(.middle).multilineTextAlignment(.leading)
            Image(systemName: "chevron.up.chevron.down").font(.system(size: 10, weight: .medium))
                .foregroundStyle(.primary.opacity(0.8))
        }.padding(.horizontal, 11).frame(minHeight: 28).contentShape(Capsule())
            .background(.primary.opacity(0.085), in: Capsule())
    }
}

// The native indicator editor and the controller-backed forms share one level
// of navigation. Changing a category must not add another Back destination.
struct SettingsHeader: View {
    @ObservedObject var model: Model
    @ObservedObject var hub: Workspace

    private var settingsSections: [(String, String)] {
        [("menu", model.tr("Меню и окно Flow", "Menu bar and window")),
         ("viewing", model.tr("Просмотр", "Playback")),
         ("look", model.tr("Оформление", "Appearance")), ("downloads", model.tr("Загрузки", "Downloads")),
         ("torrents", model.tr("Торренты", "Torrents")),
         ("video", model.tr("Видео и звук", "Video and audio")), ("skip", "Flow Skip"),
         ("strips", model.tr("Предпросмотр кадров", "Frame previews")),
         ("cache", model.tr("Кэш", "Cache")),
         ("folders", model.tr("Папки и имена", "Folders and names")),
         ("space", model.tr("Место на диске", "Storage")), ("system", model.tr("Фоновая работа", "Background")),
         ("updates", model.tr("Обновления", "Updates")), ("tools", model.tr("YouTube и диагностика", "YouTube & Diagnostics"))]
    }

    private var selection: String {
        if model.settings { return model.editingViewing ? "viewing" : "menu" }
        return hub.openingSection ?? hub.page?.field("prefs-picker")?.facts?["section"] ?? "look"
    }

    var body: some View {
        let sections = settingsSections
        let title = sections.first { $0.0 == selection }?.1 ?? model.tr("Настройки", "Settings")
        HStack(spacing: 8) {
            FlowBrand(theme: model.panelTheme)
            Spacer(minLength: 0)
            Menu {
                ForEach(sections, id: \.0) { section in
                    if section.0 == "downloads" || section.0 == "updates" { Divider() }
                    Button {
                        guard selection != section.0 else { return }
                        if section.0 == "menu" || section.0 == "viewing" {
                            if !model.settings { hub.goBack() }
                            model.editingViewing = section.0 == "viewing"
                            model.settings = true
                        } else {
                            hub.show("settings", section: section.0)
                            model.settings = false
                        }
                    } label: {
                        if selection == section.0 { Label(section.1, systemImage: "checkmark") }
                        else { Text(section.1) }
                    }
                }
            } label: {
                MenuChoiceLabel(title: title)
            }.menuStyle(.button).buttonStyle(Press()).menuIndicator(.hidden)
                .accessibilityLabel(model.tr("Раздел настроек", "Settings category")).accessibilityValue(title)
            Button {
                if model.settings { model.settings = false } else { hub.goBack() }
            } label: {
                Image(systemName: "chevron.backward").frame(width: 26, height: 26).contentShape(Circle())
            }.buttonStyle(Press()).glass().help(model.tr("Назад", "Back"))
                .accessibilityLabel(model.tr("Назад", "Back"))
        }
    }
}

private struct Dashboard: View {
    @ObservedObject var hub: Workspace
    @ObservedObject var model: Model
    @Environment(\.colorScheme) private var scheme
    @Environment(\.accessibilityReduceMotion) private var reduced
    var tint: Color {
        if let theme = model.panelTheme { return theme.accent(for: scheme) }
        return scheme == .dark ? Color(red: 0.76, green: 0.87, blue: 0.63) : Color(red: 0.18, green: 0.44, blue: 0.25)
    }
    var pageTransition: AnyTransition {
        reduced ? .identity : .opacity
    }

    var body: some View {
        ZStack(alignment: .topLeading) {
            if hub.route.isEmpty || model.settings {
                compact.transition(pageTransition)
            } else {
                WorkspaceView(model: model, hub: hub, tint: tint).transition(pageTransition)
            }
        }
        .environment(\.progressHeight, model.prefs.barHeight)
        .animation(reduced ? nil : .easeInOut(duration: 0.23), value: hub.route.isEmpty)
        .animation(reduced ? nil : .easeInOut(duration: 0.18), value: model.settings)
        .font(.system(size: 13)).padding(.horizontal, 17).padding(.vertical, 15)
        .frame(width: 334).fixedSize(horizontal: false, vertical: hub.route.isEmpty || model.settings)
        .frame(minHeight: 0, maxHeight: .infinity, alignment: .top)
        .panelDust()
        .overlay {
            if hub.fileTarget, hub.page?.modal.isEmpty != false {
                VStack(spacing: 10) {
                    Image(systemName: "arrow.down.doc").font(.system(size: 25)).foregroundStyle(tint)
                    Text(model.tr("Отпустите, чтобы добавить", "Drop to add")).font(.body)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 20))
                .padding(6).allowsHitTesting(false).transition(pageTransition)
            }
        }
        .animation(reduced ? nil : .easeInOut(duration: 0.16), value: hub.fileTarget)

        .tint(tint)
        .foregroundStyle(ink)
        .animation(reduced ? nil : .easeInOut(duration: 0.26), value: tint)
        .onDrop(of: [UTType.fileURL], isTargeted: Binding(get: { hub.fileTarget }, set: hub.dragTarget)) { providers in
            guard hub.page?.modal.isEmpty != false, hub.panel?.choosing != true else { return false }
            hub.dragTarget(false)
            LocalDrop.load(providers) { paths in
                model.settings = false
                hub.offer(paths)
            }
            return true
        }
    }

    var compact: some View {
        VStack(alignment: .leading, spacing: 12) {
            if model.settings {
                SettingsHeader(model: model, hub: hub)
            } else {
                HStack(spacing: 8) {
                    if hub.playing == nil {
                        FlowBrand(theme: model.panelTheme)
                    } else {
                        Mark(theme: model.panelTheme).frame(width: 26, height: 19).accessibilityLabel("Flow")
                    }
                    YouTubeShortcut(model: model, hub: hub)
                    if hub.playing == nil {
                        Spacer(minLength: 0)
                        if let job = model.current {
                            Text(job.stage).foregroundStyle(.secondary).lineLimit(1).font(.system(size: 12))
                        }
                    }
                    HeaderActions(model: model, hub: hub, tint: tint)
                }
            }
            ZStack(alignment: .topLeading) {
                if model.settings {
                    Editor(tint: tint, model: model).id(model.editingViewing).transition(pageTransition)
                } else {
                    monitor.transition(pageTransition)
                }
            }
            .animation(reduced ? nil : .easeInOut(duration: 0.18), value: model.settings)
        }
    }

    private func completion(_ event: TransferEffect) -> some View {
        FinishNotice(title: event.title, tint: tint, en: model.data.en).id(event.id)
            .onAppear { model.requestFit.send() }
            .onDisappear { model.requestFit.send() }
            .transition(pageTransition)
    }

    var monitor: some View {
        VStack(alignment: .leading, spacing: 12) {
            if model.data.problem || model.failure {
                Text(model.tr("Проверьте состояние очереди в Flow.", "Check the queue in Flow.")).foregroundStyle(.orange)
            }
            TransferFeedback(effects: hub.effects) { _, finished in
                if let job = model.current {
                    VStack(alignment: .leading, spacing: 12) {
                        if let finished, !model.data.problem { completion(finished) }
                        FileTitle(text: job.title, onResize: { model.requestFit.send() }).font(.system(size: 14)).id(job.id)
                        ForEach(model.prefs.sections, id: \.self) { key in
                            if !model.prefs.hidden.contains(key) { section(key, job) }
                        }
                    }.transition(pageTransition)
                } else if let finished, !model.data.problem {
                    completion(finished)
                } else if !model.data.problem {
                    VStack(alignment: .leading, spacing: 5) {
                        Text(model.tr("Очередь пуста", "The queue is empty")).font(.system(size: 14, weight: .medium))
                        Text(model.tr("Здесь появятся скорость и прогресс загрузки.", "Speed and progress will appear here."))
                            .font(.system(size: 12)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                    }.padding(.vertical, 5)
                        .transition(reduced ? .identity : .queueEmpty)
                }
            }
            Divider()
            HStack(spacing: 7) {
                shortcut("new", "plus", model.tr("Добавить", "Add"))
                shortcut("queue", "list.bullet", model.tr("Очередь", "Queue"))
                shortcut("library", "play", model.tr("Смотреть", "Watch"))
            }.font(.system(size: 12)).lineLimit(1).minimumScaleFactor(0.88)
        }.animation(reduced ? nil : .easeInOut(duration: 0.22), value: model.current?.state)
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
                let progress = model.progress(job)
                if let fraction = progress {
                    TransferBar(fraction: fraction, tint: tint, running: TransferBar.isLive(job.state), task: job.id + job.state)
                }
                HStack {
                    RollingRate(value: job.amount).foregroundStyle(.secondary)
                    Spacer()
                    RollingRate(value: Item.percent(progress, en: model.data.en), fraction: progress)
                }.monospacedDigit().font(.system(size: 12))
            }
        case "details":
            HStack(spacing: 4) {
                Image(systemName: job.state == "uploading" ? "arrow.up" : job.state == "processing" ? "gearshape" : "arrow.down")
                    .font(.system(size: 11)).foregroundStyle(.secondary)
                RollingRate(value: job.rate)
                Spacer()
                Image(systemName: "clock").font(.system(size: 11)).foregroundStyle(.secondary)
                RollingRate(value: job.eta).help(model.label("time"))
            }.monospacedDigit().lineLimit(1).minimumScaleFactor(0.86)
        case "chart":
            if !job.graph.isEmpty {
                SpeedGraph(model: model, job: job, tint: tint).id(job.id)
                    .transition(reduced ? .identity : .flowReveal)
            } else if ["analyzing", "downloading"].contains(job.state) {
                PreparingTransfer(en: model.data.en).frame(maxWidth: .infinity, minHeight: 68)
            }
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
                    .animation(reduced ? nil : .easeInOut(duration: 0.2), value: job.action)
            }
        default: EmptyView()
        }
    }
}

// A short-lived display clock for AppKit work. SwiftUI handles its own
// animations. Keep a timer fallback for macOS 13 and detached windows.
@MainActor final class MenuMotion: NSObject {
    private var invalidate: (() -> Void)?
    private var update: ((CGFloat) -> Void)?
    private var start: CFTimeInterval = 0
    private var duration: CFTimeInterval = 0
    var running: Bool { update != nil }

    func cancel() {
        invalidate?()
        invalidate = nil
        update = nil
    }

    func run(in window: NSWindow?, duration: CFTimeInterval, maxFPS: Int = 120, update: @escaping (CGFloat) -> Void) {
        cancel()
        self.update = update
        self.duration = duration
        start = CACurrentMediaTime()
        let fps = min(maxFPS, max(1, window?.screen?.maximumFramesPerSecond ?? 60))
        if #available(macOS 14, *), let window {
            let link = window.displayLink(target: self, selector: #selector(frame(_:)))
            let rate = Float(fps)
            link.preferredFrameRateRange = CAFrameRateRange(minimum: min(60, rate), maximum: rate, preferred: rate)
            invalidate = { link.invalidate() }
            link.add(to: .main, forMode: .common)
        } else {
            let timer = Timer(timeInterval: 1 / Double(fps), repeats: true) { [weak self] timer in
                MainActor.assumeIsolated {
                    guard let self else { timer.invalidate(); return }
                    self.advance(to: CACurrentMediaTime())
                }
            }
            invalidate = { timer.invalidate() }
            RunLoop.main.add(timer, forMode: .common)
        }
        // Sleep or occlusion can suspend display callbacks. Complete only
        // this run, never a replacement started by another click.
        let stamp = start
        DispatchQueue.main.asyncAfter(deadline: .now() + duration + 0.05) { [weak self] in
            guard let self, self.start == stamp else { return }
            self.advance(to: CACurrentMediaTime())
        }
    }

    @available(macOS 14, *)
    @objc private func frame(_ link: CADisplayLink) { advance(to: link.targetTimestamp) }

    private func advance(to time: CFTimeInterval) {
        guard let update else { return }
        let t = max(0, min(1, (time - start) / duration))
        if t == 1 { cancel() }
        update(t*t*(3 - 2*t))
    }
}

@MainActor final class MenuPanel: NSPanel {
    var choosing = false
    var onDismiss: () -> Void = {}
    private var closing: UUID?
    var presented: Bool { isVisible && closing == nil }
    // AppKit can keep isVisible set after WindowServer has parked the
    // window on another Space. Inspect only our own window, after its fade.
    var onScreen: Bool {
        guard presented, alphaValue > 0, isOnActiveSpace,
              NSScreen.screens.contains(where: { $0.frame.intersects(frame) }) else { return false }
        guard windowNumber > 0, let records = CGWindowListCopyWindowInfo(
            .optionIncludingWindow, CGWindowID(windowNumber)) as? [[String: Any]],
              let record = records.first else { return occlusionState.contains(.visible) }
        return record[kCGWindowIsOnscreen as String] as? Bool == true
    }

    var growthRoom: CGFloat { max(0, min(588, (screen?.visibleFrame.height ?? 720) - 32) - frame.height) }
    private let resize = MenuMotion()
    private var startHeight: CGFloat = 0
    private var endHeight: CGFloat = 0
    private var reduced: Bool {
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion { return true }
        // Window fades and frame callbacks can stall until the display wakes.
        let number = screen?.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? CGDirectDisplayID
        return CGDisplayIsAsleep(number ?? CGMainDisplayID()) != 0
    }
    override var canBecomeKey: Bool { true }
    override func cancelOperation(_ sender: Any?) { orderOut(nil) }

    // Accessory apps have no Edit menu to forward standard field-editor commands.
    static func editAction(_ event: NSEvent) -> Selector? {
        guard event.modifierFlags.intersection([.command, .control, .option, .shift]) == .command else { return nil }
        // Russian input sends "м" for the physical V key. Prefer a Latin
        // equivalent where available, then fall back to the hardware key.
        let actions = ["a": #selector(NSText.selectAll(_:)), "v": #selector(NSText.paste(_:)),
                       "c": #selector(NSText.copy(_:)), "x": #selector(NSText.cut(_:))]
        if let key = event.charactersIgnoringModifiers?.lowercased(), let action = actions[key] { return action }
        return actions[[0: "a", 9: "v", 8: "c", 7: "x"][Int(event.keyCode)] ?? ""]
    }

    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        if let editor = firstResponder as? NSTextView, let action = Self.editAction(event) {
            return editor.tryToPerform(action, with: nil)
        }
        return super.performKeyEquivalent(with: event)
    }
    override func orderOut(_ sender: Any?) {
        let notify = presented
        freezeHeight()
        super.orderOut(sender)
        contentView?.layer?.removeAnimation(forKey: "panel")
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
        animateSurface(opening: false, duration: 0.145)
        NSAnimationContext.runAnimationGroup { context in
            context.duration = 0.145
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
        followingFold = false
        resize.cancel()
        endHeight = frame.height
    }

    // Only the lower edge moves. Never let a new width of the status text
    // move an open panel out from under the user's mouse.
    // Coalesce SwiftUI's intermediate measurements to one resize per display
    // tick. The disclosure is already eased, so apply its latest size directly.
    private(set) var followingFold = false

    func followFold(height: CGFloat) {
        guard presented, height > 0 else { return }
        endHeight = height
        if followingFold && resize.running { return }
        followingFold = true
        resize.run(in: self, duration: FoldMotion.duration + 0.08) { [weak self] _ in
            guard let self, self.followingFold, self.presented else { return }
            self.setHeight(self.endHeight)
        }
    }

    func fit(height: CGFloat) {
        guard presented, height > 0 else { return }
        if followingFold {
            resize.cancel()
            followingFold = false
            setHeight(endHeight)
        }
        guard height != endHeight else { return }
        if resize.running, (height - frame.height) * (endHeight - startHeight) >= 0 {
            endHeight = height
            return
        }
        freezeHeight()
        startHeight = frame.height
        endHeight = height
        guard abs(height - startHeight) > 2, !reduced else {
            setHeight(height)
            return
        }
        resize.run(in: self, duration: 0.235) { [weak self] eased in
            guard let self else { return }
            self.setHeight(self.startHeight + (self.endHeight - self.startHeight) * eased)
        }
    }

    private func setHeight(_ height: CGFloat) {
        let h = height.rounded()
        guard frame.height != h else { return }
        setFrame(NSRect(x: frame.minX, y: frame.maxY-h, width: frame.width, height: h), display: false)
    }

    // The host may not have placed a newly created status item yet. Only
    // an actual click tells us which copy of the menu bar was used.
    static func statusAnchor(_ button: NSStatusBarButton) -> (NSScreen, NSRect)? {
        guard let window = button.window, !button.bounds.isEmpty else { return nil }
        let rect = window.convertToScreen(button.convert(button.bounds, to: nil))
        guard let screen = NSScreen.screens.first(where: {
            $0.frame.contains(NSPoint(x: rect.midX, y: rect.midY)) &&
            abs($0.frame.maxY - rect.maxY) <= max(10, $0.safeAreaInsets.top)
        }) else { return nil }
        return (screen, rect)
    }

    private var pivotX: CGFloat = 0

    private func place(_ size: CGSize, on screen: NSScreen, below anchor: NSRect) {
        let visible = screen.visibleFrame.insetBy(dx: 6, dy: 6)
        let x = min(max(visible.minX, (anchor.midX - size.width/2).rounded()), visible.maxX - size.width)
        let y = max(visible.minY, min(visible.maxY, anchor.minY - 5) - size.height)
        pivotX = anchor.midX - x
        let next = NSRect(origin: NSPoint(x: x, y: y), size: size)
        if frame != next { setFrame(next, display: true) }
    }

    func alignToStatus(_ button: NSStatusBarButton) {
        guard presented, !choosing, attachedSheet == nil, let (screen, rect) = Self.statusAnchor(button) else { return }
        place(frame.size, on: screen, below: rect)
    }

    // Scale the whole glass layer around its top edge. The window itself
    // keeps its final layout and hit area throughout both animations.
    private func animateSurface(opening: Bool, duration: Double) {
        guard let layer = contentView?.layer else { return }
        let x = pivotX - layer.bounds.width * layer.anchorPoint.x
        let y = layer.bounds.height * ((layer.superlayer?.isGeometryFlipped == true ? 0 : 1) - layer.anchorPoint.y)
        let scale: CGFloat = opening ? 0.32 : 0.38
        var small = CATransform3DMakeScale(scale, scale, 1)
        small.m41 = x * (1 - scale)
        small.m42 = y * (1 - scale)
        let motion = CABasicAnimation(keyPath: "transform")
        let current = layer.animation(forKey: "panel") == nil ? nil : layer.presentation()?.transform
        motion.fromValue = NSValue(caTransform3D: current ?? (opening ? small : CATransform3DIdentity))
        motion.toValue = NSValue(caTransform3D: opening ? CATransform3DIdentity : small)
        motion.duration = duration
        motion.timingFunction = opening ? CAMediaTimingFunction(controlPoints: 0.16, 0.83, 0.24, 1)
                                        : CAMediaTimingFunction(controlPoints: 0.45, 0, 0.86, 0.55)
        motion.isRemovedOnCompletion = opening
        motion.fillMode = .forwards
        layer.add(motion, forKey: "panel")
    }

    func present(_ size: CGSize, below button: NSStatusBarButton, fromClick: Bool = false) {
        let pointer = NSEvent.mouseLocation
        let clicked = fromClick ? NSScreen.screens.first {
            $0.frame.contains(pointer) && $0.frame.maxY - pointer.y <= NSStatusBar.system.thickness + $0.safeAreaInsets.top + 2
        } : nil
        let known = Self.statusAnchor(button)
        guard size.height > 0, let screen = clicked ?? known?.0 ?? NSScreen.main else { return }
        let fallbackX = clicked == nil ? screen.visibleFrame.maxX - size.width / 2 - 6 : pointer.x
        var anchor = NSRect(x: fallbackX, y: min(screen.visibleFrame.maxY, screen.frame.maxY - NSStatusBar.system.thickness),
                            width: 0, height: 0)
        if let (_, rect) = known, clicked == nil || rect.insetBy(dx: -6, dy: -6).contains(pointer) { anchor = rect }
        endHeight = ceil(size.height)
        place(CGSize(width: size.width, height: endHeight), on: screen, below: anchor)
        let reversing = closing != nil
        closing = nil
        ignoresMouseEvents = false
        let animate = !reduced
        if !reversing || !animate { alphaValue = animate ? 0 : 1 }
        makeKeyAndOrderFront(button)
        if animate {
            animateSurface(opening: true, duration: 0.27)
            NSAnimationContext.runAnimationGroup { context in
                context.duration = 0.15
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

// IINA exposes plugin preferences, but not its own control bar to JavaScript.
// Pass only layout numbers into Flow Skip's private @data directory. The
// player creates that directory; never create or edit IINA's preferences.
struct FlowSkipLayout: Codable, Equatable {
    let mode: Int
    let x, y: Double
    var delay = 2.5

    static func current(_ value: (String) -> NSNumber?) -> Self {
        let mode = value("oscPosition")?.intValue ?? 0
        func fraction(_ name: String, _ fallback: Double) -> Double {
            guard let n = value(name)?.doubleValue, (0...1).contains(n) else { return fallback }
            return n
        }
        let automatic = value("enableControlBarAutoHide")?.boolValue ?? true
        let delay = value("controlBarAutoHideTimeout")?.doubleValue ?? 2.5
        return Self(mode: (0...2).contains(mode) ? mode : 0,
                    x: fraction("controlBarPositionHorizontal", 0.5),
                    y: fraction("controlBarPositionVertical", 0.1),
                    delay: automatic ? min(600, max(0.1, delay)) : 0)
    }

    // IINA can replace the plugin's data directory while the menu stays
    // alive. An unchanged layout in memory does not mean the file survived.
    func publish(to folder: URL, previous: Self?) throws -> Bool {
        let target = folder.appendingPathComponent("layout.json")
        let fm = FileManager.default
        guard previous != self || !fm.fileExists(atPath: target.path) else { return true }
        guard folder.resolvingSymlinksInPath().path == folder.path,
              fm.fileExists(atPath: folder.path) else { return false }
        try JSONEncoder().encode(self).write(to: target, options: .atomic)
        return true
    }

    static func observe() -> DispatchSourceTimer {
        let queue = DispatchQueue(label: "flow.skip.layout", qos: .utility)
        let timer = DispatchSource.makeTimerSource(queue: queue)
        let folder = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(
            "Library/Application Support/com.colliderli.iina/plugins/.data/com.flow.manager.skip")
        var saved: Self?
        timer.setEventHandler {
            guard !NSRunningApplication.runningApplications(withBundleIdentifier: "com.colliderli.iina").isEmpty,
                  FileManager.default.fileExists(atPath: folder.path) else { saved = nil; return }
            let layout = current { CFPreferencesCopyAppValue($0 as CFString, "com.colliderli.iina" as CFString) as? NSNumber }
            saved = (try? layout.publish(to: folder, previous: saved)) == true ? layout : nil
        }
        timer.schedule(deadline: .now(), repeating: 1, leeway: .milliseconds(200))
        timer.resume()
        return timer
    }
}

// A status item draws a template image, so SwiftUI's numericText transition
// isn't available here. Match digits by place, even when 12.1 becomes 12.
private struct IndicatorRoll {
    private struct Column {
        let old, new: NSAttributedString
        let oldWidth, newWidth, travel: CGFloat
    }
    private var columns = [Column]()

    // pretty_bytes changes scale monotonically. At 999 KB/s → 1 MB/s
    // the displayed number falls but every changing wheel turns up.
    private static func scale(_ unit: String) -> Int {
        switch unit {
        case " KB/s", " КБ/с": return 1
        case " MB/s", " МБ/с": return 2
        case " GB/s", " ГБ/с": return 3
        case " TB/s", " ТБ/с": return 4
        case " PB/s", " ПБ/с": return 5
        default: return 0
        }
    }

    init(_ before: String, _ after: String, label: (String) -> NSAttributedString) {
        func append(_ a: String, _ b: String, travel: CGFloat = 0) {
            let old = label(a), new = a == b ? old : label(b)
            columns.append(Column(old: old, new: new, oldWidth: old.size().width,
                                  newWidth: new.size().width, travel: travel))
        }
        func parts(_ text: String) -> (whole: [String], fraction: [String], value: Double) {
            let digits = text.drop(while: { $0 == "≈" })
            let whole = digits.prefix(while: \.isNumber)
            let value = Double(digits.replacingOccurrences(of: ",", with: ".")) ?? 0
            return (whole.reversed().map(String.init), digits.dropFirst(whole.count).map(String.init), value)
        }
        let old = before.components(separatedBy: "  ")
        let new = after.components(separatedBy: "  ")
        // The origin already has current values for non-rolling fields.
        // Compare each number separately: speed may fall as progress rises.
        for (index, pair) in zip(old, new).enumerated() {
            if index > 0 { append("  ", "  ") }
            let (a, b) = pair
            guard a != b else { append(a, b); continue }
            let from = Delegate.indicatorParts(a), to = Delegate.indicatorParts(b)
            let left = parts(from.digits), right = parts(to.digits)
            let rising = (Self.scale(from.unit), left.value) < (Self.scale(to.unit), right.value)
            let travel: CGFloat = rising ? 13 : -13
            if a.hasPrefix("≈") || b.hasPrefix("≈") {
                append(a.hasPrefix("≈") ? "≈" : "", b.hasPrefix("≈") ? "≈" : "")
            }
            for i in (0..<max(left.whole.count, right.whole.count)).reversed() {
                append(i < left.whole.count ? left.whole[i] : "",
                       i < right.whole.count ? right.whole[i] : "", travel: travel)
            }
            for i in 0..<max(left.fraction.count, right.fraction.count) {
                append(i < left.fraction.count ? left.fraction[i] : "",
                       i < right.fraction.count ? right.fraction[i] : "", travel: i == 0 ? 0 : travel)
            }
            // Even at KB/s → MB/s the common suffix stays pinned.
            let shared = zip(from.unit.reversed(), to.unit.reversed()).prefix { $0 == $1 }.count
            if from.unit != to.unit {
                append(String(from.unit.dropLast(shared)), String(to.unit.dropLast(shared)))
            }
            append(String(to.unit.suffix(shared)), String(to.unit.suffix(shared)))
        }
    }

    func draw(in context: CGContext, right: CGFloat, y: CGFloat, blend: CGFloat) {
        var oldX = right, newX = right
        for column in columns.reversed() {
            oldX -= column.oldWidth
            newX -= column.newWidth
            let x = oldX + (newX - oldX) * blend
            if column.old === column.new {
                context.setAlpha(1)
                column.new.draw(at: NSPoint(x: x, y: y))
            } else if column.old.length == 0 || column.new.length == 0 {
                // Reserve full spacing for adjacent entering or retiring digits.
                // Fade them while the remaining columns slide into place.
                let entering = column.old.length == 0
                let phase = entering ? blend : 1 - blend
                let shift = (entering ? -1 : 1) * (1 - phase) * column.travel
                let origin = column.travel == 0 ? x : (entering ? newX : oldX)
                context.setAlpha(phase * phase)
                (entering ? column.new : column.old).draw(at: NSPoint(x: origin, y: y + shift))
            } else {
                context.setAlpha(1 - blend)
                column.old.draw(at: NSPoint(x: x, y: y + blend * column.travel))
                context.setAlpha(blend)
                column.new.draw(at: NSPoint(x: x, y: y - (1 - blend) * column.travel))
            }
        }
    }
}

@MainActor final class Delegate: NSObject, NSApplicationDelegate {
    let model = Model(file: URL(fileURLWithPath: FileManager.default.currentDirectoryPath).appendingPathComponent("menu.json"))
    private(set) var panel = MenuPanel(contentRect: NSRect(x: 0, y: 0, width: 334, height: 180),
                                       styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
    private var visibilityCheck: Task<Void, Never>?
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
    private var presentationRequests: DispatchSourceFileSystemObject?

    // Finder only requests "show". No links, paths or actions come from other apps.
    private func listenForLaunches() {
        let directory = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
            .appendingPathComponent("menu-actions", isDirectory: true)
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let fd = Darwin.open(directory.path, O_EVTONLY | O_DIRECTORY | O_NOFOLLOW)
        guard fd >= 0 else { return }
        let source = DispatchSource.makeFileSystemObjectSource(fileDescriptor: fd, eventMask: .write, queue: .main)
        let request = directory.appendingPathComponent("present")
        let present = { [weak self] in
            guard let self, let stamp = try? request.resourceValues(forKeys: [.contentModificationDateKey]).contentModificationDate,
                  Darwin.unlink(request.path) == 0, abs(stamp.timeIntervalSinceNow) < 45 else { return }
            if Darwin.unlink(directory.appendingPathComponent("setup").path) == 0 {
                self.model.hub.show("new")
            }
            self.showFromLauncher()
        }
        source.setEventHandler(handler: present)
        source.setCancelHandler { Darwin.close(fd) }
        presentationRequests = source
        source.resume()
        present()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showFromLauncher()
        return false
    }

    private var launchPlacement: Task<Void, Never>?

    private func showFromLauncher() {
        guard !panel.choosing, panel.attachedSheet == nil else { return }
        NSApp.unhideWithoutActivation()
        if panel.presented {
            _ = restoreIfMissing()
            if let button = status.button { panel.alignToStatus(button) }
            panel.makeKeyAndOrderFront(nil)
            panel.orderFrontRegardless()
            return
        }
        launchPlacement?.cancel()
        launchPlacement = Task { @MainActor [weak self] in
            var previous: NSRect?
            for _ in 0..<18 {
                let rect = self?.status.button.flatMap { MenuPanel.statusAnchor($0)?.1 }
                if let rect, rect == previous { break }
                previous = rect
                do { try await Task.sleep(nanoseconds: 20_000_000) } catch { return }
            }
            guard let self, !self.panel.presented else { return }
            self.show(settings: false, fromLauncher: true)
            // A late layout pass after relaunch can move the entire status
            // cluster. Stop tracking once the launch has settled.
            for delay in [120, 250, 500] {
                do { try await Task.sleep(nanoseconds: UInt64(delay) * 1_000_000) } catch { return }
                if let button = self.status.button { self.panel.alignToStatus(button) }
            }
            self.launchPlacement = nil
        }
    }

    private func configurePanel() {
        panel.isReleasedWhenClosed = false
        panel.isMovable = false
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.hidesOnDeactivate = false
        panel.level = .popUpMenu
        panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .canJoinAllApplications]
        model.hub.panel = panel
        panel.install(host.view)
        panel.onDismiss = { [weak self] in self?.didClose() }
    }

    // One delayed check per opening. Keep the hosting controller, draft,
    // pending selections and outside-click monitor when replacing a lost panel.
    private func checkPresentation() {
        visibilityCheck?.cancel()
        visibilityCheck = Task { @MainActor [weak self] in
            do { try await Task.sleep(nanoseconds: 320_000_000) } catch { return }
            self?.visibilityCheck = nil
            self?.restoreIfMissing()
        }
    }

    #if FLOW_SMOKE
    // A simulated wake notification cannot wake the real test display.
    var simulatedAwake: Bool?
    #endif
    private var displayAwake: Bool {
        #if FLOW_SMOKE
        if let simulatedAwake { return simulatedAwake }
        #endif
        return CGDisplayIsAsleep(CGMainDisplayID()) == 0
    }

    @discardableResult private func restoreIfMissing() -> Bool {
        guard visibilityCheck == nil, panel.presented, !panel.choosing, panel.attachedSheet == nil,
              !panel.onScreen, let button = status.button, !NSApp.isHidden,
              displayAwake else { return false }
        let old = panel
        let size = measuredSize()
        old.onDismiss = {}
        old.orderOut(nil)
        host.view.removeFromSuperview()
        panel = MenuPanel(contentRect: NSRect(origin: .zero, size: size),
                          styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        configurePanel()
        panel.present(size, below: button)
        if !panel.presented { didClose(); scheduleRecovery() }
        return true
    }

    private var skipLayout: DispatchSourceTimer?
    func applicationDidFinishLaunching(_ notification: Notification) {
        #if !FLOW_SMOKE
        skipLayout = FlowSkipLayout.observe()
        #endif
        NSApp.setActivationPolicy(.accessory)
        configurePanel()
        // Hovering the chart never needs a window resize. Coalesce structural changes
        // and read the new height after SwiftUI has laid out the content.
        changes = Publishers.MergeMany([
            model.hub.$route.removeDuplicates().handleEvents(receiveOutput: { [weak self] _ in
                self?.panel.freezeHeight()
            }).map { _ in () }.eraseToAnyPublisher(),
            model.$data.filter { [weak self] _ in self?.model.hub.route.isEmpty == true }
                .map { _ in () }.eraseToAnyPublisher(),
            model.$settings.removeDuplicates().handleEvents(receiveOutput: { [weak self] _ in
                self?.panel.freezeHeight()
            }).map { _ in () }.eraseToAnyPublisher(),
            model.$editingViewing.map { _ in () }.eraseToAnyPublisher(),
            model.$selected.map { _ in () }.eraseToAnyPublisher(),
            model.requestFit.eraseToAnyPublisher(),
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
            if let self, self.panel.presented, !self.panel.choosing, self.panel.attachedSheet == nil,
               event.window !== self.panel && event.window !== self.status.button?.window && event.window?.level == .normal {
                self.panel.dismiss()
            }
            return event
        }) { local = monitor }
        #endif
        configureStatus()
        let workspace = NSWorkspace.shared.notificationCenter
        for notification in [NSWorkspace.didWakeNotification, NSWorkspace.screensDidWakeNotification,
                             NSWorkspace.sessionDidBecomeActiveNotification] {
            workspace.addObserver(self, selector: #selector(menuWoke(_:)), name: notification, object: nil)
        }
        model.onChange = { [weak self] in self?.update() }
        model.hub.progressChanged = { [weak self] in self?.update() }
        update()
        #if FLOW_SMOKE
        smoke(self)
        #else
        listenForLaunches()
        DispatchQueue.global(qos: .utility).async { [weak self] in
            while let line = readLine() {
                guard let value = try? JSONDecoder().decode(Snapshot.self, from: Data(line.utf8)) else { continue }
                DispatchQueue.main.async { [weak self] in self?.model.receive(value) }
            }
            DispatchQueue.main.async { NSApp.terminate(nil) }
        }
        #endif
    }

    private func configureStatus() {
        #if !FLOW_SMOKE
        status.autosaveName = "Flow"
        #endif
        if let button = status.button {
            button.target = self
            button.action = #selector(tapped)
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
            #if compiler(>=6.4)
            if #available(macOS 27, *) {
                // The menu bar host owns the pressed state from mouse-down
                // through dismissal. Never toggle twice for the same click.
                status.expandedInterfaceDelegate = self
                button.sendAction(on: .rightMouseUp)
            }
            #endif
            button.imagePosition = .imageOnly
            button.font = .monospacedDigitSystemFont(ofSize: 13, weight: .medium)
        }
    }

    // A wake can replace the menu bar host's scene while the process and
    // its lock are still alive. Renew only the item, keeping the controller,
    // drafts and downloads intact. Coalesce display, session and Mac wakes.
    private var recovery: Task<Void, Never>?
    private var pendingRecovery = false

    @objc func menuWoke(_ notification: Notification) { scheduleRecovery() }

    private func scheduleRecovery() {
        recovery?.cancel()
        recovery = Task { @MainActor [weak self] in
            do { try await Task.sleep(nanoseconds: 750_000_000) } catch { return }
            self?.renewStatus()
        }
    }

    private func renewStatus() {
        if panel.presented { restoreIfMissing() }
        guard !panel.presented, !panel.choosing, panel.attachedSheet == nil else {
            pendingRecovery = true
            return
        }
        pendingRecovery = false
        paintMotion.cancel()
        let old = status
        old.button?.target = nil
        old.button?.action = nil
        #if compiler(>=6.4)
        if #available(macOS 27, *) {
            old.expandedInterfaceDelegate = nil
            old.expandedInterfaceSession?.cancel()
        }
        #endif
        NSStatusBar.system.removeStatusItem(old)
        status = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        configureStatus()
        displayedTitle = nil
        visibleSource = nil
        update()
    }

    private let paintMotion = MenuMotion()
    private var visibleIndicators = [String]()
    private var visibleSource: String?
    private(set) var displayedTitle: String?

    // Percent signs are attached, rate units include a leading space.
    nonisolated static func indicatorParts(_ text: String) -> (digits: String, unit: String) {
        if text.hasSuffix("%") { return (String(text.dropLast()), "%") }
        guard let gap = text.lastIndex(of: " ") else { return (text, "") }
        return (String(text[..<gap]), String(text[gap...]))
    }

    // Retain only previous numeric readings. Time, state and unknown
    // values should update immediately without turning into digit columns.
    nonisolated static func rollOrigin(from previous: String, to title: String, fields: [String]) -> String? {
        let old = previous.components(separatedBy: "  ")
        var origin = title.components(separatedBy: "  ")
        guard old.count == fields.count, origin.count == fields.count else { return nil }
        var changed = false
        for i in fields.indices {
            switch fields[i] {
            case "percent", "speed", "readRate":
                guard old[i] != origin[i], old[i].contains(where: \.isNumber),
                      origin[i].contains(where: \.isNumber) else { continue }
                origin[i] = old[i]
                changed = true
            default: continue
            }
        }
        return changed ? origin.joined(separator: "  ") : nil
    }

    // Measure once per reading. Keep the target and all column positions
    // immutable for the lifetime of a display-link animation.
    func indicatorFrames(_ title: String, font: NSFont, previous: String?, rolling: Bool) -> (CGFloat) -> NSImage {
        func label(_ value: String) -> NSAttributedString {
            NSAttributedString(string: value, attributes: [.font: font, .foregroundColor: NSColor.black])
        }
        let next = label(title), old = label(previous ?? title)
        let size = title.isEmpty ? mark.size : next.size()
        let initial = old.size().width
        let roll = rolling ? IndicatorRoll(previous ?? title, title, label: label) : nil
        return { [mark] blend in
            let width = (title.isEmpty ? size.width : ceil(initial * (1-blend) + size.width * blend)) + 12
            let image = NSImage(size: NSSize(width: width, height: 20), flipped: false) { rect in
                if title.isEmpty {
                    mark.draw(in: rect.insetBy(dx: 6, dy: 2))
                    return true
                }
                guard let context = NSGraphicsContext.current?.cgContext else { return false }
                context.saveGState()
                defer { context.restoreGState() }
                let y = ((rect.height - size.height) / 2).rounded()
                if let roll {
                    roll.draw(in: context, right: rect.width - 6, y: y, blend: blend)
                } else {
                    let point = NSPoint(x: blend < 1 ? 6 : rect.width - 6 - size.width, y: y)
                    func draw(_ value: NSAttributedString, opacity: CGFloat) {
                        context.setAlpha(opacity)
                        guard value.string == "Ⅱ" else { value.draw(at: point); return }
                        NSColor.black.setFill()
                        let x = point.x + (value.size().width - 9) / 2
                        for edge in [x, x + 6] {
                            NSBezierPath(roundedRect: NSRect(x: edge, y: 4.5, width: 3, height: 11),
                                         xRadius: 1, yRadius: 1).fill()
                        }
                    }
                    if blend < 1 { draw(old, opacity: 1-blend) }
                    draw(next, opacity: blend)
                }
                return true
            }
            image.isTemplate = true
            return image
        }
    }

    func update() {
        guard let button = status.button, let font = button.font else { return }
        let first = model.data.items.first
        let activity = model.data.packages
        let movie = activity == nil ? model.hub.playing : nil
        let layout = model.prefs.viewing
        let title = activity?.percentage ?? movie.map { $0.paused ? "Ⅱ" : layout.title($0.values) }
            ?? first.map { model.title(for: $0) } ?? ""
        let tip: String
        if let movie {
            tip = "Flow · " + (movie.paused ? model.tr("Пауза", "Paused") : model.tr("Просмотр", "Playing"))
        } else if let activity {
            tip = "Flow · \(activity.name) · \(activity.done)/\(activity.total)"
        } else if let first {
            tip = "Flow · " + first.stage + " · " + model.indicator("percent", first)
        } else { tip = "Flow" }
        if button.toolTip != tip {
            button.toolTip = tip
            button.setAccessibilityLabel(tip)
        }
        let active = activity != nil ? ["percent"] : movie.map { playing in
            playing.paused ? ["pause"] : layout.active.filter { playing.values[$0] != nil }
        } ?? model.prefs.indicators.filter { !model.prefs.hidden.contains($0) }
        let source = activity == nil ? movie?.id ?? first?.id : nil
        let sameSource = source == visibleSource
        guard displayedTitle != title || visibleIndicators != active || !sameSource else { return }
        let last = displayedTitle
        let morph = active != visibleIndicators && last?.isEmpty == false && !title.isEmpty
        let reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        // Finish the current turn before coalescing fresh measurements, but
        // never roll a completed file backwards into the next file's progress.
        let continuing = sameSource && !morph && !title.isEmpty && !reduced
        if continuing && paintMotion.running { return }
        let origin = continuing ? last.flatMap { Self.rollOrigin(from: $0, to: title, fields: active) } : nil
        visibleIndicators = active
        visibleSource = source
        displayedTitle = title
        paintMotion.cancel()
        let animate = origin != nil || (morph && !reduced)
        let frame = indicatorFrames(title, font: font, previous: animate ? origin ?? last : nil, rolling: origin != nil)
        guard animate else {
            button.image = frame(1)
            return
        }
        // Each template image is also sent to the system menu bar process.
        paintMotion.run(in: button.window, duration: 0.22, maxFPS: 60) { [weak self, weak button] eased in
            button?.image = frame(eased)
            if eased == 1 { self?.update() }
        }
    }

    @objc func tapped() {
        let event = NSApp.currentEvent
        let right = event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true
        show(settings: right)
        // A momentary button resets at the end of action delivery. Restore
        // selection only if this panel is still open and has no system session.
        if panel.presented && !trackingStatusItem {
            DispatchQueue.main.async { [weak self] in
                guard let self, self.panel.presented, !self.trackingStatusItem,
                      let button = self.status.button, !button.isHighlighted else { return }
                button.highlight(true)
            }
        }
    }
    func show(settings: Bool, fromLauncher: Bool = false) {
        if !fromLauncher { launchPlacement?.cancel(); launchPlacement = nil }
        guard let button = status.button else { return }
        guard !panel.choosing, panel.attachedSheet == nil else { return }
        if panel.presented {
            if restoreIfMissing() {
                if settings { model.settings = true }
                return
            }
            if settings && !model.settings {
                model.settings = true
            } else { panel.dismiss() }
            return
        }
        if !model.hub.route.isEmpty { model.hub.visible(true) }
        model.settings = settings
        model.selected = nil
        model.chartAge = nil
        #if !FLOW_SMOKE
        let openedAt = ProcessInfo.processInfo.systemUptime
        #endif
        panel.present(measuredSize(), below: button, fromClick: !fromLauncher)
        guard panel.presented else { scheduleRecovery(); return }
        checkPresentation()
        #if !FLOW_SMOKE
        if !settings && model.hub.route.isEmpty { model.hub.prepare() }
        outside = NSEvent.addGlobalMonitorForEvents(matching: [
            .leftMouseDown, .leftMouseDragged, .leftMouseUp, .rightMouseDown, .otherMouseDown
        ]) { [weak self] event in
            // A delayed opening press must not be treated as a second click.
            guard let self, event.timestamp > openedAt else { return }
            self.outsideClick(at: event.locationInWindow, type: event.type, inStatusSession: self.trackingStatusItem)
        }
        #endif
    }

    private func measuredSize() -> CGSize {
        host.view.layoutSubtreeIfNeeded()
        return host.view.intrinsicContentSize
    }

    private var outsidePress: NSPoint?

    func outsideClick(at point: NSPoint, type: NSEvent.EventType, inStatusSession: Bool) {
        guard panel.presented, !panel.choosing, panel.attachedSheet == nil,
              !panel.frame.contains(point) else {
            outsidePress = nil
            return
        }
        if status.button?.window?.frame.contains(point) == true {
            // During an expanded session the menu bar host reports subsequent
            // presses only to the global monitor. The opening mouse-up also
            // arrives here. Ordinary buttons still toggle in their own action.
            outsidePress = nil
            if inStatusSession && type == .leftMouseDown { panel.dismiss() }
            return
        }
        // Finder starts a file drag with the same press as an ordinary click.
        switch type {
        case .leftMouseDown: outsidePress = point
        case .leftMouseDragged:
            if let p = outsidePress, hypot(p.x-point.x, p.y-point.y) > 3 { outsidePress = nil }
        case .leftMouseUp:
            defer { outsidePress = nil }
            if let p = outsidePress, hypot(p.x-point.x, p.y-point.y) <= 3 { panel.dismiss() }
        default: panel.dismiss()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        recovery?.cancel()
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        model.hub.stop()
    }

    private func didClose() {
        launchPlacement?.cancel()
        launchPlacement = nil
        visibilityCheck?.cancel()
        visibilityCheck = nil
        #if compiler(>=6.4)
        if #available(macOS 27, *) { status.expandedInterfaceSession?.cancel() }
        #endif
        if status.button?.isHighlighted == true { status.button?.highlight(false) }
        model.hub.visible(false)
        if let outside { NSEvent.removeMonitor(outside) }
        outside = nil
        outsidePress = nil
        if pendingRecovery { scheduleRecovery() }
    }

    private var trackingStatusItem: Bool {
        #if compiler(>=6.4)
        if #available(macOS 27, *) { return status.expandedInterfaceSession != nil }
        #endif
        return false
    }
}

#if compiler(>=6.4)
@available(macOS 27, *)
extension Delegate: @MainActor NSStatusItemExpandedInterfaceDelegate {
    func statusItem(_ item: NSStatusItem, didBegin session: NSStatusItemExpandedInterfaceSession) {
        guard item === status else { session.cancel(); return }
        show(settings: NSEvent.modifierFlags.contains(.control))
        if !panel.presented && item.expandedInterfaceSession === session { session.cancel() }
    }

    func statusItemDidEndExpandedInterfaceSession(_ item: NSStatusItem, animated: Bool) {
        guard item === status, !trackingStatusItem, panel.presented, !panel.choosing, panel.attachedSheet == nil else { return }
        // The system session can end on the first press in Finder. Let the
        // existing outside monitor distinguish a click from a file drag.
        if outsidePress != nil || (NSEvent.pressedMouseButtons & 1 != 0 &&
            item.button?.window?.frame.contains(NSEvent.mouseLocation) != true) { return }
        panel.dismiss(animated: animated)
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
        if CommandLine.arguments.dropFirst().first == "--privacy" {
            app.setActivationPolicy(.accessory)
            let bundle = Workspace.executable.deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            guard Bundle(url: bundle)?.bundleIdentifier == "com.flow.manager.queue" else { return }
            AccessGuide.present(bundle, en: CommandLine.arguments.last == "en", standalone: true)
            app.run()
            return
        }
        let delegate = Delegate()
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }
}
