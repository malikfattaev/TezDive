import AppKit

/// AI-provider plugins (docs/providers/README.md): folders in the providers folder, each with a
/// provider.json. The core lists them (`tezdive providers --json`); the app shows the valid ones
/// as AI choices, signs in to them (a key, OAuth with PKCE, or nothing) and starts the core with
/// `--planner plugin:<id>` and the credential in `TEZDIVE_PROVIDER_TOKEN_<ID>`, never in arguments.
/// Credentials live in the login keychain, one item per plugin (`plugin:<id>`).

/// How a plugin is signed in to, as its manifest says.
struct PluginAuth: Equatable {
    var kind = "none"  // key | oauth | none
    var keyLabel = "API key"
    var keyURL: String?
    var keyEnv: String?
    var authorizeURL: String?
    var tokenURL: String?
    var clientID: String?
    var clientSecret: String?
    var scopes: [String] = []
    var redirectPort: Int?
    var redirectPath = "/callback"
    var redirectHost = "127.0.0.1"
    var pkce = true
    var extraAuthorizeParams: [String: String] = [:]
    var tokenStyle = "form"  // form | json

    init(kind: String = "none") { self.kind = kind }

    init(_ o: [String: Any]) {
        kind = o["kind"] as? String ?? "none"
        keyLabel = o["key_label"] as? String ?? "API key"
        keyURL = o["key_url"] as? String
        keyEnv = o["key_env"] as? String
        authorizeURL = o["authorize_url"] as? String
        tokenURL = o["token_url"] as? String
        clientID = o["client_id"] as? String
        clientSecret = o["client_secret"] as? String
        scopes = o["scopes"] as? [String] ?? []
        redirectPort = (o["redirect_port"] as? NSNumber)?.intValue
        redirectPath = o["redirect_path"] as? String ?? "/callback"
        redirectHost = o["redirect_host"] as? String ?? "127.0.0.1"
        pkce = o["pkce"] as? Bool ?? true
        extraAuthorizeParams = o["extra_authorize_params"] as? [String: String] ?? [:]
        tokenStyle = o["token_style"] as? String ?? "form"
    }
}

/// One folder in the providers folder: a plugin, or why it is not one.
struct PluginInfo: Equatable, Identifiable {
    var id: String
    var title: String
    var subtitle = ""
    var experimental = false
    var auth = PluginAuth()
    var tokenEnv: String
    var model: String?
    var error: String?  // nil: valid

    var isValid: Bool { error == nil }
    var planner: String { "plugin:\(id)" }

    /// `my-co` -> `TEZDIVE_PROVIDER_TOKEN_MY_CO`, as the core names it.
    static func tokenEnv(_ id: String) -> String {
        "TEZDIVE_PROVIDER_TOKEN_" + String(id.uppercased().map { $0.isLetter || $0.isNumber ? $0 : "_" })
    }

    /// The reason in one line, without the core's `provider plugin "<id>": ` in front.
    var reason: String {
        let text = (error ?? "").replacingOccurrences(of: "\n", with: " ")
        let prefix = "provider plugin \"\(id)\": "
        return text.hasPrefix(prefix) ? String(text.dropFirst(prefix.count)) : text
    }
}

/// Every plugin the core found, valid or not, and the folder it looked in.
struct PluginCatalog: Equatable {
    var dir = ""
    var plugins: [PluginInfo] = []

    var valid: [PluginInfo] { plugins.filter(\.isValid) }
    var invalid: [PluginInfo] { plugins.filter { !$0.isValid } }
    func plugin(_ id: String) -> PluginInfo? { plugins.first { $0.id == id && $0.isValid } }

