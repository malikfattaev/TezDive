import AppKit

/// TezDive's sign: six round petals and a stop in the middle. The same shape is drawn over the
/// screen by tezdive/overlay/mac/flower.py.
enum Flower {
    static let petals = 6
    static let reach: CGFloat = 0.58  // from the centre to a petal's own centre; its edge is at 1
    static let fillet: CGFloat = 0.12  // how soft the notch between two petals is
    static let stop: CGFloat = 0.50    // the side of the square
    static let stopCorner: CGFloat = 0.15

    static func outline(_ centre: CGPoint, _ radius: CGFloat) -> CGPath {
        let half = CGFloat.pi / CGFloat(petals), petal = 1 - reach
        // the small circle that touches two petals from outside, on the line between them
        let away = reach * cos(half) + sqrt(pow(petal + fillet, 2) - pow(reach * sin(half), 2))
        func at(_ angle: CGFloat, _ far: CGFloat) -> CGPoint {
            CGPoint(x: centre.x + cos(angle) * far * radius, y: centre.y + sin(angle) * far * radius)
        }
        let turn = atan2(away * sin(half), away * cos(half) - reach)  // where a petal meets it, seen from the petal
        let path = CGMutablePath()
        for i in 0..<petals {
            let angle = CGFloat.pi / 2 + CGFloat(i) * 2 * half
            path.addArc(center: at(angle, reach), radius: petal * radius, startAngle: angle - turn, endAngle: angle + turn, clockwise: false)
            path.addArc(center: at(angle + half, away), radius: fillet * radius, startAngle: angle + turn + .pi,
                        endAngle: angle + 2 * half - turn + .pi, clockwise: true)
        }
        path.closeSubpath()
        return path
    }

    static func square(_ centre: CGPoint, _ radius: CGFloat) -> CGPath {
        let side = stop * radius
        return CGPath(roundedRect: CGRect(x: centre.x - side / 2, y: centre.y - side / 2, width: side, height: side),
                      cornerWidth: stopCorner * radius, cornerHeight: stopCorner * radius, transform: nil)
    }
}
