import AppKit
import Combine
import ServiceManagement
import SwiftUI

enum SettingsPane: String, CaseIterable, Identifiable {
    case general = "General", ai = "AI", hearing = "Hearing", memory = "Memory", permissions = "Permissions"
    var id: String { rawValue }

    var symbol: String {
        switch self {
        case .general: return "gearshape"
        case .ai: return "sparkles"
        case .hearing: return "waveform"
        case .memory: return "brain"
        case .permissions: return "hand.raised"
        }
    }
}

/// Settings: every change counts at once. `onCoreChange` restarts the core quietly.
final class SettingsModel: ObservableObject {
    let services: Services
    let memory: MemoryStore
    private let choices: Choices
    @Published private(set) var entries: [Provider: KeyEntry] = [:]
    @Published var pane = SettingsPane.general
    @Published private(set) var ai: Provider
    @Published private(set) var speech: String
    @Published var adding: Provider?         // whose key field is open
    @Published private(set) var shortcut: Shortcut
    @Published var recording = false
    @Published private(set) var shortcutProblem: String?
    @Published private(set) var granted: Set<Permission> = []
    @Published private(set) var loginProblem: String?
    @Published private(set) var usesChatGPT = false
    @Published private(set) var chatGPT = ChatGPTPhase.off
    @Published private(set) var chatGPTWelcome = false
    @Published private(set) var chatGPTNote: String?  // after signing out, if OpenAI didn't confirm
    /// Provider plugins: the usable ones as choices, the others with why; the one in use.
    @Published private(set) var plugins: [PluginChoice] = []
    @Published private(set) var invalidPlugins: [PluginInfo] = []
    @Published private(set) var usesPlugin: String?
    @Published var addingPlugin: String?     // whose key field is open
    @Published private(set) var reloadingPlugins = false
    @Published private(set) var usesClaudeCode = false
    let claudeCode: ClaudeCodeChoice

    var onCoreChange: () -> Void = {}
    var onEditWords: () -> Void = {}
    var onMenuChange: () -> Void = {}
    var setShortcut: (Shortcut) -> Bool = { _ in true }

    init(_ services: Services, memory: MemoryStore = MemoryStore()) {
        self.services = services
        self.memory = memory
        choices = Choices(defaults: services.defaults)
        ai = choices.ai
        speech = "apple"
        shortcut = .standard
        claudeCode = ClaudeCodeChoice(services.claudeCode)
        refresh()
        reloadPlugins()
        claudeCode.onChange = { [weak self] in self?.objectWillChange.send() }
    }

    /// Read everything again: setup or the menu may have changed it.
    func refresh() {
        entries = Dictionary(uniqueKeysWithValues: Provider.allCases.map { p in
            let entry = KeyEntry(p, services)
            entry.onSaved = { [weak self] in self?.use(p) }
            return (p, entry)
        })
        ai = choices.ai
        usesChatGPT = choices.usesChatGPT
        usesPlugin = choices.pluginID
        usesClaudeCode = choices.usesClaudeCode
        showPlugins()
        claudeCode.lookAgain()  // it may have been installed or moved meanwhile
        if chatGPT != .waiting, chatGPT != .checking { chatGPT = services.chatGPT.isSignedIn() ? .signedIn : .off }
        speech = choices.speech ?? (services.appleSpeech ? "apple" : "soniox")  // On this Mac first, as the core
        shortcut = Shortcut.saved(in: services.defaults)
        look()
        memory.reload()
    }

    func look() {
        let now = Set(Permission.allCases.filter(services.granted))
        if now != granted { granted = now }
    }

    /// Choose whose AI (or ears) to use; without a key its field opens first.
    func use(_ p: Provider) {
        guard entries[p]!.isSaved else { adding = p; return }
        adding = nil
        if p == .soniox {
            speech = "soniox"
            choices.speech = speech
        } else {
            ai = p
            choices.use(p)
            (usesChatGPT, usesClaudeCode, usesPlugin) = (false, false, nil)
        }
        onCoreChange()
    }

    // ChatGPT: signed in, it is chosen like a key; signed out, choosing it starts the sign-in

    var chatGPTEmail: String? { services.chatGPT.email() }

    func useChatGPT() {
        guard chatGPT == .signedIn else { return signInToChatGPT() }
        guard !usesChatGPT else { return }
        adding = nil
        choices.useChatGPT()
        (usesChatGPT, usesClaudeCode, usesPlugin) = (true, false, nil)
        onCoreChange()
    }

