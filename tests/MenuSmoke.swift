// Compile alongside the helper with -D FLOW_SMOKE. Only synthetic data is used.
import AppKit
import SwiftUI

@MainActor func capture(_ host: NSViewController, _ name: String) {
    let view = host.view
    view.layoutSubtreeIfNeeded()
    let b = view.bounds
    precondition(abs(b.height - view.intrinsicContentSize.height) < 1, "Panel clipped its contents")
    precondition(b.width >= 300 && b.height >= 100, "Empty popover")
    let bitmap = view.bitmapImageRepForCachingDisplay(in: b)!
    view.cacheDisplay(in: b, to: bitmap)
    // The window server composites the desktop material outside NSHostingView.
    // Supply a neutral backing when rendering just this demo view offscreen.
    NSGraphicsContext.saveGraphicsState()
    let context = NSGraphicsContext(bitmapImageRep: bitmap)!
    NSGraphicsContext.current = context
    let cg = context.cgContext
    cg.setBlendMode(.destinationOver)
    let dark = view.effectiveAppearance.bestMatch(from: [.darkAqua,.aqua]) == .darkAqua
    cg.setFillColor(NSColor(white: dark ? 0.15 : 0.96, alpha: 1).cgColor)
    let bounds = cg.convertToUserSpace(CGRect(x: 0, y: 0, width: bitmap.pixelsWide, height: bitmap.pixelsHigh))
    cg.fill(bounds)
    let radius = 26 * bounds.width / b.width
    let edges = CGMutablePath()
    edges.addRect(bounds)
    edges.addRoundedRect(in: bounds, cornerWidth: radius, cornerHeight: radius)
    cg.setBlendMode(.clear)
    cg.addPath(edges)
    cg.fillPath(using: .evenOdd)
    NSGraphicsContext.restoreGraphicsState()
    try! bitmap.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: name + ".png"))
    print(name, b, view.fittingSize)
}

@MainActor @discardableResult
private func verifyScroller(_ list: NSScrollView) -> NSScroller {
    guard let scroller = list.verticalScroller else { preconditionFailure("Missing native scroller") }
    precondition(list.scrollerStyle == .overlay && list.autohidesScrollers)
    precondition(scroller.controlSize == .mini && !scroller.isHidden)
    precondition(scroller.frame.width > 0 && scroller.frame.minX >= list.bounds.maxX - MenuScroll.gutter + 1,
                 "Expanded scroller can cover the document")
    precondition(scroller.knobProportion > 0 && scroller.knobProportion < 1)
    return scroller
}

@MainActor private func queueOrderPage(_ open: Bool, _ graph: Bool, warning: Bool = false) -> WorkspacePage {
    let children = open ? """
      {"id":"u","key":"up","kind":"button","depth":1,"disabled":true,"text":"Выше в очереди"},
      {"id":"c","key":"cancel","kind":"button","depth":1,"disabled":false,"text":"Отменить без очистки"},
      {"id":"n","key":"queue-note","kind":"note","depth":1,"disabled":false,
       "text":"Экран можно погасить. При закрытой крышке или принудительном сне передача может приостановиться до пробуждения Mac."},
    """ : ""
    let notice = warning ? """
      {"id":"warn","key":"queue-status","kind":"text","depth":0,"disabled":false,
       "text":"Очередь ждёт задания «Путешествие к северным островам и ледникам Арктики, часть четвёртая. Последняя экспедиция». Нажмите «Продолжить» после исправления. «Отменить» пропустит задание."},
    """ : ""
    let problem = warning ? """
       ,"problem":{"title":"Не удалось начать загрузку. Проверьте доступ к выбранной папке."}
    """ : ""
    let raw = """
    {"seq":1,"page":"queue","modal":"","screen":"Order","revision":"1",
     "choices":"1","notice":"","warning":false,"fields":[
      \(notice)
      {"id":"1","key":"jobs","kind":"table","depth":0,"disabled":false,"index":0,
       "transfers":[{"id":"demo","state":"\(warning ? "error" : "downloading")","at":100,"fraction":0.5\(problem)}],
       "period":\(graph ? "0" : "null"),"style":"downloading","text":"0 Б/с",
       "samples":[{"age":20,"value":0,"clock":"12:00:00","rate":"0 Б/с"}],
       "rows":[["Северное сияние · 4K.mp4","\(warning ? "Ошибка" : "Скачивание")","50%","100 МБ / 200 МБ","0 Б/с","—","1 мин"]]},
      {"id":"bytes","key":"","kind":"fold","depth":0,"disabled":false,"on":\(open),"text":"Порядок очереди и сон Mac"},
      \(children)
      {"id":"2","key":"queue-totals","kind":"total","depth":0,"disabled":false,
       "summary":{"fraction":0.5,"ready":0,"count":1,"target":"Mac","amount":"100 МБ / 200 МБ",
       "rate":"1 МБ/с","elapsed":"2 мин","scope":"","eta":"—"}},
      {"id":"3","key":"details","kind":"button","text":"Подробности","depth":0,"disabled":false},
      {"id":"4","key":"pause","kind":"button","text":"Пауза","depth":0,"disabled":false},
      {"id":"5","key":"remove","kind":"button","text":"Удалить","depth":0,"disabled":false}]}
    """
    return try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
}

@MainActor private func verifyMenuIndicators() {
    precondition(ReleaseBar(progress: -1, tint: .green).measured == nil)
    precondition(ReleaseBar(progress: 0, tint: .green).measured == nil)
    for step in [0.01, 0.2, 0.3, 0.4, 1] {
        precondition(ReleaseBar(progress: step, tint: .green).measured == step)
    }
    for step in [-1.0, 0.42, 1] {
        let view = NSHostingView(rootView: ReleaseBar(progress: step, tint: .green)
            .environment(\.progressHeight, 12).frame(width: 300))
        precondition(view.intrinsicContentSize.height == 5, "An update inherited the file download style")
    }

    let stopped = GraphFrame(line: [.init(age: 60, value: 4, at: 1),
                                    .init(age: 0, value: 8, at: 2)], top: 8).stopped()
    let size = CGSize(width: 293, height: 87)
    let idle = stopped.markers(selected: nil, paused: true, in: size)!
    let hover = stopped.markers(selected: stopped.line.first, paused: true, in: size)!
    precondition(hover.point != idle.point && hover.pause != nil && hover.pause == idle.pause)
    precondition(stopped.markers(selected: stopped.line.last, paused: true, in: size)?.pause == hover.pause)
    precondition(stopped.markers(selected: nil, paused: false, in: size)?.pause == nil)

    let last = GraphPause(at: 12, age: 0)
    let frozen = GraphFrame(line: [.init(age: 60, value: 4, at: 10), .init(age: 0, value: 8, at: 12)],
                            top: 8, pauses: [last]).stopped()
    let active = frozen.markers(selected: frozen.line.first, paused: true, in: size)!.pause
    precondition(frozen.pauseCenters(current: active, in: size).count == 1)
    let resumed = GraphFrame(line: [.init(age: 60, value: 4, at: 10), .init(age: 0, value: 7, at: 14)],
                             top: 8, pauses: [.init(at: 12, age: 30)])
    let origins = GraphFrame(line: resumed.line, top: 8, pauses: resumed.pauseOrigins(from: frozen, zoom: nil))
    let halfway = resumed.moving(from: origins, fraction: 0.5).pauseCenters(current: nil, in: size)
    let positions = resumed.fittedTimeline(minimumGap: 60).pauseCenters(current: nil, in: size)
    precondition(positions.count == 1 && positions[0].x == size.width / 2)
    precondition(halfway.count == 1 && halfway[0].x < active!.x && halfway[0].x > positions[0].x)
    let old = GraphFrame(line: resumed.line, top: 8, pauses: [.init(at: 9, age: 5)])
    precondition(resumed.sliding(from: old, direction: 1, fraction: 0.25)
        .pauseCenters(current: nil, in: size).count == 1)

    precondition(Delegate.indicatorParts("10,2 МБ/с").unit == Delegate.indicatorParts("9 МБ/с").unit)
    precondition(Delegate.indicatorParts("0 MB/s").unit != Delegate.indicatorParts("25 KB/s").unit)
    precondition(Delegate.indicatorParts("0 MB/s").digits == "0")

    let ranges = PlaybackCacheRanges.spans("[[0.7,0.8],[0,0.2],[0.1,0.25],[0.9,0.4],[0.9,1.1]]")
    precondition(ranges == [0..<0.25, 0.7..<0.8, 0.9..<1])
    precondition(!ranges.contains { $0.contains(0.5) })
    precondition(PlaybackCacheRanges.spans("[]").isEmpty && PlaybackCacheRanges.spans("invalid").isEmpty)
}

@MainActor private func verifyRateAnimation(_ app: Delegate) {
    let font = NSFont.monospacedDigitSystemFont(ofSize: 13, weight: .medium)
    func width(_ text: String) -> CGFloat {
        (text as NSString).size(withAttributes: [.font: font]).width
    }
    // Start at the fixed right edge. The leading edge moves during a carry.
    func pixels(_ image: NSImage) -> [[CGFloat]] {
        let bitmap = NSBitmapImageRep(data: image.tiffRepresentation!)!
        return (0..<bitmap.pixelsWide).reversed().map { x in
            (0..<bitmap.pixelsHigh).map { bitmap.colorAt(x: x, y: $0)!.alphaComponent }
        }
    }
    func check(_ old: String, _ end: String, up: Bool, fixedPrefix: Bool = false) {
        let frame = app.indicatorFrames(end, font: font, previous: old, rolling: true)
        let start = pixels(frame(0))
        let scale = CGFloat(start[0].count) / 20
        let unit = Delegate.indicatorParts(old).unit
        let suffix = Int((6 + width(unit.trimmingCharacters(in: .whitespaces))) * scale)
        let right = Int(((6 + width(unit)) * scale).rounded())
        let left = right + Int((width("0") * scale).rounded())
        let early = pixels(frame(0.25))
        if unit == Delegate.indicatorParts(end).unit {
            precondition(start.prefix(suffix).joined().contains { $0 > 0 })
            for sample in [early, pixels(frame(0.5)), pixels(frame(0.75)), pixels(frame(1))] {
                precondition(start.prefix(suffix) == sample.prefix(suffix), "Unit moved: \(old) → \(end)")
                if fixedPrefix {
                    precondition(start.dropFirst(left+1) == sample.dropFirst(left+1), "Stationary digits moved")
                }
            }
        } else {
            precondition(start.prefix(suffix) != early.prefix(suffix), "Unit did not change")
        }
        // The outgoing glyph is still dominant at 25%. Compare its ink
        // with the shifted bitmap in both directions, independent of font.
        let step = max(1, Int((2 * scale).rounded()))
        var rise: CGFloat = 0
        for x in right..<left {
            for y in step..<(start[x].count - step) {
                rise += start[x][y] * (early[x][y-step] - early[x][y+step])
            }
        }
        precondition(up ? rise > 0 : rise < 0, "Wrong direction: \(old) → \(end)")
    }
    for (low, high) in [("12,3 МБ/с", "12,4 МБ/с"), ("12.3 MB/s", "12.4 MB/s"),
                        ("74,3%", "74,4%"), ("74.3%", "74.4%")] {
        check(low, high, up: true, fixedPrefix: true)
        check(high, low, up: false, fixedPrefix: true)
    }
    let fields = ["percent", "speed", "time"]
    let prior = Delegate.rollOrigin(from: "74,3%  12,4 МБ/с  1 мин", to: "74,4%  12,3 МБ/с  59 с", fields: fields)
    precondition(prior == "74,3%  12,4 МБ/с  59 с")
    precondition(Delegate.rollOrigin(from: "…", to: "0,0%", fields: ["percent"]) == nil)
    precondition(Delegate.rollOrigin(from: "1 мин", to: "59 с", fields: ["time"]) == nil)
    // A carry can lower the last digit even when the reading rises.
    check("9,9%", "10,0%", up: true)
    check("10,0%", "9,9%", up: false)
    check("9,9 МБ/с", "10,0 МБ/с", up: true)
    check("10,0 МБ/с", "9,9 МБ/с", up: false)
    check("999 KB/s", "1 MB/s", up: true)
    check("1 MB/s", "999 KB/s", up: false)
    for (before, after, still) in [
        ("99,9%", "100%", "%"),
        ("9,9%  3 МБ/с", "10,0%  3 МБ/с", "%  3 МБ/с"),
        ("9 МБ/с", "12,4 МБ/с", "МБ/с"),
        ("100,1 МБ/с", "99,1 МБ/с", ",1 МБ/с"),
        ("12,4 МБ/с  0:12", "12 МБ/с  0:12", "МБ/с  0:12"),
        ("1 МБ/с", "999 КБ/с", "Б/с")
    ] {
        let frame = app.indicatorFrames(after, font: font, previous: before, rolling: true)
        let start = pixels(frame(0))
        let count = Int((6 + width(still)) * CGFloat(start[0].count) / 20)
        for t: CGFloat in [0.25, 0.5, 0.75, 1] {
            precondition(start.prefix(count) == pixels(frame(t)).prefix(count), "Moved \(still)")
        }
    }
}