    /// `tezdive providers --json`. Nil when it isn't that.
    static func parse(_ data: Data) -> PluginCatalog? {
        guard let o = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let list = o["providers"] as? [[String: Any]] else { return nil }
        let plugins = list.compactMap { p -> PluginInfo? in
            guard let id = p["id"] as? String, !id.isEmpty else { return nil }
            let valid = p["valid"] as? Bool ?? false
            return PluginInfo(id: id, title: (p["title"] as? String).flatMap { $0.isEmpty ? nil : $0 } ?? id,
                              subtitle: p["subtitle"] as? String ?? "", experimental: p["experimental"] as? Bool ?? false,
                              auth: PluginAuth(p["auth"] as? [String: Any] ?? [:]),
                              tokenEnv: p["token_env"] as? String ?? PluginInfo.tokenEnv(id),
                              model: (p["planner"] as? [String: Any])?["model"] as? String,
                              error: valid ? nil : (p["error"] as? String ?? "not a valid plugin"))
        }
        return PluginCatalog(dir: o["dir"] as? String ?? "", plugins: plugins)
    }

    /// Where plugins go: TEZDIVE_PROVIDERS_DIR, else ~/Library/Application Support/TezDive/providers.
    static func defaultDir(_ env: [String: String] = ProcessInfo.processInfo.environment) -> String {
        if let d = env["TEZDIVE_PROVIDERS_DIR"], !d.isEmpty { return (d as NSString).expandingTildeInPath }
        return FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/TezDive/providers").path
    }

    static let guide = URL(string: "https://github.com/Piyusinha/open-skydive-alternative/blob/master/docs/providers/README.md")!
}

/// The list as the app last read it. Read again at launch and with Settings' Reload.
final class PluginCatalogStore {
    static let shared = PluginCatalogStore()
    private(set) var catalog = PluginCatalog()
    private(set) var loaded = false
    private var waiting: [(PluginCatalog) -> Void] = []

    func reload(_ done: @escaping (PluginCatalog) -> Void = { _ in }) {
        waiting.append(done)
        guard waiting.count == 1 else { return }
        Core.providers { [weak self] found in
            guard let self else { return }
            if let found { self.catalog = found }
            self.loaded = true
            let callers = self.waiting
            self.waiting = []
            callers.forEach { $0(self.catalog) }
        }
    }
}

// MARK: - OAuth from the manifest

/// The OAuth sign-in a plugin's manifest describes: arithmetic and parsing only, so it can be tested.
enum PluginOAuth {
    struct Attempt {
        let verifier: String
        let state: String
        let redirect: String
        var challenge: String { OAuth.challenge(verifier) }
    }

    /// `http://<redirect_host>:<redirect_port><redirect_path>`, exactly as registered with the provider.
    static func redirect(_ auth: PluginAuth) -> String {
        "http://\(auth.redirectHost):\(auth.redirectPort ?? 0)\(auth.redirectPath)"
    }

    static func attempt(_ auth: PluginAuth) -> Attempt {
        Attempt(verifier: OAuth.random(48), state: OAuth.random(), redirect: redirect(auth))
    }

    /// authorize_url with response_type, client_id, redirect_uri, scope, state and the S256
    /// challenge, then extra_authorize_params (which can't replace any of those).
    static func authorizeURL(_ auth: PluginAuth, _ a: Attempt) -> URL? {
        guard let base = auth.authorizeURL, let clientID = auth.clientID else { return nil }
        var items: [(String, String)] = [("response_type", "code"), ("client_id", clientID), ("redirect_uri", a.redirect)]
        if !auth.scopes.isEmpty { items.append(("scope", auth.scopes.joined(separator: " "))) }
        items.append(("state", a.state))
        if auth.pkce { items += [("code_challenge", a.challenge), ("code_challenge_method", "S256")] }
        let taken = Set(items.map(\.0))
        items += auth.extraAuthorizeParams.sorted { $0.key < $1.key }.filter { !taken.contains($0.key) }.map { ($0.key, $0.value) }
        let query = String(data: OAuth.form(items), encoding: .utf8)!
        return URL(string: base + (base.contains("?") ? "&" : "?") + query)
    }

