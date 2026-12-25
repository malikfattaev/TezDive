import SwiftUI

struct PanelView: View {
    @ObservedObject var model: PanelModel
    var onHeight: (CGFloat) -> Void = { _ in }
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @FocusState private var isNaming: Bool

    var body: some View {
        VStack(spacing: Style.gap) {
            VStack(spacing: 0) {
                permissions
                Line()
                VStack(spacing: 0) {
                    SwitchRow(title: "Listen", isOn: Binding(get: { model.isListening }, set: { _ in model.onToggle() }))
                        .disabled(!model.isReady || model.isStarting)
                    if !model.status.isEmpty { note(model.status).padding(.bottom, 6) }
                }
                .padding(.horizontal, Style.inset).padding(.vertical, 12)
                Line()
                VStack(spacing: 0) {
                    Caption(text: "Ask before")
                    ForEach(Ask.allCases, id: \.self) { SwitchRow(title: $0.title, isOn: model.ask($0)) }
                }
                .padding(.horizontal, Style.inset).padding(.vertical, 12)
                Line()
                VStack(spacing: 0) {
                    Caption(text: "Spending")
                    AmountRow(title: "Anthropic", dollars: model.spend.anthropic)
                    AmountRow(title: "TypeSafe", dollars: model.spend.jev)
                }
                .padding(.horizontal, Style.inset).padding(.vertical, 12)
                if model.showsSettings {
                    VStack(spacing: 0) {
                        Line()
                        answersPart
                        namePart
                    }
                    .transition(.opacity)
                }
                if model.showsKey {
                    VStack(spacing: 0) {
                        if !model.showsSettings { Line() }  // the settings are one part
                        keyPart
                    }
                    .transition(.opacity)
                }
                if let next {
                    VStack(spacing: 0) {
                        Line()
                        Button(next.title, action: next.action).buttonStyle(WideButton()).disabled(model.keyState == .checking)
                            .padding(Style.inset)
                    }
                    .transition(.opacity)
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 30, style: .continuous))  // what is still unfolding
            .glass(radius: 30)

            HStack {
                Button("Settings") { withAnimation(reduceMotion ? nil : Style.unfolding) { model.showsSettings.toggle() } }
                Spacer()
                Button("Quit") { NSApp.terminate(nil) }
            }
            .buttonStyle(WordButton())
            .padding(.horizontal, Style.inset).frame(height: 47)
            .glass(radius: 23.5)
        }
        .font(.system(size: 13))
        .foregroundStyle(.white)
        .frame(width: Style.width)
        .padding(Style.room)
        .fixedSize()
        .background(GeometryReader { space in
            Color.clear.onAppear { onHeight(space.size.height) }.onChange(of: space.size.height) { _, height in onHeight(height) }
        })
        .environment(\.colorScheme, .dark)
        .scaleEffect(model.isOpen || reduceMotion ? 1 : 0.8, anchor: model.icon)
        .animation(model.isOpen ? Style.opening : Style.closing, value: model.isOpen)
        .frame(maxHeight: .infinity, alignment: .top)
    }

    private var permissions: some View {
        VStack(spacing: 12) {
            HStack(alignment: .top, spacing: 5) {
                ForEach(Permission.allCases) { permission in
                    Ring(permission: permission, isGranted: model.granted.contains(permission)) { model.request(permission) }
                }
            }
            if let waiting = Permission.allCases.first(where: { $0.wasAsked && !model.granted.contains($0) }) {
                note(waiting == .microphone ? "Turn on TezDive in Settings: \(waiting.settingsName)"
                                           : "Drag TezDive into the \(waiting.settingsName) list")
            }
        }
        .padding(.vertical, Style.inset).padding(.horizontal, 13)
    }

    private var answersPart: some View {
        VStack(spacing: 8) {
            Caption(text: "Answers")
            Choice(options: Answers.allCases, title: \.title, chosen: model.answers)
        }
        .padding(Style.inset)
    }

    private var namePart: some View {
        VStack(spacing: 8) {
            Caption(text: "Name")
            HStack(spacing: 8) {
                Image(systemName: "person.wave.2").foregroundStyle(.white.opacity(0.7))
                TextField("TezDive", text: $model.name)
                    .textFieldStyle(.plain).focused($isNaming).onSubmit { isNaming = false }
                    .accessibilityLabel("Name")
            }
            .padding(.horizontal, 10).frame(height: 26)
            .background(Capsule().fill(.white.opacity(0.1)))
            note("Write it the way you say it")
            SwitchRow(title: "Start when I say it", isOn: model.callsByName)
            if model.callsByName.wrappedValue { note("The microphone stays on while paused. What it hears stays on this Mac.") }
        }
        .padding([.horizontal, .bottom], Style.inset)
        .onChange(of: isNaming) { _, naming in if !naming { model.saveName() } }
        .onChange(of: model.isOpen) { _, open in if !open { model.saveName() } }
        .onDisappear(perform: model.saveName)
    }

    private var keyPart: some View {
        VStack(spacing: 8) {
            Caption(text: "API key")
            HStack(spacing: 8) {
                Image(systemName: "key").foregroundStyle(.white.opacity(0.7))
                SecureField(model.keyState == .good ? "Saved. Paste another" : "Paste a key", text: $model.key)
                    .textFieldStyle(.plain).onSubmit(model.saveKey).disabled(model.keyState == .checking)
            }
            .padding(.horizontal, 10).frame(height: 26)
            .background(Capsule().fill(.white.opacity(0.1)))
            if case .bad(let problem) = model.keyState { note(problem) }
            if model.showsSettings { Button("Open log", action: model.onOpenLog).buttonStyle(WordButton()).padding(.top, 4) }
        }
        .padding([.horizontal, .bottom], Style.inset).padding(.top, model.showsSettings ? 0 : Style.inset)
    }

    private func note(_ text: String) -> some View {
        Text(text).font(.system(size: 11)).foregroundStyle(.white.opacity(0.6))
            .multilineTextAlignment(.center).fixedSize(horizontal: false, vertical: true).frame(maxWidth: .infinity)
    }

    private struct Next {
        let title: String
        let action: @MainActor () -> Void
    }

    /// The one next thing to do, until there is nothing left to do.
    private var next: Next? {
        if model.keyState == .checking { return Next(title: "Checking the key…") {} }
        if !model.key.isEmpty { return Next(title: "Save key") { model.saveKey() } }
        if model.keyState != .good { return Next(title: "Paste key") { model.pasteKey() } }
        if model.missing == .screenRecording, Permission.screenRecording.wasAsked {
            return Next(title: "It's on, restart") { relaunch() }
        }
        return nil
    }
}