@MainActor private func verifyGrainProgress(_ panel: NSPanel) async {
    verifyMenuIndicators()
    // Check the actual per-grain path on both runs. A translated texture or
    // an abrupt reversal at the caps must not pass as independent motion.
    var field = FlowGrainField(seed: 791)
    var values = [Float]()
    func positions(_ time: Float, cursor: SIMD2<Float>? = nil) -> [Float] {
        values.removeAll(keepingCapacity: true)
        field.appendSweep(to: &values, time: time, delta: 1/60, width: 300, height: 9, cursor: cursor)
        return stride(from: 0, to: values.count, by: 4).map { i in
            let x = values[i], y = values[i+1], radius = values[i+2]
            let dx = max(0, abs(x - 150) - 145.5)
            precondition(dx * dx + (y - 4.5) * (y - 4.5) <= (4.5 - radius) * (4.5 - radius))
            return x
        }
    }
    for index in 0...60 {
        let t = Float(index) / 60
        let x = FlowGrainSweep.position(t)
        precondition(abs(x + FlowGrainSweep.position(t+1) - 1) < 0.00001)
        precondition(abs(x - FlowGrainSweep.position(2-t)) < 0.00001)
    }
    // At display cadence each grain must reach the actual curved surface,
    // not simply enter the last few points of the rectangular track.
    let crossing = FlowGrainSweep.crossing
    for leg in [Float(0), 1] {
        let impact = leg * crossing
        let edge = positions(impact)
        var closest = Array(repeating: Float.infinity, count: edge.count)
        var previous = closest
        var reflected = Array(repeating: false, count: edge.count)
        for frame in -15...15 {
            let xs = positions(impact + Float(frame) / 60)
            for i in xs.indices {
                let dy = values[4*i+1] - 4.5
                let r = 4.5 - values[4*i+2]
                let cap = 4.5 - max(0, r*r - dy*dy).squareRoot()
                let distance = leg == 0 ? xs[i] : 300 - xs[i]
                closest[i] = min(closest[i], distance - cap)
                if distance > previous[i] { reflected[i] = true }
                if reflected[i] { precondition(distance >= previous[i] - 0.001) }
                previous[i] = distance
            }
        }
        precondition(reflected.allSatisfy { $0 } && closest.allSatisfy { $0 < 0.25 })
        let mid = positions(impact + crossing / 2)
        let rows = stride(from: 0, to: values.count, by: 4)
        precondition(rows.filter { values[$0+1] - values[$0+2] < 1 }.count > mid.count / 14)
        precondition(rows.filter { values[$0+1] + values[$0+2] > 8 }.count > mid.count / 14)
        let next = positions(impact + crossing / 2 + 1/60)
        let speeds = zip(mid, next).map { (leg == 0 ? 1 : -1) * ($1 - $0) }
        precondition(speeds.allSatisfy { $0 > 1 })
        precondition(speeds.max()! - speeds.min()! > 2)
        let crowded = edge.filter { leg == 0 ? $0 < 45 : $0 > 255 }
        precondition(crowded.count > edge.count / 2)
        precondition(mid.filter { abs($0 - 150) < 22.5 }.count < crowded.count)
        precondition(mid.contains { $0 < 105 } && mid.contains { $0 > 195 })
        let after = positions(impact + 0.025)
        let arrivals = zip(edge, after).filter { $0.0 < $0.1 }.count
        precondition(arrivals > edge.count / 4 && arrivals < edge.count * 3 / 4)
    }
    let beforeTouch = positions(crossing / 2)
    for _ in 0..<10 { _ = positions(crossing / 2, cursor: SIMD2(150, 4.5)) }
    let afterTouch = positions(crossing / 2)
    precondition(afterTouch.filter { abs($0 - 150) < 3 }.count < beforeTouch.filter { abs($0 - 150) < 3 }.count)
    precondition(TransferBar.isLive("done") && !TransferBar.isLive("paused"))
    guard #available(macOS 14.0, *),
          !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion else { return }
    let bar = FlowGrainView()
    bar.frame = NSRect(x: 8, y: 20, width: 300, height: 9)
    panel.contentView!.addSubview(bar)
    defer { bar.removeFromSuperview() }
    func set(_ progress: Double?, running: Bool = true) {
        bar.update(value: progress, ink: .systemGreen, running: running, task: "download", rtl: false)
    }
    set(nil)
    bar.layoutSubtreeIfNeeded()
    // Metal warms asynchronously, then notifies the view on the main queue.
    // Sample the first submitted frame, not just the existence of the renderer.
    for _ in 0..<100 {
        if bar.sample.moving && !bar.sample.grains.isEmpty { break }
        try? await Task.sleep(nanoseconds: 10_000_000)
    }
    guard FlowGrainRenderer.shared != nil else { return }
    let start = bar.sample
    try? await Task.sleep(nanoseconds: 150_000_000)
    precondition(start.moving && !start.grains.isEmpty && start.grains != bar.sample.grains)
    set(0)
    try? await Task.sleep(nanoseconds: 70_000_000)
    precondition(bar.sample.moving && bar.sample.level == 0 && !bar.sample.grains.isEmpty)
    set(0.01)
    try? await Task.sleep(nanoseconds: 100_000_000)
    precondition(bar.sweepWeight > 0 && bar.sweepWeight < 1 && bar.sample.grains.count > start.grains.count)
    let midway = bar.sweepWeight
    set(nil)
    precondition(bar.sweepWeight == midway)
    try? await Task.sleep(nanoseconds: 60_000_000)
    precondition(bar.sweepWeight > midway)
    for value in [0.4, 0.999, 1] {
        set(value)
        precondition(abs(bar.sample.level - value * 300) < 0.0001)
    }
    try? await Task.sleep(nanoseconds: 1_150_000_000)
    let filled = bar.sample
    precondition(bar.sweepWeight == 0)
    set(1)
    try? await Task.sleep(nanoseconds: 160_000_000)
    precondition(filled.moving && bar.sample.moving && bar.sample.grains != filled.grains)
    precondition(stride(from: 0, to: filled.grains.count, by: 4).contains {
        filled.grains[$0] >= 296 && filled.grains[$0] < 300 && filled.grains[$0 + 3] > 0.3
    })
    set(1, running: false)
    precondition(!bar.sample.moving)
    set(1)
    precondition(bar.sample.moving)
    set(nil)
    precondition(bar.sweepWeight == 0)
    try? await Task.sleep(nanoseconds: 100_000_000)
    precondition(bar.sweepWeight > 0 && bar.sweepWeight < 1)
    bar.update(value: 0, ink: .systemGreen, running: true, task: "another", rtl: false)
    precondition(!bar.sample.moving && bar.sample.grains.isEmpty && bar.sweepWeight == 0)
    set(0.25)
    precondition(bar.sample.moving && bar.sample.level == 75)
    bar.isHidden = true
    precondition(!bar.sample.moving)
}

// Exercise AppKit delivery without a controller, a global mouse event or a
// real download. The selector must not swallow scroll or commit mid-drag.
@MainActor private func verifySegments(_ panel: NSPanel) async {
    let hub = Workspace()
    let tabs = WorkspaceControls.tabs { ru, _ in ru }
    precondition(tabs.map(\.id) == ["new", "queue", "library", "youtube"])
    precondition(tabs.allSatisfy { WorkspaceControls.hasTabs($0.id) })
    precondition(!WorkspaceControls.hasTabs("history"))
    for origin in [""] + tabs.map(\.id) {
        hub.selectRoute(origin)
        hub.selectRoute("history")
        precondition(hub.hasParent == !origin.isEmpty)
        hub.selectRoute("settings")
        hub.goBack()
        precondition(hub.route == "history")
        hub.goBack()
        precondition(hub.route == origin && !hub.hasParent)
        hub.back()
    }
    let target = ScrollTarget()
    let list = NSScrollView(frame: NSRect(x: 0, y: 0, width: 300, height: 130))
    list.documentView = NSView(frame: NSRect(x: 0, y: 0, width: 300, height: 600))
    list.contentView.scroll(to: .zero)
    target.view = list
    MenuScroll.configure(list)
    var routes = [Int]()
    let names = tabs.map(\.name)
    let view = NSHostingView(rootView: FlowSegments(labels: names, selected: 0,
                                                   target: target, liftsOnDrag: false) { routes.append($0) })
    view.frame = NSRect(x: 8, y: 65, width: 300, height: WorkspaceControls.height)
    panel.contentView!.addSubview(list)
    panel.contentView!.addSubview(view)
    defer { view.removeFromSuperview(); list.removeFromSuperview() }
    try? await Task.sleep(nanoseconds: 120_000_000)
    precondition(view.fittingSize.height == WorkspaceControls.height)
    func point(_ x: CGFloat) -> NSPoint { view.convert(NSPoint(x: x, y: view.bounds.midY), to: nil) }
    let wheel = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 1,
                        wheel1: 52, wheel2: 0, wheel3: 0)!
    let surface = panel.contentView!.hitTest(point(33))!
    surface.scrollWheel(with: NSEvent(cgEvent: wheel)!)
    precondition(list.contentView.bounds.origin.y == 52, "Scroll lost at selector")
    verifyScroller(list)
    func mouse(_ type: NSEvent.EventType, _ x: CGFloat) {
        panel.sendEvent(NSEvent.mouseEvent(with: type, location: point(x), modifierFlags: [],
                        timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: panel.windowNumber,
                        context: nil, eventNumber: 1, clickCount: 1, pressure: 1)!)
    }
    mouse(.leftMouseDown, 33)
    for x in [100, 160, 250] { mouse(.leftMouseDragged, CGFloat(x)) }
    precondition(routes.isEmpty)
    mouse(.leftMouseUp, 250)
    mouse(.leftMouseDown, 110)
    mouse(.leftMouseUp, 110)
    mouse(.leftMouseDown, 208)
    mouse(.leftMouseUp, 208)
    precondition(routes == [3, 1, 2])
}

@MainActor private func verifyTimeline(_ panel: NSPanel) async {
    var clicks: [Double] = []
    var commits: [Double] = []
    let view = MovieTimeline(duration: 600, progress: 0.3, tint: .green, ink: .white,
                             english: true, selection: Binding(get: { clicks.last }, set: { value in
        if let value, value != clicks.last { clicks.append(value) }
    }), onCommit: { commits.append($0) })
    let host = NSHostingView(rootView: view.frame(width: 300, height: 40))
    host.frame = NSRect(x: 8, y: 35, width: 300, height: 40)
    panel.contentView!.addSubview(host)
    defer { host.removeFromSuperview() }
    try? await Task.sleep(nanoseconds: 140_000_000)
    for x: CGFloat in [45, 200] {
        let location = host.convert(NSPoint(x: x, y: host.isFlipped ? 30 : 10), to: nil)
        for event in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
            panel.sendEvent(NSEvent.mouseEvent(with: event, location: location, modifierFlags: [],
                timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: panel.windowNumber,
                context: nil, eventNumber: 1, clickCount: 1, pressure: 1)!)
        }
        try? await Task.sleep(nanoseconds: 100_000_000)
    }
    precondition(clicks == [90, 400], "Timeline click changed: \(clicks)")
    precondition(commits == clicks, "A single seek emitted more than one position")
}

@MainActor private func verifyDustBounds(_ app: Delegate) async {
    guard !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion else { return }
    let hub = app.model.hub
    func history(_ removed: Bool) -> WorkspacePage {
        let ids = Array(["A","B","C","D","E","F"].dropFirst(removed ? 1 : 0))
        let field: [String: Any] = ["id":"history","key":"history-table","kind":"table","depth":0,
            "disabled":false,"index":0,"rowIDs":ids,"removedIDs":removed ? ["A"] : [],"rows":ids.map { [$0,"Ready"] }]
        let raw: [String: Any] = ["seq":1,"page":"history","modal":"","screen":"dust","revision":"1",
            "choices":"1","notice":"","warning":false,"fields":[field]]
        return try! JSONDecoder().decode(WorkspacePage.self, from: JSONSerialization.data(withJSONObject: raw))
    }
    func surface(_ view: NSView) -> NSView? {
        if view.identifier?.rawValue == "flow-panel-dust" { return view }
        return view.subviews.lazy.compactMap(surface).first
    }
    hub.route = "history"
    hub.page = history(false)
    try? await Task.sleep(nanoseconds: 650_000_000)
    // Metal compiles the first pipeline asynchronously. Wait before deleting
    // so a cold compile cannot finish between the deletion and the assertion.
    for _ in 0..<40 {
        if CardDustMotion.metalReady { break }
        try? await Task.sleep(nanoseconds: 50_000_000)
    }
    let host: NSView = app.host.view
    hub.page = history(true)
    for _ in 0..<16 {
        try? await Task.sleep(nanoseconds: 25_000_000)
        if let layer = surface(host), !layer.bounds.isEmpty { break }
    }
    if let layer = surface(host) {
        let area = layer.convert(layer.bounds, to: host)
        precondition(abs(area.minX) < 1 && abs(area.maxX - host.bounds.maxX) < 1, "Dust clipped at list edges")
        precondition(abs(area.height - host.bounds.height) < 1, "Dust clipped by the scroll view")
    } else {
        precondition(!CardDustMotion.metalReady, "Missing panel dust")
    }
    for _ in 0..<28 {
        try? await Task.sleep(nanoseconds: 50_000_000)
        if surface(host) == nil && hub.effects.dust == nil { break }
    }
    precondition(surface(host) == nil && hub.effects.dust == nil)
}

// A synthetic cover and a distinct scrub frame. Neither requires a URL fetch.
@MainActor private func coastline(_ offset: CGFloat) -> NSBitmapImageRep {
    let image = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 320, pixelsHigh: 180, bitsPerSample: 8,
                                 samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                 bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    defer { NSGraphicsContext.restoreGraphicsState() }
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: image)
    func color(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat) -> NSColor {
        NSColor(deviceRed: r, green: g, blue: b, alpha: 1)
    }
    NSGradient(starting: color(1, 0.75, 0.49), ending: color(0.42, 0.54, 0.75))!
        .draw(in: NSRect(x: 0, y: 69, width: 320, height: 111), angle: 90)
    color(1, 0.93, 0.72).setFill()
    NSBezierPath(ovalIn: NSRect(x: 210 - offset, y: 88, width: 36, height: 36)).fill()
    NSGradient(starting: color(0.04, 0.32, 0.41), ending: color(0.53, 0.72, 0.74))!
        .draw(in: NSRect(x: 0, y: 0, width: 320, height: 69), angle: 90)
    for (layer, shade) in [color(0.4, 0.47, 0.55), color(0.12, 0.29, 0.35)].enumerated() {
        let path = NSBezierPath()
        let base = CGFloat(69 - layer * 18)
        path.move(to: NSPoint(x: 0, y: base))
        for x in stride(from: CGFloat(0), through: 320, by: 2) {
            let t = x + offset * CGFloat(layer + 1)
            let y = (50 + 12 * sin(t / 24) + 4 * sin(t / 7)) * max(0, 1 - t / (210 - CGFloat(layer) * 70))
            path.line(to: NSPoint(x: x, y: base + y))
        }
        shade.setFill()
        path.fill()
    }
    return image
}

