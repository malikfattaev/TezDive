import AVFoundation
import AppKit

/// Who a key belongs to, and everything the windows say about them.
enum Provider: String, CaseIterable, Identifiable {
    case anthropic, openai, openrouter, soniox
    var id: String { rawValue }

    var keyName: String {
        switch self {
        case .anthropic: return "ANTHROPIC_API_KEY"
        case .openai: return "OPENAI_API_KEY"
        case .openrouter: return "OPENROUTER_API_KEY"
        case .soniox: return "SONIOX_API_KEY"
        }
    }

    /// The company, as in "Anthropic says this key isn't valid."
    var company: String {
        switch self {
        case .anthropic: return "Anthropic"
        case .openai: return "OpenAI"
        case .openrouter: return "OpenRouter"
        case .soniox: return "Soniox"
        }
    }

    /// The name of the row.
    var title: String { self == .anthropic ? "Claude" : company }

    var subtitle: String {
        switch self {
        case .anthropic: return "With an Anthropic key. The one I know best"
        case .openai: return "With an OpenAI key. Newer here, and less tried"
        case .openrouter: return "One key for most models. Newer here, and less tried"
        case .soniox: return "More accurate, better with names. Needs a key"
        }
    }

    var cost: String {
        switch self {
        case .anthropic: return "You pay Anthropic for what I use. A Claude subscription doesn’t cover it."
        case .openai: return "You pay OpenAI for what I use. A ChatGPT subscription doesn’t cover it."
        case .openrouter: return "You pay OpenRouter for what I use, from credit you add there."
        case .soniox: return "You pay Soniox for the time I listen."
        }
    }

    var keyPage: URL {
        switch self {
        case .anthropic: return URL(string: "https://platform.claude.com/settings/keys")!
        case .openai: return URL(string: "https://platform.openai.com/api-keys")!
        case .openrouter: return URL(string: "https://openrouter.ai/settings/keys")!
        case .soniox: return URL(string: "https://console.soniox.com")!
        }
    }

    var billingPage: URL {
        switch self {
        case .anthropic: return URL(string: "https://platform.claude.com/settings/billing")!
        case .openai: return URL(string: "https://platform.openai.com/settings/organization/billing/overview")!
        case .openrouter: return URL(string: "https://openrouter.ai/settings/credits")!
        case .soniox: return URL(string: "https://console.soniox.com")!
        }
    }

    /// The planner (and the quicker model beside it) this key is for.
    var models: (planner: String, talker: String) {
        switch self {
        case .openai: return ("openai:gpt-6.1-terra", "openai:gpt-6.1-terra")
        case .openrouter: return ("openrouter:anthropic/claude-sonnet-5.5", "openrouter:anthropic/claude-haiku-5.5")
        default: return ("anthropic:claude-sonnet-5-5", "anthropic:claude-haiku-5-5")
        }
    }

    static let ais: [Provider] = [.anthropic, .openai, .openrouter]

    /// For Claude subscribers: TezDive's MCP server inside Claude Code (docs/mcp-setup.md). Anthropic
    /// does not allow other apps to sign in with a Claude.ai account, so TezDive doesn't offer it.
    static let claudeCodeGuide = URL(string: "https://github.com/Piyusinha/open-skydive-alternative/blob/master/docs/mcp-setup.md#use-your-claude-plan-let-claude-code-drive")!

    /// Whose key this looks like, when its first letters say so.
    static func owner(of key: String) -> Provider? {
        if key.hasPrefix("sk-ant-") { return .anthropic }
        if key.hasPrefix("sk-or-") { return .openrouter }
        return key.hasPrefix("sk-") ? .openai : nil
    }
}

struct KeyCheck {
    var ok: Bool
    var reason = ""   // wrong-key | no-credit | offline | other (ChatGPT also: not-eligible | limit)
    var message = ""
    var model = ""    // ChatGPT: the plan's model TezDive will use
}

