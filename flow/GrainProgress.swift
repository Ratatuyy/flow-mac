// Adapted from Telegram Messenger LLP, Dictator, SettingsGrains.swift and
// DictatorGrainProgressView.swift (MIT, see Dictator.LICENSE).
// Upstream f780baafd3a8a3a650ea7763d68de0058f640b03.
import SwiftUI
import AppKit
import Metal
import QuartzCore

// With no byte count, each grain travels the track and reverses on its own.
// Different arrival times keep the tails soft and the ends moving, including
// the instant when the centre of mass changes direction.
struct FlowGrainSweep {
    static let crossing: Float = 0.82
    let delay: Float
    let phase: Float
    let rate: Float
    let row: Float
    let radius: Float
    let tone: Float
    var displacement = SIMD2<Float>.zero

    static func position(_ time: Float) -> Float {
        // The last few points of travel give each impact a visible frame
        // at 60 Hz. The grain immediately accelerates away from the wall.
        let x = abs(time - 2 * (time * 0.5).rounded())
        let d = min(x, 1 - x)
        let turn: Float = 0.048
        let shift = 2 * turn / 3
        let distance = (d < turn ? d * d * d / (3 * turn * turn) : d - shift) / (1 - 2 * shift)
        return x < 0.5 ? distance : 1 - distance
    }

    mutating func point(time: Float, delta: Float, width: Float, height: Float,
                        cursor: SIMD2<Float>?) -> SIMD2<Float> {
        let travel = time / Self.crossing
        let angle = phase + travel * rate
        // Keep phase monotone. Even the slowest grain traverses the whole
        // track once per leg, with no early reversals in the tail.
        let passage = travel + delay + 0.04 * sinf(angle)
        let x = Self.position(passage)
        let mid = height / 2
        let inner = max(0, mid - radius - 0.06)
        // Reflect vertical drift instead of pulling every row towards the
        // centre. The edge rows stay populated for the entire crossing.
        // Tangential drift eases to zero at each impact. A moving contact
        // point on the rounded wall would otherwise cause a second turn.
        let cycle = 2 * Float.pi
        let drift = passage - sinf(cycle * passage) / cycle
        let lane = row + 0.21 * cosf(phase + drift * rate)
        let offset = inner * (lane > 1 ? 2 - lane : lane < -1 ? -2 - lane : lane)
        let y = mid + offset
        // Reflect each centre at the wall in its own row. Randomising the
        // turning point makes the outer grains reverse in empty space.
        let wall = mid - radius
        let margin = min(width / 2, mid - max(0, wall * wall - offset * offset).squareRoot() + 0.02)
        let base = SIMD2(margin + (width - 2 * margin) * x, y)
        let relax = 1 - expf(-delta * 14)
        var push = SIMD2<Float>.zero
        if let cursor {
            let away = base - cursor
            let d = max(0.25, (away.x * away.x + away.y * away.y).squareRoot())
            let reach = FlowGrainField.touch
            if d < reach { push = away * ((reach - d) / d) }
        }
        displacement += (push - displacement) * relax
        if displacement == .zero { return base }
        // Pointer deflection can move a grain into a narrower row.
        let dy = min(inner, max(-inner, y + displacement.y - mid))
        let cap = min(width / 2, mid - max(0, wall * wall - dy * dy).squareRoot() + 0.02)
        return SIMD2(min(width - cap, max(cap, base.x + displacement.x)), mid + dy)
    }
}

struct FlowGrainField {
    struct Grain {
        var x: Float
        var y: Float
        var vx: Float
        var vy: Float
        var radius: Float
        var tone: Float
        var pace: Float
        var age: Float
        let stop: Float
        var far: Bool
        var passed: Bool
        var fading: Bool
    }

    static let source: Float = 16
    static let thinning: Float = 0.8
    static let escape: Float = 0.12
    static let trail: Float = 16
    static let reach: Float = 2.4
    static let spread: Float = 8
    static let touch: Float = 8
    static let stride = 4

    private(set) var grains: [Grain] = []
    private var sorted: [Grain] = []
    private var starts: [Int32] = []
    private var pushes: [SIMD2<Float>] = []
    private var rooms: [Float] = []
    private var state: UInt64
    private var owed: Float = 0
    private var feed: Float = 0
    private var due: Float = 0
    private var edge: Float = 0
    private var seeded = false
    private var travelers: [FlowGrainSweep] = []

    init(seed: UInt64) {
        state = (seed &* 0x9E3779B97F4A7C15) | 1
    }

    static func inside(_ level: Float) -> Float {
        return min(20_000, max(0, level)) * source * (1 - thinning / 2)
    }

    static let trailing = source * (1 - thinning) * (1 - escape) * trail

    static func beyond(_ level: Float, width: Float) -> Float {
        return min(20_000, max(0, width - max(0, level))) * source * (1 - thinning) * escape + trailing
    }

    static func count(for level: Float, width: Float) -> Int {
        return Int(inside(level) + beyond(level, width: width))
    }

    static func fade(for level: Float) -> Float {
        return min(10, max(3, level * 0.3))
    }

