// Finder arranges the real draggable items. Render only the surrounding artwork.
import AppKit

let output = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
for scale in [1, 2] {
    let width = 512, height = 420
    let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width*scale, pixelsHigh: height*scale,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .calibratedRGB,
        bytesPerRow: 0, bitsPerPixel: 0)!
    bitmap.size = NSSize(width: width, height: height)
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: bitmap)!
    let bounds = NSRect(origin: .zero, size: bitmap.size)
    let ink = NSColor(srgbRed: 0.16, green: 0.28, blue: 0.23, alpha: 1)
    let leaf = NSColor(srgbRed: 0.31, green: 0.54, blue: 0.38, alpha: 1)
    NSGradient(starting: .white, ending: NSColor(srgbRed: 0.88, green: 0.93, blue: 0.91, alpha: 1))!
        .draw(in: bounds, angle: -65)
    func caption(_ caption: String, _ y: CGFloat, _ size: CGFloat, _ bold: Bool) {
        let string = NSAttributedString(string: caption, attributes: [
            .font: NSFont.systemFont(ofSize: size, weight: bold ? .medium : .regular),
            .foregroundColor: ink.withAlphaComponent(bold ? 1 : 0.76)])
        string.draw(at: NSPoint(x: (512-string.size().width)/2, y: 420-y-string.size().height))
    }
    caption("Перетащите Flow в «Программы»", 23, 19, true)
    caption("Drag Flow to Applications", 50, 13, false)
    for (index, opacity) in [0.32, 0.63, 1.0].enumerated() {
        let x = 222 + CGFloat(index) * 24
        let chevron = NSBezierPath()
        chevron.lineCapStyle = .round
        chevron.lineJoinStyle = .round
        chevron.lineWidth = 5
        chevron.move(to: .init(x: x, y: 298))
        chevron.line(to: .init(x: x + 16, y: 282))
        chevron.line(to: .init(x: x, y: 266))
        leaf.withAlphaComponent(opacity).setStroke()
        chevron.stroke()
    }
    NSGraphicsContext.restoreGraphicsState()
    let filename = scale == 1 ? "Install.png" : "Install@2x.png"
    try bitmap.representation(using: .png, properties: [:])!.write(to: output.appendingPathComponent(filename))
}