    func signInToChatGPT() {
        (chatGPT, chatGPTNote, adding) = (.waiting, nil, nil)
        services.chatGPT.signIn { [weak self] problem in
            guard let self, self.chatGPT == .waiting else { return }
            if let problem { self.chatGPT = .failed(problem); return announce(problem) }
            self.chatGPT = .checking
            self.services.chatGPT.check { [weak self] answer in
                guard let self, self.chatGPT == .checking else { return }
                guard answer.ok else {
                    let words = answer.message.isEmpty ? "ChatGPT couldn’t be checked. Try again." : answer.message
                    self.chatGPT = .failed(words)
                    return announce(words)
                }
                if !answer.model.isEmpty { self.choices.chatGPTModel = answer.model }
                self.chatGPT = .signedIn
                self.chatGPTWelcome = !self.services.defaults.bool(forKey: "chatgptWelcomed")
                self.useChatGPT()
            }
        }
    }

    func cancelChatGPT() {
        services.chatGPT.cancel()
        chatGPT = services.chatGPT.isSignedIn() ? .signedIn : .off
    }

    func signOutOfChatGPT() {
        services.chatGPT.signOut { [weak self] note in self?.chatGPTNote = note }
        chatGPT = .off
        chatGPTWelcome = false
        guard usesChatGPT else { return }
        // a saved key takes over; without one the core stops until another AI is chosen
        if let p = Provider.ais.first(where: { entries[$0]?.isSaved ?? false }) { return use(p) }
        onCoreChange()
    }

    // Provider plugins: chosen like a key; without a key its field opens, signed out its sign-in starts

    private func showPlugins() {
        plugins = PluginChoice.choices(services.plugins, keeping: plugins)
        invalidPlugins = services.plugins.catalog().invalid
        for p in plugins {
            p.onChange = { [weak self] in self?.objectWillChange.send() }
            p.onReady = { [weak self] in self?.usePlugin(p.id) }
        }
    }

    func reloadPlugins() {
        reloadingPlugins = true
        services.plugins.reload { [weak self] _ in
            self?.showPlugins()
            self?.reloadingPlugins = false
        }
    }

    func addProvider() { services.plugins.addProvider() }

    func usePlugin(_ id: String) {
        guard let p = plugins.first(where: { $0.id == id }) else { return }
        guard p.isReady else {
            if p.info.auth.kind == "oauth" { if p.signIn != .waiting { p.startSignIn() } } else { addingPlugin = id }
            return
        }
        (adding, addingPlugin) = (nil, nil)
        guard usesPlugin != id else { return }
        choices.usePlugin(id)
        (usesChatGPT, usesClaudeCode, usesPlugin) = (false, false, id)
        onCoreChange()
    }

    func removePluginKey(_ id: String) {
        plugins.first { $0.id == id }?.key?.remove()
        objectWillChange.send()
        if usesPlugin == id { onCoreChange() }
    }

    func signOutOfPlugin(_ id: String) {
        plugins.first { $0.id == id }?.signOut()
        if usesPlugin == id { onCoreChange() }
    }

    /// The Claude Code signed in on this Mac; only once its `claude` is found.
    func useClaudeCode() {
        guard claudeCode.isFound else { return }
        (adding, addingPlugin) = (nil, nil)
        guard !usesClaudeCode else { return }
        choices.useClaudeCode()
        (usesChatGPT, usesClaudeCode, usesPlugin) = (false, true, nil)
        onCoreChange()
    }

    /// For the pictures only.
    func pretend(plugin id: String) { (usesChatGPT, usesClaudeCode, usesPlugin) = (false, false, id) }
    func pretendClaudeCode() { (usesChatGPT, usesClaudeCode, usesPlugin) = (false, true, nil) }

    func dismissChatGPTWelcome() {
        chatGPTWelcome = false
        services.defaults.set(true, forKey: "chatgptWelcomed")
    }

    /// For the pictures only.
    func pretend(chatGPT phase: ChatGPTPhase, chosen: Bool, welcome: Bool = false) {
        (chatGPT, usesChatGPT, chatGPTWelcome) = (phase, chosen, welcome)
    }

    func useApple() {
        guard speech != "apple" else { return }
        (speech, adding) = ("apple", nil)
        choices.speech = speech
        onCoreChange()
    }

    func remove(_ p: Provider) {
        entries[p]!.remove()
        objectWillChange.send()
        if p == .soniox, speech == "soniox", services.appleSpeech { useApple() } else if p == ai || p == .soniox { onCoreChange() }
    }

    // the keys the core reads at its start

    var pace: String {
        get { services.defaults.string(forKey: "speed") ?? "balanced" }
        set { change("speed", newValue) }
    }

