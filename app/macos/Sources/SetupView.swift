import SwiftUI

/// The first-run window: 600 x 620, one step at a time, a normal Mac window with system type and
/// controls (docs/design/overlay-v3.md section 0, the "Whole product" board).
struct SetupView: View {
    static let size = CGSize(width: 600, height: 620)

    @ObservedObject var model: SetupModel
    var size = SetupView.size  // the pictures draw a taller one to show every row
    @Environment(\.accessibilityReduceMotion) private var still

    var body: some View {
        VStack(spacing: 0) {
            Stepper(step: model.step, revisit: model.revisit)
                .padding(.horizontal, 30).padding(.top, 36).padding(.bottom, 10)
            Rectangle().fill(Theme.hairline).frame(height: 0.5).opacity(0.7)
            ScrollViewReader { scroller in
                ScrollView {
                    content
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.horizontal, 44).padding(.top, 22).padding(.bottom, 20)
                }
                .scrollBounceBehavior(.basedOnSize)
                // the AI chosen (with the arrow keys, or before) is never left below the fold
                .onAppear { if model.step == .ai { scroller.scrollTo(model.chosenRow) } }
                .onChange(of: model.chosenRow) { _, row in
                    guard model.step == .ai else { return }
                    withAnimation(still ? nil : .easeOut(duration: 0.2)) { scroller.scrollTo(row) }
                }
            }
            HStack(spacing: 8) {
                Text(model.step == .end ? "All \(SetupStep.shown.count) steps done"
                     : "Step \(model.step.rawValue + 1) of \(SetupStep.shown.count)")
                    .font(.system(size: 12)).foregroundStyle(Theme.text2).monospacedDigit()
                    .accessibilityHidden(true)  // the stepper says it
                Spacer()
                buttons
            }
            .padding(.horizontal, 24).padding(.bottom, 22).padding(.top, 12)
            arrowKeys
        }
        .frame(width: size.width, height: size.height)
        .background(Theme.windowBg)
        .opacity(model.leaving ? 0 : 1)
        .animation(still ? nil : .easeOut(duration: 0.3), value: model.leaving)
        .ignoresSafeArea()
    }

    @ViewBuilder private var content: some View {
        switch model.step {
        case .hello: HelloStep()
        case .ai: AIStep(model: model)
        case .speech: SpeechStep(model: model)
        case .permissions: PermissionsStep(model: model)
        case .shortcut: ShortcutStep(model: model)
        case .tryIt: TryStep(model: model)
        case .end: EndStep(model: model)
        }
    }

    private var buttons: some View {
        HStack(spacing: 8) {
            if model.step == .tryIt, !model.canContinue {
                Button("Skip this") { model.finish() }.buttonStyle(LinkButton()).padding(.trailing, 6)
            }
            if model.step != .hello, model.step != .end {
                Button("Back") { model.back() }.buttonStyle(PillButton())
            }
            Button(mainTitle) { model.next() }
                .buttonStyle(PillButton(main: true))
                .disabled(!model.canContinue)
                .keyboardShortcut(model.canContinue ? .defaultAction : nil)
        }
    }

    private var mainTitle: String {
        switch model.step {
        case .hello: return "Let’s go"
        case .tryIt, .end: return "Finish"
        default: return "Continue"
        }
    }

    /// Up and down walk the radio rows, as they do in a system radio group.
    @ViewBuilder private var arrowKeys: some View {
        if model.step == .ai || model.step == .speech {
            Group {
                Button("") { model.step(by: -1) }.keyboardShortcut(.upArrow, modifiers: [])
                Button("") { model.step(by: 1) }.keyboardShortcut(.downArrow, modifiers: [])
            }
            .buttonStyle(.plain).opacity(0).frame(width: 0, height: 0).accessibilityHidden(true)
        }
    }
}

// MARK: - pieces

