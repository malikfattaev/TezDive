import SwiftUI

/// A small word after a title, such as "Experimental".
struct Badge: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text)
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(Color(nsColor: .systemOrange))
            .padding(.horizontal, 6).padding(.vertical, 1.5)
            .background(Capsule().fill(Color(nsColor: .systemOrange).opacity(0.14)))
            .lineLimit(1).fixedSize()
            .accessibilityHidden(true)  // the row's label says it
    }
}

private func pluginNote(_ text: String) -> some View {
    Text(text).font(.system(size: 12.5)).foregroundStyle(Theme.text2).lineSpacing(2)
        .fixedSize(horizontal: false, vertical: true)
}

extension PluginInfo {
    var badge: String? { experimental ? "Experimental" : nil }

    /// Said once under an experimental plugin.
    static let experimentalNote = "Added as a plugin, not made by TezDive. It may not work as well as the others."
}

/// The field for a plugin's key, what is being done with it, and the way on when it doesn't work.
struct PluginKeyField: View {
    @ObservedObject var entry: PluginKeyEntry
    let open: (URL) -> Void
    var canReplace = false
    @FocusState private var focused: Bool

    var body: some View {
        let p = entry.plugin
        VStack(alignment: .leading, spacing: 7) {
            if entry.isSaved {
                pluginNote(entry.words ?? "")
                if canReplace { Button("Use another key", action: entry.replace).buttonStyle(PillButton(height: 28)) }
            } else {
                Text(p.auth.keyLabel).font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.text2)
                TextField("", text: $entry.text, prompt: Text("Paste it here").font(.system(size: 13)))
                    .textFieldStyle(.roundedBorder)
                    .controlSize(.large)
                    .font(.system(size: 12.5, design: .monospaced))
                    .focused($focused)
                    .onSubmit(entry.check)
                    .disabled(entry.phase == .checking)
                    .accessibilityLabel(p.auth.keyLabel)
                status
            }
        }
        .padding(.bottom, 14)
        .onAppear { if !entry.isSaved { focused = true } }
    }

    @ViewBuilder private var status: some View {
        switch entry.phase {
        case .saved, .belongsTo: EmptyView()
        case .empty:
            pluginNote("Your words, and what the app in front shows, go to \(entry.plugin.title). The key stays in this Mac’s keychain.")
            HStack(spacing: 8) {
                getKey
                if !entry.text.trimmed.isEmpty { Button("Check it", action: entry.check).buttonStyle(PillButton()) }
                if entry.hasOldKey { Button("Keep the old one", action: entry.keepOld).buttonStyle(PillButton()) }
            }
        case .checking:
            HStack(spacing: 8) {
                ProgressView().controlSize(.small).accessibilityHidden(true)
                pluginNote("Checking…")
            }
            .frame(height: 20)
        case .failed(let words):
            Trouble(words)
            getKey
        case .noCredit, .offline, .down:
            Trouble(entry.words ?? "")
            Button("Try again", action: entry.check).buttonStyle(PillButton())
        }
    }

    @ViewBuilder private var getKey: some View {
        if let url = entry.plugin.auth.keyURL.flatMap(URL.init(string:)) {
            Button("Get a key from \(entry.plugin.title)") { open(url) }
                .buttonStyle(PillButton())
                .accessibilityHint("Opens \(entry.plugin.title)’s page in your browser")
        }
    }
}

/// A plugin as a choice in setup's AI step, after the built-in ones.
struct SetupPluginRow: View {
    @ObservedObject var model: SetupModel
    @ObservedObject var choice: PluginChoice

    var body: some View {
        let p = choice.info, chosen = model.pluginSelected == p.id
        ChoiceRow(title: p.title, subtitle: choice.subtitle, badge: p.badge, chosen: chosen, small: !chosen,
                  choose: { model.choosePlugin(p.id) },
                  side: {
                      if choice.isReady, p.auth.kind != "none" {
                          Tick().accessibilityHidden(false).accessibilityLabel(p.auth.kind == "oauth" ? "Signed in" : "Connected")
                      } else if !chosen {
                          Text(p.auth.kind == "key" ? "API key · plugin" : p.auth.kind == "oauth" ? "Sign in · plugin" : "Plugin")
                              .font(.system(size: 12)).foregroundStyle(Theme.text2).accessibilityHidden(true)
                      }
                  },
                  extra: {
                      VStack(alignment: .leading, spacing: 9) {
                          if p.experimental { pluginNote(PluginInfo.experimentalNote) }
                          switch p.auth.kind {
                          case "key":
                              if let key = choice.key { PluginKeyField(entry: key, open: model.services.open, canReplace: true) }
                          case "oauth":
                              PluginSignIn(choice: choice, main: true).padding(.bottom, 14)
                          default:
                              pluginNote("Nothing to sign in to. Your words, and what the app in front shows, go to \(p.title).")
                                  .padding(.bottom, 14)
                          }
                      }
                  })
    }
}

/// Signing in to a plugin with OAuth: the button, the wait for the browser, and what went wrong.
struct PluginSignIn: View {
    @ObservedObject var choice: PluginChoice
    var main = false

    var body: some View {
        let title = choice.info.title
        VStack(alignment: .leading, spacing: 9) {
            switch choice.signIn {
            case .off, .checking:
                pluginNote("Your words, and what the app in front shows, go to \(title). The sign-in stays in this Mac’s keychain.")
                Button("Sign in to \(title)") { choice.startSignIn() }.buttonStyle(PillButton(main: main))
            case .waiting:
                HStack(spacing: 8) {
                    ProgressView().controlSize(.small).accessibilityHidden(true)
                    pluginNote("Finish signing in in your browser. I’ll notice when you’re done.")
                }
                HStack(spacing: 8) {
                    Button("Open the browser again") { choice.startSignIn() }.buttonStyle(PillButton())
                    Button("Cancel", action: choice.cancelSignIn).buttonStyle(PillButton())
                }
            case .signedIn:
                pluginNote("Signed in to \(title).")
            case .failed(let words):
                Trouble(words)
                Button("Try again") { choice.startSignIn() }.buttonStyle(PillButton())
            }
        }
    }
}