    var screenNames: Bool {
        get { services.defaults.bool(forKey: "screenHints") }
        set { change("screenHints", newValue) }
    }

    private func change(_ key: String, _ value: Any) {
        objectWillChange.send()
        services.defaults.set(value, forKey: key)
        onMenuChange()
        onCoreChange()
    }

    var opensAtLogin: Bool {
        get { SMAppService.mainApp.status == .enabled }
        set {
            objectWillChange.send()
            loginProblem = nil
            do { if newValue { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() } } catch {
                loginProblem = "macOS didn’t allow that. Add TezDive under Login Items in System Settings."
            }
            if newValue, SMAppService.mainApp.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
        }
    }

    func record(_ new: Shortcut) {
        if let why = new.refusal { shortcutProblem = why; return }
        guard setShortcut(new) else { shortcutProblem = "Another app already uses \(new.label)."; return }
        new.save(in: services.defaults)
        (shortcut, recording, shortcutProblem) = (new, false, nil)
        onMenuChange()
    }

    func toggleRecording() {
        recording.toggle()
        shortcutProblem = nil
    }

    func pretend(recordingProblem: String) { (recording, shortcutProblem) = (true, recordingProblem) }
}

struct SettingsView: View {
    static let size = CGSize(width: 640, height: 460)
    @ObservedObject var model: SettingsModel
    var size = SettingsView.size  // the pictures draw a taller one to show every row
    private let timer = Timer.publish(every: 1, on: .main, in: .common).autoconnect()

    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 2) {
                ForEach(SettingsPane.allCases) { pane in
                    let on = model.pane == pane
                    Button { model.pane = pane } label: {
                        Label {
                            Text(pane.rawValue).font(.system(size: 13))
                        } icon: {
                            Image(systemName: pane.symbol).font(.system(size: 13)).frame(width: 18)
                                .foregroundStyle(on ? Color.accentColor : Theme.text2)
                        }
                        .foregroundStyle(Theme.text)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 8).frame(height: 30)
                        .background(RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(on ? Color(nsColor: .quaternaryLabelColor) : .clear))
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(on ? [.isSelected] : [])
                }
                Spacer()
            }
            .padding(.horizontal, 10).padding(.top, 48)
            .frame(width: 180).frame(maxHeight: .infinity)
            .background(Sidebar())

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    Text(model.pane.rawValue).font(.system(size: 20, weight: .bold)).tracking(-0.2).foregroundStyle(Theme.text)
                        .accessibilityAddTraits(.isHeader)
                    switch model.pane {
                    case .general: GeneralPane(model: model)
                    case .ai: AIPane(model: model)
                    case .hearing: HearingPane(model: model)
                    case .memory: MemoryPane(store: model.memory)
                    case .permissions: PermissionsPane(model: model)
                    }
                }
                .padding(.horizontal, 24).padding(.top, 20).padding(.bottom, 24)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .background(Theme.windowBg)
        }
        .frame(width: size.width, height: size.height)
        .ignoresSafeArea()
        .onReceive(timer) { _ in model.look() }
    }
}

/// The system's sidebar material, as in System Settings.
private struct Sidebar: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let view = NSVisualEffectView()
        view.material = .sidebar
        view.blendingMode = .behindWindow
        view.state = .followsWindowActiveState
        return view
    }
    func updateNSView(_ view: NSVisualEffectView, context: Context) {}
}

// MARK: - panes

private struct SettingRow<Side: View>: View {
    let title: String
    var subtitle: String?
    @ViewBuilder let side: Side
    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.system(size: 13)).foregroundStyle(Theme.text)
                if let subtitle {
                    Text(subtitle).font(.system(size: 12)).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 8)
            side
        }
        .padding(.horizontal, 14).padding(.vertical, 9).frame(minHeight: 40)
    }
}

private struct Footnote: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text).font(.system(size: 12.5)).lineSpacing(2).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
    }
}

private struct GeneralPane: View {
    @ObservedObject var model: SettingsModel

