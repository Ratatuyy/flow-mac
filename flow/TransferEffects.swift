// Dust shader and particle timing adapted from Telegram Messenger LLP's
// Dictator / SettingsDust.swift (MIT, see Dictator.LICENSE). Only render
// a local SwiftUI copy of the affected row. Never capture the screen.
import AppKit
import SwiftUI
import Metal
import QuartzCore

enum CardDustMotion {
    #if FLOW_SMOKE
    static var metalReady: Bool { CardDustRenderer.shared != nil }
    #endif
    static let start: Float = 0.22
    static let pace: Float = 2.65
    static let band: Float = 0.48
    static let shortest: Float = 0.7
    static let longest: Float = 1.5
    static let slowest: Float = 18
    static let fastest: Float = 32
    static let lift: Float = 15
    static let budget = 32_000

    static func ramp(_ phase: Float, from: Float, to: Float) -> Float {
        let inside = min(max(phase, from), to) - from
        return inside * inside / (2 * (to - from)) + max(phase - to, 0)
    }

    static var end: Float {
        let from = 1 / pace
        let to = (1 + band) / pace
        return to + longest / 2 - (to - from) / 2 + ramp(start, from: from, to: to)
    }

    static var duration: Double { Double(end - start) }
}

private struct CardDustUniforms {
    var rect: SIMD4<Float>
    var size: SIMD2<Float>
    var cells: SIMD2<UInt32>
    var phase: Float
    var seed: UInt32
}

private final class CardDustRenderer {
    private static let lock = NSLock()
    private static var built: CardDustRenderer?
    private static var warming = false

    static var shared: CardDustRenderer? {
        lock.lock()
        defer { lock.unlock() }
        return built
    }

    static func warm() {
        lock.lock()
        let begins = !warming
        warming = true
        lock.unlock()
        guard begins else { return }
        DispatchQueue.global(qos: .userInitiated).async {
            let renderer = CardDustRenderer()
            lock.lock()
            built = renderer
            lock.unlock()
        }
    }

    static let source = """
    #include <metal_stdlib>
    using namespace metal;

    struct DustUniforms {
        float4 rect;
        float2 size;
        uint2 cells;
        float phase;
        uint seed;
    };

    struct DustVertex {
        float4 position [[position]];
        float2 uv;
        float alpha;
    };

    static float dustRandom(uint value) {
        value = value * 747796405u + 2891336453u;
        uint word = ((value >> ((value >> 28u) + 4u)) ^ value) * 277803737u;
        word = (word >> 22u) ^ word;
        return float(word) * (1.0 / 4294967296.0);
    }

    static float dustRamp(float phase, float from, float to) {
        float inside = clamp(phase, from, to) - from;
        return inside * inside / (2.0 * (to - from)) + max(phase - to, 0.0);
    }

    vertex DustVertex dustVertex(uint vid [[vertex_id]], uint iid [[instance_id]], constant DustUniforms &u [[buffer(0)]]) {
        float2 corner = float2(vid & 1, (vid >> 1) & 1);
        uint column = iid % u.cells.x;
        uint row = iid / u.cells.x;
        float2 cell = u.size / float2(u.cells);
        float across = float(column) / float(u.cells.x);
        float from = across / \(CardDustMotion.pace);
        float to = (across + \(CardDustMotion.band)) / \(CardDustMotion.pace);
        float age = 2.0 * (dustRamp(u.phase, from, to) - dustRamp(\(CardDustMotion.start), from, to));
        uint key = iid * 3u + u.seed;
        float direction = dustRandom(key) * 6.2831853;
        float speed = mix(\(CardDustMotion.slowest), \(CardDustMotion.fastest), dustRandom(key + 1u));
        float life = mix(\(CardDustMotion.shortest), \(CardDustMotion.longest), dustRandom(key + 2u));
        float2 drift = float2(cos(direction), sin(direction)) * speed * age + float2(19.0 * age, \(CardDustMotion.lift) * age * age);
        float2 local = (float2(float(column), float(row)) + corner) * cell;
        float2 spot = (local + drift) / u.size * u.rect.zw + u.rect.xy;
        DustVertex out;
        out.position = float4(spot * 2.0 - 1.0, 0.0, 1.0);
        out.uv = float2(local.x / u.size.x, 1.0 - local.y / u.size.y);
        out.alpha = clamp(life - age, 0.0, 0.3) / 0.3;
        return out;
    }

    fragment float4 dustFragment(DustVertex in [[stage_in]], texture2d<float> image [[texture(0)]]) {
        constexpr sampler pixels(coord::normalized, address::clamp_to_edge, filter::linear);
        return image.sample(pixels, in.uv) * in.alpha;
    }
    """

