import SwiftUI

/// One choice in a radio list. Everything about the choice happens inside it.
struct ChoiceRow<Extra: View, Side: View>: View {
    let title: String
    let subtitle: String
    var badge: String? = nil  // e.g. "Experimental", after the title
    let chosen: Bool
    let small: Bool      // another row is open: 38 tall, without its second line
    let choose: () -> Void
    @ViewBuilder let side: Side
    @ViewBuilder let extra: Extra

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Button(action: choose) {
                    HStack(spacing: 12) {
                        RadioDot(on: chosen)
                        VStack(alignment: .leading, spacing: 1) {
                            HStack(spacing: 6) {
                                Text(title).font(.system(size: 13.5, weight: .semibold)).foregroundStyle(Theme.text)
                                if let badge { Badge(badge) }
                            }
                            if !small { Text(subtitle).font(.system(size: 12.5)).foregroundStyle(Theme.text2) }
                        }
                        Spacer(minLength: 0)
                    }
                    .frame(height: small ? 38 : 52)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(title)\(badge.map { ", \($0)" } ?? ""). \(subtitle)")
                .accessibilityAddTraits(chosen ? [.isSelected] : [])
                side
            }
            .padding(.horizontal, 14)
            if chosen {
                extra.padding(.leading, 42).padding(.trailing, 14)
            }
        }
    }
}

/// The field for a key, what is being done with it, and the way on when it doesn't work.
struct KeyField: View {
    @ObservedObject var entry: KeyEntry
    let open: (URL) -> Void
    /// "This is an Anthropic key.": put it where it belongs. Nil where there is only one row.
    var canReplace = false
    var move: ((Provider) -> Void)?
    @FocusState private var focused: Bool

    private var isWrong: Bool {
        switch entry.phase {
        case .failed, .belongsTo: return true
        default: return false
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            if entry.isSaved {
                line(entry.words ?? "")
                if canReplace { Button("Use another key", action: entry.replace).buttonStyle(PillButton(height: 28)) }
            } else {
                Text("\(entry.provider.company) key").font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.text2)
                HStack(spacing: 8) {
                    TextField("", text: $entry.text, prompt: Text("Paste it here").font(.system(size: 13)))
                        .textFieldStyle(.roundedBorder)
                        .controlSize(.large)
                        .font(.system(size: 12.5, design: .monospaced))
                        .focused($focused)
                        .onSubmit(entry.check)
                        .disabled(entry.phase == .checking)
                        .accessibilityLabel("\(entry.provider.company) key")
                        .accessibilityValue(isWrong ? "Not accepted" : "")
                }
                status
            }
        }
        .padding(.bottom, 14)
        .onAppear { if !entry.isSaved { focused = true } }
    }

    private func line(_ text: String) -> some View {
        Text(text).font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
    }

    private func trouble(_ text: String) -> some View { Trouble(text) }

    @ViewBuilder private var status: some View {
        switch entry.phase {
        case .saved: EmptyView()
        case .empty:
            line(entry.provider.cost)
            HStack(spacing: 8) {
                getKey
                if !entry.text.trimmed.isEmpty { Button("Check it", action: entry.check).buttonStyle(PillButton()) }
                if entry.hasOldKey { Button("Keep the old one", action: entry.keepOld).buttonStyle(PillButton()) }
            }
        case .checking:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small).accessibilityHidden(true)
                line("Checking…")
            }
            .frame(height: 20)
        case .failed(let words):
            trouble(words)
            getKey
        case .belongsTo(let other):
            trouble(entry.words ?? "")
            if let move { Button("Use it for \(other.title)") { move(other) }.buttonStyle(PillButton()) }
        case .noCredit:
            trouble(entry.words ?? "")
            HStack(spacing: 8) {
                Button("Open billing") { open(entry.provider.billingPage) }.buttonStyle(PillButton())
                retry
            }
        case .offline, .down:
            trouble(entry.words ?? "")
            retry
        }
    }

    private var retry: some View { Button("Try again", action: entry.check).buttonStyle(PillButton()) }

    private var getKey: some View {
        Button("Get a key from \(entry.provider.company)") { open(entry.provider.keyPage) }
            .buttonStyle(PillButton())
            .accessibilityHint("Opens \(entry.provider.company)’s page in your browser")
    }
}