@MainActor private func verifyMovieFrames(_ app: Delegate) async {
    let hub = app.model.hub
    let bitmap = coastline(36)
    let jpeg = bitmap.representation(using: .jpeg, properties: [:])!.base64EncodedString()
    func frame(_ payload: String) -> CGImage? {
        let raw = #"{"thumbnail":"test","jpeg":"\#(payload)"}"#
        guard case .thumbnail("test", let image) = try! JSONDecoder().decode(WorkspaceEvent.self, from: Data(raw.utf8))
            else { preconditionFailure("Thumbnail interpreted as a form") }
        return image
    }
    guard let image = frame(jpeg) else { preconditionFailure("Valid JPEG dropped") }
    precondition(frame("") == nil && frame("invalid") == nil)
    var requests: [(id: String, time: Double?, lane: Int)] = []
    hub.frameFixture = { id, screen, time, lane in
        precondition(screen == "scrub")
        requests.append((id, time, lane))
    }
    defer { hub.movieFrames.clear(); hub.frameFixture = nil }
    let state = """
    {"seq":6,"page":"library","modal":"WatchActions","screen":"scrub","revision":"6",
     "choices":"6","notice":"","warning":false,"fields":[
       {"id":"item","key":"watch-item","kind":"text","depth":0,"disabled":false,
        "facts":{"frameSource":"local"},
        "media":[{"name":"Landscape","folder":false,"caption":"2:00  ·  MP4","kind":"video","duration":120}]},
       {"id":"iina","key":"play-iina","kind":"button","depth":0,"disabled":false},
       {"id":"end","key":"watch-dismiss","kind":"button","text":"Close","depth":0,"disabled":false}]}
    """
    hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(state.utf8))
    try? await Task.sleep(nanoseconds: 580_000_000)
    func surface(_ view: NSView) -> NSView? {
        if view.identifier?.rawValue == "movie-frame-preview" { return view }
        return view.subviews.lazy.compactMap(surface).first
    }
    let panel = app.panel
    let bounds = panel.frame
    func scrub(_ event: NSEvent.EventType, _ fraction: Double) {
        guard let bar = surface(app.host.view) else { preconditionFailure("Timeline lost its drag surface") }
        let p = bar.convert(NSPoint(x: bar.bounds.width * fraction, y: bar.bounds.midY), to: nil)
        panel.sendEvent(NSEvent.mouseEvent(with: event, location: p, modifierFlags: [],
            timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: panel.windowNumber,
            context: nil, eventNumber: 1, clickCount: 1, pressure: 1)!)
    }
    scrub(.leftMouseDown, 0.1)
    try? await Task.sleep(nanoseconds: 170_000_000)
    precondition(requests.count == 1 && abs(requests[0].time! - 12) < 0.5)
    scrub(.leftMouseDragged, 0.5)
    scrub(.leftMouseDragged, 0.95)
    try? await Task.sleep(nanoseconds: 100_000_000)
    precondition(requests.count == 1, "Overlapping frame decodes")
    hub.movieFrames.receive(requests[0].id, image)
    precondition(hub.movieFrames.image == nil, "A late frame jumped across the timeline")
    try? await Task.sleep(nanoseconds: 150_000_000)
    precondition(requests.count == 2 && abs(requests[1].time! - 114) < 0.5)
    hub.movieFrames.receive(requests[1].id, image)
    try? await Task.sleep(nanoseconds: 220_000_000)
    precondition(panel.frame == bounds && hub.movieFrames.image != nil, "Preview resized the sheet")
    capture(app.host, "watch-frame")
    scrub(.leftMouseUp, 0.95)
    try? await Task.sleep(nanoseconds: 210_000_000)
    precondition(hub.movieFrames.image == nil)
    func aim(_ seconds: Double, _ source: String) {
        hub.movieFrames.aim(at: seconds, screen: "scrub", source: source, duration: 120)
    }
    aim(requests[1].time! + 0.005, "local")
    precondition(hub.movieFrames.image === image && requests.count == 2, "Local frame was decoded twice")
    aim(15, "drive")
    aim(16, "drive")
    try? await Task.sleep(nanoseconds: 65_000_000)
    precondition(requests.count == 2, "Cloud request issued while scrubbing")
    try? await Task.sleep(nanoseconds: 200_000_000)
    precondition(requests.count == 3 && requests[2].time == 16)
    aim(32, "drive")
    aim(16, "drive")
    hub.movieFrames.receive(requests[2].id, image)
    aim(30, "drive")
    try? await Task.sleep(nanoseconds: 240_000_000)
    precondition(requests.count == 4 && requests[3].time == 30 && hub.movieFrames.distant(from: 30))
    aim(16, "drive")
    precondition(requests.count == 5 && requests[4].id == requests[3].id && requests[4].time == nil)
    precondition(!hub.movieFrames.distant(from: 16) && hub.movieFrames.image === image)
    hub.movieFrames.leave("scrub")
    aim(16, "drive")
    precondition(hub.movieFrames.image == nil, "Drive frame retained across hover sessions")
    aim(16, "shared")
    try? await Task.sleep(nanoseconds: 230_000_000)
    precondition(requests.count == 6 && requests[5].time == 16)
    hub.movieFrames.clear()
    precondition(requests.count == 7 && requests[6].id == requests[5].id && requests[6].time == nil)
    hub.movieFrames.receive(requests[5].id, image)
    precondition(hub.movieFrames.image == nil, "A cancelled cloud frame leaked into the next screen")
    precondition(requests.allSatisfy { $0.lane == 0 }, "Unexpected speculative frame on a single hover")

    // Simulate a 50 Hz sweep, with both Drive reads outstanding for its duration.
    requests.removeAll()
    func sweep(_ seconds: Double, _ now: Double) {
        hub.movieFrames.aim(at: seconds, screen: "scrub", source: "drive", duration: 120, now: now)
    }
    for i in 0...30 {
        sweep(10 + Double(i) * 1.2, Double(i) * 0.02)
        if i < 5 { precondition(requests.isEmpty, "A passing pointer started a Drive read") }
        if i < 17 { precondition(requests.count <= 1, "Drive probes were not throttled") }
    }
    precondition(requests.map(\.lane) == [1, 2], "Overlapping probes or no frames during a continuous sweep")
    let first = requests[0], second = requests[1]
    precondition(first.time! > 16 && second.time! > first.time! && second.time! < 120)
    sweep(first.time!, 0.62)
    hub.movieFrames.receive(first.id, image)
    precondition(hub.movieFrames.image === image)
    try? await Task.sleep(nanoseconds: 180_000_000)
    precondition(requests.count == 3 && requests[2].lane == 0 && requests[2].time == first.time,
                 "A fast keyframe was mistaken for an exact frame")
    let exact = bitmap.cgImage!
    hub.movieFrames.receive(requests[2].id, exact)
    sweep(second.time!, 0.9)
    try? await Task.sleep(nanoseconds: 180_000_000)
    precondition(requests.count == 4 && requests[3].lane == 0 && requests[3].time == second.time)
    hub.movieFrames.receive(requests[3].id, exact)
    hub.movieFrames.receive(second.id, image)
    precondition(hub.movieFrames.image === exact, "A late probe superseded the settled frame")

    for i in 0...14 { sweep(second.time! - Double(i), 1.2 + Double(i) * 0.02) }
    precondition(requests.count == 5 && requests[4].lane == 1 && requests[4].time! < first.time!,
                 "Drive prediction did not reverse with the pointer")
    sweep(first.time!, 1.5)
    try? await Task.sleep(nanoseconds: 170_000_000)
    precondition(requests.count == 5 && hub.movieFrames.image === exact, "Return sweep missed the exact cache")
    hub.movieFrames.leave("scrub")
    precondition(requests.count == 6 && requests[5].id == requests[4].id &&
                 requests[5].lane == requests[4].lane && requests[5].time == nil)
    hub.movieFrames.receive(requests[4].id, image)
    sweep(first.time!, 2)
    precondition(hub.movieFrames.image == nil, "Hover reused a cancelled or previously cached Drive frame")
    try? await Task.sleep(nanoseconds: 200_000_000)
    hub.movieFrames.receive(requests.last!.id, exact)
    let still = requests.count
    try? await Task.sleep(nanoseconds: 460_000_000)
    precondition(requests.count == still + 2 && requests.suffix(2).map(\.lane) == [1, 2])
    let left = requests[still], right = requests[still + 1]
    sweep(left.time!, 3)
    hub.movieFrames.receive(left.id, image)
    precondition(hub.movieFrames.image === image)
    try? await Task.sleep(nanoseconds: 200_000_000)
    precondition(requests.last?.lane == 0)
    hub.movieFrames.receive(requests.last!.id, nil)
    hub.movieFrames.receive(right.id, image)
    precondition(hub.movieFrames.image == nil, "Failed exact seek left an approximate frame on screen")

    hub.movieFrames.clear()
    requests.removeAll()
    func prepared(_ time: Double) {
        hub.movieFrames.aim(at: time, screen: "scrub", source: "drive", duration: 120, prepared: true)
    }
    prepared(15)
    prepared(90)
    prepared(40)
    precondition(requests.count == 1 && requests[0].lane == 3)
    hub.movieFrames.receive(requests[0].id, image)
    precondition(hub.movieFrames.image == nil && requests.last?.time == 40)
    hub.movieFrames.receive(requests[1].id, image)
    precondition(hub.movieFrames.image === image)
    prepared(40.1)
    precondition(requests.count == 2, "One thumbnail was decoded twice")
    prepared(45)
    try? await Task.sleep(nanoseconds: 200_000_000)
    precondition(requests.map(\.lane) == [3, 3, 3, 0])
    hub.movieFrames.receive(requests[3].id, exact)
    hub.movieFrames.receive(requests[2].id, image)
    precondition(hub.movieFrames.image === exact, "A strip frame replaced an exact one")
    prepared(70)
    hub.movieFrames.receive(requests.last!.id, nil)
    prepared(80)
    precondition(requests.last?.lane == 3 && requests.last?.time == 80, "One gap disabled the strip")
    hub.movieFrames.clear()

    // The inline timeline shares the scrubber but should not queue concurrent
    // storyboard reads, retain the first video, or resize itself on arrival.
    requests.removeAll()
    hub.selectRoute("youtube")
    let cover = coastline(0).representation(using: .jpeg, properties: [:])!.base64EncodedString()
    let initial = youtubePage(cover)
    precondition(initial.field("yt-video")?.facts?["cover"] == cover && cover != jpeg)
    hub.page = initial
    try? await Task.sleep(nanoseconds: 670_000_000)
    capture(app.host, "youtube")
    let youtubeBounds = panel.frame
    scrub(.leftMouseDown, 0.15)
    try? await Task.sleep(nanoseconds: 160_000_000)
    precondition(requests.count == 1 && requests[0].lane == 0)
    for step in 20...88 { aim(Double(step), "youtube") }
    precondition(requests.count == 1)
    hub.movieFrames.receive(requests[0].id, image)
    try? await Task.sleep(nanoseconds: 130_000_000)
    precondition(hub.movieFrames.image == nil && requests.count == 2 && requests[1].time == 88)
    hub.movieFrames.receive(requests[1].id, image)
    scrub(.leftMouseDragged, 88.0 / 120)
    try? await Task.sleep(nanoseconds: 210_000_000)
    precondition(hub.movieFrames.image != nil && panel.frame == youtubeBounds)
    capture(app.host, "youtube-frame")
    scrub(.leftMouseUp, 88.0 / 120)
    try? await Task.sleep(nanoseconds: 220_000_000)
    precondition(hub.movieFrames.image == nil)
    await verifyYouTubeFolds(app, cover: cover, initial: initial)
    precondition(!hub.hasParent)
    hub.selectRoute("library")
    precondition(hub.route == "library")
}