    let device: MTLDevice
    private let queue: MTLCommandQueue
    private let pipeline: MTLRenderPipelineState

    private init?() {
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue(), let library = try? device.makeLibrary(source: CardDustRenderer.source, options: nil) else {
            return nil
        }
        let descriptor = MTLRenderPipelineDescriptor()
        descriptor.vertexFunction = library.makeFunction(name: "dustVertex")
        descriptor.fragmentFunction = library.makeFunction(name: "dustFragment")
        descriptor.colorAttachments[0].pixelFormat = .bgra8Unorm
        descriptor.colorAttachments[0].isBlendingEnabled = true
        descriptor.colorAttachments[0].sourceRGBBlendFactor = .one
        descriptor.colorAttachments[0].sourceAlphaBlendFactor = .one
        descriptor.colorAttachments[0].destinationRGBBlendFactor = .oneMinusSourceAlpha
        descriptor.colorAttachments[0].destinationAlphaBlendFactor = .oneMinusSourceAlpha
        guard let pipeline = try? device.makeRenderPipelineState(descriptor: descriptor) else {
            return nil
        }
        self.device = device
        self.queue = queue
        self.pipeline = pipeline
    }

    func makeLayer() -> CAMetalLayer {
        let layer = CAMetalLayer()
        layer.device = device
        layer.pixelFormat = .bgra8Unorm
        layer.isOpaque = false
        layer.framebufferOnly = true
        layer.presentsWithTransaction = false
        layer.actions = ["bounds": NSNull(), "position": NSNull(), "contents": NSNull(), "opacity": NSNull()]
        return layer
    }

    func texture(_ context: CGContext) -> MTLTexture? {
        guard let data = context.data else { return nil }
        let descriptor = MTLTextureDescriptor.texture2DDescriptor(pixelFormat: .bgra8Unorm, width: context.width, height: context.height, mipmapped: false)
        descriptor.usage = .shaderRead
        guard let texture = device.makeTexture(descriptor: descriptor) else { return nil }
        texture.replace(region: MTLRegionMake2D(0, 0, context.width, context.height), mipmapLevel: 0, withBytes: data, bytesPerRow: context.bytesPerRow)
        return texture
    }

    func draw(_ piece: CardDustPiece, rect: SIMD4<Float>, phase: Float, into layer: CAMetalLayer) {
        guard layer.drawableSize.width >= 1, layer.drawableSize.height >= 1, let drawable = layer.nextDrawable(), let buffer = queue.makeCommandBuffer() else { return }
        let pass = MTLRenderPassDescriptor()
        pass.colorAttachments[0].texture = drawable.texture
        pass.colorAttachments[0].loadAction = .clear
        pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0)
        pass.colorAttachments[0].storeAction = .store
        guard let encoder = buffer.makeRenderCommandEncoder(descriptor: pass) else { return }
        encoder.setRenderPipelineState(pipeline)
        var uniforms = CardDustUniforms(rect: rect, size: piece.size, cells: piece.cells, phase: phase, seed: piece.seed)
        encoder.setVertexBytes(&uniforms, length: MemoryLayout<CardDustUniforms>.stride, index: 0)
        encoder.setFragmentTexture(piece.texture, index: 0)
        encoder.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4, instanceCount: Int(piece.cells.x) * Int(piece.cells.y))
        encoder.endEncoding()
        buffer.present(drawable)
        buffer.commit()
    }
}

private struct CardDustPiece {
    let size: SIMD2<Float>
    let cells: SIMD2<UInt32>
    let seed: UInt32
    let texture: MTLTexture
}


// Track the retiring row in the scrolling document, but draw in the full
// panel. Neither the document's side insets nor its scroll mask clip dust.
private struct DustAnchor: PreferenceKey {
    struct Source {
        let bounds: Anchor<CGRect>
        let piece: CardDustPiece
        let start: CFTimeInterval
    }
    static var defaultValue: Source? { nil }
    static func reduce(value: inout Source?, nextValue: () -> Source?) {
        value = nextValue() ?? value
    }
}

