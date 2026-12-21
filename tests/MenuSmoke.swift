// Compile alongside the helper with -D FLOW_SMOKE. Only synthetic data is used.
import AppKit
import SwiftUI

@MainActor func capture(_ host: NSViewController, _ name: String) {
    let view = host.view
    view.layoutSubtreeIfNeeded()
    let b = view.bounds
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
    cg.setFillColor(NSColor(white: dark ? 0.185 : 0.96, alpha: 1).cgColor)
    cg.fill(CGRect(x: 0, y: 0, width: bitmap.pixelsWide, height: bitmap.pixelsHigh))
    let bounds = CGRect(x: 0, y: 0, width: bitmap.pixelsWide, height: bitmap.pixelsHigh)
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
    // Clicking in another app during the test should not close the fixture.
    app.popover.behavior = .applicationDefined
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
    let host = app.popover.contentViewController!
    Task { @MainActor in
        try? await Task.sleep(nanoseconds: 600_000_000)
        print("Menu", app.status.isVisible, app.status.button?.window?.frame ?? .zero)
        app.show(settings: false)
        try? await Task.sleep(nanoseconds: 700_000_000)
        guard app.popover.isShown else {
            print("Popover could not open", host.view.frame, app.status.button?.window?.isVisible ?? false)
            exit(1)
        }
        capture(host, "monitor")
        precondition(host.view.bounds.width <= 310 && host.view.bounds.height <= 365)
        precondition(Sample.age(at: 0, width: 278) == 60)
        precondition(Sample.age(at: 278, width: 278) == 0)
        precondition(Sample.nearest(to: 30, in: [points[0], points[59]]) == nil)
        model.chartAge = Sample.age(at: 139, width: 278)
        precondition(Sample.nearest(to: model.chartAge, in: points)?.clock == "21:05:29")
        try? await Task.sleep(nanoseconds: 180_000_000)
        capture(host, "hover")
        model.chartAge = nil
        app.show(settings: true)
        try? await Task.sleep(nanoseconds: 500_000_000)
        capture(host, "editor")
        precondition(model.settings)
        model.prefs.hidden.remove("speed")
        model.prefs.indicators.swapAt(0,1)
        model.persist()
        precondition(app.status.button?.title == "12,4 МБ/с  74%")
        precondition(Model(file: model.file).title(for: movie) == "12,4 МБ/с  74%")
        model.settings = false
        model.receive(Snapshot())
        precondition(app.status.button?.image != nil && app.status.button?.title.isEmpty == true)
        try? await Task.sleep(nanoseconds: 500_000_000)
        capture(host, "empty")
        app.popover.performClose(nil)
        NSApp.terminate(nil)
    }
}
