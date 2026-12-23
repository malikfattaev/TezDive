import AppKit
import Combine
import SwiftUI

/// What TezDive remembers, in the file tezdive/brain/memory.py writes. Both programs may change it,
/// so it is read again before each change and fields this app doesn't know are kept.
final class MemoryStore: ObservableObject {
    struct Item: Identifiable, Equatable {
        let id: String
        let kind: String
        let text: String
        let subject: String
        /// "Coffee: flat white", "Finder: list view first"; facts stand alone
        var line: String { kind == "fact" || subject.isEmpty ? text : "\(subject): \(text)" }
    }

    static let groups = [("fact", "About you"), ("usual", "Your usuals"), ("skill", "Ways that worked"), ("tip", "About your apps")]
    static let standard = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/TezDive/memory.json")

    let file: URL
    @Published private(set) var items: [Item] = []
    @Published private(set) var unreadable = false
    /// Just forgotten, still shown as "Forgotten. Undo" for 5 s.
    @Published private(set) var forgotten: [String: Item] = [:]
    private var removed: [String: (at: Int, raw: [String: Any])] = [:]

    init(file: URL = MemoryStore.standard) {
        self.file = file
        reload()
    }

    /// Nil when the file is there but can't be understood: then it is left alone.
    private func read() -> [[String: Any]]? {
        guard FileManager.default.fileExists(atPath: file.path) else { return [] }
        guard let data = try? Data(contentsOf: file),
              let body = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
        return body["items"] as? [[String: Any]]
    }

    private func parse(_ raw: [String: Any]) -> Item? {
        guard let id = raw["id"] as? String, let kind = raw["kind"] as? String, let text = raw["text"] as? String,
              Self.groups.contains(where: { $0.0 == kind }) else { return nil }
        return Item(id: id, kind: kind, text: text, subject: raw["subject"] as? String ?? "")
    }

    func reload() {
        let raw = read()
        unreadable = raw == nil
        var now = (raw ?? []).compactMap(parse)
        for (id, gone) in removed where !now.contains(where: { $0.id == id }) {  // keeps its line while Undo is offered
            if let item = forgotten[id] { now.insert(item, at: min(gone.at, now.count)) }
        }
        if now != items { items = now }
    }

    @discardableResult private func write(_ raw: [[String: Any]]) -> Bool {
        let body: [String: Any] = ["about": "What TezDive remembers about you. Edit or delete anything.", "items": raw]
        let new = file.deletingLastPathComponent().appendingPathComponent("memory.app.tmp")
        guard let data = try? JSONSerialization.data(withJSONObject: body, options: [.prettyPrinted, .withoutEscapingSlashes, .sortedKeys]),
              FileManager.default.createFile(atPath: new.path, contents: data, attributes: [.posixPermissions: 0o600]),
              rename(new.path, file.path) == 0 else { return false }
        return true
    }

    func forget(_ item: Item) {
        guard var raw = read(), let at = raw.firstIndex(where: { $0["id"] as? String == item.id && $0["text"] as? String == item.text })
        else { return reload() }
        let gone = raw.remove(at: at)
        guard write(raw) else { return }
        removed[item.id] = (at, gone)
        forgotten[item.id] = item
        announce("Forgotten. Undo is there for five seconds.")
        DispatchQueue.main.asyncAfter(deadline: .now() + 5) { [weak self] in
            guard let self, self.forgotten[item.id] == item else { return }
            self.forgotten[item.id] = nil
            self.removed[item.id] = nil
            self.reload()
        }
    }

    func undo(_ item: Item) {
        guard let gone = removed[item.id], var raw = read() else { return }
        raw.insert(gone.raw, at: min(gone.at, raw.count))
        guard write(raw) else { return }
        removed[item.id] = nil
        forgotten[item.id] = nil
        reload()
    }

    func forgetEverything() {
        guard read() != nil, write([]) else { return }
        removed = [:]
        forgotten = [:]
        reload()
    }
}

