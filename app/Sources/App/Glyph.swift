import AppKit

/// The menu-bar picture: TezDive's flower. Outlined when off, solid when it listens (in the bar's own
/// colour), blue while it hears somebody and green while it works, as the one on the screen.
enum Glyph: String {
    case off, listening, hearing, working, needsYou, stuck

    private var colour: NSColor? {
        switch self {
        case .hearing: return NSColor(srgbRed: 0.18, green: 0.56, blue: 1, alpha: 1)
        case .working: return NSColor(srgbRed: 0.16, green: 0.80, blue: 0.45, alpha: 1)
        default: return nil
        }
    }

    var image: NSImage {
        let image = NSImage(size: NSSize(width: 19, height: 18), flipped: false) { rect in
            if let ctx = NSGraphicsContext.current?.cgContext { self.draw(ctx, CGPoint(x: rect.midX, y: rect.midY)) }
            return true
        }
        image.isTemplate = colour == nil
        image.accessibilityDescription = "TezDive"
        return image
    }

    private func draw(_ ctx: CGContext, _ middle: CGPoint) {
        let radius: CGFloat = 8.5
        (colour ?? .black).set()
        if self == .off {
            ctx.addPath(Flower.outline(middle, radius - 0.65))
            ctx.setLineWidth(1.3)
            ctx.strokePath()
            ctx.addPath(Flower.square(middle, radius))
            ctx.fillPath()
            return
        }
        ctx.addPath(Flower.outline(middle, radius))
        if self == .needsYou || self == .stuck {  // an exclamation mark in place of the stop
            ctx.addRect(CGRect(x: middle.x - 0.9, y: middle.y - 1, width: 1.8, height: 5.2))
            ctx.addRect(CGRect(x: middle.x - 0.9, y: middle.y - 4.2, width: 1.8, height: 1.9))
        } else {
            ctx.addPath(Flower.square(middle, radius))
        }
        ctx.fillPath(using: .evenOdd)
    }
}
