/// Compare BGRA or RGBA colors directly. A change in a status light can
/// disappear in grayscale and ScreenCaptureKit may go idle after the edit.
public struct FrameGate {
    public var threshold: Int
    private var last = [SIMD4<UInt8>]()
    private var size = (0, 0)

    public init(threshold: Int = 6) { self.threshold = threshold }

    /// Stagger rows to catch one-pixel strokes between fixed sample columns.
    /// At 1280 px, every 5 x 5 square and every 21 px horizontal or vertical
    /// line contains a sample. Return the affected [x, y, w, h] in frame pixels.
    public mutating func feed(bytes: UnsafeRawPointer, width: Int, height: Int, bytesPerRow: Int) -> [Int]? {
        guard width > 0, height > 0, bytesPerRow / 4 >= width else { return nil }
        let shift = (max(width, height) + 255) / 256
        let pitch = shift * (shift - 1) + 1
        var grid = [SIMD4<UInt8>](repeating: .zero, count: ((width + pitch - 1) / pitch) * height)
        let first = size != (width, height) || last.isEmpty
        var left = width, right = -1, top = height, bottom = -1, i = -1
        for y in 0..<height {
            let row = bytes.advanced(by: y * bytesPerRow)
            for x in stride(from: (y * shift + pitch / 2) % pitch, to: width, by: pitch) {
                var sample = row.loadUnaligned(fromByteOffset: x * 4, as: SIMD4<UInt8>.self)
                sample.w = 0  // ignore alpha
                i += 1
                grid[i] = sample
                if first || sample == last[i] { continue }
                let old = last[i]
                guard Int((pointwiseMax(sample, old) &- pointwiseMin(sample, old)).max()) > threshold else { continue }
                left = min(x, left); right = max(x, right); top = min(y, top); bottom = y
            }
        }
        // Keep the last reported grid so gradual changes accumulate.
        guard first || right >= 0 else { return nil }
        last = grid
        size = (width, height)
        if first { return [0, 0, width, height] }
        let x = max(0, left - shift / 2), y = max(0, top - shift / 2)
        return [x, y, min(width, right + shift / 2 + 1) - x, min(height, bottom + shift / 2 + 1) - y]
    }

    public mutating func reset() { last = [] }
}
