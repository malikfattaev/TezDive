import AppKit

/// The menu-bar picture: TezDive's flower, in the bar's own colour. Outlined when off, solid when on.
enum Glyph: String {
    case off, on, needsYou, stuck

    var image: NSImage {
        let image = NSImage(size: NSSize(width: 19, height: 18), flipped: false) { rect in
            if let ctx = NSGraphicsContext.current?.cgContext { self.draw(ctx, CGPoint(x: rect.midX, y: rect.midY)) }
            return true
        }
        image.isTemplate = true
        image.accessibilityDescription = "TezDive"
        return image
    }

    private func draw(_ ctx: CGContext, _ middle: CGPoint) {
        let radius: CGFloat = 8.5
        NSColor.black.set()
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
