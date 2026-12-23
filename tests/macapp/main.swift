// Checks for the logic behind TezDive.app's windows. Built by test_macapp.py together with
// app/macos/Sources (without its main.swift). No window, Keychain, network, sound or permission.
import AppKit

var failures = 0
func check(_ ok: Bool, _ what: String, line: Int = #line) {
    if !ok { failures += 1; print("FAILED line \(line): \(what)") }
}
func wait(_ s: Double) { RunLoop.main.run(until: Date().addingTimeInterval(s)) }

let suite = "dev.tezdive.macapp-tests.\(getpid())"
let defaults = UserDefaults(suiteName: suite)!
var keys: [Provider: String] = [:]
var granted: Set<Permission> = []
var refused: Set<Permission> = []
var answer: KeyCheck? = KeyCheck(ok: true)
var asked: [(Provider, String)] = []
var pending: ((KeyCheck) -> Void)?
var keychainWorks = true
var services = Services(
    key: { keys[$0] }, saveKey: { if keychainWorks { keys[$0] = $1 }; return keychainWorks }, deleteKey: { keys[$0] = nil },
    checkKey: { p, k, done in asked.append((p, k)); if let answer { done(answer) } else { pending = done } },
    granted: { granted.contains($0) }, refused: { refused.contains($0) }, ask: { _ in }, openPermissionPage: { _ in },
    open: { _ in }, microphone: { "test" }, appleSpeech: true, defaults: defaults)

// --- a key: what each answer says, and that only a working one is saved
let claude = KeyEntry(.anthropic, services)
for (reason, words) in [("wrong-key", "isn’t valid"), ("no-credit", "no credit left"), ("offline", "No internet"),
                        ("other", "It may be them"), ("something new", "It may be them")] {
    answer = KeyCheck(ok: false, reason: reason, message: "raw")
    claude.text = "sk-ant-\(reason)"
    claude.check()
    check(claude.words?.contains(words) == true, "\(reason) says: \(claude.words ?? "nothing")")
    check(keys[.anthropic] == nil && claude.text == "sk-ant-\(reason)", "\(reason): not saved, still in the field")
}
answer = KeyCheck(ok: true)
keychainWorks = false
claude.text = "  sk-ant-good\n"
claude.check()
check(!claude.isSaved && claude.words?.contains("keychain") == true, "a refused Keychain is said")

// --- a key deleted in Settings stays deleted, though secrets.env still has one
let secrets = ["OPENAI_API_KEY": "from-file", "SONIOX_API_KEY": "from-file", "OTHER": "x"]
func given(_ saved: [String: String] = [:]) -> [String: String] {
    Core.withKeys(["OPENAI_API_KEY": "from-env", "PATH": "p"], file: secrets, deleted: DeletedKeys.names(defaults)) { saved[$0] }
}
check(given()["OPENAI_API_KEY"] == "from-file", "the file's key is used")
DeletedKeys.mark("OPENAI_API_KEY", true, defaults)
check(given() == ["SONIOX_API_KEY": "from-file", "OTHER": "x", "PATH": "p"], "a deleted key is not: \(given().keys)")
check(given(["OPENAI_API_KEY": "new"])["OPENAI_API_KEY"] == "new", "a key saved in the app wins")
DeletedKeys.mark("OPENAI_API_KEY", false, defaults)
check(given()["OPENAI_API_KEY"] == "from-file", "saving a key forgets the deletion")
keychainWorks = true
claude.check()
check(claude.isSaved && keys[.anthropic] == "sk-ant-good" && claude.text.isEmpty, "a working key is trimmed, saved and cleared")
claude.replace()
check(!claude.isSaved && keys[.anthropic] == "sk-ant-good", "the old key stays while a new one is typed")
claude.keepOld()
check(claude.isSaved, "and can be kept")

// an answer about an older text does not count; a pasted key is checked by itself
answer = nil
claude.replace()
claude.text = "sk-ant-first"
claude.check()
claude.text = "sk-ant-second-and-long-enough"
pending?(KeyCheck(ok: true))
check(!claude.isSaved, "a late answer about the old text is dropped")
answer = KeyCheck(ok: true)
wait(0.7)
check(asked.last?.1 == "sk-ant-second-and-long-enough" && claude.isSaved, "a pasted key is checked without a button")

// --- the steps
keys = [:]
let model = SetupModel(services)
check(model.step == .hello && model.canContinue, "starts at hello")
model.next()
check(model.step == .ai && !model.canContinue, "no going on without an AI")
model.next()
check(model.step == .ai, "next does nothing then")
model.choose(.openai)
model.entries[.openai]!.text = "sk-ant-pasted-in-the-wrong-row"
model.entries[.openai]!.check()
check(model.entries[.openai]!.phase == .belongsTo(.anthropic), "another company's key is recognised")
model.move(model.entries[.openai]!.text, from: .openai, to: .anthropic)
check(model.ai == .anthropic && model.aiWorks, "and moved to its row")
model.choose(.openrouter)
model.entries[.openrouter]!.text = "sk-or-good"
model.entries[.openrouter]!.check()
model.next()
check(defaults.string(forKey: "planner") == "openrouter:anthropic/claude-sonnet-5.5"
      && defaults.string(forKey: "talker")?.hasPrefix("openrouter:") == true, "planner and talker follow the chosen AI")
check(model.step == .speech && !model.usesSoniox && model.canContinue, "on this Mac needs nothing")
model.choose(.soniox)
check(!model.canContinue, "Soniox needs its key")
model.chooseApple()
model.next()
check(defaults.string(forKey: "speech") == "apple", "the speech choice is kept")
check(model.step == .permissions && model.permission == .microphone && !model.canContinue, "the microphone has the first screen")
granted = [.microphone]
model.look()
check(model.isAllowed(.microphone) && model.canContinue && model.permission == .microphone, "its tick follows System Settings")
model.next()
check(model.step == .permissions && model.permission == .accessibility && !model.canContinue, "Continue: the next permission, on its own screen")
refused = [.accessibility]
model.look()
check(model.asked.contains(.accessibility), "a refusal shows the way through System Settings")
model.back()
check(model.step == .permissions && model.permission == .microphone, "Back: the one before")
model.next()
granted = [.microphone, .accessibility, .screenRecording]
model.look()
model.next()
check(model.needsReopen && !model.canContinue && model.permission == .screenRecording, "screen recording needs a restart")
let again = SetupModel(services)  // as after "Reopen TezDive"
check(again.step == .permissions && again.permission == .screenRecording && !again.needsReopen && again.canContinue,
      "setup comes back to the same screen and goes on")
