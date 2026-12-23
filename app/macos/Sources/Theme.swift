import AppKit
import SwiftUI

/// Colours, the pointer glyph and small controls from docs/design/overlay-v3.md section 0 (A in Coral).
/// The windows use the system font, colours and controls; Coral is only for TezDive's own things.
enum Theme {
    static let coral = pair(0xE8603C, 0xFF7A5A)
    static let text = Color(nsColor: .labelColor)
    static let text2 = Color(nsColor: .secondaryLabelColor)
    static let windowBg = Color(nsColor: .textBackgroundColor)
    /// The grouped list's box, as in System Settings.
    static let group = pair(0xF2F2F5, 0x262628)
    static let hairline = Color(nsColor: .separatorColor)

    private static func pair(_ light: UInt32, _ dark: UInt32) -> Color {
        Color(nsColor: NSColor(name: nil) { look in
            look.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? NSColor(hex: dark) : NSColor(hex: light)
        })
    }

    static func resource(_ path: String) -> URL {
        (Bundle.main.resourceURL ?? Bundle.main.bundleURL).appendingPathComponent(path)
    }

    static var appIcon: NSImage? { NSImage(contentsOf: resource("AppIcon.icns")) }

    // MARK: the menu-bar glyph

    /// The menu-bar picture for one state (docs/design/svg/v3/menubar-pair.svg and its states),
    /// 18 x 18, drawn by the system in the bar's colour. Nil for a name it doesn't know.
    static func glyph(_ name: String) -> NSImage? {
        guard let state = Glyph(rawValue: name) else { return nil }
        let image = NSImage(size: NSSize(width: 18, height: 18), flipped: true) { _ in
            state.draw()
            return true
        }
        image.isTemplate = true
        image.accessibilityDescription = "TezDive"
        return image
    }
}

/// Two pointers riding together: yours outlined behind, TezDive's in front (overlay-v3.md 0.2, 0.6).
enum Glyph: String, CaseIterable {
    case off, listening, hearing, working, both, needsYou = "needs-you", stuck

    /// TezDive's pointer on a 24 grid.
    static let pointer: [CGPoint] = [(5, 3.2), (5, 19.2), (9.3, 15.2), (12.2, 21.4), (15, 20.1), (12.2, 14.1), (18.2, 14.1)]
        .map { CGPoint(x: $0.0, y: $0.1) }

    static func path(_ move: AffineTransform) -> NSBezierPath {
        let path = NSBezierPath()
        path.move(to: pointer[0])
        for point in pointer.dropFirst() { path.line(to: point) }
        path.close()
        path.transform(using: move)
        path.lineJoinStyle = .round
        return path
    }

    private static func place(_ x: CGFloat, _ y: CGFloat, _ scale: CGFloat) -> AffineTransform {
        var t = AffineTransform(translationByX: x, byY: y)
        t.scale(scale)
        return t
    }

    private var rear: NSBezierPath { Self.path(Self.place(-1.2, -1.4, 0.62)) }
    private var front: NSBezierPath {
        let path = Self.path(Self.place(4.6, 3.6, 0.6))
        guard self == .stuck else { return path }
        var fall = AffineTransform(translationByX: 11.4, byY: 11)  // fallen over: −38° about its middle
        fall.rotate(byDegrees: -38)
        fall.translate(x: -11.4, y: -11)
        path.transform(using: fall)
        return path
    }

    private var youFilled: Bool { self == .hearing || self == .both }

    func draw() {
        NSColor.black.set()
        let rear = rear, front = front
        rear.lineWidth = 1.9 * 0.62
        if youFilled { rear.fill() }
        rear.stroke()
        if youFilled {  // a clear gap round TezDive's pointer, so the two never melt into one
            NSGraphicsContext.current?.compositingOperation = .clear
            let gap = front.copy() as! NSBezierPath
            gap.lineWidth = 0.78 + 2.4
            gap.fill()
            gap.stroke()
            NSGraphicsContext.current?.compositingOperation = .sourceOver
        }
        if self == .off {
            front.lineWidth = 1.9 * 0.62
            front.stroke()
        } else {
            front.lineWidth = 1.3 * 0.6
            front.fill()
            front.stroke()
        }
        let corner = NSRect(x: 13.1, y: 0.9, width: 4.6, height: 4.6)
        switch self {
        case .working, .both: NSBezierPath(ovalIn: corner).fill()  // TezDive is acting
        case .needsYou:  // waiting for you
            let ring = NSBezierPath(ovalIn: corner.insetBy(dx: 0.65, dy: 0.65))
            ring.lineWidth = 1.3
            ring.stroke()
        default: break
        }
    }
}