    private mutating func random() -> Float {
        state ^= state << 13
        state ^= state >> 7
        state ^= state << 17
        return Float(state >> 40) / 16_777_216
    }

    private static func sourcePosition(_ x: Float) -> Float {
        (1 - sqrtf(max(0, 1 - 2 * thinning * x * (1 - thinning / 2)))) / thinning
    }

    private mutating func make(height: Float) -> Grain {
        let depth = random()
        let radius = 0.34 + 0.2 * random()
        let inset = radius + 0.6
        let y = inset + random() * max(0, height - inset * 2)
        let tone = 0.55 + 0.33 * depth + 0.12 * random()
        let life = random()
        let stop = 3 + min(60, -FlowGrainField.trail * logf(max(0.0001, 1 - life)))
        return Grain(x: 0, y: y, vx: 0, vy: 0, radius: radius, tone: tone, pace: 0.97 + 0.06 * depth,
                     age: 1, stop: stop, far: false, passed: false, fading: false)
    }

    private mutating func arrange(columns: Int, rows: Int) {
        let cells = columns * rows
        let cell = FlowGrainField.reach
        var starts = self.starts
        self.starts = []
        starts.removeAll(keepingCapacity: true)
        starts.append(contentsOf: repeatElement(0, count: cells + 1))
        var sorted = self.sorted
        self.sorted = []
        sorted.removeAll(keepingCapacity: true)
        sorted.append(contentsOf: grains)
        grains.withUnsafeBufferPointer { items in
            starts.withUnsafeMutableBufferPointer { starts in
                sorted.withUnsafeMutableBufferPointer { sorted in
                    for item in items {
                        let column = min(columns - 1, max(0, Int((item.x + 4) / cell)))
                        let row = min(rows - 1, max(0, Int(item.y / cell)))
                        starts[column * rows + row + 1] += 1
                    }
                    var total: Int32 = 0
                    for index in 1 ... cells {
                        let size = starts[index]
                        starts[index] = total
                        total += size
                    }
                    for item in items {
                        let column = min(columns - 1, max(0, Int((item.x + 4) / cell)))
                        let row = min(rows - 1, max(0, Int(item.y / cell)))
                        let slot = column * rows + row + 1
                        sorted[Int(starts[slot])] = item
                        starts[slot] += 1
                    }
                }
            }
        }
        self.sorted = grains
        grains = sorted
        self.starts = starts
    }

    private mutating func press(columns: Int, rows: Int, level: Float) {
        let reach = FlowGrainField.reach
        let limit = reach * reach
        let spread = FlowGrainField.spread
        let wide = spread * spread
        var pushes = self.pushes
        self.pushes = []
        pushes.removeAll(keepingCapacity: true)
        pushes.append(contentsOf: repeatElement(.zero, count: grains.count))
        rooms.removeAll(keepingCapacity: true)
        for grain in grains {
            let place = min(1, max(0, grain.x / level))
            rooms.append(min(reach, 1.28 / (1 - FlowGrainField.thinning * place).squareRoot()) * (0.2 + 0.625 * grain.radius))
        }
        grains.withUnsafeBufferPointer { items in
            starts.withUnsafeBufferPointer { starts in
                pushes.withUnsafeMutableBufferPointer { pushes in
                    for column in 0 ..< columns {
                        for row in 0 ..< rows {
                            let cell = column * rows + row
                            let from = Int(starts[cell])
                            let to = Int(starts[cell + 1])
                            guard from < to else { continue }
                            let upper = row + 1 < rows ? Int(starts[cell + 2]) : to
                            var side = 0
                            var edge = 0
                            if column + 1 < columns {
                                side = Int(starts[(column + 1) * rows + max(row - 1, 0)])
                                edge = Int(starts[(column + 1) * rows + min(row + 1, rows - 1) + 1])
                            }
                            for index in from ..< to {
                                let x = items[index].x
                                let y = items[index].y
                                let room = rooms[index]
                                var own = SIMD2<Float>(0, 0)
                                var other = index + 1
                                var last = upper
                                for pass in 0 ..< 2 {
                                    if pass == 1 {
                                        other = side
                                        last = edge
                                    }
                                    while other < last {
                                        let dx = items[other].x - x
                                        let dy = items[other].y - y
                                        let square = dx * dx + dy * dy
                                        if square < limit, square > 0.000001 {
                                            let range = room + rooms[other]
                                            let distance = square.squareRoot()
                                            if distance < range {
                                                let force = 58 * (range - distance) / distance
                                                let push = SIMD2<Float>(dx * force, dy * force)
                                                own -= push
                                                pushes[other] += push
                                            }
                                        }
                                        other += 1
                                    }
                                }
                                pushes[index] += own
                            }
                        }
                    }
                    let first = min(columns - 1, max(0, Int((level + 4) / reach)))
                    let begin = Int(starts[first * rows])
                    let count = items.count
                    var index = begin
                    while index < count {
                        if items[index].far {
                            let x = items[index].x
                            let y = items[index].y
                            var other = index + 1
                            while other < count, items[other].x - x < spread + reach {
                                if items[other].far {
                                    let dx = items[other].x - x
                                    let dy = items[other].y - y
                                    let square = dx * dx + dy * dy
                                    if square < wide, square > 0.000001 {
                                        let distance = square.squareRoot()
                                        let push = SIMD2<Float>(dx * 30 * (1 - distance / spread) / distance, 0)
                                        pushes[index] -= push
                                        pushes[other] += push
                                    }
                                }
                                other += 1
                            }
                        }
                        index += 1
                    }
                }
            }
        }
        self.pushes = pushes
    }