/// The second Claude row: a Claude subscription can't sign in here (the lead's decision, and
/// Anthropic doesn't allow other apps to use Claude.ai logins), but Claude Code can be the brain
/// on that plan while TezDive gives it eyes and hands. Not a choice of AI: its button copies the
/// `claude mcp add` line for this app and shows the steps (docs/mcp-setup.md, first section).
struct ClaudeCodeRow: View {
    let services: Services
    var compact = false  // Settings: a little shorter, as its rows are
    @State private var open = false
    @State private var copied = false

    static let subtitle = "Let Claude Code drive your Mac with your Claude plan · typed, not spoken"

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Image(systemName: "terminal").font(.system(size: 11, weight: .semibold)).foregroundStyle(Theme.text2)
                    .frame(width: 16, height: 16)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 1) {
                    Text("Use TezDive from Claude Code").font(.system(size: compact ? 13 : 13.5, weight: .semibold))
                        .foregroundStyle(Theme.text)
                    Text(Self.subtitle)
                        .font(.system(size: compact ? 12 : 12.5)).foregroundStyle(Theme.text2)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
                Spacer(minLength: 0)
                Button(copied ? "Copied" : "Copy command", action: copy)
                    .buttonStyle(PillButton())
                    .accessibilityHint("Copies the line that adds TezDive to Claude Code, and shows the steps")
            }
            .padding(.horizontal, 14).padding(.vertical, 9).frame(minHeight: 52)
            if open { steps.padding(.horizontal, 14).padding(.bottom, 12).padding(.leading, 28) }
        }
    }

    private func copy() {
        services.copy(ClaudeCode.command)
        copied = true
        withAnimation(.easeOut(duration: 0.15)) { open = true }
    }

    private var steps: some View {
        VStack(alignment: .leading, spacing: 8) {
            step(1, "In Terminal, paste the copied line and press Return:")
            Text(ClaudeCode.command)
                .font(.system(size: 11, design: .monospaced)).foregroundStyle(Theme.text)
                .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                .padding(8).frame(maxWidth: .infinity, alignment: .leading)
                .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(Theme.windowBg))
            step(2, "In System Settings › Privacy & Security, turn on Accessibility, Screen Recording and Input Monitoring for that terminal app, then reopen it.")
            step(3, "Type claude and ask for something on your Mac. Sending, paying or deleting always waits for your yes; move the mouse to take over.")
            Button("Full guide") { services.open(Provider.claudeCodeGuide) }
                .buttonStyle(LinkButton())
                .accessibilityHint("Opens the steps in your browser")
        }
    }

    private func step(_ n: Int, _ text: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text("\(n).").font(.system(size: 12, weight: .semibold)).foregroundStyle(Theme.text2)
            Text(text).font(.system(size: 12)).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }
}

/// Shown once, after the first ChatGPT sign-in (OpenAI's UI guidelines: "You're using your ChatGPT plan").
struct ChatGPTWelcome: View {
    let open: (URL) -> Void
    let dismiss: () -> Void
    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 10, style: .continuous)
        VStack(alignment: .leading, spacing: 6) {
            Text("You’re using your ChatGPT plan").font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                .accessibilityAddTraits(.isHeader)
            Text("What TezDive asks the AI counts against your ChatGPT plan, not a bill from TezDive. You can see and manage that usage in ChatGPT’s settings.")
                .font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 10) {
                Button("Got it", action: dismiss).buttonStyle(PillButton(main: true, height: 28))
                Button("Manage usage") { open(ChatGPTAuth.usagePage) }.buttonStyle(LinkButton())
            }
            .padding(.top, 2)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(shape.fill(Theme.windowBg))
        .overlay(shape.strokeBorder(Theme.hairline, lineWidth: 0.5))
    }
}