extension NSColor {
    convenience init(hex: UInt32) {
        self.init(srgbRed: CGFloat(hex >> 16 & 255) / 255, green: CGFloat(hex >> 8 & 255) / 255,
                  blue: CGFloat(hex & 255) / 255, alpha: 1)
    }
}

extension Color {
    init(hex: UInt32) { self.init(nsColor: NSColor(hex: hex)) }
}

// MARK: - small controls

/// The system's own push buttons: `main` is the accent-coloured one. 28 and up is a large button.
struct PillButton: PrimitiveButtonStyle {
    var main = false
    var height: CGFloat = 32

    func makeBody(configuration: Configuration) -> some View {
        let size: ControlSize = height >= 30 ? .large : height >= 26 ? .regular : .small
        Group {
            if main {
                Button(configuration).buttonStyle(.borderedProminent)
            } else {
                Button(configuration).buttonStyle(.bordered)
            }
        }
        .controlSize(size)
        .lineLimit(1)
    }
}

/// A line of text that opens something: the system's link button.
struct LinkButton: PrimitiveButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        Button(configuration).buttonStyle(.link).font(.system(size: 13))
    }
}

/// Done: the system's green tick.
struct Tick: View {
    var size: CGFloat = 18
    var body: some View {
        Image(systemName: "checkmark.circle.fill")
            .symbolRenderingMode(.palette)
            .foregroundStyle(.white, Color(nsColor: .systemGreen))
            .font(.system(size: size))
            .accessibilityHidden(true)
    }
}

/// A radio button drawn as the system draws one.
struct RadioDot: View {
    let on: Bool
    var body: some View {
        ZStack {
            if on {
                Circle().fill(Color.accentColor)
                Circle().fill(.white).frame(width: 6, height: 6)
            } else {
                Circle().fill(Theme.windowBg)
                Circle().strokeBorder(Color(nsColor: .tertiaryLabelColor), lineWidth: 1)
            }
        }
        .frame(width: 16, height: 16)
        .accessibilityHidden(true)
    }
}

/// A picture of an "on" switch, as System Settings shows it. Not a control.
struct SwitchPicture: View {
    let on: Bool
    var body: some View {
        Capsule().fill(on ? Color.accentColor : Color(nsColor: .quaternaryLabelColor))
            .frame(width: 32, height: 19)
            .overlay(Circle().fill(.white).shadow(color: .black.opacity(0.2), radius: 0.5, y: 0.5).padding(2).frame(width: 19)
                .frame(maxWidth: .infinity, alignment: on ? .trailing : .leading))
    }
}

/// Rows with hairlines between them inside one rounded box, as in System Settings.
struct RowGroup<Content: View>: View {
    @ViewBuilder let content: Content
    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 12, style: .continuous)
        VStack(spacing: 0) { content }
            .background(shape.fill(Theme.group))
            .clipShape(shape)
            .overlay(shape.strokeBorder(Theme.hairline.opacity(0.6), lineWidth: 0.5))
    }
}

struct Hairline: View {
    var body: some View {
        Rectangle().fill(Theme.hairline).frame(height: 0.5).padding(.horizontal, 14).accessibilityHidden(true)
    }
}

/// Something went wrong: said in words with a small sign, never in red.
struct Trouble: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Label {
            Text(text).font(.system(size: 12.5, weight: .medium)).foregroundStyle(Theme.text)
                .fixedSize(horizontal: false, vertical: true)
        } icon: {
            Image(systemName: "exclamationmark.circle.fill").foregroundStyle(Color(nsColor: .systemOrange))
                .font(.system(size: 12.5)).accessibilityHidden(true)
        }
        .labelStyle(.titleAndIcon)
    }
}

/// Read out by VoiceOver when it is running; silent otherwise.
func announce(_ text: String) {
    NSAccessibility.post(element: NSApp as Any, notification: .announcementRequested,
                         userInfo: [.announcement: text, .priority: NSAccessibilityPriorityLevel.high.rawValue])
}
