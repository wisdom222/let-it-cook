import CoreGraphics

/// The top-left corner is the hotspot. The three bars mark voice input.
public enum CookSymbol {
    public static func path(in rect: CGRect, wave: Bool = true) -> CGPath {
        let s = min(rect.width, rect.height) / 28
        var transform = CGAffineTransform(translationX: rect.minX, y: rect.minY).scaledBy(x: s, y: s)
        let path = CGMutablePath()
        path.move(to: CGPoint(x: 3, y: 3))
        path.addQuadCurve(to: CGPoint(x: 5.7, y: 2.9), control: CGPoint(x: 3.8, y: 2.3))
        path.addLine(to: CGPoint(x: 20.2, y: 7.1))
        path.addCurve(to: CGPoint(x: 25.5, y: 15.9), control1: CGPoint(x: 24.8, y: 8.5), control2: CGPoint(x: 25.5, y: 10.9))
        path.addCurve(to: CGPoint(x: 15.9, y: 25.5), control1: CGPoint(x: 25.5, y: 23), control2: CGPoint(x: 23, y: 25.5))
        path.addCurve(to: CGPoint(x: 7.1, y: 20.2), control1: CGPoint(x: 10.9, y: 25.5), control2: CGPoint(x: 8.5, y: 24.8))
        path.addLine(to: CGPoint(x: 2.9, y: 5.7))
        path.addQuadCurve(to: CGPoint(x: 3, y: 3), control: CGPoint(x: 2.3, y: 3.8))
        path.closeSubpath()
        if wave {
            for (index, h) in [CGFloat(6.5), 12.5, 8.5].enumerated() {
                let box = CGRect(x: 10.25 + 4.4 * CGFloat(index), y: 15.8 - h / 2, width: 2.7, height: h)
                path.addRoundedRect(in: box, cornerWidth: 1.35, cornerHeight: 1.35)
            }
        }
        return path.copy(using: &transform)!
    }
}
