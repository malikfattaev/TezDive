import SwiftUI

struct PanelView: View {
    @ObservedObject var model: PanelModel
    var onHeight: (CGFloat) -> Void = { _ in }
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        VStack(spacing: Style.gap) {
            VStack(spacing: 0) {
                permissions
                Line()
                VStack(spacing: 0) {
                    SwitchRow(title: "Слушать", isOn: Binding(get: { model.isListening }, set: { _ in model.onToggle() }))
                        .disabled(!model.isReady || model.isStarting)
                    if !model.status.isEmpty { note(model.status).padding(.bottom, 6) }
                }
                .padding(.horizontal, Style.inset).padding(.vertical, 12)
                Line()
                VStack(spacing: 0) {
                    Caption(text: "Спрашивать перед")
                    ForEach(Ask.allCases, id: \.self) { SwitchRow(title: $0.title, isOn: model.ask($0)) }
                }
                .padding(.horizontal, Style.inset).padding(.vertical, 12)
                Line()
                VStack(spacing: 0) {
                    Caption(text: "Расход")
                    AmountRow(title: "Сегодня", dollars: model.spend.today)
                    AmountRow(title: "За месяц", dollars: model.spend.month)
                }
                .padding(.horizontal, Style.inset).padding(.vertical, 12)
                if model.showsKey {
                    VStack(spacing: 0) {
                        Line()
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
                Button("Настройки") { withAnimation(reduceMotion ? nil : Style.unfolding) { model.showsSettings.toggle() } }
                Spacer()
                Button("Выйти") { NSApp.terminate(nil) }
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
                note(waiting == .microphone ? "Включи TezDive в настройках: \(waiting.settingsName)"
                                           : "Перетащи TezDive в список \(waiting.settingsName)")
            }
        }
        .padding(.vertical, Style.inset).padding(.horizontal, 13)
    }

    private var keyPart: some View {
        VStack(spacing: 8) {
            Caption(text: "Ключ API")
            HStack(spacing: 8) {
                Image(systemName: "key").foregroundStyle(.white.opacity(0.7))
                SecureField(model.keyState == .good ? "Сохранён. Вставь другой" : "Вставь ключ", text: $model.key)
                    .textFieldStyle(.plain).onSubmit(model.saveKey).disabled(model.keyState == .checking)
            }
            .padding(.horizontal, 10).frame(height: 26)
            .background(Capsule().fill(.white.opacity(0.1)))
            if case .bad(let problem) = model.keyState { note(problem) }
            if model.showsSettings {
                HStack(spacing: 14) {
                    Button("Открыть журнал", action: model.onOpenLog)
                    Button("Проверка", action: model.onCheck)
                }
                .buttonStyle(WordButton()).padding(.top, 4)
            }
        }
        .padding(Style.inset)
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
        if model.keyState == .checking { return Next(title: "Проверяю ключ…") {} }
        if !model.key.isEmpty { return Next(title: "Сохранить ключ") { model.saveKey() } }
        if model.keyState != .good { return Next(title: "Вставить ключ") { model.pasteKey() } }
        if model.missing == .screenRecording, Permission.screenRecording.wasAsked {
            return Next(title: "Включил, перезапустить") { relaunch() }
        }
        return nil
    }
}