// MARK: - Settings

/// A plugin in Settings → AI: choose it, add or remove its key, sign in or out.
struct SettingsPluginRow: View {
    @ObservedObject var model: SettingsModel
    @ObservedObject var choice: PluginChoice

    var body: some View {
        let p = choice.info, chosen = model.usesPlugin == p.id
        let adding = model.addingPlugin == p.id && !(choice.key?.isSaved ?? true)
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                Button { model.usePlugin(p.id) } label: {
                    HStack(spacing: 12) {
                        RadioDot(on: chosen)
                        VStack(alignment: .leading, spacing: 1) {
                            HStack(spacing: 6) {
                                Text(p.title).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                                if let badge = p.badge { Badge(badge) }
                            }
                            Text(subtitle(chosen)).font(.system(size: 12)).foregroundStyle(Theme.text2)
                                .lineLimit(1).truncationMode(.tail)
                        }
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityLabel("\(p.title)\(p.badge.map { ", \($0)" } ?? ""). \(subtitle(chosen))")
                .accessibilityAddTraits(chosen ? [.isSelected] : [])
                side(adding)
                if chosen, choice.isReady { Tick() }
            }
            .padding(.horizontal, 14).frame(height: 52)
            Group {
                if adding, let key = choice.key {
                    PluginKeyField(entry: key, open: model.services.open)
                } else if choice.signIn == .waiting {
                    pluginNote("Finish signing in in your browser. I’ll notice when you’re done.").padding(.bottom, 12)
                } else if case .failed(let words) = choice.signIn {
                    Trouble(words).padding(.bottom, 12)
                }
            }
            .padding(.leading, 42).padding(.trailing, 14)
        }
    }

    @ViewBuilder private func side(_ adding: Bool) -> some View {
        let p = choice.info
        switch p.auth.kind {
        case "key":
            if choice.key?.isSaved == true {
                Button("Remove key") { model.removePluginKey(p.id) }.buttonStyle(PillButton(height: 28))
            } else {
                Button(adding ? "Cancel" : "Add key") { model.addingPlugin = adding ? nil : p.id }.buttonStyle(PillButton(height: 28))
            }
        case "oauth":
            switch choice.signIn {
            case .signedIn: Button("Sign out") { model.signOutOfPlugin(p.id) }.buttonStyle(PillButton(height: 28))
            case .waiting: Button("Cancel", action: choice.cancelSignIn).buttonStyle(PillButton(height: 28))
            case .checking: ProgressView().controlSize(.small).accessibilityLabel("Checking")
            case .off, .failed: Button("Sign in") { choice.startSignIn() }.buttonStyle(PillButton(height: 28))
            }
        default: EmptyView()
        }
    }

    private func subtitle(_ chosen: Bool) -> String {
        let p = choice.info
        switch p.auth.kind {
        case "key" where choice.key?.isSaved == true:
            return "Key ends in \(choice.key!.ending)" + (chosen ? ". Used for everything" : "")
        case "oauth" where choice.isReady:
            return "Signed in" + (chosen ? ". Used for everything" : "")
        default:
            if chosen, !choice.isReady { return p.auth.kind == "oauth" ? "Not signed in. I can’t think without it" : "No key. I can’t think without one" }
            return choice.subtitle
        }
    }
}

/// A folder in the providers folder that isn't a usable plugin, and why, in one line.
struct InvalidPluginRow: View {
    let plugin: PluginInfo
    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: "exclamationmark.circle.fill").foregroundStyle(Color(nsColor: .systemOrange))
                .font(.system(size: 13)).frame(width: 16).accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 6) {
                    Text(plugin.id).font(.system(size: 13, weight: .semibold)).foregroundStyle(Theme.text)
                    Text("Can’t be used").font(.system(size: 12)).foregroundStyle(Theme.text2)
                }
                Text(plugin.reason).font(.system(size: 12)).foregroundStyle(Theme.text2)
                    .lineLimit(1).truncationMode(.tail)
                    .help(plugin.reason)
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 14).frame(height: 52)
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(plugin.id): can’t be used. \(plugin.reason)")
    }
}

/// "Add a provider…" (the folder and the guide) and "Reload", under the plugins.
struct AddProviderRow: View {
    @ObservedObject var model: SettingsModel
    var body: some View {
        HStack(spacing: 8) {
            VStack(alignment: .leading, spacing: 1) {
                Text("Provider plugins").font(.system(size: 13)).foregroundStyle(Theme.text)
                Text(model.plugins.isEmpty && model.invalidPlugins.isEmpty ? "Add any other AI with a small file" : "Changed a plugin? Reload")
                    .font(.system(size: 12)).foregroundStyle(Theme.text2)
            }
            Spacer(minLength: 8)
            Button("Add a provider…", action: model.addProvider).buttonStyle(PillButton(height: 28))
                .accessibilityHint("Opens the providers folder and the guide to writing one")
            Button(model.reloadingPlugins ? "Reloading…" : "Reload", action: model.reloadPlugins)
                .buttonStyle(PillButton(height: 28))
                .disabled(model.reloadingPlugins)
                .accessibilityHint("Reads the providers folder again")
        }
        .padding(.horizontal, 14).padding(.vertical, 9).frame(minHeight: 52)
    }
}