    /// The browser's request to the loopback: the code, or why not.
    static func read(callback target: String, for a: Attempt, title: String) -> Result<String, SignInProblem> {
        let q = OAuth.query(target)
        guard q["state"] == a.state else { return .failure(SignInProblem(words: "\(title) answered an older sign-in. Try again.")) }
        if let error = q["error"] {
            if error == "access_denied" { return .failure(SignInProblem(words: "\(title) didn’t allow TezDive in. Sign in again and allow it.")) }
            return .failure(SignInProblem(words: "\(title) sign-in didn’t finish (\(error.prefix(40))). Try again."))
        }
        guard let code = q["code"], !code.isEmpty else { return .failure(SignInProblem(words: "\(title) sent no sign-in code. Try again.")) }
        return .success(code)
    }

    static func exchange(_ auth: PluginAuth, code: String, _ a: Attempt) -> [(String, String)] {
        var f = [("grant_type", "authorization_code"), ("code", code), ("redirect_uri", a.redirect), ("client_id", auth.clientID ?? "")]
        if auth.pkce { f.append(("code_verifier", a.verifier)) }
        if let secret = auth.clientSecret { f.append(("client_secret", secret)) }
        return f
    }

    static func refresh(_ auth: PluginAuth, token: String) -> [(String, String)] {
        var f = [("grant_type", "refresh_token"), ("refresh_token", token), ("client_id", auth.clientID ?? "")]
        if let secret = auth.clientSecret { f.append(("client_secret", secret)) }
        return f
    }

    /// The token request, as token_style says: a form (the default) or JSON. Asks for JSON back.
    static func request(_ auth: PluginAuth, _ fields: [(String, String)]) -> URLRequest? {
        guard let url = auth.tokenURL.flatMap(URL.init(string:)) else { return nil }
        var r = URLRequest(url: url, timeoutInterval: 20)
        r.httpMethod = "POST"
        let json = auth.tokenStyle == "json"
        r.setValue(json ? "application/json" : "application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
        r.setValue("application/json", forHTTPHeaderField: "Accept")
        r.httpBody = json ? OAuth.json(fields) : OAuth.form(fields)
        return r
    }

    /// Refresh before the token runs short: when less than `margin` seconds are left, or half its
    /// life for a token that lasts less than twice the margin (so a short one isn't refreshed each time).
    /// A token whose provider gave no expiry is never refreshed early.
    static func refreshDue(expiresAt: Double, lifetime: Double, now: Double, margin: Double) -> Bool {
        guard expiresAt > 0 else { return false }
        let wanted = lifetime > 0 ? min(margin, lifetime / 2) : margin
        return expiresAt - now <= wanted
    }
}

/// What the keychain keeps of a plugin's OAuth sign-in. Only the access token leaves the app.
struct PluginRecord: Codable, Equatable {
    var accessToken: String
    var refreshToken: String?
    var expiresAt: Double = 0  // seconds since 1970; 0: the provider didn't say
    var lifetime: Double = 0   // expires_in when it was given
}

/// Signing in to plugins with OAuth, one browser sign-in at a time. Everything on the main queue.
final class PluginAccounts {
    typealias Send = (URLRequest, @escaping (Data?, Int) -> Void) -> Void

    private let load: (String) -> PluginRecord?
    private let store: (String, PluginRecord?) -> Bool
    private let send: Send
    private let now: () -> Double
    private let listen: (PluginInfo, @escaping (String) -> Void, @escaping (UInt16?) -> Void) -> Loopback
    private var loopback: Loopback?
    private var signingIn: (id: String, attempt: PluginOAuth.Attempt?, done: (String?) -> Void)?
    private var generation = 0
    private var waiting: [String: [(String?, String?) -> Void]] = [:]
    var patience: TimeInterval = 300

