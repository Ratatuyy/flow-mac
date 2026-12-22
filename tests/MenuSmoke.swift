// Compile alongside the helper with -D FLOW_SMOKE. Only synthetic data is used.
import AppKit
import SwiftUI

@MainActor func capture(_ host: NSViewController, _ name: String) {
    let view = host.view
    view.layoutSubtreeIfNeeded()
    let b = view.bounds
    precondition(abs(b.height - view.intrinsicContentSize.height) < 1, "Panel clipped its contents")
    precondition(b.width >= 300 && b.height > 100, "Empty popover")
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

// Exercise AppKit delivery without a controller, a global mouse event or a
// real download. The selector must not swallow scroll or commit mid-drag.
@MainActor private func verifySegments(_ panel: NSPanel) async {
    let target = ScrollTarget()
    let list = NSScrollView(frame: NSRect(x: 0, y: 0, width: 300, height: 130))
    list.documentView = NSView(frame: NSRect(x: 0, y: 0, width: 300, height: 600))
    list.contentView.scroll(to: .zero)
    target.view = list
    var routes = [Int]()
    let view = NSHostingView(rootView: FlowSegments(labels: ["A", "B", "C", "D"], selected: 0,
                                                   target: target) { routes.append($0) })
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
    precondition(routes == [3, 1])
}

@MainActor func smoke(_ app: Delegate) {
    precondition(WorkspaceControls.periods(for: nil) == [60, 0])
    precondition(WorkspaceControls.periods(for: 599.9) == [60, 0])
    precondition(WorkspaceControls.periods(for: 600) == [60, 600, 0])
    precondition(WorkspaceControls.periods(for: 3599) == [60, 600, 0])
    precondition(WorkspaceControls.periods(for: 3600) == [60, 600, 3600, 0])
    let old = [GraphPoint(age: 5, value: 8, at: 15), GraphPoint(age: 3, value: 4, at: 17)]
    let moved = [GraphPoint(age: 5, value: 6, at: 16), GraphPoint(age: 4, value: 4, at: 17),
                 GraphPoint(age: 3, value: 12, at: 18)]
    let origins = GraphPoint.origins(from: old, to: moved)
    precondition(origins[0].age == 4 && origins[0].value == 6)
    precondition(origins[1] == old[1] && origins[2] == old[1])
    precondition(origins[2].toward(moved[2], fraction: 0.5).value == 8)
    precondition(origins[2].toward(moved[2], fraction: 1) == moved[2])
    let drag = RowMove(from: 1, count: 4, translation: CGSize(width: 13, height: 99))
    precondition(drag.to == 3 && drag.position(2).height == 27 && drag.position(0) == .zero)
    precondition(drag.position(1) == CGSize(width: 13, height: 126))
    var keys = ["a", "b", "c", "d"]
    drag.apply(&keys)
    precondition(keys == ["a", "c", "d", "b"])
    RowMove(from: 3, count: 4, translation: CGSize(width: 0, height: -54)).apply(&keys)
    precondition(keys == ["a", "b", "c", "d"])
    let model = app.model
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
    model.receive(Snapshot(items: [movie,next], count: 2))
    precondition(app.status.button?.title == "74%")
    let host = app.host
    Task { @MainActor in
        try? await Task.sleep(nanoseconds: 600_000_000)
        print("Menu", app.status.isVisible, app.status.button?.window?.frame ?? .zero)
        app.show(settings: false)
        try? await Task.sleep(nanoseconds: 700_000_000)
        guard app.panel.isVisible else {
            print("Popover could not open", host.view.frame, app.status.button?.window?.isVisible ?? false)
            exit(1)
        }
        let button = app.status.button!
        let buttonWindow = button.window!
        let top = app.panel.frame.maxY
        let left = app.panel.frame.minX
        let curve = app.panel.contentView!.layer?.cornerRadius
        precondition(curve == 26 && button.isHighlighted)
        #if compiler(>=6.2)
        if #available(macOS 26, *) {
            precondition(app.panel.contentView is NSGlassEffectView)
        }
        #endif
        capture(host, "monitor")
        await verifySegments(app.panel)
        precondition(host.view.bounds.width <= 340 && host.view.bounds.height <= 425)
        precondition(Sample.age(at: 0, width: 300) == 60)
        precondition(Sample.age(at: 300, width: 300) == 0)
        precondition(Sample.nearest(to: 30, in: [points[0], points[59]]) == nil)
        model.chartAge = Sample.age(at: 150, width: 300)
        precondition(Sample.nearest(to: model.chartAge, in: points)?.clock == "21:05:29")
        try? await Task.sleep(nanoseconds: 180_000_000)
        capture(host, "hover")
        model.chartAge = nil
        @MainActor func verifyTransition(growing: Bool) async {
            let start = CACurrentMediaTime()
            var height = app.panel.frame.height
            while CACurrentMediaTime() - start < 0.44 {
                let rect = app.panel.frame
                precondition(rect.maxY == top && rect.minX == left, "Panel shifted")
                precondition(app.panel.contentView!.layer?.cornerRadius == curve)
                precondition(growing ? rect.height >= height : rect.height <= height, "Height bounced")
                height = rect.height
                try? await Task.sleep(nanoseconds: 7_000_000)
            }
            precondition(abs(height - host.view.intrinsicContentSize.height) < 1)
        }
        // Exercise the native form and a short dialog without invoking a real
        // controller or reading the user's configuration.
        let short = LibraryEntry(name: "Clip", caption: "4K", folder: false, position: nil, fraction: nil)
        let long = LibraryEntry(name: String(repeating: "Episode ", count: 12), caption: "4K",
                                folder: false, position: "3:17", fraction: 0.5)
        precondition(short.titleAllowance == 0 && long.titleAllowance >= 20)
        @MainActor func fixture(_ modal: String) -> WorkspacePage {
            let key = modal.isEmpty ? "sources" : "watch-dismiss"
            let kind = modal.isEmpty ? "input" : "button"
            let raw = """
            {"seq":1,"page":"new","modal":"\(modal)","screen":"A\(modal)","revision":"1",
             "choices":"1","notice":"","warning":false,"fields":[
              {"id":"1","key":"\(key)","kind":"\(kind)","text":"Flow","depth":0,"disabled":false}]}
            """
            return try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
        }
        model.hub.page = fixture("")
        model.hub.route = "new"
        await verifyTransition(growing: true)
        let fullHeight = app.panel.frame.height
        model.hub.page = fixture("WatchActions")
        await verifyTransition(growing: false)
        precondition(app.panel.frame.height < fullHeight)
        model.hub.page = fixture("")
        await verifyTransition(growing: true)
        precondition(app.panel.frame.height == fullHeight)
        // Totals, an unknown size and the inline chart must all fit the same window.
        for (fraction, period) in [("0.28", "null"), ("null", "60"), ("0.91", "0")] {
            let raw = """
            {"seq":1,"page":"queue","modal":"","screen":"Q","revision":"1",
             "choices":"1","notice":"","warning":false,"fields":[
              {"id":"1","key":"jobs","kind":"table","depth":0,"disabled":false,"index":0,
               "period":\(period),"style":"downloading","text":"1 MB/s",
               "samples":[{"age":20,"value":1000000,"clock":"12:00:00","rate":"1 MB/s"}],
               "rows":[["Movie","Downloading","0,5%","1 MB / 200 MB","1 MB/s","—","1s"]]},
              {"id":"2","key":"queue-totals","kind":"total","depth":0,"disabled":false,
               "summary":{"fraction":\(fraction),"ready":1,"count":2,"target":"Google Drive",
               "amount":"2 GB / 5 GB","rate":"1 MB/s","elapsed":"2 min","scope":"To Drive","eta":"—"}}]}
            """
            model.hub.route = "queue"
            model.hub.page = try! JSONDecoder().decode(WorkspacePage.self, from: Data(raw.utf8))
            precondition(model.hub.page?.field("jobs")?.period == Int(period))
            await verifyTransition(growing: true)
            precondition(app.panel.frame.height == fullHeight)
        }
        model.hub.back()
        await verifyTransition(growing: false)

        app.show(settings: true)
        await verifyTransition(growing: true)
        capture(host, "editor")
        precondition(model.settings)
        // Send only to the fixture panel. Do not move the pointer or click the desktop.
        let panel = app.panel
        @MainActor func mouse(_ type: NSEvent.EventType, _ x: Double, _ y: Double) {
            let point = NSPoint(x: x, y: panel.frame.height - y)
            let e = NSEvent.mouseEvent(with:type,location:point,modifierFlags:[],timestamp:ProcessInfo.processInfo.systemUptime,
                                      windowNumber:panel.windowNumber,context:nil,eventNumber:1,clickCount:1,pressure:1)!
            panel.sendEvent(e)
        }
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
        precondition(app.status.button?.title == "12,4 МБ/с  74%")
        precondition(Model(file: model.file).title(for: movie) == "12,4 МБ/с  74%")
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
        app.outsideClick(at: NSPoint(x: anchor.midX, y: anchor.midY), type: .leftMouseDown)
        precondition(panel.presented)
        app.show(settings: false)
        precondition(!panel.presented && !button.isHighlighted)
        try? await Task.sleep(nanoseconds: 200_000_000)
        precondition(!panel.isVisible)
        app.show(settings: true)
        precondition(panel.presented && model.settings)
        app.outsideClick(at: NSPoint(x: anchor.minX-50, y: anchor.minY-50), type: .leftMouseDown)
        precondition(!panel.presented)
        app.show(settings: false)
        try? await Task.sleep(nanoseconds: 360_000_000)
        precondition(panel.presented && !model.settings && button.isHighlighted && panel.alphaValue == 1)
        panel.cancelOperation(nil)
        precondition(!panel.isVisible && !button.isHighlighted)
        NSApp.terminate(nil)
    }
}