    mutating func step(delta: Float, level: Float, flow: Float, energy: Float, height: Float, width: Float, cursor: SIMD2<Float>? = nil) {
        guard height.isFinite, height > 4, delta > 0, level.isFinite, level > 0, width.isFinite else { return }
        let level = min(level, 20_000)
        let delta = min(delta, 0.025)
        let mid = height / 2
        let thinning = FlowGrainField.thinning
        let pull = (13 + 20 * powf(max(0, flow), 1.2)) * energy
        let fresh: Float = energy > 0 ? 0 : 1
        let fade = FlowGrainField.fade(for: level)
        let end = max(level, min(20_000, width)) + 3
        let columns = Int((max(end, level + 64) + 8) / FlowGrainField.reach) + 1
        let rows = Int(height / FlowGrainField.reach) + 1
        arrange(columns: columns, rows: rows)
        press(columns: columns, rows: rows, level: level)
        let blend = 1 - expf(-delta / 0.1)
        let touch = FlowGrainField.touch
        let shifted = seeded && edge > 0 && edge != level
        var index = 0
        while index < grains.count {
            var grain = grains[index]
            var push = pushes[index]
            if let cursor {
                let away = SIMD2<Float>(grain.x - cursor.x, grain.y - cursor.y)
                let square = away.x * away.x + away.y * away.y
                if square < touch * touch {
                    let distance = max(0.5, square.squareRoot())
                    let near = 1 - distance / touch
                    push += away * (3000 * near * near / distance)
                }
            }
            if push.x < 0 {
                push.x *= min(1, max(0, grain.x / 8))
            }
            let across = (grain.y - mid) / mid
            let place = min(1, max(0, grain.x / level))
            let lane = grain.passed ? 1 : 1 - 0.06 * across * across
            if shifted, !grain.passed {
                let ratio = (1 - thinning * min(1, max(0, grain.x / edge))) / (1 - thinning * place)
                grain.vx *= ratio
                if ratio > 1, !grain.fading, random() * ratio > 1 {
                    grain.fading = true
                    grain.age = min(grain.age, 0.25)
                }
            }
            let target = pull * (grain.passed ? 1 : grain.pace) * lane / (1 - thinning * place)
            grain.vx += (target - grain.vx) * blend + push.x * delta
            grain.vy += -grain.vy * blend + push.y * delta
            grain.x += grain.vx * delta
            grain.y += grain.vy * delta
            grain.age += grain.fading ? -delta : delta
            let inset = grain.radius + 0.6
            if grain.y < inset {
                grain.y = inset
                grain.vy = max(0, grain.vy)
            } else if grain.y > height - inset {
                grain.y = height - inset
                grain.vy = min(0, grain.vy)
            }
            if grain.x < -4 {
                grain.x = -4
                grain.vx = max(0, grain.vx)
            }
            if grain.passed, !grain.fading, grain.x < level {
                grain.fading = true
                grain.age = min(grain.age, 0.25)
            }
            if !grain.passed, grain.x >= level {
                grain.passed = true
                if !grain.fading {
                    owed += FlowGrainField.escape
                    if owed >= 1 {
                        owed -= 1
                        grain.far = true
                        let shown = (min(end - 1, level + grain.stop - 1) - grain.x + grain.vx * delta) / fade
                        grain.age = min(grain.age, min(1, max(0, shown)) / 4)
                    }
                }
            }
            if (grain.fading && grain.age <= 0) || grain.x > (grain.far ? end : min(end, level + grain.stop)) {
                let last = grains.count - 1
                grains[index] = grains[last]
                pushes[index] = pushes[last]
                grains.removeLast()
                pushes.removeLast()
                continue
            }
            grains[index] = grain
            index += 1
        }
        if !seeded {
            let inside = FlowGrainField.inside(level)
            let beyond = FlowGrainField.beyond(level, width: width)
            let trailing = FlowGrainField.trailing
            for _ in 0 ..< Int(inside + beyond) {
                var grain = make(height: height)
                let pick = random() * (inside + beyond)
                if pick < inside {
                    grain.x = Self.sourcePosition(random()) * level
                } else if pick < inside + trailing {
                    grain.x = level + random() * grain.stop
                    grain.passed = true
                } else {
                    grain.x = level + random() * max(0, width - level)
                    grain.far = true
                    grain.passed = true
                }
                grain.vx = pull * grain.pace / (1 - thinning * min(1, grain.x / level))
                grain.age = fresh
                grains.append(grain)
            }
        } else if grains.count < 40_000 {
            let old = min(edge, level)
            let start = min(level, old + pull / (1 - thinning * old / level) * delta)
            let under = thinning / 2 * old * (level - old) / level
            let over = (level - start) * (1 - thinning / 2 * (level + start) / level)
            due += FlowGrainField.source * (under + over)
            while due >= 1 {
                due -= 1
                var grain = make(height: height)
                if random() * (under + over) < under {
                    grain.x = old * sqrtf(random())
                } else {
                    let mass = start - thinning / 2 * start * start / level + random() * over
                    grain.x = min(level, level * (1 - sqrtf(max(0, 1 - 2 * thinning * mass / level))) / thinning)
                }
                grain.vx = pull * grain.pace / (1 - thinning * grain.x / level)
                grain.age = fresh
                grains.append(grain)
            }
            feed += FlowGrainField.source * pull * 0.98 * delta
            while feed >= 1 {
                feed -= 1
                var grain = make(height: height)
                grain.x = -grain.radius - random() * max(0.6, pull * delta)
                grain.vx = pull * grain.pace
                grains.append(grain)
            }
        }
        edge = level
        seeded = true
    }