again.next()
check(again.permission == .inputMonitoring && again.canContinue, "the optional one can be passed")
let before26 = { () -> SetupModel in var s = services; s.appleSpeech = false; return SetupModel(s) }()
check(before26.usesSoniox, "before macOS 26 there is only Soniox")
keys[.soniox] = "soniox-key"
defaults.removeObject(forKey: "speech")
check(!SetupModel(services).usesSoniox, "with a Soniox key and no choice yet, on this Mac comes first")
keys[.soniox] = nil

// --- the shortcut
again.next()
let cmdC = Shortcut(keyCode: 8, modifiers: 256, key: "C")
again.use(cmdC)
check(again.shortcut == .standard && again.shortcutProblem != nil && again.canContinue, "⌘C is refused, the old one still works")
check(Shortcut(keyCode: 8, modifiers: 0, key: "C").refusal != nil && Shortcut.standard.refusal == nil
      && Shortcut.second.refusal == nil && Shortcut(keyCode: 49, modifiers: 2048, key: "Space").refusal == nil, "which ones are sensible")
again.setShortcut = { _ in false }
again.use(.second)
check(!again.canContinue && Shortcut.saved(in: defaults) == .standard, "a taken one is not kept")
again.setShortcut = { _ in true }
again.use(.second)
check(again.canContinue && Shortcut.saved(in: defaults) == .second, "a free one is")
check(Shortcut.standard.label == "⌃⌥Space" && Shortcut.standard.menuKey == " ", "how it is written")

// --- the first request
var started = 0
again.onStartCore = { started += 1 }
again.next()
check(again.step == .tryIt && started == 1 && again.trying == .gettingReady, "the core is started for the try")
again.coreSays("off")
check(again.trying == .waiting, "ready: waiting for the shortcut")
again.coreSays("listening")
again.heard("Open Notes")
again.coreSays("working")
again.coreSays("listening")
wait(1)
check(again.trying == .notQuite("Open Notes") && again.canContinue, "Notes did not open: said so, with a way on")
again.startTrying()
again.coreSays("off")
again.cannotHear()
check(again.trying == .deaf, "no sound")
again.coreSays("listening")
again.heard("Open Notes")
again.coreSays("working")
again.notesIsOpen()
again.measured(talked: 3100, opened: 1200)
again.coreSays("listening")
wait(1)
check(again.step == .end && again.trying == .worked("You talked for 3 seconds. I had Notes open after 1."), "it worked, with the measured numbers")
check(SetupModel.sentence((2000, 2500)) == "Notes was open half a second after you stopped.", "late by half a second")
check(SetupModel.sentence(nil) == "You said it, and Notes is open.", "no numbers: none made up")
again.startTrying()
again.coreSays("stopped")
defaults.removePersistentDomain(forName: suite)

check(SetupModel.heard(in: "heard \"Open \"My Notes\"\" -> act") == "Open \"My Notes\"", "words out of a log line")
check(SetupModel.heard(in: "heard step 2 \"write hello\" -> act") == "write hello", "and out of a step's")
check(SetupModel.heard(in: "live mode ON: listening") == nil, "not out of others")

// --- Continue with ChatGPT: the OAuth arithmetic (OpenAI's open-source Sign in with ChatGPT contract)
func until(_ seconds: Double = 5, _ ok: () -> Bool) -> Bool {
    let end = Date().addingTimeInterval(seconds)
    while !ok() && Date() < end { wait(0.02) }
    return ok()
}
func jwt(_ claims: [String: Any]) -> String {
    let body = ChatGPTAuth.base64url(try! JSONSerialization.data(withJSONObject: claims))
    return "eyJ" + "hbGciOiJSUzI1NiJ9." + body + ".c2ln"  // ggignore
}
func query(_ url: URL) -> [String: String] {
    Dictionary((URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []).map { ($0.name, $0.value ?? "") }) { $1 }
}
func fields(_ body: Data) -> [String: String] {
    query(URL(string: "http://x/?" + String(data: body, encoding: .utf8)!)!)
}
let rfc7636Verifier = "dBjftJeZ4CVP" + "-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"  // ggignore
let rfc7636Challenge = "E9Melhoa2Owv" + "FrEMTJguCHaoeK1t8URWbuGJSstw-cM"  // ggignore
check(ChatGPTAuth.challenge(rfc7636Verifier) == rfc7636Challenge,
      "PKCE S256 as in RFC 7636")
let first = ChatGPTAuth.attempt(port: 1455, clientID: nil, hostID: "urn:uuid:host")
let firstURL = ChatGPTAuth.authorizeURL(first)
let asked1 = query(firstURL)
check(firstURL.absoluteString.hasPrefix("https://auth.openai.com/api/accounts/authorize?"), "the authorize page")
check(asked1["client_id"] == "dynamic_agent_client" && asked1["agent_name_hint"] == "TezDive" && asked1["login_hint"] == nil
      && asked1["ext_agent_host_id"] == "urn:uuid:host" && asked1["response_type"] == "code"
      && asked1["redirect_uri"] == "http://127.0.0.1:1455/auth/callback" && asked1["resource"] == "https://api.openai.com/v1"
      && asked1["scope"] == "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
      && asked1["code_challenge_method"] == "S256" && asked1["code_challenge"] == first.challenge
      && asked1["state"] == first.state && asked1["nonce"] == first.nonce && first.state != first.nonce, "first sign-in registers TezDive: \(asked1)")
let again2 = ChatGPTAuth.attempt(port: 50123, clientID: "oaiapp_kept", hostID: "urn:uuid:host")
let asked2 = query(ChatGPTAuth.authorizeURL(again2))
check(asked2["client_id"] == "oaiapp_kept" && asked2["agent_name_hint"] == nil && asked2["login_hint"] == nil
      && asked2["redirect_uri"] == "http://127.0.0.1:50123/auth/callback", "with a kept client id; only the port changes")

func answer(_ target: String, _ a: ChatGPTAuth.Attempt) -> String {
    switch ChatGPTAuth.read(callback: target, for: a) {
    case .success(let got): return "code \(got.code) for \(got.clientID)"
    case .failure(let p): return p.words
    }
}
check(answer("/auth/callback?code=c1&state=\(first.state)&client_id=oaiapp_new", first) == "code c1 for oaiapp_new", "the code and the issued id")
check(answer("/auth/callback?code=c1&state=other&client_id=oaiapp_new", first).contains("older sign-in"), "another attempt's answer is refused")
check(answer("/auth/callback?error=access_denied&state=\(first.state)", first) == ChatGPTAuth.notAllowed, "a refusal is not a code")
check(answer("/auth/callback?code=c1&state=\(first.state)", first).contains("registering"), "registration without an issued id")
check(answer("/auth/callback?code=c1&state=\(first.state)&client_id=dynamic_agent_client", first).contains("registering"),
      "the registration id is never kept")
