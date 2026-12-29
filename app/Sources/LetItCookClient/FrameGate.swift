import simd

/// Compare BGRA or RGBA colors directly. A change in a status light can
/// disappear in grayscale and ScreenCaptureKit may go idle after the edit.
public struct FrameGate {
    public var threshold: Int { didSet { if oldValue != threshold { reset() } } }
    private typealias Block = SIMD16<UInt8>
    private var bounds = [(Block, Block)]()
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
        let first = bounds.isEmpty || size != (width, height)
        let limit = UInt8(clamping: threshold)
        if first {
            size = (width, height)
            // The first sample sets both ends of each channel's range.
            let count = ((width + pitch - 1) / pitch) * height
            bounds = .init(repeating: (Block(repeating: 255), .zero), count: count)
        }
        var left = width, right = -1, top = height, bottom = -1, i = -1
        for y in 0..<height {
            let row = bytes.advanced(by: y * bytesPerRow)
            var x = (y + 1) % period * 4
            while x < width {
                defer { x &+= pitch }
                var sample = Block.zero
                if x + 4 <= width {
                    sample = row.loadUnaligned(fromByteOffset: x * 4, as: Block.self)
                } else {
                    withUnsafeMutableBytes(of: &sample) {
                        $0.copyMemory(from: UnsafeRawBufferPointer(start: row + x * 4, count: (width - x) * 4))
                    }
                }
                sample &= rgb
                i &+= 1
                let (low, high) = bounds[i]
                let lo = simd_min(sample, low), hi = simd_max(sample, high)
                if simd_reduce_max((lo ^ low) | (hi ^ high)) == 0 { continue }
                let delta = hi &- lo
                // Only reset channels that crossed the threshold. A blink
                // elsewhere must not hide a slow fade or a change of direction.
                let crossed = delta .> Block(repeating: limit)
                let mask = simd_char16.zero.replacing(with: -1, where: crossed)
                bounds[i] = (simd_bitselect(lo, sample, mask), simd_bitselect(hi, sample, mask))
                guard simd_reduce_max(delta) > limit else { continue }
                top = min(y, top); bottom = y
                if x < left || x + 3 > right {
                    for j in 0..<4 where max(delta[4 * j], delta[4 * j + 1], delta[4 * j + 2]) > limit {
                        left = min(left, x + j); right = max(right, x + j)
                    }
                }
            }
        }
        if first { return [0, 0, width, height] }
        guard right >= 0 else { return nil }
        let x = max(0, left - shift / 2), y = max(0, top - shift / 2)
        return [x, y, min(width, right + shift / 2 + 1) - x, min(height, bottom + shift / 2 + 1) - y]
    }

    public mutating func reset() { bounds = [] }
}