    mutating func appendSweep(to values: inout [Float], time: Float, delta: Float, width: Float,
                              height: Float, cursor: SIMD2<Float>? = nil, opacity: Float = 1) {
        guard width.isFinite, height.isFinite, width > 0, height > 4 else { return }
        if travelers.isEmpty {
            let count = min(4000, max(1, Int(min(2000, width) * 3.8)))
            travelers.reserveCapacity(count)
            for _ in 0..<count {
                let grain = make(height: height)
                // Dense core with two short tapered ends. The last grain
                // arrives before the first has travelled halfway back.
                let delay = (random() - 0.5) * 0.23 + (random() + random() - 1) * 0.078
                let traveler = FlowGrainSweep(delay: delay,
                    phase: random() * 2 * .pi, rate: 2.8 + random() * 3.4, row: 2 * random() - 1,
                    radius: grain.radius, tone: grain.tone)
                travelers.append(traveler)
            }
        }
        values.reserveCapacity(values.count + travelers.count * Self.stride)
        for i in travelers.indices {
            let point = travelers[i].point(time: time, delta: delta, width: width, height: height, cursor: cursor)
            values.append(point.x)
            values.append(point.y)
            values.append(travelers[i].radius)
            values.append(travelers[i].tone * opacity)
        }
    }

    func write(into values: inout [Float], level: Float, width: Float, opacity: Float = 1) {
        values.removeAll(keepingCapacity: true)
        values.reserveCapacity(grains.count * FlowGrainField.stride)
        guard level > 0, width > 0 else { return }
        // Progress drives the dense part of the field. Each grain that escapes
        // it already has its own lifetime and velocity in step(). Keep that
        // motion visible, gradually filling the rounded end at completion.
        let fade = FlowGrainField.fade(for: level)
        let end = max(level, width) + 2
        let finish = max(0, 1 - (width - level) / fade)
        for grain in grains {
            let left = grain.far ? (end - grain.x) / 12 : (min(end, level + grain.stop - 1) - grain.x) / fade
            let trail = min(1, max(0, left))
            let exposure = trail + (1 - trail) * finish
            values.append(grain.x)
            values.append(grain.y)
            values.append(grain.radius)
            values.append(grain.tone * min(1, grain.age * 4) * exposure * opacity)
        }
    }
}

struct FlowGrainUniforms {
    var ink = SIMD4<Float>(0, 0, 0, 1)
    var size = SIMD4<Float>(1, 1, 2, 0)
}

final class FlowGrainRenderer {
    static let didWarm = Notification.Name("FlowGrainRenderer.didWarm")
    private static let lock = NSLock()
    private static var built: FlowGrainRenderer?
    private static var warming = false

    static var shared: FlowGrainRenderer? {
        lock.lock()
        defer { lock.unlock() }
        return built
    }

    let device: MTLDevice
    private let queue: MTLCommandQueue
    private let pipeline: MTLRenderPipelineState

    static func warm() {
        lock.lock()
        let begins = !warming
        warming = true
        lock.unlock()
        guard begins else { return }
        DispatchQueue.global(qos: .userInitiated).async {
            let renderer = FlowGrainRenderer()
            lock.lock()
            built = renderer
            lock.unlock()
            if renderer != nil {
                DispatchQueue.main.async {
                    NotificationCenter.default.post(name: didWarm, object: nil)
                }
            }
        }
    }