    init(load: @escaping (String) -> PluginRecord?, store: @escaping (String, PluginRecord?) -> Bool, send: @escaping Send,
         now: @escaping () -> Double = { Date().timeIntervalSince1970 },
         listen: @escaping (PluginInfo, @escaping (String) -> Void, @escaping (UInt16?) -> Void) -> Loopback = { p, answer, ready in
             Loopback(ports: [UInt16(p.auth.redirectPort ?? 0)], path: p.auth.redirectPath, name: p.title, answer: answer, ready: ready)
         }) {
        (self.load, self.store, self.send, self.now, self.listen) = (load, store, send, now, listen)
    }

    static func keychainName(_ id: String) -> String { "plugin:\(id)" }

    static let shared = PluginAccounts(
        load: { Keychain.get(keychainName($0)).flatMap { try? JSONDecoder().decode(PluginRecord.self, from: Data($0.utf8)) } },
        store: { id, record in
            guard let record else { Keychain.delete(keychainName(id)); return true }
            guard let data = try? JSONEncoder().encode(record), let text = String(data: data, encoding: .utf8) else { return false }
            return Keychain.set(keychainName(id), text)
        },
        send: { request, done in
            URLSession.shared.dataTask(with: request) { data, response, _ in
                let status = (response as? HTTPURLResponse)?.statusCode ?? 0
                DispatchQueue.main.async { done(data, status) }
            }.resume()
        })

    func isSignedIn(_ id: String) -> Bool { !(load(id)?.accessToken ?? "").isEmpty }
    func expiresAt(_ id: String) -> Double { load(id)?.expiresAt ?? 0 }
    func lifetime(_ id: String) -> Double { load(id)?.lifetime ?? 0 }
    func canRefresh(_ id: String) -> Bool { !(load(id)?.refreshToken ?? "").isEmpty }
    var isWaiting: Bool { signingIn != nil }

    /// Opens the plugin's sign-in page with `open`; `done` gets nil when signed in, or one sentence.
    func signIn(_ p: PluginInfo, open: @escaping (URL) -> Void, done: @escaping (String?) -> Void) {
        cancel()
        generation += 1
        let now = generation
        signingIn = (p.id, nil, done)
        loopback = listen(p, { [weak self] target in self?.answered(target, p, now) }, { [weak self] port in
            guard let self, self.generation == now else { return }
            guard port != nil else {
                return self.finish("TezDive couldn’t listen for \(p.title)’s answer on port \(p.auth.redirectPort ?? 0). Is another app using it?")
            }
            let a = PluginOAuth.attempt(p.auth)
            guard let url = PluginOAuth.authorizeURL(p.auth, a) else { return self.finish("\(p.title)’s sign-in address isn’t usable.") }
            self.signingIn?.attempt = a
            open(url)
        })
        DispatchQueue.main.asyncAfter(deadline: .now() + patience) { [weak self] in
            guard let self, self.generation == now, self.signingIn != nil else { return }
            self.finish("The browser didn’t come back. Try again.")
        }
    }

    private func answered(_ target: String, _ p: PluginInfo, _ which: Int) {
        guard which == generation, let a = signingIn?.attempt else { return }
        loopback?.stop()
        NSApp?.activate(ignoringOtherApps: true)
        switch PluginOAuth.read(callback: target, for: a, title: p.title) {
        case .failure(let problem): finish(problem.words)
        case .success(let code):
            guard let request = PluginOAuth.request(p.auth, PluginOAuth.exchange(p.auth, code: code, a)) else {
                return finish("\(p.title)’s token address isn’t usable.")
            }
            send(request) { [weak self] data, status in
                guard let self, which == self.generation else { return }
                switch OAuth.answer(data, status: status) {
                case .tokens(let t):
                    guard self.store(p.id, self.record(t, keeping: nil)) else {
                        return self.finish("Signed in, but macOS wouldn’t let me save it. Unlock this Mac’s keychain and try again.")
                    }
                    self.finish(nil)
                case .refused: self.finish("\(p.title) didn’t accept that sign-in. Try again.")
                case .noToken: self.finish("\(p.title) sent no token. Try again.")
                case .failed(let status): self.finish(Self.noAnswer(p, status))
                }
            }
        }
    }

