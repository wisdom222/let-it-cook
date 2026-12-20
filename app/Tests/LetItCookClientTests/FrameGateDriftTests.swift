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
