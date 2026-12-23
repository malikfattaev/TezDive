import AppKit
import SwiftUI

/// "Claude, with Claude Code on this Mac": the Claude Code already signed in here is the planner
/// (`--planner claude-code:sonnet`), on the user's Claude plan. TezDive never sees a Claude login: it
/// runs the `claude` command, found here and given to the core as `TEZDIVE_CLAUDE_BIN`.
/// Not the "Use TezDive from Claude Code" row (Claude Code driving TezDive over MCP), which stays below.
enum ClaudeCLI {
    static let planner = "claude-code:sonnet"
    static let install = URL(string: "https://code.claude.com")!
    static let title = "Claude, with Claude Code on this Mac"
    static let subtitle = "Uses the Claude Code already signed in here · your Claude plan"

    /// Where installers put `claude`, before the login shell's PATH.
    static func places(home: String) -> [String] {
        ["/opt/homebrew/bin", "/usr/local/bin", home + "/.local/bin", home + "/.claude/local"]
    }

    /// The first executable `claude` in the usual places, then in the login shell's PATH.
    static func find(home: String, shellPath: String?, executable: (String) -> Bool) -> String? {
        let dirs = places(home: home) + (shellPath ?? "").split(separator: ":").map(String.init)
        for dir in dirs where dir.hasPrefix("/") {
            let path = (dir as NSString).appendingPathComponent("claude")
            if executable(path) { return path }
        }
        return nil
    }

    /// The PATH a login shell sets up (where a Terminal user would find `claude`); nil if it says nothing in 3 s.
    static func loginShellPath() -> String? {
        let shell = getpwuid(getuid()).flatMap { String(validatingUTF8: $0.pointee.pw_shell) } ?? "/bin/zsh"
        let p = Process()
        p.executableURL = URL(fileURLWithPath: FileManager.default.isExecutableFile(atPath: shell) ? shell : "/bin/zsh")
        p.arguments = ["-l", "-c", "printf '%s' \"$PATH\""]
        let out = Pipe()
        p.standardOutput = out
        p.standardError = FileHandle.nullDevice
        p.standardInput = FileHandle.nullDevice
        guard (try? p.run()) != nil else { return nil }
        DispatchQueue.global().asyncAfter(deadline: .now() + 3) { if p.isRunning { p.terminate() } }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        p.waitUntilExit()
        return String(data: data, encoding: .utf8).flatMap { $0.isEmpty ? nil : $0 }
    }

    /// The path found last time, if it is still there.
    static func saved(_ defaults: UserDefaults = .standard) -> String? {
        defaults.string(forKey: "claudeBin").flatMap { FileManager.default.isExecutableFile(atPath: $0) ? $0 : nil }
    }

    /// Looks again (off the main queue) and remembers the absolute path; `done` on the main queue.
    static func locate(_ defaults: UserDefaults = .standard, _ done: @escaping (String?) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let home = FileManager.default.homeDirectoryForCurrentUser.path
            let fm = FileManager.default
            var found = find(home: home, shellPath: nil) { fm.isExecutableFile(atPath: $0) }
            if found == nil { found = find(home: home, shellPath: loginShellPath()) { fm.isExecutableFile(atPath: $0) } }
            DispatchQueue.main.async {
                if let found { defaults.set(found, forKey: "claudeBin") } else { defaults.removeObject(forKey: "claudeBin") }
                done(found)
            }
        }
    }

    /// What the core needs to run it: the path, and its folder first in PATH (an npm install's
    /// `claude` starts with `#!/usr/bin/env node`, and node sits beside it).
    static func environment(_ path: String, _ env: [String: String]) -> [String: String] {
        var env = env
        env["TEZDIVE_CLAUDE_BIN"] = path
        let dir = (path as NSString).deletingLastPathComponent
        env["PATH"] = dir + ":" + (env["PATH"] ?? "/usr/bin:/bin")
        return env
    }
}

/// Claude Code as the windows see it. The pictures and the tests put pretend ones here.
struct ClaudeCodeService {
    var path: () -> String?
    var locate: (@escaping (String?) -> Void) -> Void
    /// `tezdive check-key claude-code` with that `claude`.
    var check: (String, @escaping (KeyCheck) -> Void) -> Void

    static let live = ClaudeCodeService(
        path: { ClaudeCLI.saved() },
        locate: { ClaudeCLI.locate(.standard, $0) },
        check: { path, done in
            Core.checkKey(provider: "claude-code", key: "", prepare: { ClaudeCLI.environment(path, $0) }) {
                done(KeyCheck(ok: $0.ok, reason: $0.reason, message: $0.message))
            }
        })

    /// Not installed, and nothing happens.
    static let none = ClaudeCodeService(path: { nil }, locate: { $0(nil) }, check: { _, _ in })
}

/// The row's state, in setup and in Settings: where `claude` is, and how the last check went.
final class ClaudeCodeChoice: ObservableObject {
    enum Check: Equatable { case idle, checking, ok, failed(String) }

    private let service: ClaudeCodeService
    @Published private(set) var path: String?
    @Published private(set) var check = Check.idle
    @Published private(set) var looking = false
    var onChange: () -> Void = {}