    var body: some View {
        RowGroup {
            SettingRow(title: "Shortcut", subtitle: model.recording ? "Press the new one. Esc leaves it as it is" : "Press once to talk, again to turn off") {
                Button(model.recording ? "Press it now" : model.shortcut.label, action: model.toggleRecording)
                    .buttonStyle(PillButton(height: 28))
                    .accessibilityLabel("Shortcut: \(model.shortcut.spoken)").accessibilityHint("Press to change it")
            }
            if let problem = model.shortcutProblem {
                Trouble(problem)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 14).padding(.bottom, 10)
            }
            Hairline()
            SettingRow(title: "Pace", subtitle: "Deliberate stops on each control before using it") {
                Picker("Pace", selection: Binding(get: { model.pace }, set: { model.pace = $0 })) {
                    Text("Fast").tag("fast")
                    Text("Balanced").tag("balanced")
                    Text("Deliberate").tag("deliberate")
                }
                .pickerStyle(.segmented).labelsHidden().frame(width: 216)
            }
            Hairline()
            SettingRow(title: "Open at login") {
                Toggle("Open at login", isOn: Binding(get: { model.opensAtLogin }, set: { model.opensAtLogin = $0 }))
                    .toggleStyle(.switch).labelsHidden().controlSize(.small)
            }
            if let problem = model.loginProblem {
                Trouble(problem)
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 14).padding(.bottom, 10)
            }
        }
        Footnote("Before sending, deleting or buying, I always ask.")
    }
}

/// One AI or pair of ears: choose it, add its key, or take the key away.
private struct ProviderRow: View {
    @ObservedObject var model: SettingsModel
    @ObservedObject var entry: KeyEntry
    let chosen: Bool

    var body: some View {
        let p = entry.provider, adding = model.adding == p && !entry.isSaved
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Button { model.use(p) } label: {
                    HStack(spacing: 12) {
                        RadioDot(on: chosen)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(p.title).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                            Text(subtitle).font(.system(size: 12)).foregroundStyle(Theme.text2)
                        }
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(chosen ? [.isSelected] : [])
                if entry.isSaved {
                    Button("Remove key") { model.remove(p) }.buttonStyle(PillButton(height: 28))
                    if chosen { Tick() }
                } else {
                    Button(adding ? "Cancel" : "Add key") { model.adding = adding ? nil : p }.buttonStyle(PillButton(height: 28))
                }
            }
            .padding(.horizontal, 14).frame(height: 52)
            if adding { KeyField(entry: entry, open: model.services.open).padding(.leading, 42).padding(.trailing, 14) }
        }
    }

    private var subtitle: String {
        guard entry.isSaved else {
            if chosen { return "No key. I can’t \(entry.provider == .soniox ? "hear" : "think") without one" }
            return entry.provider == .anthropic ? "The one I know best" : entry.provider == .soniox ? "More accurate, better with names" : "Newer here, and less tried"
        }
        return "Key ends in \(entry.ending)" + (chosen && entry.provider != .soniox ? ". Used for everything" : "")
    }
}

/// "Continue with ChatGPT" in Settings: sign in or out, choose it, and see that the plan is in use.
private struct ChatGPTSettingRow: View {
    @ObservedObject var model: SettingsModel

    var body: some View {
        let chosen = model.usesChatGPT, signedIn = model.chatGPT == .signedIn
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Button(action: model.useChatGPT) {
                    HStack(spacing: 12) {
                        RadioDot(on: chosen)
                        VStack(alignment: .leading, spacing: 1) {
                            Text("ChatGPT").font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                            Text(subtitle(signedIn, chosen)).font(.system(size: 12)).foregroundStyle(Theme.text2)
                                .lineLimit(1).truncationMode(.middle)
                        }
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(chosen ? [.isSelected] : [])
                switch model.chatGPT {
                case .signedIn:
                    Button("Sign out", action: model.signOutOfChatGPT).buttonStyle(PillButton(height: 28))
                    if chosen { Tick() }
                case .waiting:
                    Button("Cancel", action: model.cancelChatGPT).buttonStyle(PillButton(height: 28))
                case .checking:
                    ProgressView().controlSize(.small).accessibilityLabel("Checking")
                case .off, .failed:
                    Button("Continue with ChatGPT") { model.signInToChatGPT() }.buttonStyle(PillButton(height: 28))
                }
            }
            .padding(.horizontal, 14).frame(height: 52)
            VStack(alignment: .leading, spacing: 8) {
                switch model.chatGPT {
                case .waiting:
                    Text("Finish signing in in your browser. I’ll notice when you’re done.")
                        .font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                case .failed(let words):
                    Trouble(words)
                default:
                    if let note = model.chatGPTNote { Text(note).font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true) }
                }
                if signedIn, model.chatGPTWelcome {
                    ChatGPTWelcome(open: model.services.open, dismiss: model.dismissChatGPTWelcome)
                } else if signedIn, chosen {
                    HStack(spacing: 6) {
                        Text("Using ChatGPT plan").font(.system(size: 12.5)).foregroundStyle(Theme.text2)
                        Button("Manage usage") { model.services.open(ChatGPTAuth.usagePage) }.buttonStyle(LinkButton())
                    }
                }
            }
            .padding(.leading, 42).padding(.trailing, 14)
            .padding(.bottom, showsMore ? 12 : 0)
        }
    }

    private var showsMore: Bool {
        switch model.chatGPT {
        case .waiting, .failed: return true
        case .signedIn: return model.usesChatGPT || model.chatGPTWelcome || model.chatGPTNote != nil
        default: return model.chatGPTNote != nil
        }
    }

    private func subtitle(_ signedIn: Bool, _ chosen: Bool) -> String {
        guard signedIn else { return "Your plan. No key" }
        return model.chatGPTEmail.map { "Signed in as \($0)" } ?? "Signed in"
    }
}