struct MemoryPane: View {
    @ObservedObject var store: MemoryStore
    @State private var asking = false
    private let timer = Timer.publish(every: 2, on: .main, in: .common).autoconnect()

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if store.unreadable {
                Text("I can’t read my notes about you. The file may have been changed by hand.")
                    .font(.system(size: 13)).foregroundStyle(Theme.text).fixedSize(horizontal: false, vertical: true)
                showFile
            } else if store.items.isEmpty {
                VStack(spacing: 6) {
                    Image(systemName: "brain").font(.system(size: 30, weight: .light)).foregroundStyle(Theme.text2)
                        .padding(.bottom, 6).accessibilityHidden(true)
                    Text("Nothing yet").font(.system(size: 15, weight: .semibold)).foregroundStyle(Theme.text)
                    Text("Tell me something, like “always use Chrome” or “Sam means Sam Okafor”, and it shows up here.")
                        .font(.system(size: 13)).lineSpacing(2).foregroundStyle(Theme.text2).multilineTextAlignment(.center)
                        .fixedSize(horizontal: false, vertical: true).frame(width: 320)
                }
                .frame(maxWidth: .infinity)
                .padding(.top, 70)
            } else {
                ForEach(MemoryStore.groups, id: \.0) { kind, title in
                    let mine = store.items.filter { $0.kind == kind }
                    if !mine.isEmpty { group(title, mine) }
                }
                HStack(spacing: 8) {
                    Button("Forget everything…") { asking = true }.buttonStyle(PillButton())
                    showFile
                }
            }
        }
        .onReceive(timer) { _ in store.reload() }
        .sheet(isPresented: $asking) {
            ForgetEverything(count: store.items.count - store.forgotten.count) { yes in
                asking = false
                if yes { store.forgetEverything() }
            }
        }
    }

    private var showFile: some View {
        Button("Show the file") { NSWorkspace.shared.activateFileViewerSelecting([store.file]) }.buttonStyle(PillButton())
    }

    private func group(_ title: String, _ items: [MemoryStore.Item]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(title).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text).padding(.leading, 4)
                .accessibilityAddTraits(.isHeader)
            RowGroup {
                ForEach(items) { item in
                    if item.id != items.first?.id { Hairline() }
                    MemoryRow(item: item, gone: store.forgotten[item.id] != nil,
                              forget: { store.forget(item) }, undo: { store.undo(item) })
                }
            }
        }
    }
}

private struct MemoryRow: View {
    let item: MemoryStore.Item
    let gone: Bool
    let forget: () -> Void
    let undo: () -> Void
    @State private var over = false
    @FocusState private var focused: Bool

    var body: some View {
        HStack(spacing: 10) {
            if gone {
                Text("Forgotten.").font(.system(size: 13)).foregroundStyle(Theme.text2)
                Button("Undo", action: undo).buttonStyle(LinkButton())
                Spacer()
            } else {
                Text(item.line).font(.system(size: 13)).foregroundStyle(Theme.text)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
                Spacer(minLength: 10)
                Button("Forget", action: forget).buttonStyle(PillButton(height: 24))
                    .focused($focused)
                    .opacity(over || focused ? 1 : 0)
                    .accessibilityLabel("Forget: \(item.line)")
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 8).frame(minHeight: 40)
        .contentShape(Rectangle())
        .onHover { over = $0 }
        .accessibilityAction(named: gone ? "Undo" : "Forget", gone ? undo : forget)  // VoiceOver does not hover
    }
}

struct ForgetEverything: View {
    let count: Int
    let answer: (Bool) -> Void
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text("Forget everything?").font(.system(size: 15, weight: .bold)).foregroundStyle(Theme.text)
            Text(count == 1 ? "The one thing I’ve learned about you. This can’t be undone."
                 : "All \(count) things I’ve learned about you. This can’t be undone.")
                .font(.system(size: 13)).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 8) {
                Spacer()
                Button("Forget everything") { answer(true) }.buttonStyle(PillButton())
                Button("Keep") { answer(false) }.buttonStyle(PillButton(main: true)).keyboardShortcut(.defaultAction)
            }
            .padding(.top, 12)
            Button("") { answer(false) }.keyboardShortcut(.cancelAction).buttonStyle(.plain).frame(height: 0).opacity(0)
                .accessibilityHidden(true)
        }
        .padding(20).frame(width: 400).background(Theme.windowBg)
    }
}