    private static let source = """
    #include <metal_stdlib>
    using namespace metal;

    struct GrainUniforms {
        float4 ink;
        float4 size;
    };

    struct GrainVertex {
        float4 position [[position]];
        float2 local;
        float radius [[flat]];
        float alpha [[flat]];
    };

    vertex GrainVertex grainVertex(uint vid [[vertex_id]], uint iid [[instance_id]], constant GrainUniforms &u [[buffer(0)]], constant float4 *grains [[buffer(1)]]) {
        float4 grain = grains[iid];
        float2 corner = float2(vid & 1, (vid >> 1) & 1) * 2.0 - 1.0;
        float2 local = corner * (grain.z + 0.15 + 0.3 / u.size.z);
        float2 point = grain.xy + local;
        GrainVertex out;
        out.position = float4(point.x / u.size.x * 2.0 - 1.0, 1.0 - point.y / u.size.y * 2.0, 0.0, 1.0);
        out.local = local;
        out.radius = grain.z;
        out.alpha = grain.w;
        return out;
    }

    fragment float4 grainFragment(GrainVertex in [[stage_in]], constant GrainUniforms &u [[buffer(0)]]) {
        float soft = 0.1 + 0.3 / u.size.z;
        float cover = (1.0 - smoothstep(in.radius - soft, in.radius + soft, length(in.local))) * in.alpha * u.ink.w;
        return float4(u.ink.rgb * cover, cover);
    }
    """

    private init?() {
        guard let device = MTLCreateSystemDefaultDevice(), let queue = device.makeCommandQueue(), let library = try? device.makeLibrary(source: FlowGrainRenderer.source, options: nil) else {
            return nil
        }
        let descriptor = MTLRenderPipelineDescriptor()
        descriptor.vertexFunction = library.makeFunction(name: "grainVertex")
        descriptor.fragmentFunction = library.makeFunction(name: "grainFragment")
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
        layer.maximumDrawableCount = 3
        layer.presentsWithTransaction = false
        layer.actions = ["bounds": NSNull(), "position": NSNull(), "contents": NSNull(), "opacity": NSNull()]
        return layer
    }

    // The display link owns the simulation. Never wait for a drawable on the
    // main thread. Keep only one outstanding submission for each visible bar.
    private let pool = NSLock()
    private var spare: [MTLBuffer] = []
    private func upload(_ grains: [Float], size: Int, command: MTLCommandBuffer) -> MTLBuffer? {
        pool.lock()
        let slot = spare.firstIndex { $0.length >= size }
        let recycled = slot.map { spare.remove(at: $0) }
        pool.unlock()
        guard let store = recycled ?? device.makeBuffer(length: max(16384, (size + 4095) & ~4095),
                                                       options: .storageModeShared) else { return nil }
        grains.withUnsafeBytes { store.contents().copyMemory(from: $0.baseAddress!, byteCount: size) }
        command.addCompletedHandler { [weak self] _ in
            guard let self else { return }
            self.pool.lock()
            if self.spare.count < 12 { self.spare.append(store) }
            self.pool.unlock()
        }
        return store
    }
    fileprivate func draw(_ uniforms: FlowGrainUniforms, grains: [Float], into layer: CAMetalLayer,
                          valid: () -> Bool) {
        // nextDrawable can stall when the layer is occluded. Do not present
        // a frame retired by a task switch or pause while it waited.
        guard let drawable = layer.nextDrawable(), valid(), let buffer = queue.makeCommandBuffer() else { return }
        let pass = MTLRenderPassDescriptor()
        pass.colorAttachments[0].texture = drawable.texture
        pass.colorAttachments[0].loadAction = .clear
        pass.colorAttachments[0].clearColor = MTLClearColorMake(0, 0, 0, 0)
        pass.colorAttachments[0].storeAction = .store
        guard let encoder = buffer.makeRenderCommandEncoder(descriptor: pass) else { return }
        var values = uniforms
        let length = MemoryLayout<FlowGrainUniforms>.stride
        let count = grains.count / FlowGrainField.stride
        let size = grains.count * MemoryLayout<Float>.stride
        if count > 0, let store = upload(grains, size: size, command: buffer) {
            encoder.setRenderPipelineState(pipeline)
            encoder.setVertexBytes(&values, length: length, index: 0)
            encoder.setVertexBuffer(store, offset: 0, index: 1)
            encoder.setFragmentBytes(&values, length: length, index: 0)
            encoder.drawPrimitives(type: .triangleStrip, vertexStart: 0, vertexCount: 4, instanceCount: count)
        }
        encoder.endEncoding()
        guard valid() else { return }
        buffer.present(drawable)
        buffer.commit()
    }

    static func components(_ color: NSColor) -> SIMD4<Float> {
        let rgb = color.usingColorSpace(.sRGB) ?? color
        return SIMD4(Float(rgb.redComponent), Float(rgb.greenComponent), Float(rgb.blueComponent), Float(rgb.alphaComponent))
    }
}

// One lane per visible bar. Simulation and packing are confined to this lane,
// so a dense or occluded neighbour cannot block the pointer on the main thread.
private final class FlowGrainFrames {
    private let queue = DispatchQueue(label: "flow.grains.present", qos: .userInitiated)
    private let lock = NSLock()
    private var generation: UInt = 0
    private var pending = false
    var busy: Bool { lock.withLock { pending } }
    #if FLOW_SMOKE
    private var snapshot: [Float] = []
    var sample: [Float] { lock.withLock { snapshot } }
    #endif

