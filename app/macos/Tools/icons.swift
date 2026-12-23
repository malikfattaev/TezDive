// Draws Resources/AppIcon.icns from docs/design/svg/v3/icon-pair-coral.svg, at every size macOS asks for.
// WebKit draws the SVG at 1024 px (NSImage would drop its shadows). WebKit's snapshots are never
// see-through, so it is drawn on black and on white and the transparency is worked out from the two.
// Run it again only when the SVG changes:
//   swift app/macos/Tools/icons.swift        (from the repo root)
import AppKit
import WebKit

let svg = "docs/design/svg/v3/icon-pair-coral.svg", out = "app/macos/Resources/AppIcon.icns"
let side = 1024

/// The page drawn on one background colour, as 8-bit RGBA pixels.
final class Drawer: NSObject, WKNavigationDelegate {
    let view = WKWebView(frame: NSRect(x: 0, y: 0, width: side, height: side))
    var backgrounds = ["#000", "#fff"]
    var pictures: [[UInt8]] = []
    var done: ([[UInt8]]) -> Void = { _ in }

    func next() {
        guard let colour = backgrounds.first else { return done(pictures) }
        backgrounds.removeFirst()
        view.navigationDelegate = self
        view.loadHTMLString("<html><body style='margin:0;background:\(colour)'>"
            + (try! String(contentsOfFile: svg, encoding: .utf8)) + "</body></html>", baseURL: nil)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        let config = WKSnapshotConfiguration()
        config.rect = NSRect(x: 0, y: 0, width: side, height: side)
        config.snapshotWidth = NSNumber(value: Double(side) / Double(NSScreen.main?.backingScaleFactor ?? 2))  // points
        webView.takeSnapshot(with: config) { image, error in
            guard let cg = image?.cgImage(forProposedRect: nil, context: nil, hints: nil) else {
                print("no picture: \(error?.localizedDescription ?? "?")")
                exit(1)
            }
            var pixels = [UInt8](repeating: 0, count: side * side * 4)
            let context = CGContext(data: &pixels, width: side, height: side, bitsPerComponent: 8, bytesPerRow: side * 4,
                                    space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
            context.draw(cg, in: CGRect(x: 0, y: 0, width: side, height: side))
            self.pictures.append(pixels)
            self.next()
        }
    }
}

/// On black a pixel shows c·a, on white c·a + 1 − a: so a = 1 − (white − black), and c·a is the black one.
func seeThrough(black: [UInt8], white: [UInt8]) -> CGImage {
    var pixels = [UInt8](repeating: 0, count: side * side * 4)
    for i in stride(from: 0, to: pixels.count, by: 4) {
        var lift = 0
        for c in 0..<3 { lift = max(lift, Int(white[i + c]) - Int(black[i + c])) }
        let alpha = 255 - min(255, max(0, lift))
        for c in 0..<3 { pixels[i + c] = min(UInt8(alpha), black[i + c]) }  // premultiplied
        pixels[i + 3] = UInt8(alpha)
    }
    let context = CGContext(data: &pixels, width: side, height: side, bitsPerComponent: 8, bytesPerRow: side * 4,
                            space: CGColorSpace(name: CGColorSpace.sRGB)!,
                            bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
    return context.makeImage()!
}

func write(_ big: CGImage) -> Never {
    let set = FileManager.default.temporaryDirectory.appendingPathComponent("TezDive-\(getpid()).iconset")
    try! FileManager.default.createDirectory(at: set, withIntermediateDirectories: true)
    for points in [16, 32, 128, 256, 512] {
        for scale in [1, 2] {
            let px = points * scale
            let context = CGContext(data: nil, width: px, height: px, bitsPerComponent: 8, bytesPerRow: 0,
                                    space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
            context.interpolationQuality = .high
            context.draw(big, in: CGRect(x: 0, y: 0, width: px, height: px))
            let rep = NSBitmapImageRep(cgImage: context.makeImage()!)
            let name = "icon_\(points)x\(points)\(scale == 2 ? "@2x" : "").png"
            try! rep.representation(using: .png, properties: [:])!.write(to: set.appendingPathComponent(name))
        }
    }
    let tool = Process()
    tool.executableURL = URL(fileURLWithPath: "/usr/bin/iconutil")
    tool.arguments = ["-c", "icns", set.path, "-o", out]
    try! tool.run()
    tool.waitUntilExit()
    try? FileManager.default.removeItem(at: set)
    exit(tool.terminationStatus)
}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let drawer = Drawer()
drawer.done = { write(seeThrough(black: $0[0], white: $0[1])) }
drawer.next()
app.run()
