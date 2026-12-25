import AppKit
import SwiftUI

/// What the panel shows, and what its buttons do.
@MainActor final class PanelModel: ObservableObject {
    enum KeyState: Equatable { case missing, checking, good, bad(String) }

    @Published var isOpen = false  // the panel grows out of the icon when this turns on, and back when off
    var icon = UnitPoint.top       // where the icon is, seen from the panel
    @Published var isListening = false
    @Published var isStarting = false
    @Published var status = ""  // what it is doing, or what is wrong; empty when there is nothing to say
    @Published var key = ""
    @Published var keyState: KeyState = Keychain.get() == nil ? .missing : .good
    @Published var granted = Permission.granted
    @Published var showsSettings = false
    @Published var name = Name.given
    @Published var spend = Spend.now

    var onToggle: () -> Void = {}
    var onReady: () -> Void = {}  // everything it needs is there, or the key is another one
    var onSettingsChanged: () -> Void = {}
    var onOpenLog: () -> Void = {}
    var onLook: () -> Void = {}
    private var timer: Timer?
    private let helper = DragHelper()

    var isReady: Bool { keyState == .good && missing == nil }
    var missing: Permission? { Permission.allCases.first { !granted.contains($0) } }
    var showsKey: Bool { showsSettings || keyState != .good }

    /// Permissions are given in System Settings, so look again and again while the panel is open.
    func watch(_ on: Bool) {
        timer?.invalidate()
        timer = nil
        guard on else { return }
        look()
        timer = Timer.scheduledTimer(withTimeInterval: 0.8, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.look() }
        }
    }

    private func look() {
        onLook()
        let spent = Spend.now
        if spent != spend { spend = spent }
        Permission.lookAgainAtScreen()
        let now = Permission.granted
        guard now != granted else { return }
        let wasReady = isReady
        granted = now
        if isReady, !wasReady { onReady() }
    }

    func request(_ permission: Permission) {
        permission.request()
        if permission != .microphone { helper.show(for: permission) }
        objectWillChange.send()
    }

    func ask(_ kind: Ask) -> Binding<Bool> {
        Binding(get: { kind.isOn }, set: { [weak self] on in
            self?.objectWillChange.send()
            kind.isOn = on
            self?.onSettingsChanged()
        })
    }

    var answers: Binding<Answers> {
        Binding(get: { Answers.chosen }, set: { [weak self] chosen in
            guard chosen != Answers.chosen else { return }
            self?.objectWillChange.send()
            Answers.chosen = chosen
            self?.onSettingsChanged()
        })
    }

    var callsByName: Binding<Bool> {
        Binding(get: { CallByName.isOn }, set: { [weak self] on in
            self?.objectWillChange.send()
            CallByName.isOn = on
            self?.onSettingsChanged()
        })
    }

    /// The name in the field is the one it answers to from now on.
    func saveName() {
        name = String(name.trimmingCharacters(in: .whitespacesAndNewlines).prefix(40))
        guard name != Name.given else { return }
        Name.given = name
        onSettingsChanged()
    }

    func pasteKey() {
        key = NSPasteboard.general.string(forType: .string) ?? ""
        if key.isEmpty { keyState = .bad("Copy the key first") } else { saveKey() }
    }

    func saveKey() {
        let key = key.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty, keyState != .checking else { return }
        keyState = .checking
        Core.checkKey(key) { [weak self] problem in
            MainActor.assumeIsolated {
                guard let self else { return }
                if let problem {
                    self.keyState = .bad(problem)
                } else if Keychain.set(key) {
                    self.key = ""
                    self.keyState = .good
                    self.showsSettings = false
                    if self.isReady { self.onReady() }
                } else {
                    self.keyState = .bad("Keychain did not save the key")
                }
            }
        }
    }
}
