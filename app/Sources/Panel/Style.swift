import SwiftUI

/// The look of the panel: the system's own glass with round corners, thin lines between the parts, one blue.
enum Style {
    static let width: CGFloat = 240
    static let height: CGFloat = 760  // of the window: room for all there can be in the panel
    static let inset: CGFloat = 16
    static let gap: CGFloat = 8  // under the menu bar, and between the two pieces of glass
    /// Clear room around the glass for its soft shadow, which the window's edge would cut off square.
    static let room = EdgeInsets(top: gap, leading: 28, bottom: 36, trailing: 28)
    static let opening = Animation.spring(response: 0.3, dampingFraction: 0.8)
    static let closing = Animation.easeIn(duration: fade)
    static let fade = 0.14
    static let unfolding = Animation.spring(response: 0.3, dampingFraction: 0.9)  // the settings, in the open panel
    static let blue = Color(red: 0, green: 0.48, blue: 1)
    static let green = Color(red: 0.37, green: 1, blue: 0.53)
    static let line = Color.white.opacity(0.13)
}

extension View {
    @ViewBuilder func glass(radius: CGFloat) -> some View {
        let shape = RoundedRectangle(cornerRadius: radius, style: .continuous)
        if #available(macOS 26.0, *) {
            // Tinted: by itself a small piece of glass turns white over a white page, and its white words vanish.
            glassEffect(.regular.tint(.black.opacity(0.3)), in: shape)
        } else {
            background(shape.fill(.regularMaterial).shadow(color: .black.opacity(0.3), radius: 12, y: 6))
                .overlay(shape.strokeBorder(.white.opacity(0.18), lineWidth: 0.5))
        }
    }
}

struct Line: View {
    var body: some View { Style.line.frame(height: 1) }
}

/// A permission as a ring: green all round when it is there, grey with a button to allow it when not.
struct Ring: View {
    let permission: Permission
    let isGranted: Bool
    let allow: () -> Void

    var body: some View {
        VStack(spacing: 10) {
            ZStack {
                Circle().stroke(.white.opacity(0.22), lineWidth: 5)
                Circle().trim(from: 0, to: isGranted ? 1 : 0)
                    .stroke(Style.green, style: StrokeStyle(lineWidth: 5, lineCap: .round))
                    .rotationEffect(.degrees(-90))
                VStack(spacing: 3) {
                    Image(systemName: permission.symbol).font(.system(size: 14)).frame(height: 16)
                    Text(permission.title).font(.system(size: 8, weight: .medium))
                }
            }
            .padding(2.5)
            .frame(width: 60, height: 60)
            .animation(.easeOut(duration: 0.45), value: isGranted)
            .help(permission.why)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("\(permission.title). \(permission.why)")
            .accessibilityValue(isGranted ? "Разрешено" : "Не разрешено")
            if !isGranted {
                Button("Разрешить", action: allow).buttonStyle(SmallButton())
                    .accessibilityLabel("Разрешить: \(permission.why)")
            }
        }
        .frame(width: 66)
    }
}

/// What the rows under it are about: small and quiet, so that the rows are what is read.
struct Caption: View {
    let text: String

    var body: some View {
        Text(text).font(.system(size: 11, weight: .medium)).foregroundStyle(.white.opacity(0.45))
            .frame(maxWidth: .infinity, alignment: .leading).frame(height: 22)
            .accessibilityAddTraits(.isHeader)
    }
}

/// A name on the left, a switch on the right.
struct SwitchRow: View {
    let title: String
    @Binding var isOn: Bool

    var body: some View {
        HStack {
            Text(title)
            Spacer()
            Toggle(title, isOn: $isOn).labelsHidden().toggleStyle(.switch).controlSize(.regular).tint(Style.blue)
        }
        .frame(height: 32)
    }
}

/// A name on the left, a sum of money on the right.
struct AmountRow: View {
    let title: String
    let dollars: Double

    var body: some View {
        HStack {
            Text(title)
            Spacer()
            Text(String(format: "$%.2f", dollars)).monospacedDigit().foregroundStyle(.white.opacity(0.7))
        }
        .frame(height: 26)
        .accessibilityElement(children: .combine)
    }
}

/// The wide blue button.
struct WideButton: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 13, weight: .medium)).foregroundStyle(.white)
            .frame(maxWidth: .infinity).frame(height: 24)
            .background(Capsule().fill(Style.blue))
            .brightness(configuration.isPressed ? -0.12 : 0)
            .opacity(isEnabled ? 1 : 0.5)
            .contentShape(Capsule())
    }
}

/// The same blue, small enough to sit under a ring.
struct SmallButton: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(.system(size: 10.5, weight: .medium)).foregroundStyle(.white).lineLimit(1).fixedSize()
            .frame(width: 66, height: 20)
            .background(Capsule().fill(Style.blue))
            .brightness(configuration.isPressed ? -0.12 : 0)
            .contentShape(Capsule())
    }
}

/// Words at the bottom that are buttons.
struct WordButton: ButtonStyle {
    func makeBody(configuration: Configuration) -> some View {
        configuration.label.opacity(configuration.isPressed ? 0.5 : 1).contentShape(Rectangle())
    }
}