    private var field = FlowGrainField(seed: UInt64.random(in: 1 ... UInt64.max))
    private var sweep = FlowGrainField(seed: UInt64.random(in: 1 ... UInt64.max))
    private var packed: [Float] = []

    func cancel() {
        lock.withLock {
            generation &+= 1
            pending = false
        }
    }

    func resetField() {
        queue.async { self.field = FlowGrainField(seed: UInt64.random(in: 1 ... UInt64.max)) }
    }

    func submit(renderer: FlowGrainRenderer, layer: CAMetalLayer, uniforms: FlowGrainUniforms,
                level: Float, delta: Float, flow: Float, energy: Float, cursor: SIMD2<Float>?,
                sweepTime: Float, blend: Float, paused: Bool) {
        let stamp = lock.withLock { () -> UInt? in
            guard !pending else { return nil }
            pending = true
            return generation
        }
        guard let stamp else { return }
        queue.async { [self] in
            defer { lock.withLock { if stamp == generation { pending = false } } }
            func valid() -> Bool { lock.withLock { stamp == generation } }
            guard valid() else { return }
            let width = uniforms.size.x, height = uniforms.size.y
            if blend < 1 {
                if paused || field.grains.isEmpty {
                    field.step(delta: 1/60, level: level, flow: 0, energy: 0, height: height, width: width)
                }
                if delta > 0 {
                    field.step(delta: delta, level: level, flow: flow, energy: energy,
                               height: height, width: width, cursor: cursor)
                }
                field.write(into: &packed, level: level, width: width, opacity: 1 - blend)
            } else {
                packed.removeAll(keepingCapacity: true)
            }
            if blend > 0 {
                sweep.appendSweep(to: &packed, time: sweepTime, delta: delta, width: width,
                                  height: height, cursor: cursor, opacity: blend)
            }
            guard valid() else { return }
            #if FLOW_SMOKE
            lock.withLock { if stamp == generation { snapshot = packed } }
            #endif
            autoreleasepool { renderer.draw(uniforms, grains: packed, into: layer, valid: valid) }
        }
    }
}

@available(macOS 14.0, *)
final class FlowGrainView: NSView {
    private var frames = FlowGrainFrames()
    private var running = true
    private var indefinite = false
    private var sweepTime: Double = 0
    private var sweepMix: Float = 0
    private var outgoingLevel: CGFloat = 0
    private weak var clip: NSClipView?
    private var rtl = false
    private var task: String?
    private var timeline: CGFloat { track.bounds.width }
    // Keep the front on the current measured fraction. The simulation fades
    // new grains in without predicting or delaying the next progress sample.
    private var level: CGFloat { timeline * fraction }
    #if FLOW_SMOKE
    var sweepWeight: Float { sweepMix }
    var sample: (moving: Bool, level: CGFloat, grains: [Float]) {
        (link != nil, level, frames.sample)
    }
    #endif
    private let track = CALayer()
    private let fill = CALayer()
    private var canvas: CAMetalLayer?
    private var link: CADisplayLink?
    private var fraction: Double = 0
    private var color: NSColor = .clear
    private var last: CFTimeInterval = 0
    private var flow: Double = 0
    private var energy: CGFloat = 0
    private var cursor: SIMD2<Float>?
    private var tracking: NSTrackingArea?

    override var isFlipped: Bool { true }

    init() {
        super.init(frame: .zero)
        wantsLayer = true
        track.masksToBounds = true
        layer?.addSublayer(track)
        track.addSublayer(fill)
        setAccessibilityRole(.progressIndicator)
        setAccessibilityMinValue(0)
        setAccessibilityMaxValue(1)
        NotificationCenter.default.addObserver(self, selector: #selector(rendererReady), name: FlowGrainRenderer.didWarm, object: nil)
        NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(rendererReady), name: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil)
    }

    required init?(coder: NSCoder) { fatalError() }

    deinit {
        NSWorkspace.shared.notificationCenter.removeObserver(self)
    }

    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    private var animating: Bool { running && (indefinite || fraction > 0) }

    @objc private func rendererReady() {
        place()
    }

    override func viewDidChangeEffectiveAppearance() {
        super.viewDidChangeEffectiveAppearance()
        place()
    }

    override func viewDidChangeBackingProperties() {
        super.viewDidChangeBackingProperties()
        place()
    }

