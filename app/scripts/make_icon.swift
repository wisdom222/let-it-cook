// make icon supplies CookSymbol.swift before this file.
import AppKit
import CoreGraphics
import Foundation

let outPath = CommandLine.arguments.count > 1 ? CommandLine.arguments[1] : "app/Resources/AppIcon.icns"

func color(_ hex: UInt32, alpha: CGFloat = 1.0) -> CGColor {
    CGColor(
        colorSpace: CGColorSpace(name: CGColorSpace.sRGB)!,
        components: [
            CGFloat((hex >> 16) & 0xFF) / 255.0,
            CGFloat((hex >> 8) & 0xFF) / 255.0,
            CGFloat(hex & 0xFF) / 255.0,
            alpha,
        ]
    )!
}

func drawIcon(size px: Int) -> NSBitmapImageRep {
    let s = CGFloat(px)
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: px,
        pixelsHigh: px,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!
    rep.size = NSSize(width: s, height: s)

    NSGraphicsContext.saveGraphicsState()
    let ctx = NSGraphicsContext(bitmapImageRep: rep)!.cgContext
    let cs = CGColorSpace(name: CGColorSpace.sRGB)!

    ctx.translateBy(x: 0, y: s)
    ctx.scaleBy(x: s / 1024, y: -s / 1024)
    let box = CGRect(x: 100, y: 100, width: 824, height: 824)
    let tile = CGPath(roundedRect: box, cornerWidth: 188, cornerHeight: 188, transform: nil)
    func gradient(_ colors: [UInt32], _ top: CGPoint, _ bottom: CGPoint) {
        let paint = CGGradient(colorsSpace: cs, colors: colors.map { color($0) } as CFArray, locations: nil)!
        ctx.drawLinearGradient(paint, start: top, end: bottom, options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
    }
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.016), blur: s * 0.024, color: color(0x431204, alpha: 0.32))
    ctx.addPath(tile)
    ctx.setFillColor(color(0xC8330B))
    ctx.fillPath()
    ctx.restoreGState()
    ctx.addPath(tile)
    ctx.clip()
    gradient([0xFFB255, 0xFA6129, 0xC72B13], CGPoint(x: 325, y: 90), CGPoint(x: 650, y: 915))
    ctx.setStrokeColor(color(0xFFF2CA, alpha: 0.42))
    ctx.setLineWidth(8)
    ctx.addPath(tile)
    ctx.strokePath()
    // A porcelain voice pointer with the waveform cut through to the tile.
    let pointer = CookSymbol.path(in: CGRect(x: 133, y: 133, width: 700, height: 700))
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -s * 0.026), blur: s * 0.036, color: color(0x8C1601, alpha: 0.48))
    ctx.translateBy(x: 0, y: 11)
    ctx.addPath(pointer)
    ctx.setFillColor(color(0xF8BC87))
    ctx.fillPath(using: .evenOdd)
    ctx.restoreGState()
    ctx.addPath(pointer)
    ctx.clip(using: .evenOdd)
    gradient([0xFFFFFF, 0xFFF8ED, 0xFFE8C9], CGPoint(x: 420, y: 300), CGPoint(x: 627, y: 790))
    NSGraphicsContext.restoreGraphicsState()
    return rep
}

let fm = FileManager.default
let tmpDir = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("Let it Cook-\(ProcessInfo.processInfo.processIdentifier).iconset")
try? fm.removeItem(at: tmpDir)
try fm.createDirectory(at: tmpDir, withIntermediateDirectories: true)

// iconset names: icon_<pt>x<pt>.png and the 2x variant with an "@2x" suffix.
let specs: [(String, Int)] = [16, 32, 128, 256, 512].flatMap { pt in
    [1, 2].map { scale in ("icon_\(pt)x\(pt)\(scale == 2 ? "@" + "2x" : "").png", pt * scale) }
}

for (name, px) in specs {
    let rep = drawIcon(size: px)
    let data = rep.representation(using: .png, properties: [:])!
    try data.write(to: tmpDir.appendingPathComponent(name))
}

let outURL = URL(fileURLWithPath: outPath)
try fm.createDirectory(at: outURL.deletingLastPathComponent(), withIntermediateDirectories: true)

let proc = Process()
proc.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
proc.arguments = ["-c", "icns", tmpDir.path, "-o", outURL.path]
try proc.run()
proc.waitUntilExit()
guard proc.terminationStatus == 0 else {
    fputs("iconutil failed with status \(proc.terminationStatus)\n", stderr)
    exit(1)
}

// Keep a 512px preview copy only if LET_IT_COOK_ICON_PREVIEW is set.
if let preview = ProcessInfo.processInfo.environment["LET_IT_COOK_ICON_PREVIEW"], !preview.isEmpty {
    try? fm.removeItem(atPath: preview)
    try fm.copyItem(at: tmpDir.appendingPathComponent("icon_512x512.png"), to: URL(fileURLWithPath: preview))
}

try? fm.removeItem(at: tmpDir)
print("wrote \(outURL.path)")