    private static func noAnswer(_ p: PluginInfo, _ status: Int) -> String {
        "\(p.title)’s sign-in service didn’t answer (\(status > 0 ? "HTTP \(status)" : "no answer")). Try again in a minute."
    }

    private func record(_ t: OAuth.Tokens, keeping old: String?) -> PluginRecord {
        let life = t.expiresIn ?? 0
        return PluginRecord(accessToken: t.access, refreshToken: t.refresh ?? old, expiresAt: life > 0 ? now() + life : 0, lifetime: life)
    }

    private func finish(_ problem: String?) {
        loopback?.stop()
        loopback = nil
        let done = signingIn?.done
        signingIn = nil
        done?(problem)
    }

    /// Stops waiting for the browser.
    func cancel() {
        generation += 1
        loopback?.stop()
        loopback = nil
        signingIn = nil
    }

    /// An access token with at least `margin` seconds left (see refreshDue), refreshed when needed:
    /// `done(token, nil)` or `done(nil, sentence)`. A refresh the provider refuses for good signs out.
    func freshToken(_ p: PluginInfo, margin: Double = 60, done: @escaping (String?, String?) -> Void) {
        let again = "\(p.title) needs you to sign in again."
        guard let record = load(p.id), !record.accessToken.isEmpty else { return done(nil, again) }
        guard PluginOAuth.refreshDue(expiresAt: record.expiresAt, lifetime: record.lifetime, now: now(), margin: margin) else {
            return done(record.accessToken, nil)
        }
        guard let refresh = record.refreshToken,
              let request = PluginOAuth.request(p.auth, PluginOAuth.refresh(p.auth, token: refresh)) else {
            // nothing to refresh with: use it while it lasts a minute more, then sign in again
            return record.expiresAt - now() > 60 ? done(record.accessToken, nil) : done(nil, again)
        }
        waiting[p.id, default: []].append(done)
        guard waiting[p.id]!.count == 1 else { return }  // one refresh at a time: a refresh token may work once
        send(request) { [weak self] data, status in
            guard let self else { return }
            let callers = self.waiting.removeValue(forKey: p.id) ?? []
            guard self.load(p.id)?.refreshToken == refresh else {
                return callers.forEach { $0(nil, "\(p.title)’s sign-in changed meanwhile. Try again.") }
            }
            switch OAuth.answer(data, status: status) {
            case .tokens(let t):
                _ = self.store(p.id, self.record(t, keeping: refresh))
                callers.forEach { $0(t.access, nil) }
            case .refused:
                _ = self.store(p.id, nil)
                callers.forEach { $0(nil, again) }
            case .noToken, .failed:
                // not signed out: the old token may still do until it runs out
                if record.expiresAt - self.now() > 60 { return callers.forEach { $0(record.accessToken, nil) } }
                callers.forEach { $0(nil, Self.noAnswer(p, status)) }
            }
        }
    }

    /// Forgets the tokens on this Mac (a manifest has no address to revoke them at).
    func signOut(_ id: String) {
        if signingIn?.id == id { cancel() }
        waiting[id] = nil
        _ = store(id, nil)
    }
}

// MARK: - what the windows use

/// Plugins as the setup and settings windows see them. The pictures and the tests put pretend ones here.
struct PluginServices {
    var catalog: () -> PluginCatalog
    var reload: (@escaping (PluginCatalog) -> Void) -> Void
    var key: (String) -> String?
    var saveKey: (String, String) -> Bool
    var deleteKey: (String) -> Void
    /// `tezdive check-key plugin:<id>` with this key.
    var checkKey: (String, String, @escaping (KeyCheck) -> Void) -> Void
    var isSignedIn: (String) -> Bool
    var signIn: (PluginInfo, @escaping (String?) -> Void) -> Void
    var cancel: () -> Void
    var signOut: (String) -> Void
    /// Creates the providers folder and opens it, with the guide.
    var addProvider: () -> Void