    init(_ service: ClaudeCodeService) {
        self.service = service
        path = service.path()
    }

    var isFound: Bool { path != nil }

    func lookAgain() {
        looking = true
        service.locate { [weak self] found in
            guard let self else { return }
            (self.path, self.looking) = (found, false)
            self.onChange()
        }
    }

    func runCheck() {
        guard let path, check != .checking else { return }
        check = .checking
        service.check(path) { [weak self] answer in
            guard let self else { return }
            self.check = answer.ok ? .ok : .failed(answer.message.isEmpty ? "Claude Code didn’t answer. Open Terminal, type claude, and sign in there." : answer.message)
            announce(answer.ok ? "Claude Code answered." : "Claude Code didn’t answer.")
        }
    }

    /// For the pictures only.
    func pretend(_ check: Check) { self.check = check }
}

private func ccNote(_ text: String) -> some View {
    Text(text).font(.system(size: 12.5)).foregroundStyle(Theme.text2).lineSpacing(2).fixedSize(horizontal: false, vertical: true)
}

/// What is under the row when it is open: where `claude` is and the Check button, or how to get it.
struct ClaudeCodeDetail: View {
    @ObservedObject var choice: ClaudeCodeChoice
    let open: (URL) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            if let path = choice.path {
                ccNote("I’ll ask the Claude Code at \(abbreviated(path)). What it does counts against your Claude plan; nothing to pay TezDive.")
                HStack(spacing: 8) {
                    Button(choice.check == .checking ? "Checking…" : "Check", action: choice.runCheck)
                        .buttonStyle(PillButton())
                        .disabled(choice.check == .checking)
                        .accessibilityHint("Asks Claude Code for one short answer")
                    switch choice.check {
                    case .checking: ProgressView().controlSize(.small).accessibilityHidden(true)
                    case .ok: Label("Claude Code answered", systemImage: "checkmark.circle.fill").font(.system(size: 12.5))
                        .foregroundStyle(Theme.text2).labelStyle(.titleAndIcon)
                    default: EmptyView()
                    }
                }
                if case .failed(let words) = choice.check { Trouble(words) }
            } else {
                Trouble("Install Claude Code first")
                ccNote("Then sign in to it once in Terminal, and come back.")
                HStack(spacing: 8) {
                    Button("Get Claude Code") { open(ClaudeCLI.install) }.buttonStyle(PillButton())
                        .accessibilityHint("Opens code.claude.com in your browser")
                    Button(choice.looking ? "Looking…" : "Look again", action: choice.lookAgain).buttonStyle(PillButton())
                        .disabled(choice.looking)
                }
            }
        }
        .padding(.bottom, 14)
    }

    private func abbreviated(_ path: String) -> String { (path as NSString).abbreviatingWithTildeInPath }
}

/// The row in setup's AI step, right after the Claude key.
struct SetupClaudeCodeRow: View {
    @ObservedObject var model: SetupModel
    @ObservedObject var choice: ClaudeCodeChoice

    var body: some View {
        let chosen = model.claudeCodeSelected
        ChoiceRow(title: ClaudeCLI.title, subtitle: ClaudeCLI.subtitle, chosen: chosen, small: !chosen,
                  choose: model.chooseClaudeCode,
                  side: {
                      if choice.check == .ok { Tick().accessibilityHidden(false).accessibilityLabel("Answered") } else if !chosen {
                          Text(choice.isFound ? "Claude plan" : "Not installed").font(.system(size: 12)).foregroundStyle(Theme.text2)
                              .accessibilityHidden(true)
                      }
                  },
                  extra: { ClaudeCodeDetail(choice: choice, open: model.services.open) })
    }
}

/// The row in Settings → AI, right after the Claude key.
struct SettingsClaudeCodeRow: View {
    @ObservedObject var model: SettingsModel
    @ObservedObject var choice: ClaudeCodeChoice

    var body: some View {
        let chosen = model.usesClaudeCode
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Button(action: model.useClaudeCode) {
                    HStack(spacing: 12) {
                        RadioDot(on: chosen)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(ClaudeCLI.title).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                            Text(choice.isFound ? ClaudeCLI.subtitle : "Install Claude Code first").font(.system(size: 12))
                                .foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .disabled(!choice.isFound)
                .accessibilityAddTraits(chosen ? [.isSelected] : [])
                if choice.isFound {
                    Button(choice.check == .checking ? "Checking…" : "Check", action: choice.runCheck)
                        .buttonStyle(PillButton(height: 28)).disabled(choice.check == .checking)
                    if chosen { Tick() }
                } else {
                    Button("Install…") { model.services.open(ClaudeCLI.install) }.buttonStyle(PillButton(height: 28))
                        .accessibilityLabel("Get Claude Code").accessibilityHint("Opens code.claude.com in your browser")
                }
            }
            .padding(.horizontal, 14).padding(.vertical, 9).frame(minHeight: 52)
            Group {
                switch choice.check {
                case .ok: ccNote("Claude Code answered. Ready to use.").padding(.bottom, 12)
                case .failed(let words): Trouble(words).padding(.bottom, 12)
                default: EmptyView()
                }
            }
            .padding(.leading, 42).padding(.trailing, 14)
        }
    }
}
