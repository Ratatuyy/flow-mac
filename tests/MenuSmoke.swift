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
    let radius = 16 * bounds.width / b.width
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

@MainActor func smoke(_ app: Delegate) {
    let drag = RowMove(from: 1, count: 4, dy: 99)
    precondition(drag.to == 3 && drag.displacement(2) == -27 && drag.displacement(0) == 0)
    var keys = ["a", "b", "c", "d"]
    drag.apply(&keys)
    precondition(keys == ["a", "c", "d", "b"])
    RowMove(from: 3, count: 4, dy: -54).apply(&keys)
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
    let host = app.panel.contentViewController!
    Task { @MainActor in
        try? await Task.sleep(nanoseconds: 600_000_000)
        print("Menu", app.status.isVisible, app.status.button?.window?.frame ?? .zero)
        app.show(settings: false)
        try? await Task.sleep(nanoseconds: 700_000_000)
        guard app.panel.isVisible else {
            print("Popover could not open", host.view.frame, app.status.button?.window?.isVisible ?? false)
            exit(1)
        }
        capture(host, "monitor")
        precondition(host.view.bounds.width <= 340 && host.view.bounds.height <= 425)
        precondition(Sample.age(at: 0, width: 300) == 60)
        precondition(Sample.age(at: 300, width: 300) == 0)
        precondition(Sample.nearest(to: 30, in: [points[0], points[59]]) == nil)
        model.chartAge = Sample.age(at: 150, width: 300)
        precondition(Sample.nearest(to: model.chartAge, in: points)?.clock == "21:05:29")
        try? await Task.sleep(nanoseconds: 180_000_000)
        capture(host, "hover")
        model.chartAge = nil
        app.show(settings: true)
        try? await Task.sleep(nanoseconds: 500_000_000)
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
            mouse(.leftMouseDragged,31,140 - Double(dy))
            try? await Task.sleep(nanoseconds: 50_000_000)
        }
        capture(host,"dragging")
        mouse(.leftMouseUp,31,113)
        try? await Task.sleep(nanoseconds: 300_000_000)
        capture(host,"dropped")
        precondition(model.prefs.indicators.first == "speed" && !model.prefs.hidden.contains("speed"))
        precondition(app.status.button?.title == "12,4 МБ/с  74%")
        precondition(Model(file: model.file).title(for: movie) == "12,4 МБ/с  74%")
        model.settings = false
        model.receive(Snapshot())
        precondition(app.status.button?.image != nil && app.status.button?.title.isEmpty == true)
        try? await Task.sleep(nanoseconds: 500_000_000)
        capture(host, "empty")
        app.panel.cancelOperation(nil)
        precondition(!app.panel.isVisible)
        NSApp.terminate(nil)
    }
}