check(answer("/auth/callback?code=c2&state=\(again2.state)", again2) == "code c2 for oaiapp_kept", "a later sign-in keeps its id")
check(answer("/auth/callback?code=c2&state=\(again2.state)&client_id=oaiapp_other", again2).contains("another registration"),
      "and refuses another")

let tokenJSON = { (access: String, refresh: String?, scope: String) -> Data in
    var o: [String: Any] = ["access_token": access, "token_type": "Bearer", "expires_in": 3600, "scope": scope]
    if let refresh { o["refresh_token"] = refresh }
    return try! JSONSerialization.data(withJSONObject: o)
}
if case .success(let t) = ChatGPTAuth.tokens(tokenJSON("a1", "r1", ChatGPTAuth.scopes), status: 200) {
    check(t.access == "a1" && t.refresh == "r1" && t.expiresIn == 3600 && t.scopes.contains(ChatGPTAuth.planScope), "tokens read")
} else { check(false, "tokens read") }
for code in ["invalid_grant", "refresh_token_reused", "refresh_token_expired"] {
    let bad = try! JSONSerialization.data(withJSONObject: ["error": code, "error_description": "echo r1"])
    if case .failure(let p) = ChatGPTAuth.tokens(bad, status: 400) { check(p.signInAgain && !p.words.contains("r1"), "\(code): sign in again") }
    else { check(false, "\(code) fails") }
}
if case .failure(let p) = ChatGPTAuth.tokens(nil, status: 0) { check(!p.signInAgain, "no answer is not a sign-out") } else { check(false, "no answer fails") }
let goodID = jwt(["iss": "https://auth.openai.com", "aud": "oaiapp_new", "sub": "user-1", "email": "you@example.com",
                  "nonce": first.nonce, "exp": Date().timeIntervalSince1970 + 3600])
if case .success(let who) = ChatGPTAuth.identity(goodID, first) {
    check(who.email == "you@example.com" && who.subject == "user-1", "who signed in")
} else { check(false, "a good ID token is read") }
if case .success(let who) = ChatGPTAuth.identity(nil, first) { check(who.email == nil, "no ID token: signed in, no name") }
else { check(false, "an ID token is not required (as in Mode)") }
let replayed = jwt(["iss": "https://auth.openai.com", "aud": "oaiapp_new", "sub": "user-1", "nonce": "old", "exp": 9e9])
if case .success = ChatGPTAuth.identity(replayed, first) { check(false, "another nonce is refused") }

// --- the account: a real loopback on this Mac, a pretend OpenAI, a pretend Keychain
var saved: ChatGPTRecord?
var posts: [(URL, [String: String])] = []
var tokenAnswer: (Data?, Int) = (nil, 0)
var clock = Date().timeIntervalSince1970
var opened: [URL] = []
let account = ChatGPTAccount(
    load: { saved }, store: { saved = $0; return true },
    post: { url, body, done in posts.append((url, fields(body))); let a = tokenAnswer; DispatchQueue.main.async { done(a.0, a.1) } },
    now: { clock },
    listen: { Loopback(ports: [0], path: ChatGPTAuth.path, name: "ChatGPT", answer: $0, ready: $1) })
var outcome: String?? = .none
account.signIn(open: { url in
    opened.append(url)
    let q = query(url)
    let id = jwt(["iss": "https://auth.openai.com", "aud": "oaiapp_new", "sub": "user-1", "email": "you@example.com",
                  "nonce": q["nonce"]!, "exp": clock + 3600])
    var o = try! JSONSerialization.jsonObject(with: tokenJSON("access-1", "refresh-1", ChatGPTAuth.scopes)) as! [String: Any]
    o["id_token"] = id
    tokenAnswer = (try! JSONSerialization.data(withJSONObject: o), 200)
    // the browser, after the user said yes: a GET to the loopback
    let back = URL(string: q["redirect_uri"]! + "?code=the-code&state=\(q["state"]!)&client_id=oaiapp_new")!
    URLSession.shared.dataTask(with: back) { _, _, _ in }.resume()
}) { outcome = .some($0) }
check(until { outcome != nil }, "the browser's answer arrives on the loopback")
check(outcome == .some(nil) && account.isSignedIn && account.email == "you@example.com", "signed in: \(String(describing: outcome))")
check(opened.count == 1 && posts.last?.1["code"] == "the-code" && posts.last?.1["grant_type"] == "authorization_code"
      && posts.last?.1["client_id"] == "oaiapp_new" && posts.last?.1["code_verifier"]?.count ?? 0 >= 43
      && posts.last?.1["redirect_uri"] == query(opened[0])["redirect_uri"], "the code is exchanged with the same redirect")
check(saved?.refreshToken == "refresh-1" && saved?.clientID == "oaiapp_new" && saved?.hostID.hasPrefix("urn:uuid:") == true,
      "kept in one record")
var given: (String?, String?) = (nil, nil)
account.freshToken(minimumLife: 600) { given = ($0, $1) }
check(given.0 == "access-1" && posts.count == 1, "a token with time left is given without asking")
clock += 3400
tokenAnswer = (tokenJSON("access-2", "refresh-2", ""), 200)
var answers = 0
account.freshToken(minimumLife: 600) { given = ($0, $1); answers += 1 }
account.freshToken(minimumLife: 600) { _, _ in answers += 1 }  // asked twice while refreshing: one refresh
check(until { answers == 2 }, "both callers answered")
check(given.0 == "access-2" && posts.count == 2 && posts[1].1["grant_type"] == "refresh_token" && posts[1].1["refresh_token"] == "refresh-1"
      && saved?.refreshToken == "refresh-2" && saved?.canUsePlan == true, "refreshed once; the new refresh token replaces the old")
clock += 3500
tokenAnswer = (nil, 0)
given = (nil, nil)
account.freshToken(minimumLife: 600) { given = ($0, $1) }
check(until { given.1 != nil } && account.isSignedIn, "no network: still signed in")
tokenAnswer = (try! JSONSerialization.data(withJSONObject: ["error": "refresh_token_reused"]), 400)
given = (nil, nil)
account.freshToken(minimumLife: 600) { given = ($0, $1) }
check(until { given.1 != nil } && !account.isSignedIn && saved?.clientID == "oaiapp_new" && saved?.hostID != nil,
      "a refused refresh signs out, keeping the client and host ids")