private func youtubePage(_ cover: String, open: String? = nil) -> WorkspacePage {
    let download = """
       ,{"id":"d","key":"yt-destination","kind":"text","depth":1,"disabled":false,"text":"Загрузки / YouTube"},
       {"id":"f","key":"yt-folder","kind":"button","depth":1,"disabled":false,"text":"Папка…"},
       {"id":"w","key":"yt-when","kind":"select","depth":1,"disabled":false,"options":["Сразу","Через 30 с","Через 2 мин"],"index":1},
       {"id":"fq","key":"yt-file-quality","kind":"select","depth":1,"disabled":false,"options":["Как в плеере","1080p"],"index":0},
       {"id":"fs","key":"yt-file-skip","kind":"select","depth":1,"disabled":false,"options":["Как в плеере","Оригинал"],"index":0},
       {"id":"fn","key":"yt-file-note","kind":"text","depth":1,"disabled":false,
        "text":"Отсчёт идёт только во время просмотра. «Скачать» начнёт сразу."}
    """
    let account = """
       ,{"id":"z","key":"yt-sync","kind":"toggle","depth":1,"on":false,"disabled":false,
         "text":"Отметить досмотренное в текущем аккаунте YouTube"},
       {"id":"help","key":"yt-help","kind":"text","depth":1,"disabled":false,
        "text":"Позиция сохраняется в Flow. В YouTube можно отправить только отметку о полном просмотре."},
       {"id":"site","key":"yt-open-site","kind":"button","depth":1,"disabled":false,"text":"Открыть на YouTube с этого места"},
       {"id":"clear","key":"yt-history-clear","kind":"button","depth":1,"disabled":false,"text":"Очистить историю YouTube в Flow"}
    """
    let youtube = """
    {"seq":7,"page":"youtube","modal":"","screen":"youtube-form","revision":"7",
     "choices":"7","notice":"","warning":false,"fields":[
       {"id":"url","key":"yt-source","kind":"input","depth":0,"disabled":false,"value":"https://youtu.be/example_123"},
       {"id":"yt","key":"yt-video","kind":"text","depth":0,"disabled":false,
        "facts":{"frameSource":"youtube","videoID":"example_123","frameScreen":"scrub","cover":"\(cover)"},
        "media":[{"name":"Прогулка по побережью","folder":false,"caption":"186 МБ  ·  4K  ·  MP4","kind":"video",
                  "duration":120,"position":"0:24","fraction":0.2}]},
       {"id":"q","key":"yt-quality","kind":"select","depth":0,"disabled":false,"options":["2160p"],"index":0},
       {"id":"a","key":"yt-audio","kind":"select","depth":0,"disabled":false,"options":["Русский"],"index":0},
       {"id":"s","key":"yt-subtitle","kind":"select","depth":0,"disabled":false,"options":["Без субтитров"],"index":0},
       {"id":"k","key":"yt-skip","kind":"select","depth":0,"disabled":false,"options":["Умный пропуск"],"index":0},
       {"id":"b","key":"yt-buffer","kind":"select","depth":0,"disabled":false,"options":["Авто · 90 с"],"index":0},
       {"id":"p","key":"yt-parallel","kind":"toggle","depth":0,"on":true,"disabled":false,"text":"Скачивать во время просмотра"},
       {"id":"yt-download","key":"yt-download","kind":"fold","depth":0,"on":\(open == "yt-download"),"disabled":false,
        "text":"Параметры скачивания"}\(open == "yt-download" ? download : ""),
       {"id":"yt-account","key":"yt-account","kind":"fold","depth":0,"on":\(open == "yt-account"),"disabled":false,
        "text":"Аккаунт и прогресс"}\(open == "yt-account" ? account : ""),
       {"id":"save","key":"yt-save","kind":"button","depth":0,"disabled":false,"text":"Скачать"},
       {"id":"play","key":"yt-play","kind":"button","depth":0,"disabled":false,"text":"Смотреть в IINA"}]}
    """
    return try! JSONDecoder().decode(WorkspacePage.self, from: Data(youtube.utf8))
}