    private func place() {
        let width = track.frame.width
        guard width > 0 else { stop(); return }
        // Pause on the last Metal frame when covered. Swapping to solid
        // fill here can flash as the panel becomes visible again.
        let reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
        if !reduced, canvas != nil, let window, !window.occlusionState.contains(.visible) {
            stop()
            return
        }
        let moving = !reduced && window?.occlusionState.contains(.visible) == true && !isHiddenOrHasHiddenAncestor &&
            !visibleRect.isEmpty && track.bounds.height > 4
        let renderer = moving ? FlowGrainRenderer.shared : nil
        if moving, renderer == nil {
            FlowGrainRenderer.warm()
        }
        let flows = renderer != nil
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        let dark = effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        track.backgroundColor = (dark ? NSColor.white : NSColor.black).withAlphaComponent(dark ? 0.14 : 0.10).cgColor
        fill.anchorPoint = CGPoint(x: rtl ? 1 : 0, y: 0)
        fill.position = CGPoint(x: rtl ? width : 0, y: 0)
        fill.backgroundColor = color.cgColor
        fill.bounds = CGRect(x: 0, y: 0, width: level, height: track.bounds.height)
        fill.isHidden = flows
        CATransaction.commit()
        guard let renderer else {
            stop()
            canvas?.removeFromSuperlayer()
            canvas = nil
            return
        }
        let layer = canvas ?? renderer.makeLayer()
        if canvas == nil {
            track.addSublayer(layer)
            canvas = layer
        }
        let scale = window?.backingScaleFactor ?? 2
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        layer.setAffineTransform(CGAffineTransform(scaleX: rtl ? -1 : 1, y: 1))
        layer.frame = track.bounds
        layer.contentsScale = scale
        layer.drawableSize = CGSize(width: max(1, track.bounds.width * scale), height: max(1, track.bounds.height * scale))
        CATransaction.commit()
        if animating {
            start()
        } else {
            stop()
            sweepMix = indefinite ? 1 : 0
            if fraction <= 0 { reset() }
            render()
        }
    }

    @objc private func viewportChanged() {
        if visibleRect.isEmpty { stop() }
        else if link == nil && animating { place() }
    }
    override func viewDidHide() { super.viewDidHide(); stop() }
    override func viewDidUnhide() { super.viewDidUnhide(); place() }

    private func start() {
        guard link == nil else { return }
        let link = displayLink(target: self, selector: #selector(tick(_:)))
        link.preferredFrameRateRange = CAFrameRateRange(minimum: 30, maximum: 60, preferred: 60)
        link.add(to: .main, forMode: .common)
        self.link = link
        last = CACurrentMediaTime()
        render()
    }

    private func reset() {
        frames.cancel()
        frames = FlowGrainFrames()
        sweepMix = indefinite ? 1 : 0
        outgoingLevel = 0
        flow = 0
        energy = 0
        sweepTime = 0
    }

    func stop() {
        link?.invalidate()
        link = nil
        cursor = nil
        frames.cancel()
    }

    @objc private func tick(_ link: CADisplayLink) {
        let now = CACurrentMediaTime()
        guard window != nil, canvas != nil else {
            stop()
            return
        }
        guard window?.occlusionState.contains(.visible) == true,
              !isHiddenOrHasHiddenAncestor, !visibleRect.isEmpty else { stop(); return }
        guard !frames.busy else { return }
        let delta = CGFloat(min(0.05, max(0, now - last)))
        last = now
        // Both simulations keep advancing on the same display link during
        // the handoff. A change in direction reverses the existing blend.
        let step = Float(delta) / 0.26
        sweepMix = indefinite ? min(1, sweepMix + step) : max(0, sweepMix - step)
        if sweepMix > 0 { sweepTime += delta }
        if sweepMix < 1 {
            energy += (1 - energy) * min(1, delta * 4)
            if !indefinite {
                let wanted = pow(fraction, 1.15)
                flow += (wanted - flow) * min(1, Double(delta) * 1.5)
            }
        }
        render(delta: Float(delta))
    }

    private func render(delta: Float = 0) {
        guard let renderer = FlowGrainRenderer.shared, let canvas else { return }
        var uniforms = FlowGrainUniforms()
        uniforms.ink = FlowGrainRenderer.components(color)
        uniforms.size = SIMD4(Float(track.bounds.width), Float(track.bounds.height), Float(canvas.contentsScale), 0)
        let blend = sweepMix * sweepMix * (3 - 2 * sweepMix)
        canvas.opacity = indefinite || fraction > 0 ? 1 : 0
        guard indefinite || fraction > 0 else { return }
        frames.submit(renderer: renderer, layer: canvas, uniforms: uniforms,
                      level: Float(indefinite ? outgoingLevel : level), delta: delta,
                      flow: Float(flow), energy: Float(energy), cursor: cursor,
                      sweepTime: Float(sweepTime), blend: blend, paused: link == nil)
    }

    func update(value: Double?, ink: NSColor, running: Bool, task: String?, rtl: Bool) {
        let next = value.map { $0.isFinite ? min(1, max(0, $0)) : 0 } ?? 1
        // A rounded 0% following a check is still waiting for the first
        // visible byte. Never carry this state over to a different task.
        let continuing = self.task == task && self.running && running && link != nil
        let waiting = value == nil || (continuing && indefinite && next == 0)
        let switching = indefinite != waiting
        let regressed = !indefinite && !waiting && next < fraction - 0.001
        let restart = self.task != task || regressed || (switching && !continuing)
        guard restart || switching || next != fraction || ink != color || self.running != running || self.rtl != rtl else {
            if link == nil, animating { place() }
            return
        }
        if switching && continuing {
            if waiting {
                outgoingLevel = level
            } else if sweepMix == 1 {
                frames.resetField()
                flow = 0
                energy = 0
            }
        }
        self.task = task
        self.indefinite = waiting
        self.running = running
        self.rtl = rtl
        setAccessibilityValue(value == nil ? nil : next)
        self.fraction = next
        self.color = ink
        if restart {
            stop()
            canvas?.removeFromSuperlayer()
            canvas = nil
            reset()
        }
        place()
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        // AppKit updates an inVisibleRect area itself when the queue scrolls.
        guard tracking == nil else { return }
        let area = NSTrackingArea(rect: .zero, options: [.mouseMoved, .mouseEnteredAndExited, .activeAlways, .inVisibleRect], owner: self, userInfo: nil)
        addTrackingArea(area)
        tracking = area
    }

    private func follow(_ event: NSEvent) {
        let spot = convert(event.locationInWindow, from: nil)
        cursor = SIMD2(Float(rtl ? track.bounds.width - spot.x : spot.x), Float(spot.y - track.frame.minY))
    }

    override func mouseEntered(with event: NSEvent) {
        super.mouseEntered(with: event)
        follow(event)
    }

    override func mouseMoved(with event: NSEvent) {
        super.mouseMoved(with: event)
        follow(event)
    }

    override func mouseExited(with event: NSEvent) {
        super.mouseExited(with: event)
        cursor = nil
    }

    override func viewWillMove(toWindow newWindow: NSWindow?) {
        if let window {
            NotificationCenter.default.removeObserver(self, name: NSWindow.didChangeOcclusionStateNotification, object: window)
        }
        if let clip {
            NotificationCenter.default.removeObserver(self, name: NSView.boundsDidChangeNotification, object: clip)
            self.clip = nil
        }
        stop()
        super.viewWillMove(toWindow: newWindow)
    }

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        cursor = nil
        if let window {
            if let content = enclosingScrollView?.contentView {
                clip = content
                NotificationCenter.default.addObserver(self, selector: #selector(viewportChanged),
                                                      name: NSView.boundsDidChangeNotification, object: content)
            }
            NotificationCenter.default.addObserver(self, selector: #selector(rendererReady), name: NSWindow.didChangeOcclusionStateNotification, object: window)
        }
        place()
    }

    override func layout() {
        super.layout()
        let thickness = bounds.height
        let frame = NSRect(origin: .zero, size: bounds.size)
        guard track.frame != frame else { return }
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        track.frame = frame
        track.cornerRadius = thickness / 2
        fill.cornerRadius = thickness / 2
        reset()
        CATransaction.commit()
        place()
    }
}

private struct ProgressHeightKey: EnvironmentKey { static let defaultValue = Preferences().barHeight }
extension EnvironmentValues {
    var progressHeight: Int {
        get { self[ProgressHeightKey.self] }
        set { self[ProgressHeightKey.self] = newValue }
    }
}

// Updates always use the classic 5 pt track, independent of the user's
// download style. Keep the fill mounted at zero until a real reading arrives.
struct ReleaseBar: View {
    let progress: Double
    let tint: Color
    @Environment(\.accessibilityReduceMotion) private var reduced
    var measured: Double? { progress > 0 ? min(1, progress) : nil }