/// How a ChatGPT sign-in is going, in setup and in Settings.
enum ChatGPTPhase: Equatable { case off, waiting, checking, signedIn, failed(String) }

/// "Continue with ChatGPT" as the windows see it (ChatGPTSignIn.swift does the work).
struct ChatGPTService {
    var isSignedIn: () -> Bool
    var email: () -> String?
    var signIn: (_ done: @escaping (String?) -> Void) -> Void
    var cancel: () -> Void
    var signOut: (@escaping (String?) -> Void) -> Void
    /// Is the plan usable, and with which model: `tezdive check-key chatgpt` with a fresh token.
    var check: (@escaping (KeyCheck) -> Void) -> Void

    static let live = ChatGPTService(
        isSignedIn: { ChatGPTAccount.shared.isSignedIn },
        email: { ChatGPTAccount.shared.email },
        signIn: { done in ChatGPTAccount.shared.signIn(open: { NSWorkspace.shared.open($0) }, done: done) },
        cancel: { ChatGPTAccount.shared.cancel() },
        signOut: { ChatGPTAccount.shared.signOut(done: $0) },
        check: { done in
            ChatGPTAccount.shared.freshToken(minimumLife: 120) { token, problem in
                guard let token else { return done(KeyCheck(ok: false, reason: "wrong-key", message: problem ?? ChatGPTAuth.signInAgain)) }
                Core.checkKey(provider: "chatgpt", key: token) {
                    done(KeyCheck(ok: $0.ok, reason: $0.reason, message: $0.message, model: $0.model))
                }
            }
        })

    /// Signed out, and nothing happens: for the pictures and the tests.
    static let off = ChatGPTService(isSignedIn: { false }, email: { nil }, signIn: { _ in }, cancel: {}, signOut: { $0(nil) },
                                    check: { _ in })
}

/// Everything the setup and settings windows touch outside themselves. The pictures and the
/// tests put pretend ones here, so they never reach the Keychain, macOS or the network.
/// Claude Code, on the user's Claude plan, as the brain: TezDive's MCP server gives it eyes and hands
/// (screen, act, confirm...) and needs no key. See docs/mcp-setup.md, first section.
enum ClaudeCode {
    /// The exact `claude mcp add` line for this app: its own Python in a release build, the
    /// project's .venv in a development build.
    static var command: String { command(python: Core.bundledPython, projectDir: Core.projectDir) }

    static func command(python: String?, projectDir: String) -> String {
        let server: [String]
        if let python {
            server = [python, "-m", "tezdive.interface.cli", "mcp", "--overlay"]
        } else {
            let dir = projectDir.isEmpty ? "/path/to/tezdive" : projectDir
            server = [(dir as NSString).appendingPathComponent(".venv/bin/tezdive"), "mcp", "--overlay"]
        }
        return (["claude", "mcp", "add", "--scope", "user", "tezdive", "--"] + server).map(quoted).joined(separator: " ")
    }

    /// As a shell word: as it is when it is plain, else in single quotes.
    static func quoted(_ word: String) -> String {
        let plain = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_./=:@+,")
        if !word.isEmpty, word.unicodeScalars.allSatisfy(plain.contains) { return word }
        return "'" + word.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }
}

struct Services {
    var key: (Provider) -> String?
    var saveKey: (Provider, String) -> Bool
    var deleteKey: (Provider) -> Void
    var checkKey: (Provider, String, @escaping (KeyCheck) -> Void) -> Void
    var granted: (Permission) -> Bool
    var refused: (Permission) -> Bool
    var ask: (Permission) -> Void
    var openPermissionPage: (Permission) -> Void
    var open: (URL) -> Void
    var microphone: () -> String
    var appleSpeech: Bool
    var defaults: UserDefaults
    var chatGPT = ChatGPTService.off
    var plugins = PluginServices.none
    var claudeCode = ClaudeCodeService.none
    var copy: (String) -> Void = { text in
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(text, forType: .string)
    }

