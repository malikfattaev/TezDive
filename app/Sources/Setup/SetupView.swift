import AppKit
import SwiftUI

/// The one window: the key and the permissions. Shown at the first start, and from the menu.
@MainActor final class SetupModel: ObservableObject {
    enum KeyState: Equatable { case missing, checking, good, bad(String) }

    @Published var key = ""
    @Published var keyState: KeyState = Keychain.get() == nil ? .missing : .good
    @Published var granted = Set(Permission.allCases.filter(\.isGranted))
    var onDone: () -> Void = {}
    private var timer: Timer?

    var isReady: Bool { keyState == .good && granted.count == Permission.allCases.count }

    /// macOS tells a running program about this one only after it has been started again.
    var needsRestart: Bool { Permission.screenRecording.wasAsked && !granted.contains(.screenRecording) }

    func watch(_ on: Bool) {
        timer?.invalidate()
        timer = !on ? nil : Timer.scheduledTimer(withTimeInterval: 0.7, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                let now = Set(Permission.allCases.filter(\.isGranted))
                if let self, now != self.granted { withAnimation { self.granted = now } }
            }
        }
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
                    withAnimation { self.keyState = .good }
                    self.key = ""
                } else {
                    self.keyState = .bad("Связка ключей не сохранила ключ")
                }
            }
        }
    }
}

struct SetupView: View {
    @ObservedObject var model: SetupModel

    var body: some View {
        VStack(spacing: 22) {
            VStack(spacing: 10) {
                if let icon = Theme.appIcon { Image(nsImage: icon).resizable().frame(width: 72, height: 72).accessibilityHidden(true) }
                Text("TezDive").font(.system(size: 26, weight: .bold))
                Text("Говори, что сделать. Я сделаю.").font(.system(size: 14)).foregroundStyle(.secondary)
            }
            VStack(spacing: 0) {
                keyRow
                ForEach(Permission.allCases) { permission in
                    Divider().padding(.leading, 52)
                    row(permission.symbol, permission.title, permission.why) {
                        if model.granted.contains(permission) { Tick() } else {
                            Button(permission.wasAsked ? "Настройки" : "Разрешить") {
                                permission.request()
                                model.objectWillChange.send()
                            }
                        }
                    }
                }
            }
            .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Color(nsColor: .controlBackgroundColor)))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(Color(nsColor: .separatorColor)))

            VStack(spacing: 10) {
                if model.needsRestart {
                    Button { relaunch() } label: { Text("Перезапустить").frame(maxWidth: .infinity) }
                        .buttonStyle(.borderedProminent).controlSize(.large)
                    Text("Включил запись экрана? Она заработает после перезапуска.").font(.system(size: 12)).foregroundStyle(.secondary)
                } else {
                    Button { model.onDone() } label: { Text("Начать").frame(maxWidth: .infinity) }
                        .buttonStyle(.borderedProminent).controlSize(.large).keyboardShortcut(.defaultAction)
                        .disabled(!model.isReady)
                    Text("Живу в верхней панели. Включить и выключить: \(HotKey.shown)").font(.system(size: 12)).foregroundStyle(.secondary)
                }
            }
        }
        .padding(28)
        .frame(width: 420)
        .onAppear { model.watch(true) }
        .onDisappear { model.watch(false) }
    }

    private var keyRow: some View {
        VStack(alignment: .leading, spacing: 8) {
            row("key.fill", "Ключ API", model.keyState == .good ? "Хранится в связке ключей" : "Вставь свой ключ") {
                switch model.keyState {
                case .good: Button("Заменить") { model.keyState = .missing }.buttonStyle(.link); Tick()
                case .checking: ProgressView().controlSize(.small)
                default: EmptyView()
                }
            }
            if model.keyState != .good {
                HStack {
                    SecureField("sk-…", text: $model.key).textFieldStyle(.roundedBorder).onSubmit(model.saveKey)
                        .disabled(model.keyState == .checking)
                    Button("Проверить", action: model.saveKey).disabled(model.key.isEmpty || model.keyState == .checking)
                }
                .padding(.leading, 52).padding(.trailing, 14)
                if case .bad(let problem) = model.keyState {
                    Text(problem).font(.system(size: 12)).foregroundStyle(.red).padding(.leading, 52)
                }
            }
        }
        .padding(.bottom, model.keyState == .good ? 0 : 12)
    }

    private func row<Trailing: View>(_ symbol: String, _ title: String, _ note: String, @ViewBuilder trailing: () -> Trailing) -> some View {
        HStack(spacing: 12) {
            Image(systemName: symbol).font(.system(size: 16)).frame(width: 26).foregroundStyle(.secondary).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 1) {
                Text(title).font(.system(size: 14, weight: .medium))
                Text(note).font(.system(size: 12)).foregroundStyle(.secondary)
            }
            Spacer()
            trailing()
        }
        .padding(.horizontal, 14)
        .frame(height: 52)
    }
}

private struct Tick: View {
    var body: some View {
        Image(systemName: "checkmark.circle.fill").symbolRenderingMode(.palette)
            .foregroundStyle(.white, Color(nsColor: .systemGreen)).font(.system(size: 18)).accessibilityLabel("Готово")
    }
}

@MainActor final class SetupWindow: NSObject, NSWindowDelegate {
    var onDone: () -> Void = {}
    private var window: NSWindow?

    func show() {
        if window == nil {
            let model = SetupModel()
            model.onDone = { [weak self] in
                self?.window?.close()
                self?.onDone()
            }
            let new = NSWindow(contentViewController: NSHostingController(rootView: SetupView(model: model)))
            new.styleMask = [.titled, .closable, .fullSizeContentView]
            new.titlebarAppearsTransparent = true
            new.titleVisibility = .hidden
            new.title = "TezDive"
            new.isMovableByWindowBackground = true
            new.isReleasedWhenClosed = false
            new.delegate = self
            new.center()
            window = new
        }
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    func windowWillClose(_ notification: Notification) { window = nil }
}