saved?.refreshToken = "refresh-3"; saved?.scopes = [ChatGPTAuth.planScope]; saved?.accessToken = "access-3"
tokenAnswer = (nil, 200)
var note: String?? = .none
account.signOut { note = .some($0) }
check(until { note != nil } && note == .some(nil) && !account.isSignedIn && saved?.accessToken == nil, "signed out")
check(posts.last?.0 == ChatGPTAuth.revokeURL && posts.last?.1["token"] == "refresh-3" && posts.last?.1["token_type_hint"] == "refresh_token",
      "the session is revoked at OpenAI")
// a second sign-in registers TezDive again, as Mode does, and may be another person
outcome = .none
account.signIn(open: { url in
    let q = query(url)
    check(q["client_id"] == "dynamic_agent_client" && q["agent_name_hint"] == "TezDive" && q["ext_agent_host_id"] == saved?.hostID,
          "every sign-in registers, from the same Mac id")
    let id = jwt(["iss": "https://auth.openai.com", "aud": "oaiapp_two", "sub": "user-2", "email": "two@example.com",
                  "nonce": q["nonce"]!, "exp": clock + 3600])
    var o = try! JSONSerialization.jsonObject(with: tokenJSON("access-x", "refresh-x", ChatGPTAuth.scopes)) as! [String: Any]
    o["id_token"] = id
    tokenAnswer = (try! JSONSerialization.data(withJSONObject: o), 200)
    URLSession.shared.dataTask(with: URL(string: q["redirect_uri"]! + "?code=c&state=\(q["state"]!)&client_id=oaiapp_two")!) { _, _, _ in }.resume()
}) { outcome = .some($0) }
check(until { outcome != nil } && outcome == .some(nil) && account.isSignedIn && account.email == "two@example.com"
      && saved?.clientID == "oaiapp_two" && saved?.refreshToken == "refresh-x", "the new account replaces the old")
// a sign-in without plan use is not a sign-in
outcome = .none
account.signIn(open: { url in
    let q = query(url)
    tokenAnswer = (tokenJSON("a", "r", "openid profile email"), 200)
    URLSession.shared.dataTask(with: URL(string: q["redirect_uri"]! + "?code=c&state=\(q["state"]!)&client_id=oaiapp_two")!) { _, _, _ in }.resume()
}) { outcome = .some($0) }
check(until { outcome != nil } && outcome == .some(ChatGPTAuth.notAllowed), "without chatgpt.tokens.use.direct it can't be used")

// --- setup: ChatGPT is the first choice, and choosing it sets the planner
let gptDefaults = UserDefaults(suiteName: suite + ".gpt")!
var gptServices = services
gptServices.defaults = gptDefaults
var gptSignedIn = false
var gptAnswer = KeyCheck(ok: true, model: "gpt-6.2-terra")
gptServices.chatGPT = ChatGPTService(isSignedIn: { gptSignedIn }, email: { gptSignedIn ? "you@example.com" : nil },
                                     signIn: { done in gptSignedIn = true; done(nil) }, cancel: {}, signOut: { gptSignedIn = false; $0(nil) },
                                     check: { $0(gptAnswer) })
keys = [:]
let gpt = SetupModel(gptServices)
gpt.go(.ai)
check(gpt.chatGPTSelected && !gpt.canContinue, "nothing set up yet: ChatGPT is chosen first, and needs a sign-in")
gpt.step(by: 1)
check(gpt.ai == .anthropic && !gpt.chatGPTSelected, "down: Claude, after ChatGPT")
gpt.step(by: -1)
check(gpt.chatGPTSelected, "up: ChatGPT again")
gptAnswer = KeyCheck(ok: false, reason: "not-eligible", message: "Your ChatGPT plan can't be used with TezDive.")
gpt.signInToChatGPT()
check(gpt.chatGPT == .failed("Your ChatGPT plan can't be used with TezDive.") && !gpt.canContinue, "a plan that can't be used is said")
gptAnswer = KeyCheck(ok: true, model: "gpt-6.2-terra")
gpt.signInToChatGPT()
check(gpt.chatGPT == .signedIn && gpt.chatGPTWelcome && gpt.canContinue, "signed in, with the welcome once")
gpt.dismissChatGPTWelcome()
gpt.next()
check(gptDefaults.string(forKey: "planner") == "chatgpt:gpt-6.2-terra" && gptDefaults.string(forKey: "talker") == "chatgpt:gpt-6.2-terra"
      && Choices(defaults: gptDefaults).usesChatGPT && gpt.step == .speech, "the plan's model is the planner")
check(!SetupModel(gptServices).chatGPTWelcome, "the welcome is not shown again")
gpt.revisit(.hello)
check(gpt.step == .hello, "the stepper opens a step already done")
gpt.revisit(.shortcut)
check(gpt.step == .hello, "but doesn't skip ahead")
check(SetupStep.shown.map(\.label) == ["Welcome", "AI", "Hearing", "Permissions", "Shortcut", "Try it"], "six named steps")
let settingsGPT = SettingsModel(gptServices)
check(settingsGPT.usesChatGPT && settingsGPT.chatGPT == .signedIn, "Settings shows ChatGPT in use")
keys[.anthropic] = "sk-ant-x"
settingsGPT.refresh()
settingsGPT.use(.anthropic)
check(!settingsGPT.usesChatGPT && gptDefaults.string(forKey: "planner") == "anthropic:claude-sonnet-5-5", "a key can replace it")
settingsGPT.useChatGPT()
check(settingsGPT.usesChatGPT && gptDefaults.string(forKey: "planner") == "chatgpt:gpt-6.2-terra", "and ChatGPT come back")
settingsGPT.signOutOfChatGPT()
check(!gptSignedIn && settingsGPT.chatGPT == .off, "signing out in Settings")
keys = [:]
gptDefaults.removePersistentDomain(forName: suite + ".gpt")

