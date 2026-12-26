/// Compare BGRA or RGBA colors directly. A change in a status light can
/// disappear in grayscale and ScreenCaptureKit may go idle after the edit.
public struct FrameGate {
    public var threshold: Int
    private typealias Block = SIMD16<UInt8>
    private var last = [Block]()
    private var size = (0, 0)

    public init(threshold: Int = 6) { self.threshold = threshold }

    /// Shift the four-pixel blocks by one block each row. At 1280 px every
    /// column is sampled in six rows, including the sides of a hollow icon.
    /// Return the affected [x, y, w, h] in frame pixels.
    public mutating func feed(bytes: UnsafeRawPointer, width: Int, height: Int, bytesPerRow: Int) -> [Int]? {
        guard width > 0, height > 0, bytesPerRow / 4 >= width else { return nil }
        let shift = (max(width, height) + 255) / 256
        let period = max(1, 2 * shift - 4), pitch = 4 * period
        let rgb: Block = [255, 255, 255, 0, 255, 255, 255, 0, 255, 255, 255, 0, 255, 255, 255, 0]
        var grid = [Block](repeating: .zero, count: ((width + pitch - 1) / pitch) * height)
        let first = size != (width, height) || last.isEmpty
        var left = width, right = -1, top = height, bottom = -1, i = -1
        for y in 0..<height {
            let row = bytes.advanced(by: y * bytesPerRow)
            var x = (y + 1) % period * 4
            while x < width {
                defer { x &+= pitch }
                var sample: Block
                if x + 4 <= width {
                    sample = row.loadUnaligned(fromByteOffset: x * 4, as: Block.self)
                } else {
                    sample = .zero
                    withUnsafeMutableBytes(of: &sample) {
                        $0.copyMemory(from: UnsafeRawBufferPointer(start: row + x * 4, count: (width - x) * 4))
                    }
                }
                sample &= rgb
                i &+= 1
                grid[i] = sample
                if first || sample == last[i] { continue }
                let old = last[i]
                let delta = pointwiseMax(sample, old) &- pointwiseMin(sample, old)
                guard Int(delta.max()) > threshold else { continue }
                top = min(y, top); bottom = y
                if x < left || x + 3 > right {
                    for j in 0..<4 where Int(max(delta[4 * j], delta[4 * j + 1], delta[4 * j + 2])) > threshold {
                        left = min(left, x + j); right = max(right, x + j)
                    }
                }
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