/// Where you are in setup: each step named, with done (a tick), now (filled) and next (an empty
/// ring), joined by a line that fills as you go. A step already done can be opened again.
/// System accent colour, not Coral: this is the Mac's window, not TezDive's own thing.
struct Stepper: View {
    let step: SetupStep
    var revisit: (SetupStep) -> Void = { _ in }

    var body: some View {
        let steps = SetupStep.shown
        HStack(alignment: .top, spacing: 0) {
            ForEach(Array(steps.enumerated()), id: \.element) { i, s in
                let done = s.rawValue < step.rawValue, now = s == step
                VStack(spacing: 6) {
                    ZStack {
                        HStack(spacing: 0) {
                            line(i == 0 ? nil : s.rawValue <= step.rawValue)
                            line(i == steps.count - 1 ? nil : steps[i + 1].rawValue <= step.rawValue)
                        }
                        if done, step != .end {
                            Button { revisit(s) } label: { node(i + 1, done: done, now: now) }
                                .buttonStyle(.plain).help("Back to \(s.label)").accessibilityHidden(true)
                        } else {
                            node(i + 1, done: done, now: now)
                        }
                    }
                    .frame(height: 24)
                    Text(s.label)
                        .font(.system(size: 11.5, weight: now ? .semibold : .regular))
                        .foregroundStyle(now ? Theme.text : done ? Theme.text2 : Color(nsColor: .tertiaryLabelColor))
                        .lineLimit(1).fixedSize()
                }
                .frame(maxWidth: .infinity)
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Setup progress")
        .accessibilityValue(step == .end ? "All steps done"
                            : "Step \(step.rawValue + 1) of \(steps.count): \(step.label)")
    }

    /// Half the line between two steps; nil where there is none (before the first, after the last).
    @ViewBuilder private func line(_ reached: Bool?) -> some View {
        Rectangle()
            .fill(reached == nil ? Color.clear : reached! ? Color.accentColor : Color(nsColor: .separatorColor))
            .frame(height: 2)
    }

    @ViewBuilder private func node(_ n: Int, done: Bool, now: Bool) -> some View {
        ZStack {
            if done {
                Circle().fill(Color.accentColor)
                Image(systemName: "checkmark").font(.system(size: 10.5, weight: .bold)).foregroundStyle(.white)
            } else if now {
                Circle().fill(Theme.windowBg)
                Circle().strokeBorder(Color.accentColor, lineWidth: 2)
                Text("\(n)").font(.system(size: 11.5, weight: .bold)).foregroundStyle(Color.accentColor)
            } else {
                Circle().fill(Theme.windowBg)
                Circle().strokeBorder(Color(nsColor: .tertiaryLabelColor), lineWidth: 1.2)
                Text("\(n)").font(.system(size: 11, weight: .medium)).foregroundStyle(Theme.text2)
            }
        }
        .frame(width: 22, height: 22)
        .background(Circle().fill(Theme.windowBg).frame(width: 28, height: 28))  // a gap in the line
        .contentShape(Circle())
    }
}

/// The app icon, title and line under it, centred, as the first page of a Mac app's setup.
private struct Heading: View {
    let title: String
    var subtitle: String?
    var icon: CGFloat = 0
    var body: some View {
        VStack(spacing: 6) {
            if icon > 0, let image = Theme.appIcon {
                Image(nsImage: image).resizable().frame(width: icon, height: icon).padding(.bottom, 10)
                    .accessibilityHidden(true)
            }
            Text(title).font(.system(size: 24, weight: .bold)).tracking(-0.3).foregroundStyle(Theme.text)
                .multilineTextAlignment(.center)
                .accessibilityAddTraits(.isHeader)
            if let subtitle {
                Text(subtitle).font(.system(size: 14)).foregroundStyle(Theme.text2).multilineTextAlignment(.center)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity)
        .padding(.bottom, 4)
    }
}

/// TezDive's own words in a step.
private struct Voice: View {
    let text: String
    var quiet = false
    var centred = false
    init(_ text: String, quiet: Bool = false, centred: Bool = false) { (self.text, self.quiet, self.centred) = (text, quiet, centred) }
    var body: some View {
        Text(text).font(.system(size: quiet ? 13 : 15)).lineSpacing(quiet ? 2 : 3)
            .foregroundStyle(quiet ? Theme.text2 : Theme.text)
            .multilineTextAlignment(centred ? .center : .leading)
            .fixedSize(horizontal: false, vertical: true)
    }
}

// MARK: - steps

private struct HelloStep: View {
    var body: some View {
        VStack(spacing: 18) {
            Heading(title: "Hello, I’m TezDive.", icon: 112)
            VStack(spacing: 10) {
                Voice("Say what you want. I click and type in your own apps, and I start while you’re still talking.", centred: true)
                Voice("Move the mouse and I stop. Before I send, pay or delete anything, I count down from 10: say “no” to stop me.", quiet: true, centred: true)
            }
            .frame(width: 420)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 36)
    }
}

private struct AIStep: View {
    @ObservedObject var model: SetupModel

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Heading(title: "Who does the thinking?", subtitle: "TezDive needs an AI behind it. Pick one.")
            RowGroup {
                ChatGPTRow(model: model).id("chatgpt")
                ForEach(Provider.ais) { p in
                    Hairline()
                    AIRow(model: model, entry: model.entries[p]!).id("key:\(p.rawValue)")
                    if p == .anthropic {
                        Hairline()
                        SetupClaudeCodeRow(model: model, choice: model.claudeCode).id("claude-code")
                        Hairline()
                        ClaudeCodeRow(services: model.services)
                    }
                }
                ForEach(model.plugins) { p in
                    Hairline()
                    SetupPluginRow(model: model, choice: p).id("plugin:\(p.id)")
                }
            }
            if !model.chatGPTWelcome {  // room for the welcome, once; the row says the same about OpenAI
                Voice("Your words, and what the app in front shows, go to the AI you pick.", quiet: true).padding(.horizontal, 4)
            }
        }
    }
}

private struct AIRow: View {
    @ObservedObject var model: SetupModel
    @ObservedObject var entry: KeyEntry