// --- memory.json, written by tezdive/brain/memory.py (path given by the test)
let file = URL(fileURLWithPath: CommandLine.arguments[1])
let store = MemoryStore(file: file)
check(store.items.map(\.line) == ["Always use Chrome", "Coffee: flat white", "Finder: list view first"], "\(store.items.map(\.line))")
store.forget(store.items[0])
check(store.items.count == 3 && store.forgotten.count == 1 && MemoryStore(file: file).items.count == 2, "gone from the file, its line offers Undo")
store.undo(store.items[0])
check(MemoryStore(file: file).items.map(\.id) == ["m1", "m2", "m3"], "undo puts it back in its place")
store.forget(store.items[1])  // what the test looks for afterwards
let broken = file.deletingLastPathComponent().appendingPathComponent("broken.json")
try! Data("{broken".utf8).write(to: broken)
let other = MemoryStore(file: broken)
other.forgetEverything()
check(other.unreadable && (try? String(contentsOf: broken, encoding: .utf8)) == "{broken", "a broken file is left alone")

// --- the menu-bar glyph: one template picture per state; "listening" is the designer's menubar-pair.svg
func alpha(_ image: NSImage) -> [UInt8] {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 72, pixelsHigh: 72, bitsPerSample: 8, samplesPerPixel: 4,
                               hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 72 * 4, bitsPerPixel: 32)!
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    image.draw(in: NSRect(x: 0, y: 0, width: 72, height: 72))
    NSGraphicsContext.current = nil
    return (0..<72 * 72).map { rep.bitmapData![$0 * 4 + 3] }
}
let pictures = Glyph.allCases.compactMap { Theme.glyph($0.rawValue) }
check(pictures.count == 7 && pictures.allSatisfy { $0.isTemplate && $0.size == NSSize(width: 18, height: 18) }, "seven 18 pt templates")
check(Set(pictures.map(alpha)).count == 7, "every state looks different")
check(Theme.glyph("bicycle") == nil, "an unknown state has no picture")
let design = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent("../../docs/design/svg/v3/menubar-pair.svg")
if let svg = NSImage(contentsOf: design), let ours = Theme.glyph("listening") {
    let a = alpha(svg), b = alpha(ours)
    let off = zip(a, b).filter { abs(Int($0) - Int($1)) > 96 }.count
    check(off < 72 * 72 / 100, "listening is drawn as menubar-pair.svg (\(off) pixels differ)")
} else {
    check(false, "menubar-pair.svg is readable")
}

// --- "Use TezDive from Claude Code": the exact line that adds this app's MCP server
let installed = ClaudeCode.command(python: "/Applications/TezDive.app/Contents/Resources/python/bin/python3", projectDir: "")
check(installed == "claude mcp add --scope user tezdive -- /Applications/TezDive.app/Contents/Resources/python/bin/python3 -m tezdive.interface.cli mcp --overlay",
      "the installed app's command: \(installed)")
check(ClaudeCode.command(python: nil, projectDir: "/Users/me/My Code/tezdive")
      == "claude mcp add --scope user tezdive -- '/Users/me/My Code/tezdive/.venv/bin/tezdive' mcp --overlay",
      "a development build points at the project's .venv, quoted")