    static let live = PluginServices(
        catalog: { PluginCatalogStore.shared.catalog },
        reload: { PluginCatalogStore.shared.reload($0) },
        key: { Keychain.get(PluginAccounts.keychainName($0)) },
        saveKey: { Keychain.set(PluginAccounts.keychainName($0), $1) },
        deleteKey: { Keychain.delete(PluginAccounts.keychainName($0)) },
        checkKey: { id, key, done in
            Core.checkKey(provider: "plugin:\(id)", key: key) { done(KeyCheck(ok: $0.ok, reason: $0.reason, message: $0.message)) }
        },
        isSignedIn: { PluginAccounts.shared.isSignedIn($0) },
        signIn: { p, done in PluginAccounts.shared.signIn(p, open: { NSWorkspace.shared.open($0) }, done: done) },
        cancel: { PluginAccounts.shared.cancel() },
        signOut: { PluginAccounts.shared.signOut($0) },
        addProvider: {
            let known = PluginCatalogStore.shared.catalog.dir
            let dir = URL(fileURLWithPath: known.isEmpty ? PluginCatalog.defaultDir() : known)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            NSWorkspace.shared.open(dir)
            let readme = URL(fileURLWithPath: Core.projectDir + "/docs/providers/README.md")
            if Core.projectDir.isEmpty || !FileManager.default.fileExists(atPath: readme.path) || !NSWorkspace.shared.open(readme) {
                NSWorkspace.shared.open(PluginCatalog.guide)
            }
        })

    /// No plugins, and nothing happens.
    static let none = PluginServices(
        catalog: { PluginCatalog() }, reload: { $0(PluginCatalog()) }, key: { _ in nil }, saveKey: { _, _ in true }, deleteKey: { _ in },
        checkKey: { _, _, _ in }, isSignedIn: { _ in false }, signIn: { _, _ in }, cancel: {}, signOut: { _ in }, addProvider: {})
}

/// One plugin's key being typed, checked and saved (like KeyEntry, for a provider TezDive doesn't know).
final class PluginKeyEntry: ObservableObject {
    let plugin: PluginInfo
    private let services: PluginServices
    @Published var text = "" { didSet { if text != oldValue { edited() } } }
    @Published private(set) var phase = KeyEntry.Phase.empty
    private var justChecked = false
    private var attempt = 0
    var onSaved: (() -> Void)?

    init(_ plugin: PluginInfo, _ services: PluginServices) {
        self.plugin = plugin
        self.services = services
        if !(services.key(plugin.id) ?? "").isEmpty { phase = .saved }
    }

    var isSaved: Bool { phase == .saved }
    var hasOldKey: Bool { !(services.key(plugin.id) ?? "").isEmpty }
    var ending: String { String((services.key(plugin.id) ?? "").suffix(4)) }

    private func edited() {
        attempt += 1
        phase = .empty
        let now = attempt
        guard text.trimmed.count >= 20 else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { [weak self] in if self?.attempt == now { self?.check() } }
    }

    func check() {
        let key = text.trimmed
        guard !key.isEmpty, phase != .checking else { return }
        attempt += 1
        let now = attempt
        phase = .checking
        services.checkKey(plugin.id, key) { [weak self] in self?.answered($0, key, now) }
        DispatchQueue.main.asyncAfter(deadline: .now() + 16) { [weak self] in self?.answered(KeyCheck(ok: false, reason: "other"), key, now) }
    }