extension View {
    func panelDust() -> some View {
        overlayPreferenceValue(DustAnchor.self) { source in
            if let source, let renderer = CardDustRenderer.shared {
                GeometryReader { panel in
                    let row = panel[source.bounds]
                    if panel.size.width > 0, panel.size.height > 0, !row.isEmpty {
                        TimelineView(.animation(minimumInterval: 1.0 / 60)) { _ in
                            let delta = max(0, CACurrentMediaTime() - source.start)
                            let time = min(1, delta / 0.84)
                            DustSurface(renderer: renderer, piece: source.piece, row: row, size: panel.size,
                                        phase: CardDustMotion.start + Float(time * CardDustMotion.duration))
                                .frame(width: panel.size.width, height: panel.size.height)
                        }
                    }
                }
                .allowsHitTesting(false).accessibilityHidden(true)
                .transition(.identity)
            }
        }
    }
}

private struct DustSurface: NSViewRepresentable {
    let renderer: CardDustRenderer
    let piece: CardDustPiece
    let row: CGRect
    let size: CGSize
    let phase: Float

    func makeNSView(context: Context) -> NSView {
        let view = NSView()
        #if FLOW_SMOKE
        view.identifier = NSUserInterfaceItemIdentifier("flow-panel-dust")
        #endif
        view.wantsLayer = true
        view.layer = renderer.makeLayer()
        return view
    }

    func updateNSView(_ view: NSView, context: Context) {
        guard let surface = view.layer as? CAMetalLayer else { return }
        let scale = context.environment.displayScale
        let pixels = CGSize(width: ceil(size.width * scale), height: ceil(size.height * scale))
        if surface.drawableSize != pixels { surface.drawableSize = pixels }
        // SwiftUI's origin is top left, the vertex shader starts at bottom left.
        let rect = SIMD4<Float>(Float(row.minX / size.width), Float(1 - row.maxY / size.height),
                                Float(row.width / size.width), Float(row.height / size.height))
        renderer.draw(piece, rect: rect, phase: phase, into: surface)
    }
}

// ImageRenderer cannot read a live Metal layer. Sample the same field just
// once for the retiring row, without attaching another display link to it.
struct RetiringProgress: View {
    let fraction: Double
    let tint: Color
    let height: Int

    @ViewBuilder var body: some View {
        if height == 5 {
            ClassicBar(fraction: fraction, tint: tint).frame(height: 5)
        } else {
            Canvas { context, size in
                let width = Float(size.width), level = Float(min(1, max(0, fraction))) * width
                guard width > 0, level > 0 else { return }
                var field = FlowGrainField(seed: 71)
                field.step(delta: 1 / 60, level: level, flow: 0, energy: 0, height: Float(height), width: width)
                var points = [Float]()
                field.write(into: &points, level: level, width: width)
                let color = NSColor(tint).cgColor
                context.withCGContext { cg in
                    cg.setFillColor(color)
                    for i in stride(from: 0, to: points.count, by: 4) {
                        let r = CGFloat(points[i + 2])
                        cg.setAlpha(CGFloat(points[i + 3]))
                        cg.fillEllipse(in: CGRect(x: CGFloat(points[i]) - r, y: CGFloat(points[i + 1]) - r,
                                                  width: 2 * r, height: 2 * r))
                    }
                }
            }
            .frame(height: CGFloat(height)).background(Color.secondary.opacity(0.20)).clipShape(Capsule())
        }
    }
}

struct DissolvingRow<Row: View>: View {
    let row: Row
    @Environment(\.colorScheme) private var scheme
    @Environment(\.displayScale) private var scale
    @State private var piece: CardDustPiece?
    @State private var start = CACurrentMediaTime()
    @State private var faded = false

    init(@ViewBuilder content: () -> Row) { row = content() }

    @MainActor private func prepare(_ size: CGSize) {
        guard size.width > 0, size.height > 0 else { return }
        defer { withAnimation(.easeOut(duration: 0.44)) { faded = true } }
        guard let renderer = CardDustRenderer.shared else { return }
        let image = ImageRenderer(content: row.font(.system(size: 13)).environment(\.colorScheme, scheme))
        image.proposedSize = ProposedViewSize(size)
        image.scale = scale
        guard let pixels = image.cgImage,
              let context = CGContext(data: nil, width: pixels.width, height: pixels.height,
                                      bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(),
                                      bitmapInfo: CGBitmapInfo.byteOrder32Little.rawValue | CGImageAlphaInfo.premultipliedFirst.rawValue)
        else { return }
        context.draw(pixels, in: CGRect(x: 0, y: 0, width: pixels.width, height: pixels.height))
        guard let texture = renderer.texture(context) else { return }
        let w = Float(size.width), h = Float(size.height)
        let step = max(0.92, sqrt(w * h / Float(CardDustMotion.budget)))
        start = CACurrentMediaTime()
        piece = CardDustPiece(size: [w, h],
                              cells: [max(1, UInt32(w / step)), max(1, UInt32(h / step))],
                              seed: UInt32.random(in: 1...UInt32.max), texture: texture)
    }

