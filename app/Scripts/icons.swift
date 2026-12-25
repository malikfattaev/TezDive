// Draws Resources/AppIcon.icns: Vocenna's flower on a light plate. Run it again only when the drawing changes
// (from the repo root; the shape itself is the app's own):
//   cat app/Sources/App/Flower.swift app/Scripts/icons.swift > /tmp/icons.swift && swift /tmp/icons.swift
// Apple's grid for a Mac icon: a plate of 824 in the middle of 1024. The Dock draws every icon this way, so
// a plate of another size looks smaller or larger than its neighbours.

let srgb = CGColorSpace(name: CGColorSpace.sRGB)!

func colour(_ hex: Int, _ alpha: CGFloat = 1) -> CGColor {
    CGColor(srgbRed: CGFloat(hex >> 16 & 255) / 255, green: CGFloat(hex >> 8 & 255) / 255, blue: CGFloat(hex & 255) / 255, alpha: alpha)
}

func png(_ side: Int) -> Data {
    let ctx = CGContext(data: nil, width: side, height: side, bitsPerComponent: 8, bytesPerRow: 0, space: srgb,
                        bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    ctx.scaleBy(x: CGFloat(side) / 1024, y: CGFloat(side) / 1024)
    let shadows = CGFloat(side) / 1024  // (a shadow is not scaled with the rest)
    let middle = CGPoint(x: 512, y: 512), radius: CGFloat = side <= 32 ? 372 : 336

    func paint(_ path: CGPath, _ colours: [CGColor], from: CGPoint, to: CGPoint) {
        ctx.saveGState()
        ctx.addPath(path)
        ctx.clip()
        ctx.drawLinearGradient(CGGradient(colorsSpace: srgb, colors: colours as CFArray, locations: nil)!, start: from, end: to,
                               options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
        ctx.restoreGState()
    }
    func light(_ path: CGPath, _ c: CGColor, at: CGPoint, _ reach: CGFloat) {
        ctx.saveGState()
        ctx.addPath(path)
        ctx.clip()
        ctx.drawRadialGradient(CGGradient(colorsSpace: srgb, colors: [c, c.copy(alpha: 0)!] as CFArray, locations: nil)!,
                               startCenter: at, startRadius: 0, endCenter: at, endRadius: reach, options: [])
        ctx.restoreGState()
    }

    let plate = CGPath(roundedRect: CGRect(x: 100, y: 100, width: 824, height: 824), cornerWidth: 186, cornerHeight: 186, transform: nil)
    paint(plate, [colour(0xFFFFFF), colour(0xE3ECF8)], from: CGPoint(x: 512, y: 924), to: CGPoint(x: 512, y: 100))

    let flower = Flower.outline(middle, radius)
    ctx.saveGState()
    ctx.setShadow(offset: CGSize(width: 0, height: -16 * shadows), blur: 48 * shadows, color: colour(0x1B55E0, 0.5))
    ctx.addPath(flower)
    ctx.setFillColor(colour(0x2A80FF))
    ctx.fillPath()
    ctx.restoreGState()
    paint(flower, [colour(0x63D0FF), colour(0x2389FF), colour(0x3A47EE)],
          from: CGPoint(x: 512 - radius * 0.35, y: 512 + radius), to: CGPoint(x: 512 + radius * 0.35, y: 512 - radius))
    light(flower, colour(0xC9F3FF, 0.75), at: CGPoint(x: 512 - radius * 0.42, y: 512 + radius * 0.72), radius * 0.95)
    light(flower, colour(0x8E5CFF, 0.55), at: CGPoint(x: 512 + radius * 0.55, y: 512 - radius * 0.75), radius * 0.9)
    ctx.saveGState()  // a rim of light, inside the edge
    ctx.addPath(flower)
    ctx.clip()
    ctx.addPath(flower)
    ctx.setLineWidth(14)
    ctx.setStrokeColor(colour(0xFFFFFF, 0.38))
    ctx.strokePath()
    ctx.restoreGState()

    ctx.setShadow(offset: CGSize(width: 0, height: -8 * shadows), blur: 26 * shadows, color: colour(0x0A2A9A, 0.35))
    ctx.addPath(Flower.square(middle, radius))
    ctx.setFillColor(colour(0xFFFFFF))
    ctx.fillPath()
    return NSBitmapImageRep(cgImage: ctx.makeImage()!).representation(using: .png, properties: [:])!
}

let set = FileManager.default.temporaryDirectory.appendingPathComponent("Vocenna-\(getpid()).iconset")
try! FileManager.default.createDirectory(at: set, withIntermediateDirectories: true)
for points in [16, 32, 128, 256, 512] {
    try! png(points).write(to: set.appendingPathComponent("icon_\(points)x\(points).png"))
    try! png(points * 2).write(to: set.appendingPathComponent("icon_\(points)x\(points)@2x.png"))
}
let task = try! Process.run(URL(fileURLWithPath: "/usr/bin/iconutil"),
                            arguments: ["-c", "icns", set.path, "-o", "app/Resources/AppIcon.icns"])
task.waitUntilExit()
try! FileManager.default.removeItem(at: set)
