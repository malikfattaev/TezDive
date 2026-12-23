import AppKit

enum Theme {
    static var appIcon: NSImage? {
        (Bundle.main.resourceURL?.appendingPathComponent("AppIcon.icns")).flatMap(NSImage.init(contentsOf:))
    }
}

/// The menu-bar picture: TezDive's pointer. Outlined when off, solid when it listens, with a mark
/// at its side for what is going on. Drawn by the system in the bar's own colour.
enum Glyph: String {
    case off, listening, hearing, working, needsYou, stuck

    var image: NSImage {
        let image = NSImage(size: NSSize(width: 20, height: 18), flipped: true) { _ in
            self.draw()
            return true
        }
        image.isTemplate = true
        image.accessibilityDescription = "TezDive"
        return image
    }

    private func draw() {
        NSColor.black.set()
        let arrow = NSBezierPath()
        let points: [(CGFloat, CGFloat)] = [(3, 1.8), (3, 14.8), (6.5, 11.6), (8.8, 16.6), (11.1, 15.5), (8.8, 10.6), (13.4, 10.6)]
        arrow.move(to: NSPoint(x: points[0].0, y: points[0].1))
        for p in points.dropFirst() { arrow.line(to: NSPoint(x: p.0, y: p.1)) }
        arrow.close()
        arrow.lineJoinStyle = .round
        arrow.lineWidth = 1.3
        arrow.stroke()
        if self != .off { arrow.fill() }
        switch self {
        case .hearing:  // two waves of sound
            for radius in [3.2, 6.0] as [CGFloat] {
                let wave = NSBezierPath()
                wave.appendArc(withCenter: NSPoint(x: 11.6, y: 5.2), radius: radius, startAngle: -45, endAngle: 45)
                wave.lineWidth = 1.4
                wave.lineCapStyle = .round
                wave.stroke()
            }
        case .working:
            NSBezierPath(ovalIn: NSRect(x: 13.4, y: 1.6, width: 5, height: 5)).fill()
        case .needsYou, .stuck:
            let mark = "!" as NSString
            mark.draw(at: NSPoint(x: 14, y: -1.5), withAttributes: [.font: NSFont.systemFont(ofSize: 13, weight: .heavy)])
        default: break
        }
    }
}