    static let live = Services(
        key: { Keychain.get($0.keyName) },
        saveKey: { Keychain.set($0.keyName, $1) },
        deleteKey: { Keychain.delete($0.keyName) },
        checkKey: { provider, key, done in
            Core.checkKey(provider: provider.rawValue, key: key) { done(KeyCheck(ok: $0.ok, reason: $0.reason, message: $0.message)) }
        },
        granted: { $0.isGranted },
        refused: { $0.wasRefused },
        ask: { $0.request() },
        openPermissionPage: { $0.openSettings() },
        open: { NSWorkspace.shared.open($0) },
        microphone: { AVCaptureDevice.default(for: .audio)?.localizedName ?? "No microphone found" },
        appleSpeech: ProcessInfo.processInfo.isOperatingSystemAtLeast(.init(majorVersion: 26, minorVersion: 0, patchVersion: 0)),
        defaults: .standard, chatGPT: .live, plugins: .live, claudeCode: .live)

    static let soundInputPage = URL(string: "x-apple.systempreferences:com.apple.Sound-Settings.extension?input")!
}

/// One key being typed, checked and saved. Used by the rows in setup and in Settings.
final class KeyEntry: ObservableObject {
    enum Phase: Equatable {
        case empty, checking, saved
        case failed(String)          // the sentence under the field
        case noCredit, offline, down(String)
        case belongsTo(Provider)     // a key, but somebody else's
    }

    let provider: Provider
    private let services: Services
    @Published var text = "" { didSet { if text != oldValue { edited() } } }
    @Published private(set) var phase = Phase.empty
    private var justChecked = false  // false: the key was here before, nobody has asked about it yet
    var onSaved: (() -> Void)?
    private var attempt = 0

    init(_ provider: Provider, _ services: Services) {
        self.provider = provider
        self.services = services
        if let key = services.key(provider), !key.isEmpty { phase = .saved }
    }

    var isSaved: Bool { phase == .saved }
    var ending: String { String((services.key(provider) ?? "").suffix(4)) }

    private func edited() {
        attempt += 1  // an answer about the old text no longer counts
        phase = .empty
        let now = attempt
        guard text.trimmed.count >= 20 else { return }
        // a pasted key is checked by itself, half a second after the last change
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in
            if self?.attempt == now { self?.check() }
        }
    }

    func check() {
        let key = text.trimmed
        guard !key.isEmpty, phase != .checking else { return }
        if provider != .soniox, let owner = Provider.owner(of: key), owner != provider {
            return settle(.belongsTo(owner))
        }
        attempt += 1
        let now = attempt
        phase = .checking
        services.checkKey(provider, key) { [weak self] in self?.answered($0, key, now) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 16) { [weak self] in  // never wait for ever
            self?.answered(KeyCheck(ok: false, reason: "other"), key, now)
        }
    }

    private func answered(_ answer: KeyCheck, _ key: String, _ which: Int) {
        guard which == attempt, phase == .checking else { return }
        if answer.ok {
            guard services.saveKey(provider, key) else {
                return settle(.down("The key works, but macOS wouldn’t let me save it. Unlock this Mac’s keychain and try again."))
            }
            text = ""
            justChecked = true
            settle(.saved)
            onSaved?()
            return
        }
        switch answer.reason {
        case "wrong-key":
            settle(.failed(provider == .soniox
                ? "Soniox didn’t accept that key. Try copying it again" + (services.appleSpeech ? ", or use On this Mac for now." : ".")
                : "\(provider.company) says this key isn’t valid. Copy it again, all of it?"))
        case "no-credit": settle(.noCredit)
        case "offline": settle(.offline)
        default: settle(.down("\(provider.company) isn’t answering. It may be them, not you."))
        }
    }

    private func settle(_ new: Phase) {
        phase = new
        if let words { announce(words) }
    }

    var hasOldKey: Bool { !(services.key(provider) ?? "").isEmpty }

    func keepOld() {
        guard hasOldKey else { return }
        replace()
        phase = .saved
    }

    /// What the row says now, if anything.
    var words: String? {
        switch phase {
        case .empty: return nil
        case .checking: return "Checking…"
        case .saved: return justChecked ? "\(provider.title) answered. The key is saved on this Mac." : "I found a key on this Mac."
        case .failed(let s), .down(let s): return s
        case .noCredit: return "The key works, but the account has no credit left."
        case .offline: return "No internet right now."
        case .belongsTo(let other): return "This is an \(other.company) key."
        }
    }

    func remove() {
        services.deleteKey(provider)
        replace()
    }

    /// Ask for a new key; the old one stays until the new one works.
    func replace() {
        attempt += 1
        text = ""
        justChecked = false
        phase = .empty
    }

    /// For the pictures only.
    func pretend(_ phase: Phase, text: String = "") {
        self.text = text
        attempt += 1
        self.phase = phase
        justChecked = true
    }
}