check(ClaudeCode.quoted("it's") == "'it'\\''s'", "a quote inside is kept: \(ClaudeCode.quoted("it's"))")
check(ClaudeCodeRow.subtitle == "Let Claude Code drive your Mac with your Claude plan · typed, not spoken", "the row's subtitle")
var copiedText = ""
var copying = services
copying.copy = { copiedText = $0 }
copying.copy(ClaudeCode.command)
check(copiedText.hasPrefix("claude mcp add --scope user tezdive -- ") && copiedText.hasSuffix(" mcp --overlay"),
      "the button copies the command: \(copiedText)")

// --- provider plugins: the list from `tezdive providers --json`, and OAuth driven by the manifest
let listJSON = """
{"dir": "/tmp/providers", "providers": [
 {"id": "acme", "folder": "/tmp/providers/acme", "valid": true, "error": null, "title": "Acme AI", "subtitle": "One key",
  "experimental": false, "auth": {"kind": "key", "key_label": "Acme key", "key_url": "https://acme.example/keys"},
  "token_env": "TEZDIVE_PROVIDER_TOKEN_ACME", "planner": {"format": "openai-chat", "base_url": "https://acme.example/v1", "model": "m1"}},
 {"id": "my-co", "folder": "/tmp/providers/my-co", "valid": true, "error": null, "title": "My Co", "subtitle": "",
  "experimental": true, "auth": {"kind": "oauth", "authorize_url": "https://login.my.example/authorize?tenant=t1",
  "token_url": "https://login.my.example/token", "client_id": "cid", "scopes": ["read", "offline_access"],
  "redirect_port": 53682, "redirect_path": "/cb", "redirect_host": "localhost", "pkce": true,
  "extra_authorize_params": {"prompt": "consent", "state": "not-yours"}, "token_style": "json"},
  "token_env": "TEZDIVE_PROVIDER_TOKEN_MY_CO", "planner": {"format": "openai-responses", "base_url": "https://api.my.example/v1", "model": null}},
 {"id": "broken", "folder": "/tmp/providers/broken", "valid": false,
  "error": "provider plugin \\"broken\\": planner.base_url: missing; auth.redirect_port: must be a whole number"}
]}
"""
let catalog = PluginCatalog.parse(Data(listJSON.utf8))
check(catalog?.dir == "/tmp/providers" && catalog?.valid.map(\.id) == ["acme", "my-co"] && catalog?.invalid.map(\.id) == ["broken"],
      "valid and invalid plugins: \(String(describing: catalog))")
let acme = catalog!.plugin("acme")!, myco = catalog!.plugin("my-co")!
check(acme.auth.kind == "key" && acme.auth.keyLabel == "Acme key" && acme.tokenEnv == "TEZDIVE_PROVIDER_TOKEN_ACME" && !acme.experimental,
      "a key plugin")
check(myco.experimental && myco.auth.redirectHost == "localhost" && myco.auth.tokenStyle == "json" && myco.auth.scopes == ["read", "offline_access"]
      && myco.badge == "Experimental", "an oauth plugin")
check(catalog!.plugin("broken") == nil && catalog!.invalid[0].reason == "planner.base_url: missing; auth.redirect_port: must be a whole number",
      "an invalid one says why, without its name again: \(catalog!.invalid[0].reason)")
check(PluginInfo.tokenEnv("my-co.x") == "TEZDIVE_PROVIDER_TOKEN_MY_CO_X", "the token's name as the core makes it")
check(PluginCatalog.parse(Data("not json".utf8)) == nil, "a broken answer is not a list")
check(PluginCatalog.defaultDir(["TEZDIVE_PROVIDERS_DIR": "/x/p"]) == "/x/p"
      && PluginCatalog.defaultDir([:]).hasSuffix("/Library/Application Support/TezDive/providers"), "where plugins go")

let pa = PluginOAuth.attempt(myco.auth)
let paURL = PluginOAuth.authorizeURL(myco.auth, pa)!
let paq = query(paURL)
check(paURL.absoluteString.hasPrefix("https://login.my.example/authorize?tenant=t1&response_type=code&"), "appended to the manifest's own query: \(paURL)")
check(paq["client_id"] == "cid" && paq["redirect_uri"] == "http://localhost:53682/cb" && paq["scope"] == "read offline_access"
      && paq["state"] == pa.state && paq["code_challenge"] == OAuth.challenge(pa.verifier) && paq["code_challenge_method"] == "S256"
      && paq["prompt"] == "consent" && paq["tenant"] == "t1", "the authorize URL from the manifest: \(paq)")
check(paURL.absoluteString.components(separatedBy: "state=").count == 2, "an extra param can't replace the state")
check(paURL.absoluteString.contains("scope=read%20offline_access"), "scopes space-separated, encoded")
var nopkce = myco.auth
(nopkce.pkce, nopkce.clientSecret, nopkce.scopes, nopkce.extraAuthorizeParams) = (false, "s3", [], [:])
let npq = query(PluginOAuth.authorizeURL(nopkce, pa)!)
check(npq["code_challenge"] == nil && npq["scope"] == nil && npq["client_secret"] == nil, "no PKCE, no scope; the secret never in the URL")
func pluginAnswer(_ t: String) -> String {
    switch PluginOAuth.read(callback: t, for: pa, title: "My Co") { case .success(let c): return "code \(c)"; case .failure(let p): return p.words }
}
check(pluginAnswer("/cb?code=k1&state=\(pa.state)") == "code k1", "the code")
check(pluginAnswer("/cb?code=k1&state=old").contains("older sign-in"), "another attempt's answer is refused")
check(pluginAnswer("/cb?error=access_denied&state=\(pa.state)").contains("didn’t allow"), "a refusal")
check(pluginAnswer("/cb?state=\(pa.state)").contains("no sign-in code"), "no code")

let exchange = PluginOAuth.request(myco.auth, PluginOAuth.exchange(myco.auth, code: "k1", pa))!
let exBody = try! JSONSerialization.jsonObject(with: exchange.httpBody!) as! [String: String]
check(exchange.url?.absoluteString == "https://login.my.example/token" && exchange.httpMethod == "POST"
      && exchange.value(forHTTPHeaderField: "Content-Type") == "application/json" && exchange.value(forHTTPHeaderField: "Accept") == "application/json"
      && exBody == ["grant_type": "authorization_code", "code": "k1", "redirect_uri": "http://localhost:53682/cb", "client_id": "cid",
                    "code_verifier": pa.verifier], "token_style json: a JSON body \(exBody)")
var formAuth = myco.auth
(formAuth.tokenStyle, formAuth.clientSecret) = ("form", "s3")
let refreshReq = PluginOAuth.request(formAuth, PluginOAuth.refresh(formAuth, token: "r/1+"))!
check(refreshReq.value(forHTTPHeaderField: "Content-Type") == "application/x-www-form-urlencoded"
      && String(data: refreshReq.httpBody!, encoding: .utf8) == "grant_type=refresh_token&refresh_token=r%2F1%2B&client_id=cid&client_secret=s3",
      "token_style form: a form body with the secret when given: \(String(data: refreshReq.httpBody!, encoding: .utf8)!)")

// token answers, JSON or form-encoded
let jsonTokens = Data(#"{"access_token":"a1","refresh_token":"r1","expires_in":1800,"scope":"read offline_access","token_type":"Bearer"}"#.utf8)
check(OAuth.answer(jsonTokens, status: 200) == .tokens(OAuth.Tokens(access: "a1", refresh: "r1", expiresIn: 1800, scopes: ["read", "offline_access"], idToken: nil)),
      "a JSON answer")
check(OAuth.answer(Data("access_token=a%2B2&expires_in=3600&scope=repo%2Cgist&token_type=bearer".utf8), status: 200)
      == .tokens(OAuth.Tokens(access: "a+2", refresh: nil, expiresIn: 3600, scopes: ["repo", "gist"], idToken: nil)), "a form-encoded answer")
check(OAuth.answer(Data(#"{"access_token":"a3"}"#.utf8), status: 200) == .tokens(OAuth.Tokens(access: "a3", refresh: nil, expiresIn: nil, scopes: [], idToken: nil)),
      "no expiry given: none assumed")
check(OAuth.answer(Data("error=invalid_grant&error_description=r1".utf8), status: 400) == .refused("invalid_grant"), "a refused grant, form-encoded")
check(OAuth.answer(Data(#"{"error":"authorization_pending"}"#.utf8), status: 200) == .failed(200), "an error with 200 is not tokens")
check(OAuth.answer(Data("<html>down</html>".utf8), status: 502) == .failed(502) && OAuth.answer(nil, status: 0) == .failed(0), "no answer")
check(OAuth.answer(Data("{}".utf8), status: 200) == .noToken, "no token")

// refresh timing
let t0 = 1_000_000.0
check(!PluginOAuth.refreshDue(expiresAt: t0 + 3600, lifetime: 3600, now: t0, margin: 45 * 60), "an hour's token, new: not yet")
check(PluginOAuth.refreshDue(expiresAt: t0 + 1700, lifetime: 3600, now: t0, margin: 45 * 60), "under half its life left: refresh")
check(!PluginOAuth.refreshDue(expiresAt: t0 + 1700, lifetime: 3600, now: t0, margin: 20 * 60)
      && PluginOAuth.refreshDue(expiresAt: t0 + 1100, lifetime: 3600, now: t0, margin: 20 * 60), "the idle renewal's 20 minutes")
check(!PluginOAuth.refreshDue(expiresAt: t0 + 600, lifetime: 600, now: t0, margin: 45 * 60)
      && PluginOAuth.refreshDue(expiresAt: t0 + 290, lifetime: 600, now: t0, margin: 45 * 60), "a 10-minute token: at half, not every time")
check(PluginOAuth.refreshDue(expiresAt: t0 + 100, lifetime: 0, now: t0, margin: 600), "lifetime unknown: the margin")
check(!PluginOAuth.refreshDue(expiresAt: 0, lifetime: 0, now: t0, margin: 600), "no expiry: never early")

// the account: a real loopback, a pretend provider, a pretend keychain
var pluginSaved: [String: PluginRecord] = [:]
var pluginSent: [URLRequest] = []
var pluginAnswerData: (Data?, Int) = (nil, 0)
var pclock = t0
let paccounts = PluginAccounts(load: { pluginSaved[$0] }, store: { id, r in pluginSaved[id] = r; return true },
                               send: { r, done in pluginSent.append(r); let a = pluginAnswerData; DispatchQueue.main.async { done(a.0, a.1) } },
                               now: { pclock },
                               listen: { _, answer, ready in Loopback(ports: [0], path: "/cb", name: "My Co", answer: answer, ready: ready) })
var pout: String?? = .none
var popened: URL?
paccounts.signIn(myco, open: { url in
    popened = url
}) { pout = .some($0) }
check(until { popened != nil }, "the sign-in page is opened")
check(query(popened!)["redirect_uri"] == "http://localhost:53682/cb", "the redirect is the manifest's, exactly")
paccounts.cancel()
check(!paccounts.isWaiting, "cancelled")
// a sign-in answered on the loopback (the manifest's port is fixed; this test listens on a free one)
var port: UInt16 = 0
let paccounts2 = PluginAccounts(load: { pluginSaved[$0] }, store: { id, r in pluginSaved[id] = r; return true },
                                send: { r, done in pluginSent.append(r); let a = pluginAnswerData; DispatchQueue.main.async { done(a.0, a.1) } },
                                now: { pclock },
                                listen: { _, answer, ready in Loopback(ports: [0], path: "/cb", name: "My Co", answer: answer) { port = $0 ?? 0; ready($0) } })
pout = .none
paccounts2.signIn(myco, open: { url in
    let q = query(url)
    pluginAnswerData = (jsonTokens, 200)
    URLSession.shared.dataTask(with: URL(string: "http://127.0.0.1:\(port)/cb?code=k9&state=\(q["state"]!)")!) { _, _, _ in }.resume()
}) { pout = .some($0) }
check(until { pout != nil } && pout == .some(nil), "signed in: \(String(describing: pout))")
let sentBody = try! JSONSerialization.jsonObject(with: pluginSent.last!.httpBody!) as! [String: String]
check(sentBody["code"] == "k9" && sentBody["redirect_uri"] == "http://localhost:53682/cb" && sentBody["code_verifier"]!.count >= 43, "exchanged")
check(pluginSaved["my-co"] == PluginRecord(accessToken: "a1", refreshToken: "r1", expiresAt: t0 + 1800, lifetime: 1800)
      && paccounts2.isSignedIn("my-co") && paccounts2.canRefresh("my-co"), "kept: \(String(describing: pluginSaved["my-co"]))")
var ptoken: (String?, String?) = (nil, nil)
paccounts2.freshToken(myco, margin: 45 * 60) { ptoken = ($0, $1) }
check(ptoken.0 == "a1" && pluginSent.count == 1, "fresh enough: given without asking")
pclock += 1000
pluginAnswerData = (Data(#"{"access_token":"a2","expires_in":1800}"#.utf8), 200)
var pcalls = 0
paccounts2.freshToken(myco, margin: 45 * 60) { ptoken = ($0, $1); pcalls += 1 }
paccounts2.freshToken(myco, margin: 45 * 60) { _, _ in pcalls += 1 }
check(until { pcalls == 2 } && ptoken.0 == "a2" && pluginSent.count == 2, "refreshed once for both")
let refreshBody = try! JSONSerialization.jsonObject(with: pluginSent[1].httpBody!) as! [String: String]
check(refreshBody == ["grant_type": "refresh_token", "refresh_token": "r1", "client_id": "cid"]
      && pluginSaved["my-co"]?.refreshToken == "r1" && pluginSaved["my-co"]?.expiresAt == pclock + 1800, "no new refresh token: the old one is kept")
pclock += 1500
pluginAnswerData = (nil, 0)
ptoken = (nil, nil)
paccounts2.freshToken(myco, margin: 45 * 60) { ptoken = ($0, $1) }
check(until { ptoken.0 != nil || ptoken.1 != nil } && ptoken.0 == "a2" && paccounts2.isSignedIn("my-co"),
      "offline, token still good for 5 minutes: used, still signed in")
pluginAnswerData = (Data(#"{"error":"invalid_grant"}"#.utf8), 400)
ptoken = (nil, nil)
paccounts2.freshToken(myco, margin: 45 * 60) { ptoken = ($0, $1) }
check(until { ptoken.1 != nil } && ptoken.1 == "My Co needs you to sign in again." && !paccounts2.isSignedIn("my-co"), "a refused refresh signs out")
pluginSaved["my-co"] = PluginRecord(accessToken: "a5", refreshToken: nil, expiresAt: pclock + 30, lifetime: 3600)
ptoken = (nil, nil)
paccounts2.freshToken(myco, margin: 60) { ptoken = ($0, $1) }
check(ptoken.1 != nil && !paccounts2.canRefresh("my-co"), "nothing to refresh with and about to run out: sign in again")
paccounts2.signOut("my-co")
check(pluginSaved["my-co"] == nil, "signed out")

// choosing a plugin: the planner and talker, in setup and Settings
let plDefaults = UserDefaults(suiteName: suite + ".plugins")!
var plKeys: [String: String] = [:]
var plServices = services
plServices.defaults = plDefaults
var plSignedIn = false
plServices.plugins = PluginServices(
    catalog: { catalog! }, reload: { $0(catalog!) }, key: { plKeys[$0] }, saveKey: { plKeys[$0] = $1; return true },
    deleteKey: { plKeys[$0] = nil }, checkKey: { id, k, done in asked.append((.anthropic, "plugin:\(id) \(k)")); done(KeyCheck(ok: true)) },
    isSignedIn: { _ in plSignedIn }, signIn: { _, done in plSignedIn = true; done(nil) }, cancel: {}, signOut: { _ in plSignedIn = false },
    addProvider: {})
keys = [:]
let plSetup = SetupModel(plServices)
plSetup.go(.ai)
check(plSetup.plugins.map(\.id) == ["acme", "my-co"], "valid plugins only, after the built-in rows")
plSetup.step(by: 5)
check(plSetup.pluginSelected == "acme" && !plSetup.chatGPTSelected && !plSetup.canContinue, "down past OpenRouter: the first plugin; it needs its key")
plSetup.plugins[0].key!.text = "acme-key-0123456789abcdef"
plSetup.plugins[0].key!.check()
check(plSetup.plugins[0].isReady && plKeys["acme"] == "acme-key-0123456789abcdef" && plSetup.canContinue, "its key is checked with check-key plugin:acme and saved")
check(asked.last?.1 == "plugin:acme acme-key-0123456789abcdef", "checked as plugin:acme")
plSetup.next()
check(plDefaults.string(forKey: "planner") == "plugin:acme" && plDefaults.string(forKey: "talker") == "plugin:acme"
      && Choices(defaults: plDefaults).pluginID == "acme", "the plugin is the planner")
plDefaults.set("plugin:my-co:big-model", forKey: "planner")
check(Choices(defaults: plDefaults).pluginID == "my-co", "plugin:<id>:<model> is that plugin")
let plSettings = SettingsModel(plServices)
check(plSettings.usesPlugin == "my-co" && plSettings.invalidPlugins.map(\.id) == ["broken"], "Settings shows the plugin in use and the broken one")
plSettings.usePlugin("acme")
check(plSettings.usesPlugin == "acme" && plDefaults.string(forKey: "planner") == "plugin:acme", "a plugin with a key: chosen")
plSettings.usePlugin("my-co")
check(plSignedIn && plSettings.usesPlugin == "my-co" && plDefaults.string(forKey: "planner") == "plugin:my-co", "signed out: sign in, then chosen")
plKeys["x"] = nil
keys[.anthropic] = "sk-ant-x"
plSettings.refresh()
plSettings.use(.anthropic)
check(plSettings.usesPlugin == nil && plDefaults.string(forKey: "planner") == "anthropic:claude-sonnet-5-5", "a built-in key replaces it")
plSettings.signOutOfPlugin("my-co")
check(!plSignedIn, "signing out of a plugin")
keys = [:]
plDefaults.removePersistentDomain(forName: suite + ".plugins")

// --- "Claude, with Claude Code on this Mac": find `claude`, choose it, check it
let execs: Set<String> = ["/Users/me/.local/bin/claude", "/opt/custom/bin/claude"]
check(ClaudeCLI.find(home: "/Users/me", shellPath: "/opt/custom/bin:/usr/bin", executable: execs.contains) == "/Users/me/.local/bin/claude",
      "the usual places come first")
check(ClaudeCLI.find(home: "/Users/other", shellPath: "/usr/bin:relative:/opt/custom/bin", executable: execs.contains) == "/opt/custom/bin/claude",
      "then the login shell's PATH (absolute folders only)")
check(ClaudeCLI.find(home: "/Users/other", shellPath: nil, executable: execs.contains) == nil, "not found")
check(ClaudeCLI.places(home: "/h") == ["/opt/homebrew/bin", "/usr/local/bin", "/h/.local/bin", "/h/.claude/local"], "the places looked in")
let ccEnv = ClaudeCLI.environment("/opt/homebrew/bin/claude", ["PATH": "/usr/bin:/bin", "TEZDIVE_CLAUDE_BIN": "old"])
check(ccEnv["TEZDIVE_CLAUDE_BIN"] == "/opt/homebrew/bin/claude" && ccEnv["PATH"] == "/opt/homebrew/bin:/usr/bin:/bin",
      "the core gets the absolute path, and its folder (for node) first in PATH")
check(ClaudeCLI.planner == "claude-code:sonnet" && ClaudeCLI.title == "Claude, with Claude Code on this Mac"
      && ClaudeCLI.subtitle == "Uses the Claude Code already signed in here · your Claude plan", "the row's words and planner")

let ccDefaults = UserDefaults(suiteName: suite + ".cc")!
var ccServices = services
ccServices.defaults = ccDefaults
var ccPath: String? = nil
var ccChecked: [String] = []
var ccAnswer = KeyCheck(ok: true)
ccServices.claudeCode = ClaudeCodeService(path: { ccPath }, locate: { $0(ccPath) }, check: { p, done in ccChecked.append(p); done(ccAnswer) })
keys = [:]
let ccSetup = SetupModel(ccServices)
ccSetup.go(.ai)
ccSetup.step(by: 2)
check(ccSetup.claudeCodeSelected && !ccSetup.chatGPTSelected && !ccSetup.canContinue && !ccSetup.claudeCode.isFound,
      "after the Claude key; not installed: no going on")
ccPath = "/Users/me/.local/bin/claude"
ccSetup.claudeCode.lookAgain()
check(ccSetup.claudeCode.isFound && ccSetup.canContinue, "found after Look again")
ccAnswer = KeyCheck(ok: false, reason: "wrong-key", message: "Claude Code isn’t signed in. Type claude in Terminal and sign in.")
ccSetup.claudeCode.runCheck()
check(ccChecked == ["/Users/me/.local/bin/claude"] && ccSetup.claudeCode.check == .failed("Claude Code isn’t signed in. Type claude in Terminal and sign in."),
      "Check runs check-key claude-code with that claude, and says what it said")
ccAnswer = KeyCheck(ok: true)
ccSetup.claudeCode.runCheck()
check(ccSetup.claudeCode.check == .ok, "and when it answers")
ccSetup.step(by: -1)
check(ccSetup.ai == .anthropic && !ccSetup.claudeCodeSelected, "up: the Claude key")
ccSetup.step(by: 1)
ccSetup.next()
check(ccDefaults.string(forKey: "planner") == "claude-code:sonnet" && ccDefaults.string(forKey: "talker") == "claude-code:sonnet"
      && Choices(defaults: ccDefaults).usesClaudeCode, "chosen: --planner claude-code:sonnet")
let ccSettings = SettingsModel(ccServices)
check(ccSettings.usesClaudeCode && ccSettings.usesPlugin == nil && !ccSettings.usesChatGPT, "Settings shows it in use")
keys[.anthropic] = "sk-ant-x"
ccSettings.refresh()
ccSettings.use(.anthropic)
check(!ccSettings.usesClaudeCode && ccDefaults.string(forKey: "planner") == "anthropic:claude-sonnet-5-5", "a key replaces it")
ccSettings.useClaudeCode()
check(ccSettings.usesClaudeCode && ccDefaults.string(forKey: "planner") == "claude-code:sonnet", "and it comes back")
ccPath = nil
ccSettings.claudeCode.lookAgain()
ccSettings.use(.anthropic)
ccSettings.useClaudeCode()
check(!ccSettings.usesClaudeCode, "not installed: it can't be chosen")
keys = [:]
ccDefaults.removePersistentDomain(forName: suite + ".cc")

print(failures == 0 ? "all good" : "\(failures) failed")
exit(failures == 0 ? 0 : 1)
