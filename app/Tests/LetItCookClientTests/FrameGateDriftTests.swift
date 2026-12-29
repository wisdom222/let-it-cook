import Testing
@testable import LetItCookClient

extension FrameGate {
    mutating func feed(_ pixels: [UInt8], width: Int, height: Int) -> [Int]? {
        precondition(pixels.count == width * height * 4)
        return pixels.withUnsafeBytes {
            feed(bytes: $0.baseAddress!, width: width, height: height, bytesPerRow: width * 4)
        }
    }
}

struct FrameGateDriftTests {
    @Test(arguments: [1, 4, 156])
    func animationCannotResetAnotherColorChannel(blink: Int) {
        var gate = FrameGate()
        var pixels = [UInt8](repeating: 120, count: 160)
        func sample() -> [Int]? { gate.feed(pixels, width: 40, height: 1) }
        #expect(sample() == [0, 0, 40, 1])
        pixels[0] = 124
        pixels[blink] = 240 // another channel, an adjacent pixel or a distant icon
        #expect(sample() == [blink / 4, 0, 1, 1])
        pixels[0] = 127
        #expect(sample() == [0, 0, 1, 1])
        #expect(sample() == nil)
    }

    @Test func aReversalCountsOnlyAfterTheRangeExceedsTheThreshold() {
        var gate = FrameGate()
        func sample(_ color: UInt8) -> [Int]? { gate.feed([0, color, 0, 255], width: 1, height: 1) }
        #expect(sample(120) != nil)
        #expect(sample(124) == nil)
        #expect(sample(120) == nil)
        #expect(sample(118) == nil)
        #expect(sample(117) != nil)
        #expect(sample(117) == nil)
        #expect(sample(123) == nil)
        gate.reset()
        #expect(sample(117) != nil)
        #expect(sample(116) == nil)
        gate.threshold = 0
        #expect(sample(116) != nil)
        #expect(sample(116) == nil)
    }

    @Test func detectsSmallHollowIndicatorsAtEveryOffset() throws {
        // ScreenCaptureKit can go idle as soon as the focus ring appears.
        let w = 1280, h = 19
        var pixels = [UInt8](repeating: 0, count: w * h * 4)
        var gate = FrameGate()
        _ = gate.feed(pixels, width: w, height: h)
        for side in [6, 8, 12] {
            for offset in 0..<48 {
                let x = offset.isMultiple(of: 2) ? offset / 2 : w - side - offset / 2
                let y = offset.isMultiple(of: 2) ? 0 : h - side
                for row in 0..<side {
                    for col in 0..<side where row == 0 || col == 0 || row == side - 1 || col == side - 1 {
                        pixels[((row + y) * w + col + x) * 4] ^= 255
                    }
                }
                let change = gate.feed(pixels, width: w, height: h)
                let box = try #require(change)
                #expect(box[0] < x + side && box[0] + box[2] > x)
                #expect(box[1] < y + side && box[1] + box[3] > y)
            }
        }
    }

    @Test func checksTheLastPixelsOfShortOrUnpaddedRows() {
        for w in [1, 2, 3, 5, 6, 7] {
            var pixels = [UInt8](repeating: 0, count: 8 * w)
            var gate = FrameGate()
            #expect(gate.feed(pixels, width: w, height: 2) == [0, 0, w, 2])
            pixels[8 * w - 1] = 255
            #expect(gate.feed(pixels, width: w, height: 2) == nil)
            pixels[8 * w - 2] = 7
            #expect(gate.feed(pixels, width: w, height: 2) == [w - 1, 1, 1, 1])
        }
    }

    @Test func noticesThinLinesBetweenTheOldSampleCenters() {
        for (w, h) in [(1280, 800), (720, 1280), (390, 276)] {
            var gate = FrameGate()
            var pixels = [UInt8](repeating: 0, count: w * h * 4)
            _ = gate.feed(pixels, width: w, height: h)
            for i in 0..<21 { pixels[(50 * w + i) * 4 + 1] = 255 }
            #expect(gate.feed(pixels, width: w, height: h) != nil)
            for i in 0..<21 { pixels[(i * w + 80) * 4 + 1] = 255 }
            #expect(gate.feed(pixels, width: w, height: h) != nil)
        }
    }

    @Test func boundsContainTheChangedPixelInANarrowWindow() throws {
        var gate = FrameGate()
        let w = 390, h = 276, x = 19, y = 6
        var pixels = [UInt8](repeating: 0, count: w * h * 4)
        _ = gate.feed(pixels, width: w, height: h)
        pixels[(y * w + x) * 4 + 1] = 255
        let changed = gate.feed(pixels, width: w, height: h)
        let box = try #require(changed)
        #expect((box[0]..<(box[0] + box[2])).contains(x))
        #expect((box[1]..<(box[1] + box[3])).contains(y))
        #expect(gate.feed(pixels, width: h, height: w) == [0, 0, h, w])
    }

    @Test func seesAColorChangeAtConstantLumaAndIgnoresAlphaAndPadding() {
        var gate = FrameGate()
        let w = 1280, h = 800, stride = w * 4 + 13
        var bytes = [UInt8](repeating: 0, count: 1 + stride * h)
        let offset = 1 + 12 * stride + 7 * 4
        func change(_ bgra: [UInt8]) -> [Int]? {
            bytes.replaceSubrange(offset..<(offset + 4), with: bgra)
            bytes[stride] &+= 50
            return bytes.withUnsafeBytes {
                gate.feed(bytes: $0.baseAddress! + 1, width: w, height: h, bytesPerRow: stride)
            }
        }
        #expect(change([0, 0, 255, 255]) == [0, 0, w, h])
        #expect(change([0, 0, 255, 0]) == nil)
        #expect(change([0, 130, 0, 255]) == [5, 10, 5, 5])
        #expect(change([6, 130, 0, 255]) == nil)
        #expect(change([7, 130, 0, 255]) == [5, 10, 5, 5])
        gate.reset()
        #expect(change([7, 130, 0, 255]) == [0, 0, w, h])
    }

    @Test func reportsGradualChangesAgainstTheLastChangedFrame() {
        var gate = FrameGate(threshold: 6)
        let w = 1280, h = 800
        var pixels = [UInt8](repeating: 80, count: w * h * 4)
        let p = (12 * w + 7) * 4
        #expect(gate.feed(pixels, width: w, height: h) == [0, 0, w, h])
        pixels[p] = 84
        #expect(gate.feed(pixels, width: w, height: h) == nil)
        pixels[p] = 88
        #expect(gate.feed(pixels, width: w, height: h) == [5, 10, 5, 5])
        #expect(gate.feed(pixels, width: w, height: h) == nil)
    }
}