    var body: some View {
        row.opacity(piece == nil && !faded ? 1 : 0)
            .overlay {
                GeometryReader { proxy in
                    Color.clear.onAppear { prepare(proxy.size) }
                }
            }
            .anchorPreference(key: DustAnchor.self, value: .bounds) { bounds in
                piece.map { .init(bounds: bounds, piece: $0, start: start) }
            }
            .allowsHitTesting(false).accessibilityHidden(true)
    }
}

// The check lands first. Two ripples and a short spray follow the pen tip.
struct CompletionMark: View {
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var start = CACurrentMediaTime()

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60, paused: reduced)) { _ in
            let age = reduced ? 2 : max(0, CACurrentMediaTime() - start)
            Canvas { context, size in
                let center = CGPoint(x: size.width / 2, y: size.height / 2)
                let inline = size.height < 28
                let r = min(center.x, center.y) * (inline ? 0.79 : 0.52)
                func fraction(_ delay: Double, _ duration: Double) -> CGFloat {
                    CGFloat(min(1, max(0, (age - delay) / duration)))
                }
                func circle(_ radius: CGFloat) -> Path {
                    Path(ellipseIn: CGRect(x: center.x - radius, y: center.y - radius, width: 2 * radius, height: 2 * radius))
                }
                for delay in [0.17, 0.29] where !inline {
                    let p = fraction(delay, 0.52)
                    context.stroke(circle(r * (1 + 0.88 * (1 - pow(1 - p, 2)))),
                                   with: .color(tint.opacity(0.45 * (1 - p))), lineWidth: 1.2 - p)
                }
                for i in 0..<20 where !inline {
                    let jitter = CGFloat((i * 17) % 7) / 7
                    let p = fraction(0.13 + 0.10 * jitter, 0.38 + jitter * 0.20)
                    let angle = CGFloat(i) * 2.39996
                    let reach = r * (0.94 + (1 - pow(1 - p, 2)) * (0.63 + 0.32 * jitter))
                    var spark = context
                    spark.translateBy(x: cos(angle) * reach, y: sin(angle) * reach)
                    spark.fill(circle((0.65 + jitter) * (1 - p)), with: .color(tint.opacity(sin(Double(p) * Double.pi))))
                }
                let draw = fraction(0, 0.24)
                let radius = r * (1 - pow(1 - draw, 3) + 0.09 * sin(draw * .pi))
                context.fill(circle(radius), with: .color(tint.opacity(0.16)))
                context.stroke(circle(radius), with: .color(tint), lineWidth: max(1.4, r * 0.115))
                var check = Path()
                check.move(to: CGPoint(x: center.x - 0.46*r, y: center.y - 0.01*r))
                check.addLine(to: CGPoint(x: center.x - 0.13*r, y: center.y + 0.33*r))
                check.addLine(to: CGPoint(x: center.x + 0.49*r, y: center.y - 0.34*r))
                context.stroke(check.trimmedPath(from: 0, to: fraction(0.09, 0.23)), with: .color(tint),
                               style: StrokeStyle(lineWidth: max(1.7, r * 0.16), lineCap: .round, lineJoin: .round))
            }
        }.accessibilityHidden(true)
    }
}

struct FinishNotice: View {
    let title: String
    let tint: Color
    let en: Bool
    @Environment(\.accessibilityReduceMotion) private var reduced
    @State private var visible = false
    var body: some View {
        HStack(spacing: 4) {
            ZStack {
                if visible { CompletionMark(tint: tint) }
            }.frame(width: 56, height: 56)
            VStack(alignment: .leading, spacing: 4) {
                Text(en ? "Download complete" : "Загрузка завершена")
                    .font(.system(size: 14, weight: .medium)).foregroundStyle(tint)
                Text(title).font(.system(size: 12)).lineLimit(1).truncationMode(.middle)
            }
            Spacer(minLength: 0)
        }.accessibilityElement(children: .combine)
            .opacity(visible ? 1 : 0)
            .task {
                if !reduced {
                    do { try await Task.sleep(nanoseconds: 160_000_000) } catch { return }
                }
                withAnimation(reduced ? nil : .easeOut(duration: 0.20)) { visible = true }
            }
    }
}