@MainActor private func verifyYouTubeFolds(_ app: Delegate, cover: String, initial: WorkspacePage) async {
    let panel = app.panel, hub = app.model.hub
    let closed = panel.frame
    // Reproduce the menu moving without keyboard focus, without activating
    // another application, bringing up the real controller or touching files.
    let focus = MenuPanel(contentRect: NSRect(x: 0, y: 0, width: 1, height: 1),
                          styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
    let wasKey = panel.isKeyWindow
    if wasKey {
        focus.alphaValue = 0
        focus.ignoresMouseEvents = true
        focus.makeKeyAndOrderFront(nil)
    }
    defer {
        if wasKey { focus.orderOut(nil); panel.makeKey() }
    }
    func anchor(_ view: NSView, _ id: String) -> NSView? {
        if view.identifier?.rawValue == "anchor-" + id { return view }
        return view.subviews.lazy.compactMap { anchor($0, id) }.first
    }
    for (id, captureName) in [("yt-download", "youtube-options"), ("yt-account", "youtube-account")] {
        let open = youtubePage(cover, open: id)
        guard let scroll = anchor(app.host.view, id)?.enclosingScrollView, let document = scroll.documentView
        else { preconditionFailure("Missing YouTube disclosure \(id)") }
        let folded = document.bounds.height
        for opening in [true, false] {
            let start = CACurrentMediaTime()
            var heights = [panel.frame.height]
            var documents = [document.bounds.height]
            hub.page = opening ? open : initial
            while CACurrentMediaTime() - start < 0.56 {
                try? await Task.sleep(nanoseconds: 9_000_000)
                let rect = panel.frame
                precondition(!panel.isKeyWindow && rect.maxY == closed.maxY && rect.minX == closed.minX,
                             "YouTube disclosure moved or focused the panel")
                heights.append(rect.height)
                documents.append(document.bounds.height)
            }
            let delta = heights.last! - heights[0]
            if !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion && CGDisplayIsAsleep(CGMainDisplayID()) == 0 {
                precondition(Set(documents).count > 2, "\(id) jumped to its final size")
                if abs(delta) > 4 { precondition(Set(heights).count > 2, "\(id) skipped all intermediate panel heights") }
            }
            precondition(opening ? delta >= 0 : delta <= 0)
            if opening {
                precondition(document.bounds.height > folded, "\(id) did not expand")
                capture(app.host, captureName)
            } else {
                precondition(panel.frame == closed && document.bounds.height == folded, "\(id) did not close")
            }
        }
        hub.page = open
        try? await Task.sleep(nanoseconds: 110_000_000)
        hub.page = initial
        try? await Task.sleep(nanoseconds: 530_000_000)
        precondition(panel.frame == closed && document.bounds.height == folded, "\(id) lost a quick reversal")
    }
}

@MainActor private func verifyHistory(_ panel: NSPanel, model: Model) async {
    let zoom = HistoryViewport(source: "download", start: 10, end: 15, page: 0, pages: 0, zoomed: true)
    let seconds = GraphFrame(line: [GraphPoint(age: 60, value: 10, at: 10),
                                    GraphPoint(age: 48, value: 12, at: 11)], top: 12)
    precondition(seconds.reading(54, allowedGap: zoom.allowedGap)?.at == 10.5)
    precondition(zoom.allowedGap == 48)
    var commands = [[String: Any]]()
    func navigation(_ pages: Int) -> HistoryNavigation {
        let view = HistoryViewport(source: "download", start: 100, end: 160, page: min(2, pages),
                                   pages: pages, zoomed: false)
        return HistoryNavigation(view: view, height: 108, tint: .blue, model: model) { commands.append($0) }
    }
    let chart = Color.gray.frame(width: 300, height: 108)
    let host = NSHostingView(rootView: chart.modifier(navigation(0)))
    host.frame = NSRect(x: 8, y: 35, width: 300, height: 135)
    panel.contentView!.addSubview(host)
    defer { host.removeFromSuperview() }
    try? await Task.sleep(nanoseconds: 120_000_000)
    func mouse(_ type: NSEvent.EventType, _ x: CGFloat) {
        let point = host.convert(NSPoint(x: x, y: host.bounds.midY), to: nil)
        panel.sendEvent(NSEvent.mouseEvent(with: type, location: point, modifierFlags: [],
                        timestamp: ProcessInfo.processInfo.systemUptime, windowNumber: panel.windowNumber,
                        context: nil, eventNumber: 1, clickCount: 1, pressure: 1)!)
    }
    mouse(.leftMouseDown, 223)
    mouse(.leftMouseDragged, 150)
    mouse(.leftMouseDragged, 77)
    precondition(commands.isEmpty, "Zoom committed before release")
    mouse(.leftMouseUp, 77)
    try? await Task.sleep(nanoseconds: 80_000_000)
    precondition(commands.count == 1 && commands[0]["action"] as? String == "zoom")
    precondition(abs((commands[0]["start"] as! Double) - 115) < 0.5)
    precondition(abs((commands[0]["end"] as! Double) - 145) < 0.5)

    mouse(.leftMouseDown, 77)
    mouse(.leftMouseDragged, 223)
    mouse(.leftMouseUp, 223)
    precondition(commands.count == 2)
    for key in ["start", "end"] {
        precondition(commands[0][key] as! Double == commands[1][key] as! Double)
    }
    commands.removeLast()
    let earlier = GraphFrame(line: [GraphPoint(age: 15, value: 2, at: 45)], top: 2)
    let later = GraphFrame(line: [GraphPoint(age: 45, value: 6, at: 75)], top: 6)
    let mid = later.sliding(from: earlier, direction: 1, fraction: 0.5)
    precondition(mid.line.map(\.age) == [45, 15] && mid.top == 4)
    precondition(earlier.sliding(from: later, direction: -1, fraction: 0.5) == mid)
    host.rootView = chart.modifier(navigation(3))
    try? await Task.sleep(nanoseconds: 120_000_000)
    func surface(_ view: NSView) -> HistorySwipe.Surface? {
        if let swipe = view as? HistorySwipe.Surface { return swipe }
        return view.subviews.compactMap(surface).first
    }
    let swipe = surface(host)!
    for (x, y): (Int32, Int32) in [(0, 64), (64, 0), (-64, 0)] {
        let wheel = CGEvent(scrollWheelEvent2Source: nil, units: .pixel, wheelCount: 2,
                            wheel1: y, wheel2: x, wheel3: 0)!
        swipe.scrollWheel(with: NSEvent(cgEvent: wheel)!)
    }
    precondition(commands.compactMap { $0["action"] as? String } == ["zoom", "older", "newer"])
}

@MainActor private func verifyTransferFeedback() {
    func table(_ values: [String: Any]) -> Field {
        var raw: [String: Any] = ["id":"t","key":"jobs","kind":"table","disabled":false,"depth":0]
        raw.merge(values) { _, new in new }
        return try! JSONDecoder().decode(Field.self, from: JSONSerialization.data(withJSONObject: raw))
    }
    let previous = table(["rows":[["One"], ["Two"]],
                          "transfers":[["id":"1","state":"verifying","fraction":1.0,"at":1],
                                       ["id":"2","state":"paused","at":1]]])
    let empty = table(["rows":[]])
    let missing = TransferEffect.changes(from: previous, to: empty)
    precondition(missing.finish == nil && missing.dust == nil)
    let done = table(["rows":[["One"]], "finishedIDs":["1"], "removedIDs":["2"],
                      "transfers":[["id":"1","state":"done","at":2]]])
    let change = TransferEffect.changes(from: previous, to: done)
    precondition(change.finish?.title == "One" && change.dust?.title == "Two")
    precondition(change.dust?.removed?.index == 1)
    let duplicate = TransferEffect.changes(from: done, to: done)
    precondition(duplicate.dust == nil && duplicate.finish == nil)
    let history = table(["key":"history-table","rows":[["Item"]],"rowIDs":["h"]])
    let forgotten = table(["key":"history-table","rows":[],"removedIDs":["h"]])
    precondition(TransferEffect.changes(from: history, to: forgotten).dust?.title == "Item")
    precondition(TransferEffect.changes(from: previous, to: forgotten).dust == nil)

    // Completion IDs can span several polls. The arrival of a new job must
    // retire the old notice immediately, even before its timeout expires.
    let effects = TransferEffects()
    let job = Item(id: "1", title: "One", stage: "", state: "verifying", amount: "", rate: "", eta: "",
                   action: "", fraction: 1, graph: [], peak: "")
    let live = Snapshot(items: [job], count: 1)
    let finished = Snapshot(finishedIDs: ["1"])
    effects.summary(live, finished)
    let summaryID = effects.finish?.id
    effects.summary(finished, finished)
    precondition(summaryID != nil && effects.finish?.id == summaryID)
    effects.summary(finished, live)
    precondition(effects.finish == nil)

    func queue(_ field: Field) -> WorkspacePage {
        WorkspacePage(seq: 1, page: "queue", modal: "", screen: "queue", revision: "", choices: "",
                      notice: "", warning: false, problem: nil, loading: nil, theme: nil, fields: [field], picker: nil)
    }
    let complete = queue(table(["rows": [], "finishedIDs": ["1"]]))
    effects.update(queue(previous))
    effects.update(complete)
    let queueID = effects.finish?.id
    effects.update(complete)
    precondition(queueID != nil && effects.finish?.id == queueID)
    effects.update(queue(previous))
    precondition(effects.finish == nil)
}

@MainActor func smoke(_ app: Delegate) {
    // A system drop must receive a reference, never a file promise or a copy.
    let root = URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    let installed = root.appendingPathComponent("Личная папка #1/Flow.app", isDirectory: true)
    try! FileManager.default.createDirectory(at: installed, withIntermediateDirectories: true)
    let shortcut = root.appendingPathComponent("Flow.app")
    try! FileManager.default.createSymbolicLink(at: shortcut, withDestinationURL: installed)
    let item = FlowAccessIcon.reference(to: shortcut)
    precondition(item.types == [.fileURL])
    let pasted = URL(string: item.string(forType: .fileURL)!)!
    precondition(pasted.isFileURL && pasted.path == installed.resolvingSymlinksInPath().path)
    verifyTransferFeedback()
    func packageHeight(_ states: [String], _ fraction: Double?) -> CGFloat {
        let rows = states.map { ["Test", $0] }
        let view = NSHostingView(rootView: PackageRows(rows: rows, tint: .green, ink: .white, fraction: fraction)
            .frame(width: 300))
        return view.fittingSize.height
    }
    let resting = packageHeight(["pending", "pending", "pending"], nil)
    let loading = packageHeight(["active", "pending", "pending"], nil)
    precondition(resting == 3 * 21 + 2 * 7 && loading == resting + 12)
    precondition(packageHeight(["ok", "active", "pending"], 0.3) == loading)
    precondition(packageHeight(["ok", "failed", "active"], 1) == loading)
    precondition(packageHeight(["ok", "failed", "ok"], nil) == resting)
    precondition(WorkspaceControls.periods(for: nil) == [60, 0])
    precondition(WorkspaceControls.periods(for: 599.9) == [60, 0])
    precondition(WorkspaceControls.periods(for: 600) == [60, 600, 0])
    precondition(WorkspaceControls.periods(for: 3599) == [60, 600, 0])
    precondition(WorkspaceControls.periods(for: 3600) == [60, 600, 3600, 0])
    let old = [GraphPoint(age: 5, value: 8, at: 15), GraphPoint(age: 3, value: 4, at: 17)]
    let moved = [GraphPoint(age: 5, value: 6, at: 16), GraphPoint(age: 4, value: 4, at: 17),
                 GraphPoint(age: 3, value: 12, at: 18)]
    let curve = GraphFrame(line: old, top: 8)
    let stopped = curve.stopped()
    precondition(stopped.line.count == old.count + 2 && stopped.line.last?.value == 0)
    precondition(stopped.line.last?.at == old.last?.at && stopped.line.last!.age > 0)
    let short = GraphFrame(line: [.init(age: 60, value: 4, at: 1), .init(age: 0, value: 8, at: 2)], top: 8)
    let longer = GraphFrame(line: [short.line[0], .init(age: 30, value: 8, at: 2),
                                   .init(age: 0, value: 3, at: 3)], top: 8)
    let origin = GraphFrame(line: GraphPoint.origins(from: short.line, to: longer.line), top: 8)
    for step in 0...60 {
        let frame = longer.moving(from: origin, fraction: Double(step) / 60)
        precondition(frame.reading(45, allowedGap: frame.queueGap) != nil)
        precondition(frame.line.last!.age == 0 && abs(frame.line[1].age - Double(step)/2) < 0.001)
    }
    let middle = curve.reading(4)!
    precondition(abs(middle.value - 6) < 0.001 && middle.age == 4 && middle.at == 16)
    precondition(curve.reading(4.3)!.age == 4.3 && curve.reading(4.3)!.value > 6)
    let gap = GraphFrame(line: [GraphPoint(age: 22, value: 7, at: 1), old[1]], top: 8)
    precondition(gap.reading(6) == nil && curve.reading(6) == nil)
    let past = GraphFrame(line: [.init(age: 59.5, value: 3, at: 11),
                                 .init(age: 58.5, value: 2, at: 12)], top: 3)
    let now = GraphFrame(line: [.init(age: 59.5, value: 2, at: 12),
                                .init(age: 58.5, value: 1, at: 13)], top: 2)
    let edge = now.extendingEdge(from: past)
    precondition(edge.line.first?.age == 60.5 && edge.reading(60) != nil && edge.top == 2)
    let pastBatch = GraphFrame(line: (0...14).map {
        GraphPoint(age: 60 - Double($0) / 2, value: Double($0), at: Double($0))
    }, top: 14)
    let batch = GraphFrame(line: (6...16).map {
        GraphPoint(age: 60 - Double($0 - 6) / 2, value: Double($0), at: Double($0))
    }, top: 16).extendingEdge(from: pastBatch)
    let start = GraphFrame(line: GraphPoint.origins(from: pastBatch.line, to: batch.line), top: pastBatch.top)
    precondition(start.reading(59.75) == pastBatch.reading(59.75))
    for step in 0...30 {
        precondition(batch.moving(from: start, fraction: Double(step)/30).reading(60) != nil)
    }
    let afterPause = GraphFrame(line: [.init(age: 60, value: 1, at: 99),
                                      .init(age: 59, value: 2, at: 100)], top: 2)
    precondition(afterPause.extendingEdge(from: batch) == afterPause)
    precondition(Item.percent(0.9999, en: true) == "99.9%" && Item.percent(0.0189, en: false) == "1,9%")
    let before = GraphFrame(line: old, top: 12).fittedTimeline()
    let after = GraphFrame(line: moved, top: 15).fittedTimeline()
    precondition(after.moving(from: before, fraction: 0) == before)
    precondition(after.moving(from: before, fraction: 1) == after)
    let origins = GraphPoint.origins(from: old, to: moved)
    precondition(origins[0].age == 4 && origins[0].value == 6)
    precondition(origins[1] == old[1] && origins[2] == old[1])
    precondition(origins[2].toward(moved[2], fraction: 0.5).value == 8)
    precondition(origins[2].toward(moved[2], fraction: 1) == moved[2])
    let layout = FlowSkipLayout.current { ["oscPosition": 1, "controlBarPositionHorizontal": 0.37,
                                           "controlBarPositionVertical": 42][$0] as NSNumber? }
    precondition(layout == FlowSkipLayout(mode: 1, x: 0.37, y: 0.1))
    precondition(FlowSkipLayout.current { $0 == "enableControlBarAutoHide" ? 0 : nil }.delay == 0)
    precondition(FlowSkipLayout.current { $0 == "controlBarAutoHideTimeout" ? 1.2 : nil }.delay == 1.2)
    do {
        let fm = FileManager.default
        let root = fm.temporaryDirectory.resolvingSymlinksInPath().appendingPathComponent(UUID().uuidString, isDirectory: true)
        try fm.createDirectory(at: root, withIntermediateDirectories: false)
        defer { try? fm.removeItem(at: root) }
        let folder = root.appendingPathComponent("plugin", isDirectory: true)
        let target = folder.appendingPathComponent("layout.json")
        let missing = try layout.publish(to: folder, previous: nil)
        precondition(!missing)
        try fm.createDirectory(at: folder, withIntermediateDirectories: false)
        _ = try layout.publish(to: folder, previous: nil)
        try fm.removeItem(at: target)
        _ = try layout.publish(to: folder, previous: layout)
        let restored = try JSONDecoder().decode(FlowSkipLayout.self, from: Data(contentsOf: target))
        precondition(restored == layout)
        let alias = root.appendingPathComponent("link")
        try fm.createSymbolicLink(at: alias, withDestinationURL: folder)
        let followed = try layout.publish(to: alias, previous: nil)
        precondition(!followed)
    } catch { preconditionFailure("Layout publication: \(error)") }
    let drag = RowMove(from: 1, count: 4, translation: CGSize(width: 13, height: 99))
    precondition(drag.to == 3 && drag.position(2).height == 27 && drag.position(0) == .zero)
    precondition(drag.position(1) == CGSize(width: 13, height: 126))
    var keys = ["a", "b", "c", "d"]
    drag.apply(&keys)
    precondition(keys == ["a", "c", "d", "b"])
    RowMove(from: 3, count: 4, translation: CGSize(width: 0, height: -54)).apply(&keys)
    precondition(keys == ["a", "b", "c", "d"])
    let model = app.model
    model.receive(Snapshot(packages: PackageActivity(done: 1, total: 3, name: "Deno", fraction: 0.5)))
    precondition(app.displayedTitle == "50%")
    model.receive(Snapshot(packages: PackageActivity(done: 2, total: 3, name: "FFmpeg", fraction: 1)))
    precondition(app.displayedTitle == "99%")
    model.receive(Snapshot())
    let points = (0..<60).map { step -> Sample in
        let x = Double(step)
        let value = 9 + 2*sin(x/3.0) + 1.2*cos(x*0.46) + sin(0.9*x)
        let rate = String(format: "%.1f МБ/с", value).replacingOccurrences(of: ".", with: ",")
        return Sample(age: 59-x, value: value, clock: String(format: "21:05:%02d", step), rate: rate)
    }
    let movie = Item(id: "demo", title: "Северное сияние · 4K.mp4", stage: "Скачивается", state: "downloading",
                     amount: "3,7 ГБ / 5,0 ГБ", rate: "12,4 МБ/с", eta: "1 мин 45 с", action: "pause",
                     fraction: 0.74, graph: points, peak: "13,1 МБ/с")
    let next = Item(id: "next", title: "Утро в горах.mp4", stage: "Ожидает", state: "queued", amount: "",
                    rate: "—", eta: "—", action: "", fraction: nil, graph: [], peak: "")
    model.prefs = Preferences()
    // Coalesce rapid readings of the same job, never the beginning of the next.
    for fraction in [0.92, 0.93, 0.94] {
        let sample = Item(id: "previous", title: "Test", stage: "", state: "downloading",
                          amount: "", rate: "1 МБ/с", eta: "", action: "", fraction: fraction, graph: [], peak: "")
        model.receive(Snapshot(items: [sample], count: 1))
    }
    if !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
        precondition(app.displayedTitle == "93,0%", "An in-flight percentage was replaced")
    }
    model.receive(Snapshot(items: [movie,next], count: 2))
    precondition(app.displayedTitle == "74,0%" && app.status.button?.image != nil)
    let idleImage = app.status.button!.image!
    #if compiler(>=6.4)
    if #available(macOS 27, *) {
        precondition(app.status.expandedInterfaceDelegate === app)
    }
    #endif
    let reading = TransferReading(id: movie.id, state: movie.state, at: 100, fraction: 0.745)
    precondition(model.progress(reading) == 0.745)
    var newer = movie
    newer.at = 101
    model.receive(Snapshot(items: [newer, next], count: 2))
    precondition(model.progress(reading) == 0.74)
    let host = app.host
    Task { @MainActor in
        try? await Task.sleep(nanoseconds: 600_000_000)
        print("Menu", app.status.isVisible, app.status.button?.window?.frame ?? .zero)
        _ = app.applicationShouldHandleReopen(NSApp, hasVisibleWindows: false)
        // Feedback belongs to the status button. A second capsule baked
        // into the image used to flash on release even at a constant width.
        for _ in 0..<24 {
            try? await Task.sleep(nanoseconds: 10_000_000)
            precondition(app.status.button?.image === idleImage, "Press repainted the percentage")
        }
        try? await Task.sleep(nanoseconds: 450_000_000)
        guard app.panel.isVisible else {
            print("Popover could not open", host.view.frame, app.status.button?.window?.isVisible ?? false)
            exit(1)
        }
        let button = app.status.button!
        let buttonWindow = button.window!
        let top = app.panel.frame.maxY
        let left = app.panel.frame.minX
        if let (screen, rect) = MenuPanel.statusAnchor(button) {
            let visible = screen.visibleFrame.insetBy(dx: 6, dy: 6)
            let width = app.panel.frame.width
            let expected = min(max(visible.minX, (rect.midX - width / 2).rounded()), visible.maxX - width)
            precondition(abs(left - expected) <= 1 && top < rect.minY, "Launcher missed status button")
        }
        let curve = app.panel.contentView!.layer?.cornerRadius
        precondition(curve == 26 && button.image != nil && app.displayedTitle == "74,0%")
        precondition(button.image === idleImage)
        precondition(app.panel.collectionBehavior.contains(.canJoinAllSpaces))
        let local = URL(fileURLWithPath: "/tmp/Flow example.mp4")
        @MainActor func urls(_ providers: [NSItemProvider]) async -> [String] {
            await withCheckedContinuation { continuation in
                LocalDrop.load(providers) { continuation.resume(returning: $0) }
            }
        }
        let paths = await urls([NSItemProvider(object: local as NSURL)])
        precondition(paths == [local.path])
        let remote = await urls([NSItemProvider(object: URL(string: "https://example.invalid")! as NSURL)])
        precondition(remote.isEmpty)
        let paths2 = await urls([local, URL(fileURLWithPath: "/tmp/Test.torrent")].map { NSItemProvider(object: $0 as NSURL) })
        precondition(paths2 == [local.path, "/tmp/Test.torrent"])
        let board = NSPasteboard.withUniqueName()
        defer { board.releaseGlobally() }
        let editor = SourceTextView(frame: NSRect(x: 0, y: 0, width: 246, height: 80))
        let firstURL = "https://example.invalid/first?next=https://example.invalid/"
        board.setString(firstURL, forType: .string)
        editor.pasteBoard(board)
        board.clearContents()
        board.setString("https://example.invalid/2 https://example.invalid/3", forType: .string)
        editor.pasteBoard(board)
        precondition(editor.string == firstURL + "\nhttps://example.invalid/2\nhttps://example.invalid/3")
        for letter in ["v", "м"] {
            let key = NSEvent.keyEvent(with: .keyDown, location: .zero, modifierFlags: [.command, .capsLock],
                                       timestamp: 0, windowNumber: app.panel.windowNumber, context: nil,
                                       characters: letter, charactersIgnoringModifiers: letter, isARepeat: false, keyCode: 9)!
            precondition(MenuPanel.editAction(key) == #selector(NSText.paste(_:)))
        }
        editor.setSelectedRange(NSRange(location: 0, length: (editor.string as NSString).length))
        board.clearContents()
        board.setString(firstURL, forType: .string)
        editor.pasteBoard(board)
        precondition(editor.string == firstURL)
        board.clearContents()
        board.setString(String(repeating: "a", count: 32769), forType: .string)
        editor.pasteBoard(board)
        precondition(editor.string == firstURL)
        let draft = SourceDraft("/tmp/A.torrent\n/tmp/B.torrent", kind: 1)
        precondition(draft.text.isEmpty && draft.files.count == 2)
        precondition(SourceDraft(firstURL, kind: 0).height > draft.height)
        let wrapped = SourceDraft("https://example.invalid/watch?v=sample\nhttps://example.invalid/sample-video-2", kind: 0)
        precondition(wrapped.height(for: 231) > wrapped.height(for: 300))
        precondition(wrapped.height(for: 231) <= 72)
        precondition(!SourceDraft.accepts(String(repeating: "link\n", count: 101)))
        precondition(YouTubeVideo.url("example_123")?.host == "www.youtube.com")
        precondition(YouTubeVideo.url("example&123") == nil)
        // Resize the document first, as AppKit does before the binding updates.
        let clip = SourceClipView(frame: NSRect(x: 0, y: 0, width: 230, height: 18))
        clip.documentView = editor
        for count in [2, 4, 7, 3, 1] {
            editor.frame.size.height = CGFloat(16 * count)
            let proposed = clip.bounds.offsetBy(dx: 0, dy: 14)
            let offset = clip.constrainBoundsRect(proposed).minY
            precondition(count > 4 ? offset > 0 : offset == 0, "Unexpected scroll before field resize")
        }
        #if compiler(>=6.2)
        if #available(macOS 26, *) {
            precondition(app.panel.contentView is NSGlassEffectView)
        }
        #endif
        let monitorHeight = app.panel.frame.height
        capture(host, "monitor")
        verifyRateAnimation(app)
        await verifySegments(app.panel)
        await verifyGrainProgress(app.panel)
        await verifyHistory(app.panel, model: model)
        await verifyTimeline(app.panel)
        precondition(host.view.bounds.width <= 340 && host.view.bounds.height <= 425)
        precondition(Sample.age(at: 0, width: 300) == 60)
        precondition(Sample.age(at: 300, width: 300) == 0)
        precondition(Sample.nearest(to: 30, in: [points[0], points[59]]) == nil)
        model.chartAge = Sample.age(at: 150, width: 300)
        precondition(Sample.nearest(to: model.chartAge, in: points)?.clock == "21:05:29")
        try? await Task.sleep(nanoseconds: 180_000_000)
        capture(host, "hover")
        model.chartAge = nil
        @MainActor func verifyTransition(growing: Bool, line: Int = #line) async {
            let start = CACurrentMediaTime()
            var height = app.panel.frame.height
            while CACurrentMediaTime() - start < 0.60 {
                let rect = app.panel.frame
                precondition(rect.maxY == top && rect.minX == left, "Panel shifted")
                precondition(app.panel.contentView!.layer?.cornerRadius == curve)
                precondition(growing ? rect.height >= height : rect.height <= height, "Height bounced at \(line), \(height) to \(rect.height), growing \(growing)")
                height = rect.height
                try? await Task.sleep(nanoseconds: 7_000_000)
            }
            precondition(abs(height - host.view.intrinsicContentSize.height) < 1,
                         "Height \(height) vs \(host.view.intrinsicContentSize.height) on \(model.hub.page?.screen ?? "-")")
            precondition(abs(height - host.view.bounds.height) < 1 &&
                         abs(height - app.panel.contentView!.bounds.height) < 1,
                         "The glass or the hosted view missed the last resize")
        }
        // Exercise the native form and a short dialog without invoking a real
        // controller or reading the user's configuration.
        let short = LibraryEntry(name: "Clip", caption: "4K", folder: false, position: nil, kind: "video", fraction: nil, duration: nil)
        let long = LibraryEntry(name: String(repeating: "Episode ", count: 12), caption: "4K",
                                folder: false, position: "3:17", kind: "video", fraction: 0.5, duration: 394)
        precondition(MovieTimeline.seconds(-10, width: 200, duration: 600) == 0)
        precondition(MovieTimeline.seconds(40, width: 200, duration: 600) == 120)
        precondition(MovieTimeline.seconds(201, width: 200, duration: 600) == 599.9)
        precondition(MovieTimeline.seconds(95, width: 200, duration: 10) == 4.75)
        precondition(MovieTimeline.clock(3671) == "1:01:11")
        precondition(short.titleAllowance == 0 && long.titleAllowance >= 20)
        @MainActor func fixture(_ modal: String) -> WorkspacePage {
            let key = modal.isEmpty ? "sources" : "watch-dismiss"
            let kind = modal.isEmpty ? "input" : "button"
            let value = modal.isEmpty ? (1...8).map { "https://example.invalid/\($0)" }.joined(separator: "\\n") : ""
            let raw = """
            {"seq":1,"page":"new","modal":"\(modal)","screen":"A\(modal)","revision":"1",
             "choices":"1","notice":"","warning":false,"fields":[
              {"id":"1","key":"\(key)","kind":"\(kind)","text":"Flow","value":"\(value)","depth":0,"disabled":false}]}
            """
            return try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
        }
        model.hub.page = fixture("")
        model.hub.route = "new"
        await verifyTransition(growing: true)
        @MainActor func sourceEditor(_ view: NSView) -> SourceTextView? {
            if let editor = view as? SourceTextView { return editor }
            for child in view.subviews { if let found = sourceEditor(child) { return found } }
            return nil
        }
        guard let source = sourceEditor(app.host.view), let links = source.enclosingScrollView,
              let container = source.textContainer else { preconditionFailure("Missing links editor") }
        precondition(container.size.width < verifyScroller(links).frame.minX, "Links overlap the scrollbar")
        let fullHeight = app.panel.frame.height
        model.hub.page = fixture("WatchActions")
        await verifyTransition(growing: false)
        precondition(app.panel.frame.height < fullHeight)
        model.hub.page = fixture("")
        await verifyTransition(growing: true)
        precondition(app.panel.frame.height == fullHeight)
        // The disclosure is already open when the background size lookup finishes.
        // Keep the result above the bottom mask without pinning it to the top.
        func analysis(_ pending: Bool) -> WorkspacePage {
            let padding = (0..<22).map { i in
                #"{"id":"p\#(i)","key":"p","kind":"text","text":"Option","depth":0,"disabled":false}"#
            }.joined(separator: ",")
            let raw = """
            {"seq":2,"page":"new","modal":"","screen":"A","revision":"2",
             "choices":"1","notice":"","warning":false,"loading":"\(pending ? "size" : "")","fields":[
              \(padding),
              {"id":"sel","key":"selection","kind":"fold","text":"Details","depth":0,"on":true,"disabled":false},
              {"id":"bytes","key":"size-summary","kind":"text","text":"\(pending ? "Checking" : "Size · 42 MB")","depth":1,"disabled":false},
              {"id":"more","key":"row-summary","kind":"text","text":"More information","depth":1,"disabled":false}]}
            """
            return try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
        }
        @MainActor func anchor(_ view: NSView) -> NSView? {
            if view.identifier?.rawValue == "anchor-bytes" { return view }
            for child in view.subviews { if let match = anchor(child) { return match } }
            return nil
        }
        model.hub.page = analysis(true)
        try? await Task.sleep(nanoseconds: 580_000_000)
        let summary = anchor(host.view)!
        let resultClip = summary.enclosingScrollView!.contentView
        precondition(summary.convert(summary.bounds, to: resultClip).maxY > resultClip.bounds.maxY)
        model.hub.page = analysis(false)
        try? await Task.sleep(nanoseconds: 540_000_000)
        let result = anchor(host.view)!
        let gap = resultClip.bounds.maxY - result.convert(result.bounds, to: resultClip).maxY
        precondition(gap >= 16 && gap <= 20, "Size outside the viewport or too much scrolling: \(gap)")
        let position = resultClip.bounds.origin
        let list = result.enclosingScrollView!
        // ScrollAttachment configures AppKit on the next main-queue turn.
        for _ in 0..<30 {
            if list.verticalScroller?.controlSize == .mini { break }
            try? await Task.sleep(nanoseconds: 10_000_000)
        }
        let prior = verifyScroller(list).doubleValue
        model.hub.page = analysis(false)
        try? await Task.sleep(nanoseconds: 320_000_000)
        precondition(resultClip.bounds.origin == position)
        resultClip.scroll(to: .zero)
        result.enclosingScrollView!.reflectScrolledClipView(resultClip)
        try? await Task.sleep(nanoseconds: 60_000_000)
        let thumb = verifyScroller(list)
        precondition(thumb.doubleValue != prior, "Scroller did not follow the document")
        if #available(macOS 14, *) {
            precondition(thumb.frame.minY >= WorkspaceControls.height, "Scroller went behind the tabs")
            precondition(thumb.frame.maxY <= list.bounds.height - 16, "Scroller went into the bottom fade")
        }
        // Send only to the fixture panel. Do not move the pointer or click the desktop.
        let panel = app.panel
        @MainActor func mouse(_ type: NSEvent.EventType, _ x: Double, _ y: Double) {
            let point = NSPoint(x: x, y: panel.frame.height - y)
            let e = NSEvent.mouseEvent(with:type,location:point,modifierFlags:[],timestamp:ProcessInfo.processInfo.systemUptime,
                                      windowNumber:panel.windowNumber,context:nil,eventNumber:1,clickCount:1,pressure:1)!
            panel.sendEvent(e)
        }
        // Expanding ordinary content must not change even one outer frame.
        func addForm(_ open: Bool) -> WorkspacePage {
            let details = open ? #",{"id":"data","key":"description","kind":"text","text":"Options","depth":1,"disabled":false}"# : ""
            let raw = """
            {"seq":3,"page":"new","modal":"","screen":"Stable","revision":"3",
             "choices":"1","notice":"","warning":false,"fields":[
              {"id":"source","key":"source-kind","kind":"select","index":0,"options":["URL"],"depth":0,"disabled":false},
              {"id":"opts","key":"selection","kind":"fold","on":\(open),"text":"More","depth":0,"disabled":false}\(details)]}
            """
            return try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
        }
        model.hub.page = addForm(false)
        try? await Task.sleep(nanoseconds: 460_000_000)
        let fixed = panel.frame
        for expanded in [true, false] {
            model.hub.page = addForm(expanded)
            for _ in 0..<28 {
                try? await Task.sleep(nanoseconds: 13_000_000)
                precondition(panel.frame == fixed, "Disclosure changed panel bounds")
            }
        }
        // Flow Skip replaces a disclosure subtree inside the same Add screen.
        func skipForm(_ open: Bool) -> WorkspacePage {
            let extra = open ? #",{"id":"marks","key":"skip-summary","kind":"text","text":"SponsorBlock","depth":1,"disabled":false,"facts":{"duration":"600","caption":"Фрагментов 2 · 0:45","lengths":"Всего 10:00 · без вставок 9:15"},"rows":[["105","120","Интеграция","0:15","1:45","2:00","on"],["415","445","Интеграция","0:30","6:55","7:25","on"]]}"# : ""
            let raw = """
            {"seq":4,"page":"new","modal":"","screen":"Stable","revision":"4",
             "choices":"1","notice":"","warning":false,"fields":[
              {"id":"source","key":"source-kind","kind":"select","index":0,"options":["URL"],"depth":0,"disabled":false},
              {"id":"mode","key":"skip-options","kind":"fold","text":"Рекламные интеграции","on":false,"depth":0,"disabled":false,"facts":{"mode":"Умный пропуск"}},
              {"id":"opts","key":"skip-inspection","kind":"fold","on":\(open),"text":"Рекламные интеграции","depth":0,"disabled":false}\(extra)]}
            """
            return try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
        }
        model.hub.page = skipForm(false)
        try? await Task.sleep(nanoseconds: 400_000_000)
        let skipBounds = panel.frame
        for (expanded, frames) in [(true, 5), (false, 4), (true, 36), (false, 32)] {
            model.hub.page = skipForm(expanded)
            for _ in 0..<frames {
                try? await Task.sleep(nanoseconds: 13_000_000)
                precondition(panel.frame == skipBounds, "Flow Skip changed panel bounds")
            }
            if frames == 36 { capture(host, "skip-timeline") }
        }
        // Totals, an unknown size and the inline chart must all fit the same window.
        var closedQueue: WorkspacePage?
        for (fraction, period) in [("0.28", "null"), ("null", "60"), ("0.91", "0"),
                                   ("0.91", "null"), ("0.91", "0")] {
            let raw = """
            {"seq":1,"page":"queue","modal":"","screen":"Q","revision":"1",
             "choices":"1","notice":"","warning":false,"fields":[
              {"id":"1","key":"jobs","kind":"table","depth":0,"disabled":false,"index":0,
               "period":\(period),"style":"downloading","text":"1 MB/s",
               "samples":[{"age":20,"value":1000000,"clock":"12:00:00","rate":"1 MB/s"}],
               "rows":[["Movie","Downloading","0,5%","1 MB / 200 MB","1 MB/s","—","1s"]]},
              {"id":"2","key":"queue-totals","kind":"total","depth":0,"disabled":false,
               "summary":{"fraction":\(fraction),"ready":1,"count":2,"target":"Google Drive",
               "amount":"2 GB / 5 GB","rate":"1 MB/s","elapsed":"2 min","scope":"To Drive","eta":"—"}},
              {"id":"3","key":"details","kind":"button","text":"Подробности","depth":0,"disabled":false},
              {"id":"4","key":"pause","kind":"button","text":"Пауза","depth":0,"disabled":false},
              {"id":"5","key":"remove","kind":"button","text":"Удалить","depth":0,"disabled":false}]}
            """
            model.hub.route = "queue"
            model.hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
            precondition(model.hub.page?.field("jobs")?.period == Int(period))
            await verifyTransition(growing: period != "null")
            if period == "null" { closedQueue = model.hub.page }
            precondition(app.panel.frame.height <= fullHeight)
        }
        // A running install uses one compact layout from preparation to the last byte.
        let previousQueue = model.hub.page!
        for step in [-1.0, 0.42, 1.0] {
            let raw = """
            {"seq":7,"page":"settings","modal":"InstallDialog","screen":"I","revision":"3",
             "choices":"1","notice":"","warning":false,"fields":[
              {"id":"1","key":"install-heading","kind":"heading","text":"Устанавливаем обновление Flow 1.2.3","depth":0,"disabled":false},
              {"id":"2","key":"install-progress","kind":"text","text":"Проверяем сборку и состояние очереди…","depth":0,"disabled":false,"progress":\(step)}]}
            """
            model.hub.route = "settings"
            model.hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
            await verifyTransition(growing: false)
            precondition(app.panel.frame.height == 100)
            if step == 0.42 { capture(host, "install") }
        }
        model.hub.route = "queue"
        model.hub.page = previousQueue
        await verifyTransition(growing: true)
        // Reverse a collapse before its delayed cleanup can discard the chart.
        let openQueue = model.hub.page!
        let before = app.panel.frame.height
        model.hub.page = closedQueue!
        try? await Task.sleep(nanoseconds: 115_000_000)
        model.hub.page = openQueue
        try? await Task.sleep(nanoseconds: 600_000_000)
        precondition(app.panel.frame.height == before && abs(host.view.bounds.height - before) < 1)
        // Disclose the totals with the real footer in place. Even a second
        // click in mid-fold must leave the original top and bottom intact.
        model.hub.page = closedQueue!
        await verifyTransition(growing: false)
        let folded = panel.frame.height
        let y = folded - 67
        @MainActor func totals() {
            mouse(.leftMouseDown, 100, y)
            mouse(.leftMouseUp, 100, y)
        }
        totals()
        await verifyTransition(growing: true)
        precondition(panel.frame.height > folded)
        capture(host, "totals")
        totals()
        await verifyTransition(growing: false)
        precondition(panel.frame.height == folded)
        totals()
        try? await Task.sleep(nanoseconds: 115_000_000)
        totals()
        try? await Task.sleep(nanoseconds: 550_000_000)
        precondition(panel.frame.height == folded && panel.frame.maxY == top)
        // The last disclosure already includes 9 pt below its label. Extra
        // document padding would create a large gap before the totals.
        model.hub.page = queueOrderPage(false, false)
        try? await Task.sleep(nanoseconds: 540_000_000)
        let orderHeader = anchor(host.view)!
        let orderList = orderHeader.enclosingScrollView!
        let orderClip = orderList.contentView
        let orderHeight = panel.frame.height
        let bottom = orderClip.bounds.maxY - orderHeader.convert(orderHeader.bounds, to: orderClip).maxY
        precondition(abs(bottom) <= 1, "Unexpected blank space after queue order")
        model.hub.page = queueOrderPage(true, false)
        await verifyTransition(growing: true)
        precondition(panel.frame.height > orderHeight && orderClip.bounds.minY == 0)
        capture(host, "queue-order")
        model.hub.page = queueOrderPage(false, false)
        await verifyTransition(growing: false)
        precondition(panel.frame.height == orderHeight)
        model.hub.page = queueOrderPage(true, false)
        try? await Task.sleep(nanoseconds: 115_000_000)
        model.hub.page = queueOrderPage(false, false)
        try? await Task.sleep(nanoseconds: 580_000_000)
        precondition(panel.frame.height == orderHeight && panel.frame.maxY == top && !panel.followingFold)
        // Even with a long warning and an open graph the last control can
        // scroll clear of the fixed footer. Removing the warning refits it.
        model.hub.page = queueOrderPage(false, true, warning: true)
        await verifyTransition(growing: true)
        var finalScroll = orderClip.bounds
        finalScroll.origin.y = orderList.documentView!.bounds.height - finalScroll.height
        precondition(finalScroll.minY > 0)
        orderClip.scroll(to: orderClip.constrainBoundsRect(finalScroll).origin)
        orderList.reflectScrolledClipView(orderClip)
        try? await Task.sleep(nanoseconds: 120_000_000)
        precondition(abs(orderClip.bounds.maxY - orderHeader.convert(orderHeader.bounds, to: orderClip).maxY) <= 1)
        model.hub.page = queueOrderPage(false, true)
        await verifyTransition(growing: false)
        precondition(orderClip.bounds.minY == 0 && panel.frame.height < fullHeight)
        // Pausing a waiting job and starting it immediately are both valid.
        // Verify the actual viewport, since the outer panel stays 334 pt even
        // when an oversized footer pushes the entire workspace off both edges.
        for resume in ["Продолжить", "Запустить сейчас"] {
            let raw = """
            {"seq":1,"page":"queue","modal":"","screen":"Wide","revision":"1",
             "choices":"1","notice":"","warning":false,"fields":[
              {"id":"notice","key":"queue-warning","kind":"text","depth":0,"disabled":false,
               "text":"Очередь ждёт задания «Путешествие к северным островам». Нажмите «Продолжить» после исправления."},
              {"id":"1","key":"jobs","kind":"table","depth":0,"disabled":false,"index":0,
               "transfers":[{"id":"demo","state":"error","at":100,"problem":{"title":"Не удалось прочитать cookies Safari","recovery":"privacy"}}],
               "rows":[["Путешествие к северным островам и ледникам Арктики · 4K.mp4","Ошибка","0%","Размер не сообщён","—","—","—"]]},
              {"id":"bytes","key":"order","kind":"fold","depth":0,"disabled":false,"on":false,"text":"Порядок очереди и сон Mac"},
              {"id":"2","key":"queue-totals","kind":"total","depth":0,"disabled":false,
               "summary":{"ready":0,"count":1,"target":"Mac","amount":"0 Б / —","rate":"—","elapsed":"—","scope":"","eta":"—"}},
              {"id":"3","key":"details","kind":"button","text":"Подробности","depth":0,"disabled":false},
              {"id":"4","key":"pause","kind":"button","text":"Пауза","depth":0,"disabled":false},
              {"id":"5","key":"remove","kind":"button","text":"Удалить","depth":0,"disabled":false},
              {"id":"6","key":"queue-later","kind":"button","text":"В очередь","depth":0,"disabled":false},
              {"id":"7","key":"resume","kind":"button","text":"\(resume)","depth":0,"disabled":false}]}
            """
            model.hub.route = "queue"
            model.hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
            try? await Task.sleep(nanoseconds: 580_000_000)
            let list = anchor(host.view)!.enclosingScrollView!
            let rect = list.convert(list.bounds, to: host.view)
            capture(host, resume == "Продолжить" ? "queue-error" : "queue-start")
            precondition(rect.minX >= 16 && rect.maxX <= host.view.bounds.width - 2, "Queue extends past its insets: \(rect)")
        }
        // Keep shared links synthetic and out of pasteboards. The same form
        // survives a failed request, then gives way to a compact file sheet.
        model.hub.route = "library"
        @MainActor func watchScreen(_ name: String, modal: String, fields: String) async {
            let raw = """
            {"seq":6,"page":"library","modal":"\(modal)","screen":"\(modal)6","revision":"6",
             "choices":"6","notice":"","warning":false,"fields":[\(fields)]}
            """
            model.hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
            try? await Task.sleep(nanoseconds: 600_000_000)
            capture(host, name)
        }
        let linkForm = """
          {"id":"link","key":"watch-link","kind":"input","depth":0,"disabled":false},
          {"id":"tip","key":"watch-link-tip","kind":"text","depth":0,"disabled":false,
           "text":"Вставьте ссылку на файл или папку. Flow проверит доступ через подключённый аккаунт."},
          {"id":"cancel","key":"watch-link-cancel","kind":"button","depth":0,"disabled":false,"text":"Отмена"},
          {"id":"open","key":"watch-link-open","kind":"button","depth":0,"disabled":false,"style":"primary","text":"Открыть"}
        """
        await watchScreen("watch-link", modal: "WatchLink", fields: linkForm)
        let linkHeight = panel.frame.height
        await watchScreen("watch-link-error", modal: "WatchLink", fields: linkForm + """
          ,{"id":"error","key":"watch-link-error","kind":"text","depth":0,"disabled":false,
            "text":"Нет доступа к файлу или папке. Проверьте ссылку и аккаунт Google Диска."}
        """)
        precondition(panel.frame.height > linkHeight && panel.frame.height < 320)
        await watchScreen("youtube-landing", modal: "", fields: """
          {"id":"summary","key":"library-summary","kind":"text","depth":0,"disabled":false},
          {"id":"home","key":"watch-home","kind":"button","depth":0,"disabled":false},
          {"id":"refresh","key":"watch-refresh","kind":"button","depth":0,"disabled":false,
           "facts":{"mode":"downloads","downloads":"YouTube","root":"YouTube","folder":""}},
          {"id":"status","key":"watch-status","kind":"text","depth":0,"disabled":false,
           "facts":{"mode":"downloads","count":"3","total":"3","size":"1,1 ГБ"}},
          {"id":"files","key":"watch-files","kind":"table","depth":0,"disabled":false,
           "rows":[["Прогулка по побережью.mp4"],["Северное сияние.mp4"],["Утро в горах.mp4"]],"media":[
            {"name":"Прогулка по побережью","folder":false,"caption":"2:00  ·  186 МБ  ·  4K  ·  MP4","kind":"video","duration":120,"position":"0:24","fraction":0.2},
            {"name":"Северное сияние","folder":false,"caption":"4:18  ·  397 МБ  ·  4K  ·  MP4","kind":"video"},
            {"name":"Утро в горах","folder":false,"caption":"7:36  ·  560 МБ  ·  4K  ·  MP4","kind":"video"}]}
        """)
        await watchScreen("watch-shared", modal: "", fields: """
          {"id":"summary","key":"library-summary","kind":"text","depth":0,"disabled":false},
          {"id":"home","key":"watch-home","kind":"button","depth":0,"disabled":false},
          {"id":"up","key":"watch-up","kind":"button","depth":0,"disabled":false},
          {"id":"refresh","key":"watch-refresh","kind":"button","depth":0,"disabled":false,
           "facts":{"mode":"shared","root":"Северное сияние и полярная ночь","folder":"Зима/Декабрь"}},
          {"id":"files","key":"watch-files","kind":"table","depth":0,"disabled":false,
           "rows":[["Закат.mp4"]],"media":[{"name":"Закат.mp4","folder":false,"caption":"2:00  ·  4K","kind":"video"}]}
        """)
        await watchScreen("watch-restricted", modal: "WatchActions", fields: """
          {"id":"item","key":"watch-item","kind":"text","depth":0,"disabled":false,
           "media":[{"name":"Закат.mp4","folder":false,"caption":"125 МБ  ·  MP4","kind":"file"}]},
          {"id":"why","key":"watch-restriction","kind":"text","depth":0,"disabled":false,
           "text":"Владелец запретил скачивание. Откройте файл на Google Диске."},
          {"id":"web","key":"watch-drive-open","kind":"button","depth":0,"disabled":false},
          {"id":"end","key":"watch-dismiss","kind":"button","text":"Закрыть","depth":0,"disabled":false}
        """)
        precondition(panel.frame.height < 320)
        await verifyDustBounds(app)
        model.hub.route = "library"
        await verifyMovieFrames(app)
        // Exercise the real Watch footer and a short, widely spaced normalized series.
        let watching = """
        {"seq":7,"page":"library","modal":"WatchActions","screen":"movie","revision":"7",
         "choices":"7","notice":"","warning":false,"fields":[
          {"id":"title","key":"watch-item","kind":"text","depth":0,"disabled":false,
           "media":[{"name":"Clip","folder":false,"caption":"2:00  ·  4K","kind":"video","duration":120}]},
          {"id":"iina","key":"play-iina","kind":"button","depth":0,"disabled":false},
          {"id":"monitor","key":"playback-status","kind":"viewing","style":"iina","depth":0,"disabled":false,
           "facts":{"source":"Cloud","speed":"2 MB/s","time":"0:15 / 2:00","status":"Playing","size":"500 MB",
                    "bufferBytes":"70 MB","received":"90 MB","reserve":"0:25","stalls":"0","average":"2 MB/s"},
           "automatic":true,"period":0,"span":1,"paused":false,
           "progress":0.125,"buffered":0.33,"samples":[
            {"at":10,"wall":110,"age":60,"value":1500000,"clock":"0:10","rate":"1.5 MB/s"},
            {"at":11,"wall":111,"age":0,"value":2000000,"clock":"0:11","rate":"2 MB/s"}]},
          {"id":"end","key":"watch-dismiss","kind":"button","text":"Close","depth":0,"disabled":false}]}
        """
        model.hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(watching.utf8))
        try? await Task.sleep(nanoseconds: 650_000_000)
        let movieHeight = panel.frame.height
        @MainActor func toggleFacts() {
            let y = panel.frame.height - 33
            mouse(.leftMouseDown, 48, y)
            mouse(.leftMouseUp, 48, y)
        }
        toggleFacts()
        await verifyTransition(growing: true)
        precondition(panel.frame.height > movieHeight, "Watch details did not expand")
        capture(host, "watch-details")
        toggleFacts()
        await verifyTransition(growing: false)
        toggleFacts()
        try? await Task.sleep(nanoseconds: 118_000_000)
        toggleFacts()
        try? await Task.sleep(nanoseconds: 600_000_000)
        precondition(panel.frame.height == movieHeight && panel.frame.maxY == top)
        let stream = watching
            .replacingOccurrences(of: #""source":"Cloud""#,
                with: #""origin":"youtube","source":"YouTube","ranges":"[[0,0.25],[0.7,0.84]]","diskCache":"72 МБ / 512 МБ","targetReserve":"01:30""#)
            .replacingOccurrences(of: #""paused":false"#, with: #""paused":true,"pauses":[{"at":11,"age":0}]"#)
            .replacingOccurrences(of: "Playing", with: "Пауза")
            .replacingOccurrences(of: #"{"id":"iina","key":"play-iina""#,
                                  with: #"{"id":"save","key":"yt-monitor-save","text":"Скачать""#)
        model.hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(stream.utf8))
        try? await Task.sleep(nanoseconds: 500_000_000)
        precondition(panel.frame.height == movieHeight && panel.frame.width == 334)
        capture(host, "youtube-playback")
        model.chartAge = 30
        try? await Task.sleep(nanoseconds: 380_000_000)
        capture(host, "youtube-paused-hover")
        let resumed = stream
            .replacingOccurrences(of: #""paused":true"#, with: #""paused":false"#)
            .replacingOccurrences(of: #""at":11,"age":0"#, with: #""at":11,"age":30"#)
            .replacingOccurrences(of: #""at":11,"wall":111,"age":0"#, with: #""at":12,"wall":112,"age":0"#)
            .replacingOccurrences(of: "Пауза", with: "Просмотр")
        model.hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(resumed.utf8))
        try? await Task.sleep(nanoseconds: 960_000_000)
        capture(host, "youtube-resumed-hover")
        model.chartAge = nil
        toggleFacts()
        await verifyTransition(growing: true)
        precondition(panel.frame.height > movieHeight)
        capture(host, "youtube-cache")
        toggleFacts()
        await verifyTransition(growing: false)
        mouse(.leftMouseDown, 251, movieHeight - 33)
        mouse(.leftMouseUp, 251, movieHeight - 33)
        try? await Task.sleep(nanoseconds: 440_000_000)
        precondition(model.settings && model.editingViewing)
        let transfer = model.prefs.hidden
        mouse(.leftMouseDown, 53, 140)
        mouse(.leftMouseUp, 53, 140)
        try? await Task.sleep(nanoseconds: 230_000_000)
        precondition(model.prefs.hidden == transfer && model.prefs.viewing.active == ["readRate", "position"])
        let saved = try! JSONDecoder().decode(Preferences.self, from: Data(contentsOf: model.file))
        precondition(saved.viewing.active == ["readRate", "position"])
        let old = #"{"indicators":["percent","speed","time","direction"],"sections":["progress","chart","details","upcoming","controls"],"hidden":["speed","time","direction"]}"#
        let legacy = try! JSONDecoder().decode(Preferences.self, from: Data(old.utf8))
        precondition(legacy.valid && legacy.viewing.active == ["readRate"] && legacy.barHeight == 9)
        for height in Preferences.heights {
            model.prefs.progressHeight = height
            let restored = try! JSONDecoder().decode(Preferences.self, from: JSONEncoder().encode(model.prefs))
            precondition(restored.barHeight == height)
        }
        precondition(Preferences(progressHeight: 7).barHeight == 9 && Preferences(progressHeight: 13).barHeight == 9)
        model.prefs.progressHeight = 5
        model.editingViewing = false
        let previousLayout = model.layout
        model.layout = previousLayout
        model.persist()
        let restored = Model(file: model.file)
        precondition(restored.prefs.barHeight == 5 && restored.prefs.valid)
        model.prefs.progressHeight = 9
        precondition(TransferBar.isLive("uploading") && !TransferBar.isLive("paused"))
        var plain = FlowGrainField(seed: 53)
        plain.step(delta: 1/60, level: 116, flow: 0.5, energy: 0, height: 12, width: 300)
        precondition(plain.grains.count == FlowGrainField.count(for: 116, width: 300))
        var touched = plain
        for _ in 0..<12 {
            plain.step(delta: 1/60, level: 116, flow: 0.5, energy: 1, height: 12, width: 300)
            touched.step(delta: 1/60, level: 116, flow: 0.5, energy: 1, height: 12, width: 300,
                         cursor: SIMD2(40, 6))
        }
        func near(_ field: FlowGrainField) -> Int {
            field.grains.filter { abs($0.x - 40) < 3 && abs($0.y - 6) < 3 }.count
        }
        precondition(near(touched) < near(plain))
        var packed: [Float] = []
        touched.write(into: &packed, level: 116, width: 300)
        precondition(packed.count == touched.grains.count * 4 && packed.allSatisfy { $0.isFinite })
        // The edge is a change in density, never a hard cut. Preserve both
        // the short trail and the few long-lived grains ahead of it.
        let visible = stride(from: 0, to: packed.count, by: 4).filter { packed[$0+3] > 0.05 }
        let dense = visible.filter { packed[$0] >= 76 && packed[$0] < 116 }
        let trail = visible.filter { packed[$0] >= 116 && packed[$0] < 156 }
        precondition(!trail.isEmpty && trail.count < dense.count)
        precondition(visible.contains { packed[$0] >= 156 && packed[$0] < 300 })
        touched.write(into: &packed, level: 0, width: 300)
        precondition(packed.isEmpty)
        model.settings = false
        model.prefs.playback = nil
        let event = #"{"playing":{"id":"a","title":"Test","paused":false,"values":{"readRate":"0 MB/s"}}}"#
        for paused in [false, true, false] {
            let value = event.replacingOccurrences(of: "false", with: String(paused))
            guard case .playback(let playing) = try! JSONDecoder().decode(WorkspaceEvent.self, from: Data(value.utf8)) else {
                preconditionFailure("Lost playback event")
            }
            model.hub.playing = playing
            precondition(app.displayedTitle == (paused ? "Ⅱ" : "0 MB/s"))
            try? await Task.sleep(nanoseconds: 285_000_000)
        }
        // Several readings can arrive before the display link fires once.
        for rate in ["12 MB/s", "13 MB/s", "9 MB/s"] {
            model.hub.playing = Playing(id: "a", title: "Test", paused: false, values: ["readRate": rate])
        }
        if !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            precondition(app.displayedTitle == "12 MB/s", "Retargeted a running roll")
        }
        try? await Task.sleep(nanoseconds: 600_000_000)
        precondition(app.displayedTitle == "9 MB/s", "Lost the latest reading")
        model.hub.playing = nil
        model.hub.route = "queue"
        model.hub.page = closedQueue!
        try? await Task.sleep(nanoseconds: 520_000_000)
        model.hub.back()
        await verifyTransition(growing: folded < monitorHeight)

        app.show(settings: true)
        await verifyTransition(growing: true)
        capture(host, "editor")
        precondition(model.settings)
        mouse(.leftMouseDown,53,140)
        mouse(.leftMouseUp,53,140)
        try? await Task.sleep(nanoseconds: 250_000_000)
        precondition(!model.prefs.hidden.contains("speed"), "Checkbox did not toggle")
        mouse(.leftMouseDown,31,140)
        try? await Task.sleep(nanoseconds: 60_000_000)
        for dy in [5,11,18,23,27] {
            mouse(.leftMouseDragged,31 + Double(dy)/2,140 - Double(dy))
            try? await Task.sleep(nanoseconds: 50_000_000)
        }
        capture(host,"dragging")
        precondition(model.prefs.indicators.first == "percent", "Saved before release")
        mouse(.leftMouseUp,44,113)
        try? await Task.sleep(nanoseconds: 300_000_000)
        capture(host,"dropped")
        precondition(model.prefs.indicators.first == "speed" && !model.prefs.hidden.contains("speed"))
        precondition(app.displayedTitle == "12,4 МБ/с  74,0%" && app.status.button?.image != nil)
        precondition(Model(file: model.file).title(for: movie) == "12,4 МБ/с  74,0%")
        // Grab a label rather than its handle. Crossing multiple slots should
        // not toggle the checkbox, nor move anything in the other group.
        mouse(.leftMouseDown,112,252)
        for dy in [6,22,44,61,78] {
            mouse(.leftMouseDragged,103,252 + Double(dy))
            try? await Task.sleep(nanoseconds: 26_000_000)
        }
        mouse(.leftMouseUp,103,330)
        try? await Task.sleep(nanoseconds: 310_000_000)
        precondition(model.prefs.sections[3] == "progress" && !model.prefs.hidden.contains("progress"))
        precondition(model.prefs.indicators.first == "speed")
        precondition(panel.frame.minX == left && panel.frame.maxY == top)
        model.settings = false
        model.receive(Snapshot())
        precondition(app.status.button?.image != nil && app.status.button?.title.isEmpty == true)
        await verifyTransition(growing: false)
        capture(host, "empty")
        // The menu editor and the other categories share an upper-right Back
        // button. A short form must fit without reserving the four-tab strip.
        let settings = """
        {"page":"settings","modal":"","screen":"prefs.system","seq":1,"revision":"1","choices":"1",
         "warning":false,"notice":"","fields":[
           {"id":"1","key":"prefs-picker","kind":"select","text":"Select","facts":{"section":"system"},
            "depth":0,"disabled":false,"index":0,"options":["Фоновая работа"]},
           {"id":"2","key":"setting-menu_bar","kind":"toggle","on":true,"depth":0,"disabled":false,
            "facts":{"preference":"Показывать Flow в строке меню"}},
           {"id":"3","key":"prefs-undo","kind":"button","disabled":true,"depth":0},
           {"id":"4","key":"save-settings","kind":"button","disabled":false,"depth":0}]}
        """
        model.hub.route = "settings"
        model.hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(settings.utf8))
        try? await Task.sleep(nanoseconds: 520_000_000)
        capture(host, "preferences")
        precondition(panel.frame.height < 240, "Short settings grew to the full tab height")
        mouse(.leftMouseDown,304,29)
        mouse(.leftMouseUp,304,29)
        try? await Task.sleep(nanoseconds: 450_000_000)
        precondition(model.hub.route.isEmpty)
        model.hub.page = nil
        model.hub.route = "queue"
        await verifyTransition(growing: true)
        precondition(app.panel.frame.height == WorkspacePage.emptyQueueHeight + 30)
        model.hub.back()
        await verifyTransition(growing: false)
        model.settings = true
        try? await Task.sleep(nanoseconds: 85_000_000)
        model.settings = false
        await verifyTransition(growing: false)

        // Reproduce the system-wide mouse-down followed by the button action.
        let anchor = buttonWindow.frame
        let logo = button.image!
        let icon = NSPoint(x: anchor.midX, y: anchor.midY)
        app.outsideClick(at: icon, type: .leftMouseDown, inStatusSession: false)
        precondition(panel.presented)
        app.show(settings: false)
        precondition(!panel.presented && !button.isHighlighted)
        for _ in 0..<15 {
            try? await Task.sleep(nanoseconds: 12_000_000)
            precondition(button.image === logo, "Dismissal repainted the logo")
        }
        precondition(!panel.isVisible)

        // The remote menu bar delivers the opening release, then a second
        // press without a corresponding target/action. No performClick here.
        app.show(settings: false)
        app.outsideClick(at: icon, type: .leftMouseUp, inStatusSession: true)
        precondition(panel.presented)
        app.outsideClick(at: icon, type: .leftMouseDown, inStatusSession: true)
        app.outsideClick(at: icon, type: .leftMouseUp, inStatusSession: true)
        precondition(!panel.presented && button.image === logo)
        try? await Task.sleep(nanoseconds: 200_000_000)
        precondition(!panel.isVisible)

        app.show(settings: true)
        precondition(panel.presented && model.settings)
        let outside = NSPoint(x: panel.frame.minX - 50, y: panel.frame.minY - 50)
        app.outsideClick(at: outside, type: .leftMouseDown, inStatusSession: true)
        #if compiler(>=6.4)
        if #available(macOS 27, *) {
            app.statusItemDidEndExpandedInterfaceSession(app.status, animated: false)
            precondition(panel.presented, "Ending the system highlight cancelled a potential file drop")
        }
        #endif
        app.outsideClick(at: .init(x: outside.x + 12, y: outside.y), type: .leftMouseDragged, inStatusSession: true)
        app.outsideClick(at: outside, type: .leftMouseUp, inStatusSession: true)
        precondition(panel.presented)
        panel.choosing = true
        app.outsideClick(at: outside, type: .rightMouseDown, inStatusSession: true)
        panel.choosing = false
        precondition(panel.presented)
        app.outsideClick(at: outside, type: .leftMouseDown, inStatusSession: true)
        app.outsideClick(at: outside, type: .leftMouseUp, inStatusSession: true)
        precondition(!panel.presented)
        app.show(settings: false)
        try? await Task.sleep(nanoseconds: 360_000_000)
        precondition(panel.presented && !model.settings && button.image != nil && panel.alphaValue == 1)
        precondition(button.image === logo)
        panel.cancelOperation(nil)
        precondition(!panel.isVisible && !button.isHighlighted)
        // Programmatic button actions exercise AppKit's momentary fallback.
        // After the action returns AppKit clears the pressed state internally.
        button.performClick(nil)
        try? await Task.sleep(nanoseconds: 60_000_000)
        precondition(panel.presented && button.isHighlighted && button.image === logo)
        button.performClick(nil)
        try? await Task.sleep(nanoseconds: 200_000_000)
        precondition(!panel.isVisible && !button.isHighlighted && button.image === logo)

        // Simulate wake callbacks only in this fixture, without sleeping
        // the host or broadcasting a notification to other applications.
        let original = app.status
        app.show(settings: true)
        app.menuWoke(Notification(name: NSWorkspace.didWakeNotification))
        app.menuWoke(Notification(name: NSWorkspace.screensDidWakeNotification))
        try? await Task.sleep(nanoseconds: 950_000_000)
        precondition(panel.presented && model.settings && app.status === original)
        panel.dismiss()
        try? await Task.sleep(nanoseconds: 1_050_000_000)
        let renewed = app.status
        precondition(renewed !== original && renewed.button?.image != nil && !panel.isVisible)
        model.receive(Snapshot(items: [movie], count: 1))
        app.menuWoke(Notification(name: NSWorkspace.sessionDidBecomeActiveNotification))
        try? await Task.sleep(nanoseconds: 1_050_000_000)
        precondition(app.status !== renewed && app.displayedTitle == "12,4 МБ/с  74,0%")
        let fresh = app.status.button!
        precondition(fresh.image != nil && fresh.window != nil)
        fresh.performClick(nil)
        try? await Task.sleep(nanoseconds: 250_000_000)
        precondition(panel.presented && panel.alphaValue == 1)
        fresh.performClick(nil)
        try? await Task.sleep(nanoseconds: 230_000_000)
        precondition(!panel.isVisible)
        // Simulate a window left logically ordered but physically missing.
        // Keep the existing hosted view and the settings page across repair.
        app.show(settings: true)
        try? await Task.sleep(nanoseconds: 235_000_000)
        precondition(panel.presented)
        app.simulatedAwake = false
        panel.alphaValue = 0
        try? await Task.sleep(nanoseconds: 540_000_000)
        precondition(app.panel === panel && panel.presented)
        app.simulatedAwake = true
        app.menuWoke(Notification(name: NSWorkspace.screensDidWakeNotification))
        try? await Task.sleep(nanoseconds: 1_150_000_000)
        let recovered = app.panel
        precondition(recovered !== panel && recovered.onScreen && !panel.isVisible)
        precondition(model.settings && model.hub.panel === recovered && host.view.window === recovered)
        app.show(settings: false)
        try? await Task.sleep(nanoseconds: 450_000_000)
        precondition(!recovered.isVisible && app.panel === recovered)
        NSApp.terminate(nil)
    }
}