    var body: some View {
        let p = entry.provider, chosen = model.ai == p && !model.chatGPTSelected && !model.claudeCodeSelected && model.pluginSelected == nil
        ChoiceRow(title: p.title, subtitle: p.subtitle, chosen: chosen, small: !chosen,
                  choose: { model.choose(p) },
                  side: {
                      if entry.isSaved { Tick().accessibilityHidden(false).accessibilityLabel("Connected") } else if !chosen {
                          Text(p == .anthropic ? "API key" : "API key · newer here").font(.system(size: 12)).foregroundStyle(Theme.text2)
                              .accessibilityHidden(true)
                      }
                  },
                  extra: {
                      KeyField(entry: entry, open: model.services.open, canReplace: true) { model.move(entry.text.trimmed, from: p, to: $0) }
                  })
    }
}

private struct ChatGPTRow: View {
    @ObservedObject var model: SetupModel

    var body: some View {
        let chosen = model.chatGPTSelected
        ChoiceRow(title: "ChatGPT", subtitle: "Use your ChatGPT plan. No key, nothing to pay TezDive",
                  chosen: chosen, small: !chosen, choose: model.chooseChatGPT,
                  side: {
                      if model.chatGPT == .signedIn { Tick().accessibilityHidden(false).accessibilityLabel("Signed in") } else if !chosen {
                          Text("Sign in").font(.system(size: 12)).foregroundStyle(Theme.text2).accessibilityHidden(true)
                      }
                  },
                  extra: {
                      VStack(alignment: .leading, spacing: 9) {
                          switch model.chatGPT {
                          case .off:
                              note("Your words, and what the app in front shows, go to OpenAI on your plan. The sign-in stays in this Mac’s keychain.")
                              Button("Continue with ChatGPT") { model.signInToChatGPT() }.buttonStyle(PillButton(main: true))
                          case .waiting:
                              HStack(spacing: 8) {
                                  ProgressView().controlSize(.small).accessibilityHidden(true)
                                  note("Finish signing in in your browser. I’ll notice when you’re done.")
                              }
                              HStack(spacing: 8) {
                                  Button("Open the browser again") { model.signInToChatGPT() }.buttonStyle(PillButton())
                                  Button("Cancel", action: model.cancelChatGPT).buttonStyle(PillButton())
                              }
                          case .checking:
                              HStack(spacing: 8) {
                                  ProgressView().controlSize(.small).accessibilityHidden(true)
                                  note("Signed in. Checking your plan…")
                              }
                              .frame(height: 20)
                          case .signedIn:
                              note(model.chatGPTEmail.map { "Signed in as \($0). Using ChatGPT plan." } ?? "Signed in. Using ChatGPT plan.")
                              if model.chatGPTWelcome {
                                  ChatGPTWelcome(open: model.services.open, dismiss: model.dismissChatGPTWelcome)
                              } else {
                                  Button("Manage usage") { model.services.open(ChatGPTAuth.usagePage) }.buttonStyle(LinkButton())
                              }
                          case .failed(let words):
                              Trouble(words)
                              Button("Try again") { model.signInToChatGPT() }.buttonStyle(PillButton())
                          }
                      }
                      .padding(.bottom, 14)
                  })
    }
}

private struct SpeechStep: View {
    @ObservedObject var model: SetupModel

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Heading(title: "How should I hear you?", subtitle: "You can change this later.")
            RowGroup {
                if model.services.appleSpeech {
                    ChoiceRow(title: "On this Mac", subtitle: "Apple’s own. Private and free, no key",
                              chosen: !model.usesSoniox, small: false, choose: model.chooseApple,
                              side: { EmptyView() },
                              extra: {
                                  note("Your voice stays on this Mac. Only the words go to the AI you picked. The first time, macOS may fetch its speech model.")
                                      .padding(.bottom, 14)
                              })
                    Hairline()
                }
                SonioxRow(model: model, entry: model.entries[.soniox]!)
            }
        }
    }
}