private struct AIPane: View {
    @ObservedObject var model: SettingsModel
    var body: some View {
        RowGroup {
            ChatGPTSettingRow(model: model)
            ForEach(Provider.ais) { p in
                Hairline()
                ProviderRow(model: model, entry: model.entries[p]!, chosen: model.ai == p && !model.usesChatGPT && !model.usesClaudeCode && model.usesPlugin == nil)
                if p == .anthropic {
                    Hairline()
                    SettingsClaudeCodeRow(model: model, choice: model.claudeCode)
                    Hairline()
                    ClaudeCodeRow(services: model.services, compact: true)
                }
            }
            ForEach(model.plugins) { p in
                Hairline()
                SettingsPluginRow(model: model, choice: p)
            }
            ForEach(model.invalidPlugins) { p in
                Hairline()
                InvalidPluginRow(plugin: p)
            }
            Hairline()
            AddProviderRow(model: model)
        }
        Footnote("What you say, and what the app in front shows while I work, goes to the AI you pick. If it stops answering, I tell you. I don’t switch to another one by myself.")
    }
}

private struct HearingPane: View {
    @ObservedObject var model: SettingsModel
    var body: some View {
        let soniox = model.speech == "soniox"
        RowGroup {
            if model.services.appleSpeech {
                Button(action: model.useApple) {
                    HStack(spacing: 12) {
                        RadioDot(on: !soniox)
                        VStack(alignment: .leading, spacing: 1) {
                            Text("On this Mac").font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                            Text(model.speech == "whisper" ? "Whisper. Private and free" : "Apple’s own. Private and free, no key")
                                .font(.system(size: 12)).foregroundStyle(Theme.text2)
                        }
                        Spacer(minLength: 0)
                        if !soniox { Tick() }
                    }
                    .padding(.horizontal, 14).frame(height: 52).contentShape(Rectangle())
                }
                .buttonStyle(.plain).accessibilityAddTraits(soniox ? [] : [.isSelected])
                Hairline()
            }
            ProviderRow(model: model, entry: model.entries[.soniox]!, chosen: soniox)
        }
        Footnote(soniox
            ? "While I’m listening, Soniox gets your microphone audio, the names of your installed apps and the words in your list below."
            : "Your voice stays on this Mac. Only the words go to your AI.")
        RowGroup {
            SettingRow(title: "Microphone", subtitle: model.services.microphone()) {
                Button("Change…") { model.services.open(Services.soundInputPage) }.buttonStyle(PillButton(height: 28))
                    .accessibilityLabel("Change the microphone")
            }
            Hairline()
            SettingRow(title: "Words I get wrong", subtitle: "Names and places, one to a line") {
                Button("Edit", action: model.onEditWords).buttonStyle(PillButton(height: 28))
                    .accessibilityLabel("Edit the words I get wrong")
            }
            if soniox {
                Hairline()
                SettingRow(title: "Learn names from the screen", subtitle: "Also sends names in the front window to Soniox") {
                    Toggle("Learn names from the screen", isOn: Binding(get: { model.screenNames }, set: { model.screenNames = $0 }))
                        .toggleStyle(.switch).labelsHidden().controlSize(.small)
                }
            }
        }
    }
}

private struct PermissionsPane: View {
    @ObservedObject var model: SettingsModel
    var body: some View {
        RowGroup {
            ForEach(Permission.allCases, id: \.self) { p in
                let ok = model.granted.contains(p)
                if p != .microphone { Hairline() }
                SettingRow(title: p.title, subtitle: p.note(granted: ok)) {
                    if ok { Tick().accessibilityHidden(false).accessibilityLabel("Allowed") } else {
                        Button("Allow") {
                            if model.services.refused(p) { model.services.openPermissionPage(p) } else { model.services.ask(p) }
                        }
                        .buttonStyle(PillButton(height: 28)).accessibilityLabel("Allow \(p.title)")
                    }
                }
            }
        }
        Footnote("Each one is a switch in System Settings, under Privacy & Security.")
    }
}