    var body: some View {
        ZStack {
            ClassicBar(fraction: measured ?? 0, tint: tint)
                .opacity(measured == nil ? 0 : 1)
            if measured == nil { ActivityLine(tint: tint).transition(.opacity) }
        }.frame(height: 5)
            .animation(reduced ? nil : .easeInOut(duration: 0.18), value: measured == nil)
            .accessibilityHidden(true)
    }
}

struct TransferBar: View {
    let fraction: Double?
    let tint: Color
    var running = true
    var task: String? = nil
    @Environment(\.progressHeight) private var height
    @Environment(\.accessibilityReduceMotion) private var reduced

    static func isLive(_ state: String?) -> Bool {
        guard let state else { return true }
        // Completed items can remain visible while their batch is in progress.
        // History uses a separate static presentation.
        return ["analyzing","downloading","uploading","processing","verifying","seeding","done"].contains(state)
    }

    var body: some View {
        Group {
            if height != 5, !reduced, #available(macOS 14.0, *) {
                GrainHost(fraction: fraction, tint: tint, running: running, task: task)
                    .frame(height: CGFloat(height)).allowsHitTesting(false)
            } else if let fraction {
                ClassicBar(fraction: fraction, tint: tint).frame(height: 5)
            } else {
                ActivityLine(tint: tint)
            }
        }.accessibilityHidden(true)
    }
}

@available(macOS 14.0, *)
private struct GrainHost: NSViewRepresentable {
    var fraction: Double?
    var tint: Color
    var running: Bool
    var task: String?
    @Environment(\.layoutDirection) private var direction
    func makeNSView(context: Context) -> FlowGrainView { FlowGrainView() }
    func updateNSView(_ view: FlowGrainView, context: Context) {
        view.update(value: fraction, ink: NSColor(tint), running: running, task: task,
                    rtl: direction == .rightToLeft)
    }
    static func dismantleNSView(_ view: FlowGrainView, coordinator: ()) { view.stop() }
}