private func note(_ text: String) -> some View {
    Text(text).font(.system(size: 12.5)).foregroundStyle(Theme.text2).lineSpacing(2)
        .fixedSize(horizontal: false, vertical: true)
}

private struct SonioxRow: View {
    @ObservedObject var model: SetupModel
    @ObservedObject var entry: KeyEntry

    var body: some View {
        ChoiceRow(title: "Soniox", subtitle: Provider.soniox.subtitle, chosen: model.usesSoniox, small: false,
                  choose: { model.choose(.soniox) },
                  side: { if entry.isSaved { Tick() } },
                  extra: {
                      VStack(alignment: .leading, spacing: 9) {
                          note("While I’m listening, Soniox gets your microphone audio, the names of your installed apps and your own list of words I get wrong.")
                          KeyField(entry: entry, open: model.services.open, canReplace: true)
                      }
                  })
    }
}

/// One permission per screen: the four as a row of dots with their own live ticks (the one on
/// screen outlined), and below it that one permission: why, the button, and a tick the moment
/// System Settings says yes (SetupModel.look, once a second). Continue goes to the next one.
private struct PermissionsStep: View {
    @ObservedObject var model: SetupModel

    var body: some View {
        let p = model.permission
        VStack(alignment: .leading, spacing: 16) {
            Heading(title: "A few things only you can allow",
                    subtitle: "One at a time. macOS asks about each one, and you can change your mind in System Settings.")
            HStack(spacing: 8) {
                ForEach(Array(Permission.allCases.enumerated()), id: \.element) { i, q in chip(q, i) }
            }
            card(p)
        }
    }