    private func answered(_ answer: KeyCheck, _ key: String, _ which: Int) {
        guard which == attempt, phase == .checking else { return }
        if answer.ok {
            guard services.saveKey(plugin.id, key) else {
                return settle(.down("The key works, but macOS wouldn’t let me save it. Unlock this Mac’s keychain and try again."))
            }
            text = ""
            justChecked = true
            settle(.saved)
            onSaved?()
            return
        }
        switch answer.reason {
        case "wrong-key": settle(.failed("\(plugin.title) says this key isn’t valid. Copy it again, all of it?"))
        case "no-credit": settle(.noCredit)
        case "offline": settle(.offline)
        case "bad-plugin": settle(.down(answer.message.isEmpty ? "This plugin can’t be used as it is." : answer.message))
        default: settle(.down("\(plugin.title) isn’t answering. It may be them, not you."))
        }
    }

    private func settle(_ new: KeyEntry.Phase) {
        phase = new
        if let words { announce(words) }
    }

    var words: String? {
        switch phase {
        case .empty: return nil
        case .checking: return "Checking…"
        case .saved: return justChecked ? "\(plugin.title) answered. The key is saved on this Mac." : "I found a key on this Mac."
        case .failed(let s), .down(let s): return s
        case .noCredit: return "The key works, but the account has no credit left."
        case .offline: return "No internet right now."
        case .belongsTo: return nil
        }
    }

    func keepOld() { if hasOldKey { replace(); phase = .saved } }

    func remove() {
        services.deleteKey(plugin.id)
        replace()
    }

    func replace() {
        attempt += 1
        text = ""
        justChecked = false
        phase = .empty
    }

    /// For the pictures only.
    func pretend(_ phase: KeyEntry.Phase, text: String = "") {
        self.text = text
        attempt += 1
        self.phase = phase
        justChecked = true
    }
}

/// One valid plugin in a window: its key or its sign-in, and whether it is ready to be the AI.
final class PluginChoice: ObservableObject, Identifiable {
    let info: PluginInfo
    let key: PluginKeyEntry?
    private let services: PluginServices
    @Published var signIn = ChatGPTPhase.off
    var onChange: () -> Void = {}
    /// It just became usable: a key was saved, or the sign-in finished.
    var onReady: () -> Void = {}

    init(_ info: PluginInfo, _ services: PluginServices) {
        self.info = info
        self.services = services
        key = info.auth.kind == "key" ? PluginKeyEntry(info, services) : nil
        if info.auth.kind == "oauth", services.isSignedIn(info.id) { signIn = .signedIn }
        key?.onSaved = { [weak self] in
            self?.objectWillChange.send()
            self?.onChange()
            self?.onReady()
        }
    }

    var id: String { info.id }

    var isReady: Bool {
        switch info.auth.kind {
        case "key": return key?.isSaved ?? false
        case "oauth": return signIn == .signedIn
        default: return true
        }
    }

    /// Opens the provider's page in the browser; `onReady` runs once signed in.
    func startSignIn() {
        signIn = .waiting
        services.signIn(info) { [weak self] problem in
            guard let self, self.signIn == .waiting else { return }
            if let problem {
                self.signIn = .failed(problem)
                return announce(problem)
            }
            self.signIn = .signedIn
            announce("Signed in to \(self.info.title).")
            self.onChange()
            self.onReady()
        }
    }

    func cancelSignIn() {
        services.cancel()
        signIn = services.isSignedIn(info.id) ? .signedIn : .off
    }

    func signOut() {
        services.signOut(info.id)
        signIn = .off
        onChange()
    }

    /// A line under the title when the manifest has none.
    var subtitle: String {
        if !info.subtitle.isEmpty { return info.subtitle }
        switch info.auth.kind {
        case "key": return "With \(info.auth.keyLabel.lowercased().hasPrefix("api") ? "an" : "a") \(info.auth.keyLabel)"
        case "oauth": return "Sign in with your \(info.title) account"
        default: return "Nothing to sign in to"
        }
    }

    static func choices(_ services: PluginServices, keeping old: [PluginChoice] = []) -> [PluginChoice] {
        services.catalog().valid.map { info in old.first { $0.info == info } ?? PluginChoice(info, services) }
    }
}