extension String {
    var trimmed: String { trimmingCharacters(in: .whitespacesAndNewlines) }
}

/// Which AI and which ears are in use, as the core reads them (`planner`, `talker`, `speech`).
struct Choices {
    let defaults: UserDefaults

    var ai: Provider {
        let planner = defaults.string(forKey: "planner") ?? ""
        return Provider.ais.first { planner.hasPrefix($0.rawValue + ":") } ?? .anthropic
    }

    /// The planner is the user's ChatGPT plan ("chatgpt:<model>").
    var usesChatGPT: Bool { (defaults.string(forKey: "planner") ?? "").hasPrefix("chatgpt:") }

    /// The plan's model found by the last check, or TezDive's usual one.
    var chatGPTModel: String {
        get { defaults.string(forKey: "chatgptModel") ?? "gpt-6.1-terra" }
        nonmutating set { defaults.set(newValue, forKey: "chatgptModel") }
    }

    /// The planner is the Claude Code signed in on this Mac ("claude-code:<model>").
    var usesClaudeCode: Bool { (defaults.string(forKey: "planner") ?? "").hasPrefix("claude-code:") }

    func useClaudeCode() {
        guard !usesClaudeCode else { return }
        defaults.set(ClaudeCLI.planner, forKey: "planner")
        defaults.set(ClaudeCLI.planner, forKey: "talker")
    }

    /// The planner is a provider plugin ("plugin:<id>" or "plugin:<id>:<model>"): its id.
    var pluginID: String? {
        let planner = defaults.string(forKey: "planner") ?? ""
        guard planner.hasPrefix("plugin:") else { return nil }
        let id = planner.dropFirst("plugin:".count).split(separator: ":", maxSplits: 1).first.map(String.init) ?? ""
        return id.isEmpty ? nil : id
    }

    /// The plugin as planner and talker, with its manifest's model (a model set by hand is kept).
    func usePlugin(_ id: String) {
        guard pluginID != id else { return }
        defaults.set("plugin:\(id)", forKey: "planner")
        defaults.set("plugin:\(id)", forKey: "talker")
    }

    func useChatGPT() {
        defaults.set("chatgpt:\(chatGPTModel)", forKey: "planner")
        defaults.set("chatgpt:\(chatGPTModel)", forKey: "talker")
    }

    func use(_ ai: Provider) {
        guard ai != self.ai || usesChatGPT || usesClaudeCode || pluginID != nil || defaults.string(forKey: "planner") == nil else { return }  // keeps a model set by hand
        defaults.set(ai.models.planner, forKey: "planner")
        defaults.set(ai.models.talker, forKey: "talker")
    }

    /// "apple" | "soniox" | "whisper"; nil until chosen
    var speech: String? {
        get { defaults.string(forKey: "speech") }
        nonmutating set { defaults.set(newValue, forKey: "speech") }
    }
}