    /// A permission in the row: its icon, its name and a tick once allowed; the one on screen is outlined.
    private func chip(_ p: Permission, _ i: Int) -> some View {
        let ok = model.isAllowed(p), now = model.page == i
        let shape = RoundedRectangle(cornerRadius: 10, style: .continuous)
        return Button { if i < model.page { model.show(i) } } label: {
            VStack(spacing: 6) {
                ZStack(alignment: .bottomTrailing) {
                    PermissionIcon(permission: p)
                    if ok { Tick(size: 13).background(Circle().fill(Theme.windowBg)).offset(x: 5, y: 4) }
                }
                Text(p.title).font(.system(size: 11.5, weight: now ? .semibold : .regular))
                    .foregroundStyle(ok || now ? Theme.text : Theme.text2).lineLimit(1).minimumScaleFactor(0.85)
                Text(ok ? "Allowed" : now ? "Now" : p.isOptional ? "Optional" : i < model.page ? "Not yet" : "Next")
                    .font(.system(size: 10.5)).foregroundStyle(Theme.text2)
            }
            .frame(maxWidth: .infinity).padding(.vertical, 10)
            .background(shape.fill(Theme.group))
            .overlay(shape.strokeBorder(now ? Color.accentColor : Theme.hairline.opacity(0.6), lineWidth: now ? 1.5 : 0.5))
            .contentShape(shape)
        }
        .buttonStyle(.plain)
        .disabled(i > model.page)
        .accessibilityLabel(p.title)
        .accessibilityValue(ok ? "Allowed" : "Not allowed yet")
    }

    @ViewBuilder private func card(_ p: Permission) -> some View {
        let reopen = p == .screenRecording && model.needsReopen, ok = model.isAllowed(p)
        RowGroup {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 10) {
                    PermissionIcon(permission: p)
                    Text(p.title + (p.isOptional ? " (optional)" : "")).font(.system(size: 15, weight: .semibold))
                        .foregroundStyle(Theme.text).accessibilityAddTraits(.isHeader)
                    Spacer()
                    Text("\(model.page + 1) of \(Permission.allCases.count)").font(.system(size: 12)).foregroundStyle(Theme.text2)
                        .monospacedDigit()
                }
                Text(p.why).font(.system(size: 13)).foregroundStyle(Theme.text).fixedSize(horizontal: false, vertical: true)
                if ok {
                    HStack(spacing: 8) {
                        Tick()
                        Text("Allowed").font(.system(size: 13.5, weight: .semibold)).foregroundStyle(Theme.text)
                    }
                    .frame(height: 30)
                    .accessibilityElement(children: .combine)
                } else if reopen {
                    note("macOS wants me to close and open again for this one. We’ll come back to this page.")
                    main("Reopen TezDive", model.onReopen)
                } else if model.asked.contains(p) {
                    note("macOS only asks once, so now it’s a switch in System Settings. Find TezDive in the list and turn it on. The tick here appears as soon as you do.")
                    SwitchHint()
                    HStack(spacing: 8) {
                        main("Open System Settings") { model.services.openPermissionPage(p) }
                        if p == .screenRecording {  // macOS may not tell a running app that it was switched on
                            Button("It’s on. Reopen TezDive", action: model.onReopen).buttonStyle(PillButton())
                        }
                    }
                } else {
                    main(p.askLabel) { model.ask(p) }
                }
                if p.isOptional, !ok {
                    note("You can go on without it.")
                }
            }
            .padding(16)
        }
    }

    private func main(_ title: String, _ action: @escaping () -> Void) -> some View {
        Button(title, action: action).buttonStyle(PillButton(main: true))
            .keyboardShortcut(model.canContinue ? nil : .defaultAction)
    }
}