struct TransferEffect: Identifiable {
    let id = UUID()
    let job: String
    let title: String
    // Retain just the deleted row, without its chart or live actions.
    var removed: (key: String, index: Int, row: [String], fraction: Double?, active: Bool)?

    static func changes(from previous: Field, to next: Field) -> (dust: TransferEffect?, finish: TransferEffect?) {
        guard previous.key == next.key, let rows = previous.rows else { return (nil, nil) }
        var dust: TransferEffect?, finish: TransferEffect?
        let remaining = Set(next.rowIDs ?? next.transfers?.map(\.id) ?? [])
        let removed = Set(next.removedIDs ?? [])
        let finished = Set(next.finishedIDs ?? [])
        for (i, row) in rows.enumerated() {
            guard let job = previous.cardID(at: i), let title = row.first else { continue }
            if removed.contains(job), !remaining.contains(job) {
                let fraction = previous.transfers.flatMap { $0.indices.contains(i) ? $0[i].fraction : nil }
                dust = TransferEffect(job: job, title: title, removed: (previous.key, i, row, fraction, previous.index == i))
            } else if finished.contains(job), let values = previous.transfers, values.indices.contains(i),
                      !["done", "seeding", "cancelled"].contains(values[i].state) {
                finish = TransferEffect(job: job, title: title)
            }
        }
        return (dust, finish)
    }
}

extension Field {
    func cardID(at position: Int) -> String? {
        if let rowIDs, rowIDs.indices.contains(position) { return rowIDs[position] }
        return jobID(at: position)
    }
}

@MainActor final class TransferEffects: ObservableObject {
    @Published private(set) var dust: TransferEffect?
    @Published private(set) var finish: TransferEffect?
    private var prior: Field?

    func reset() {
        prior = nil
        if dust != nil { dust = nil }
        if finish != nil { finish = nil }
    }

    func summary(_ before: Snapshot, _ after: Snapshot) {
        if before.problem || after.problem || (before.items.isEmpty && !after.items.isEmpty) {
            if finish != nil { finish = nil }
            return
        }
        guard let ids = after.finishedIDs,
              let item = before.items.first(where: { ids.contains($0.id) }) else { return }
        celebrate(TransferEffect(job: item.id, title: item.title))
    }

    private func celebrate(_ event: TransferEffect) {
        finish = event
        DispatchQueue.main.asyncAfter(deadline: .now() + 2.20) { [weak self] in
            if self?.finish?.id == event.id { self?.finish = nil }
        }
    }

    func update(_ page: WorkspacePage) {
        guard page.modal.isEmpty else {
            if page.modal != "Confirm" { reset() }
            return
        }
        guard let field = page.field("jobs") ?? page.field("history-table") else { reset(); return }
        let reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if !reduced { CardDustRenderer.warm() }
        defer { prior = field }
        guard let prior, prior.key == field.key else { reset(); return }
        if finish != nil, prior.rows?.isEmpty == true, field.rows?.isEmpty == false { finish = nil }
        guard field.removedIDs != nil || field.finishedIDs != nil else { return }
        let change = TransferEffect.changes(from: prior, to: field)
        if let complete = change.finish { celebrate(complete) }
        if let gone = change.dust, !reduced {
            dust = gone
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.68) { [weak self] in
                if self?.dust?.id == gone.id { self?.dust = nil }
            }
        }
    }
}

extension AnyTransition {
    static var queueEmpty: AnyTransition {
        .asymmetric(insertion: .opacity.animation(.easeOut(duration: 0.20).delay(0.14)), removal: .opacity)
    }
}

struct TransferFeedback<Content: View>: View {
    @ObservedObject var effects: TransferEffects
    @Environment(\.accessibilityReduceMotion) private var reduced
    @ViewBuilder var content: (TransferEffect?, TransferEffect?) -> Content
    var body: some View {
        // Overlap outgoing and incoming views. A vertical stack would briefly
        // reserve space for both the previous download and its replacement.
        ZStack(alignment: .topLeading) {
            content(effects.dust, effects.finish)
        }
            .animation(reduced || effects.dust != nil ? nil : .easeInOut(duration: 0.26), value: effects.dust?.id)
            .animation(reduced ? nil : .easeInOut(duration: 0.26), value: effects.finish?.id)
    }
}
