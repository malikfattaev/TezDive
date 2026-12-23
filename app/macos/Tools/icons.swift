// Draws Resources/AppIcon.icns: TezDive's pointer on black. Run it again only when the drawing changes:
//   swift app/macos/Tools/icons.swift        (from the repo root)
import AppKit

func png(_ side: Int) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: side, pixelsHigh: side, bitsPerSample: 8, samplesPerPixel: 4,
                               hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let unit = CGFloat(side) / 1024
    let plate = NSBezierPath(roundedRect: NSRect(x: 100 * unit, y: 100 * unit, width: 824 * unit, height: 824 * unit),
                             xRadius: 186 * unit, yRadius: 186 * unit)
    NSGradient(starting: NSColor(white: 0.17, alpha: 1), ending: NSColor(white: 0.03, alpha: 1))!.draw(in: plate, angle: -90)
    let grid: [(CGFloat, CGFloat)] = [(5, 3.2), (5, 19.2), (9.3, 15.2), (12.2, 21.4), (15, 20.1), (12.2, 14.1), (18.2, 14.1)]
    let scale = 24.5 * unit
    let arrow = NSBezierPath()
    for (i, p) in grid.enumerated() {
        let point = NSPoint(x: 512 * unit + (p.0 - 11.2) * scale, y: 512 * unit - (p.1 - 12.3) * scale)
        i == 0 ? arrow.move(to: point) : arrow.line(to: point)
    }
    arrow.close()
    arrow.lineJoinStyle = .round
    arrow.lineWidth = 34 * unit
    NSColor(srgbRed: 0.04, green: 0.52, blue: 1, alpha: 1).set()
    arrow.fill()
    arrow.stroke()
    return rep.representation(using: .png, properties: [:])!
}

let set = FileManager.default.temporaryDirectory.appendingPathComponent("TezDive-\(getpid()).iconset")
try! FileManager.default.createDirectory(at: set, withIntermediateDirectories: true)
for points in [16, 32, 128, 256, 512] {
    try! png(points).write(to: set.appendingPathComponent("icon_\(points)x\(points).png"))
    try! png(points * 2).write(to: set.appendingPathComponent("icon_\(points)x\(points)@2x.png"))
}
let task = try! Process.run(URL(fileURLWithPath: "/usr/bin/iconutil"),
                            arguments: ["-c", "icns", set.path, "-o", "app/macos/Resources/AppIcon.icns"])
task.waitUntilExit()
try! FileManager.default.removeItem(at: set)