/// A picture of the switch to look for. Not a control.
private struct SwitchHint: View {
    var body: some View {
        HStack(spacing: 10) {
            if let icon = Theme.appIcon {
                Image(nsImage: icon).resizable().frame(width: 26, height: 26)
            }
            Text("TezDive").font(.system(size: 13)).foregroundStyle(Theme.text)
            Spacer()
            SwitchPicture(on: true)
        }
        .padding(.horizontal, 10).frame(width: 270, height: 34)
        .background(RoundedRectangle(cornerRadius: 8, style: .continuous).fill(Theme.windowBg))
        .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).strokeBorder(Theme.hairline, lineWidth: 0.5))
        .accessibilityHidden(true)
    }
}

private struct ShortcutStep: View {
    @ObservedObject var model: SetupModel

    var body: some View {
        VStack(spacing: 16) {
            Heading(title: "How will you call me?", subtitle: "Press it once and I listen. Press it again and I’m off.")
            HStack(spacing: 8) {
                ForEach(Array(model.shortcut.caps.enumerated()), id: \.offset) { _, cap in KeyCap(text: cap) }
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 18)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("The shortcut is \(model.shortcut.spoken)")
            if let problem = model.shortcutProblem {
                VStack(spacing: 12) {
                    Trouble(problem).frame(maxWidth: 440)
                    HStack(spacing: 8) {
                        Button("Use \(other.label)") { model.use(other) }.buttonStyle(PillButton())
                        Button("Tap right ⌥ twice") { model.use(.rightOptionTwice) }.buttonStyle(PillButton())
                    }
                }
            } else if model.shortcutChecked {
                HStack(spacing: 9) {
                    Tick()
                    Voice("That works. Press another one if you’d rather use that.", quiet: true, centred: true)
                }
            } else {
                Voice("Press it now to check, or press another one to use that.", quiet: true, centred: true)
            }
        }
    }

    private var other: Shortcut { model.shortcut == .second ? .standard : .second }
}

private struct KeyCap: View {
    let text: String
    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 10, style: .continuous)
        Text(text == "Space" ? "space" : text)
            .font(.system(size: 18, weight: .medium)).foregroundStyle(Theme.text)
            .padding(.horizontal, 14)
            .frame(minWidth: text == "Space" ? 150 : 50).frame(height: 50)
            .background(shape.fill(Theme.group))
            .overlay(shape.strokeBorder(Theme.hairline, lineWidth: 0.5))
            .shadow(color: .black.opacity(0.12), radius: 0, y: 1)
    }
}

private struct TryStep: View {
    @ObservedObject var model: SetupModel

    var body: some View {
        VStack(spacing: 16) {
            switch model.trying {
            case .silent, .deaf: quiet
            case .notQuite(let words):
                Heading(title: "Not quite")
                Voice("I heard “\(words)”, but Notes didn’t open.", centred: true).frame(width: 440)
                HStack(spacing: 8) {
                    Button("Try again", action: model.startTrying).buttonStyle(PillButton(main: true))
                    Button("See what happened", action: model.onOpenLog).buttonStyle(PillButton())
                }
            case .noCore:
                Heading(title: "Not quite")
                Voice("I couldn’t get started. If trying again doesn’t help, open TezDive again from your Applications folder.",
                      centred: true)
                    .frame(width: 440)
                HStack(spacing: 8) {
                    Button("Try again", action: model.startTrying).buttonStyle(PillButton(main: true))
                    Button("See what happened", action: model.onOpenLog).buttonStyle(PillButton())
                }
            default:
                Heading(title: "Let’s go round the block")
                VStack(spacing: 8) {
                    Voice(model.shortcut.isDoubleTap ? "Tap right ⌥ twice and say" : "Press \(model.shortcut.label) and say",
                          quiet: true, centred: true)
                    Text("Open Notes and write\n“hello from the back seat”.").font(.system(size: 22, weight: .semibold)).lineSpacing(3)
                        .multilineTextAlignment(.center).foregroundStyle(Theme.text)
                }
                .frame(maxWidth: .infinity)
                .padding(.vertical, 22)
                .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Theme.group))
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    RoundedRectangle(cornerRadius: 1).fill(Theme.coral).frame(width: 2, height: 14).offset(y: 2)
                        .accessibilityHidden(true)  // the caret, in TezDive's coral as on the screen
                    Voice(progress, quiet: true)
                }
                .padding(.top, 4)
                .frame(maxWidth: 440)
            }
        }
    }

    private var progress: String {
        switch model.trying {
        case .gettingReady: return "Getting ready. This can take a moment the first time"
        case .listening: return "Listening. Say it now"
        case .heard(let words): return "“\(words)”"
        default: return "Waiting for the shortcut"
        }
    }

    @ViewBuilder private var quiet: some View {
        Heading(title: "Let’s go round the block")
        Voice(model.trying == .deaf
              ? "I can’t hear: no sound reaches me. Another app may be holding the microphone, or it’s switched off."
              : "I’m listening, but I haven’t heard you yet.", quiet: true, centred: true)
            .frame(width: 440)
        RowGroup {
            HStack(spacing: 12) {
                Image(systemName: "mic").font(.system(size: 14, weight: .medium)).foregroundStyle(Theme.text)
                    .frame(width: 28, height: 28)
                    .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(Theme.windowBg))
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Microphone").font(.system(size: 12, weight: .medium)).foregroundStyle(Theme.text2)
                    Text(model.services.microphone()).font(.system(size: 13.5)).foregroundStyle(Theme.text)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 14).padding(.vertical, 10)
            .accessibilityElement(children: .combine)
        }
        .frame(width: 360)
        HStack(spacing: 8) {
            Button("Try again", action: model.startTrying).buttonStyle(PillButton(main: true))
            Button("Use another microphone") { model.services.open(Services.soundInputPage) }.buttonStyle(PillButton())
        }
    }
}

private struct EndStep: View {
    @ObservedObject var model: SetupModel

    var body: some View {
        VStack(spacing: 18) {
            Heading(title: "That was you and me.", icon: 88)
            if case .worked(let sentence) = model.trying { Voice(sentence, centred: true).frame(width: 420) }
            RowGroup {
                HStack(spacing: 12) {
                    if let glyph = Theme.glyph("listening") {
                        Image(nsImage: glyph).renderingMode(.template).foregroundStyle(Theme.text).accessibilityHidden(true)
                            .frame(width: 28, height: 28)
                            .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(Theme.windowBg))
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text("I’m in the menu bar when you need me").font(.system(size: 13.5, weight: .semibold)).foregroundStyle(Theme.text)
                        Text("Next time, try “show me how to…” and I’ll point instead of clicking.")
                            .font(.system(size: 12.5)).foregroundStyle(Theme.text2).fixedSize(horizontal: false, vertical: true)
                    }
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 14).padding(.vertical, 12)
                .accessibilityElement(children: .combine)
            }
            .frame(width: 440)
        }
        .frame(maxWidth: .infinity)
        .padding(.top, 24)
    }
}

/// The SF Symbol for a permission in a small tile, as System Settings shows it.
private struct PermissionIcon: View {
    let permission: Permission
    var body: some View {
        Image(systemName: symbol).font(.system(size: 14, weight: .medium)).foregroundStyle(Theme.text)
            .frame(width: 28, height: 28)
            .background(RoundedRectangle(cornerRadius: 7, style: .continuous).fill(Theme.windowBg))
            .overlay(RoundedRectangle(cornerRadius: 7, style: .continuous).strokeBorder(Theme.hairline.opacity(0.6), lineWidth: 0.5))
            .accessibilityHidden(true)
    }

    private var symbol: String {
        switch permission {
        case .microphone: return "mic"
        case .accessibility: return "accessibility"
        case .screenRecording: return "rectangle.dashed.badge.record"
        case .inputMonitoring: return "computermouse"
        }
    }
}
