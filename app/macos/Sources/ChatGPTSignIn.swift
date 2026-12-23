import AppKit

/// "Continue with ChatGPT": OpenAI's Sign in with ChatGPT for open-source, locally run apps
/// (developers.openai.com/siwc/token-sharing-open-source/sign-in). OAuth with PKCE in the user's
/// browser, answered on a loopback address this app listens on (http://127.0.0.1:1455/auth/callback;
/// only the port may change). Ported from the owner's Mode app (engine/llm ChatGptAuth.kt and
/// feature/settings ChatGptAccount.kt), which works: every sign-in registers TezDive again
/// (client_id=dynamic_agent_client, agent_name_hint=TezDive, ext_agent_host_id=this Mac's id) and the
/// answer brings the client id to use with that account's tokens (an issued id belongs to one
/// account or workspace only).
///
/// The tokens live in one login-keychain item (`CHATGPT_ACCOUNT`), never in a file or the log. The
/// access token lasts an hour; `freshToken` refreshes it, and each refresh brings a new refresh
/// token that replaces the old one. Only the access token ever leaves the app: to the core, through
/// its environment (`TEZDIVE_CHATGPT_TOKEN`).
///
/// The ID token only says who signed in (shown in the windows). As in Mode, it is not verified: it
/// comes straight from OpenAI's token endpoint over TLS, and state plus PKCE tie the answer to this
/// attempt. A nonce in it that isn't this attempt's is still refused.

/// What the app keeps of a sign-in. Signing out clears the tokens but keeps this Mac's host id and
/// the client id (OpenAI: "retain its account/client mapping and this host's ID").
struct ChatGPTRecord: Codable, Equatable {
    var hostID: String
    var clientID: String?
    var email: String?
    var subject: String?
    var idToken: String?
    var accessToken: String?
    var refreshToken: String?
    var expiresAt: Double = 0  // seconds since 1970
    var scopes: [String] = []

    var canUsePlan: Bool { scopes.contains(ChatGPTAuth.planScope) }
    var isSignedIn: Bool { !(refreshToken ?? "").isEmpty && canUsePlan }

    mutating func forgetTokens() {
        (idToken, accessToken, refreshToken, expiresAt, scopes) = (nil, nil, nil, 0, [])
    }
}

/// Something went wrong, said in one sentence. `signInAgain`: the tokens are no good any more.
struct SignInProblem: Error, Equatable {
    let words: String
    var signInAgain = false
}

/// The parts of the flow that are only arithmetic and parsing, so they can be tested.
enum ChatGPTAuth {
    static let issuer = "https://auth.openai.com"
    static let api = "https://api.openai.com/v1"
    static let register = "dynamic_agent_client"
    static let planScope = "chatgpt.tokens.use.direct"
    static let scopes = "openid profile email offline_access resource.invoke \(planScope)"
    static let port: UInt16 = 1455
    static let path = "/auth/callback"
    static let appName = "TezDive"
    static let tokenURL = URL(string: issuer + "/api/accounts/oauth/token")!
    static let revokeURL = URL(string: issuer + "/api/accounts/oauth/revoke")!
    static let usagePage = URL(string: "https://chatgpt.com/settings/usage")!

    static let signInAgain = "ChatGPT needs you to sign in again."
    static let notAllowed = "ChatGPT didn’t allow TezDive to use your plan. Sign in again and allow it, or use a key below."

    /// One sign-in attempt: what to keep until the browser comes back.
    struct Attempt {
        let verifier: String
        let state: String
        let nonce: String
        let redirect: String
        let clientID: String?  // nil: TezDive registers now
        let hostID: String
        var challenge: String { ChatGPTAuth.challenge(verifier) }
    }

    struct Tokens {
        let access: String
        let refresh: String?
        let expiresIn: Double
        let scopes: [String]
        let idToken: String?
    }

    static func base64url(_ data: Data) -> String { OAuth.base64url(data) }
    static func random(_ bytes: Int = 32) -> String { OAuth.random(bytes) }
    static func challenge(_ verifier: String) -> String { OAuth.challenge(verifier) }

    static func attempt(port: UInt16, clientID: String?, hostID: String) -> Attempt {
        Attempt(verifier: random(48), state: random(), nonce: random(), redirect: "http://127.0.0.1:\(port)\(path)",
                clientID: clientID, hostID: hostID)
    }

    static func authorizeURL(_ a: Attempt) -> URL {
        var items: [(String, String)] = [("client_id", a.clientID ?? register)]
        if a.clientID == nil { items.append(("agent_name_hint", appName)) }
        items += [("ext_agent_host_id", a.hostID), ("response_type", "code"), ("redirect_uri", a.redirect),
                  ("scope", scopes), ("resource", api), ("state", a.state), ("nonce", a.nonce),
                  ("code_challenge_method", "S256"), ("code_challenge", a.challenge)]
        return URL(string: issuer + "/api/accounts/authorize?" + String(data: form(items), encoding: .utf8)!)!
    }

    /// The browser's request to the loopback ("/auth/callback?code=...&state=..."): the code and the
    /// client id to use, or why not. A refusal or another attempt's answer is never a code to use.
    static func read(callback target: String, for a: Attempt) -> Result<(code: String, clientID: String), SignInProblem> {
        let query = OAuth.query(target)
        func value(_ name: String) -> String? { query[name] }
        guard value("state") == a.state else {
            return .failure(SignInProblem(words: "ChatGPT answered an older sign-in. Try again."))
        }
        if let error = value("error") {
            if error == "access_denied" { return .failure(SignInProblem(words: notAllowed)) }
            return .failure(SignInProblem(words: "ChatGPT sign-in didn’t finish (\(error.prefix(40))). Try again."))
        }
        guard let code = value("code"), !code.isEmpty else {
            return .failure(SignInProblem(words: "ChatGPT sent no sign-in code. Try again."))
        }
        let issued = value("client_id").flatMap { $0.isEmpty || $0 == register ? nil : $0 }
        if let saved = a.clientID {
            if let issued, issued != saved {
                return .failure(SignInProblem(words: "ChatGPT answered for another registration. Try again."))
            }
            return .success((code, saved))
        }
        guard let issued else {
            return .failure(SignInProblem(words: "ChatGPT didn’t finish registering TezDive. Try again."))
        }
        return .success((code, issued))
    }

    static func exchange(code: String, _ a: Attempt, clientID: String) -> [(String, String)] {
        [("grant_type", "authorization_code"), ("client_id", clientID), ("code", code), ("code_verifier", a.verifier),
         ("redirect_uri", a.redirect), ("resource", api)]
    }

    static func refresh(_ token: String, clientID: String) -> [(String, String)] {
        [("grant_type", "refresh_token"), ("client_id", clientID), ("refresh_token", token), ("resource", api)]
    }

    static func revoke(_ token: String, clientID: String) -> [(String, String)] {
        [("token", token), ("token_type_hint", "refresh_token"), ("client_id", clientID)]
    }

    static func form(_ fields: [(String, String)]) -> Data { OAuth.form(fields) }

    /// The token endpoint's answer. Its error codes are OpenAI's (errors-and-recovery); the body is
    /// never quoted, it may echo what was sent.
    static func tokens(_ data: Data?, status: Int) -> Result<Tokens, SignInProblem> {
        switch OAuth.answer(data, status: status) {
        case .refused: return .failure(SignInProblem(words: signInAgain, signInAgain: true))
        case .failed(let status):
            return .failure(SignInProblem(words: "ChatGPT’s sign-in service didn’t answer (\(status > 0 ? "HTTP \(status)" : "no answer")). Try again in a minute."))
        case .noToken: return .failure(SignInProblem(words: "ChatGPT sent no token. Try again."))
        case .tokens(let t):
            return .success(Tokens(access: t.access, refresh: t.refresh, expiresIn: t.expiresIn ?? 3600, scopes: t.scopes, idToken: t.idToken))
        }
    }

    /// The ID token's claims (its middle part), not verified here.
    static func claims(_ jwt: String?) -> [String: Any]? {
        let parts = (jwt ?? "").split(separator: ".")
        guard parts.count >= 2 else { return nil }
        var body = String(parts[1]).replacingOccurrences(of: "-", with: "+").replacingOccurrences(of: "_", with: "/")
        while body.count % 4 != 0 { body += "=" }
        return Data(base64Encoded: body).flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
    }

    /// Who signed in, from the ID token when there is one (Mode reads it the same way, unchecked).
    /// Only a nonce that belongs to another attempt is refused.
    static func identity(_ idToken: String?, _ a: Attempt) -> Result<(email: String?, subject: String?), SignInProblem> {
        guard let c = claims(idToken) else { return .success((nil, nil)) }
        if let nonce = c["nonce"] as? String, nonce != a.nonce {
            return .failure(SignInProblem(words: "ChatGPT’s answer didn’t match this sign-in. Try again."))
        }
        return .success((c["email"] as? String, c["sub"] as? String))
    }
}

/// The signed-in ChatGPT account. Everything runs on the main queue.
final class ChatGPTAccount {
    /// POST a form; the answer's body and HTTP status (0: no answer at all).
    typealias Post = (URL, Data, @escaping (Data?, Int) -> Void) -> Void

    private let load: () -> ChatGPTRecord?
    private let store: (ChatGPTRecord) -> Bool
    private let post: Post
    private let now: () -> Double
    private let listen: (@escaping (String) -> Void, @escaping (UInt16?) -> Void) -> Loopback
    private var loopback: Loopback?
    private var attempt: ChatGPTAuth.Attempt?
    private var finishing: ((String?) -> Void)?
    private var generation = 0
    private var waiting: [(String?, String?) -> Void] = []
    /// How long the browser has to come back.
    var patience: TimeInterval = 300

    init(load: @escaping () -> ChatGPTRecord?, store: @escaping (ChatGPTRecord) -> Bool, post: @escaping Post,
         now: @escaping () -> Double = { Date().timeIntervalSince1970 },
         listen: @escaping (@escaping (String) -> Void, @escaping (UInt16?) -> Void) -> Loopback = {
             Loopback(ports: [ChatGPTAuth.port, 0], path: ChatGPTAuth.path, name: "ChatGPT", answer: $0, ready: $1)
         }) {
        (self.load, self.store, self.post, self.now, self.listen) = (load, store, post, now, listen)
    }

    static let keychainName = "CHATGPT_ACCOUNT"

    static let shared = ChatGPTAccount(
        load: { Keychain.get(keychainName).flatMap { try? JSONDecoder().decode(ChatGPTRecord.self, from: Data($0.utf8)) } },
        store: { record in
            guard let data = try? JSONEncoder().encode(record), let text = String(data: data, encoding: .utf8) else { return false }
            return Keychain.set(keychainName, text)
        },
        post: { url, body, done in
            var request = URLRequest(url: url, timeoutInterval: 20)
            request.httpMethod = "POST"
            request.setValue("application/x-www-form-urlencoded", forHTTPHeaderField: "Content-Type")
            request.httpBody = body
            URLSession.shared.dataTask(with: request) { data, response, _ in
                let status = (response as? HTTPURLResponse)?.statusCode ?? 0
                DispatchQueue.main.async { done(data, status) }
            }.resume()
        })

    var isSignedIn: Bool { load()?.isSignedIn ?? false }
    var email: String? { load()?.email }
    var expiresAt: Double { load()?.accessToken == nil ? 0 : load()?.expiresAt ?? 0 }
    var isWaiting: Bool { finishing != nil }

    /// Opens OpenAI's sign-in page with `open`; `done` gets nil when signed in, or one sentence.
    /// Like Mode, each sign-in registers TezDive anew, so any ChatGPT account can sign in.
    func signIn(open: @escaping (URL) -> Void, done: @escaping (String?) -> Void) {
        cancel()
        var record = load() ?? ChatGPTRecord(hostID: "urn:uuid:" + UUID().uuidString.lowercased())
        if load() == nil { _ = store(record) }  // this Mac's id stays the same from now on
        record.clientID = nil
        generation += 1
        let now = generation
        finishing = done
        loopback = listen({ [weak self] target in self?.answered(target, now) }, { [weak self] port in
            guard let self, self.generation == now else { return }
            guard let port else { return self.finish("TezDive couldn’t listen for ChatGPT’s answer on this Mac. Try again.") }
            let a = ChatGPTAuth.attempt(port: port, clientID: record.clientID, hostID: record.hostID)
            self.attempt = a
            open(ChatGPTAuth.authorizeURL(a))
        })
        DispatchQueue.main.asyncAfter(deadline: .now() + patience) { [weak self] in
            guard let self, self.generation == now, self.attempt != nil, self.finishing != nil else { return }
            self.finish("The browser didn’t come back. Try again.")
        }
    }

    private func answered(_ target: String, _ which: Int) {
        guard which == generation, let a = attempt else { return }
        loopback?.stop()
        NSApp?.activate(ignoringOtherApps: true)
        switch ChatGPTAuth.read(callback: target, for: a) {
        case .failure(let problem): finish(problem.words)
        case .success(let (code, clientID)):
            post(ChatGPTAuth.tokenURL, ChatGPTAuth.form(ChatGPTAuth.exchange(code: code, a, clientID: clientID))) { [weak self] data, status in
                guard let self, which == self.generation else { return }
                self.exchanged(ChatGPTAuth.tokens(data, status: status), a, clientID)
            }
        }
    }

    private func exchanged(_ result: Result<ChatGPTAuth.Tokens, SignInProblem>, _ a: ChatGPTAuth.Attempt, _ clientID: String) {
        let tokens: ChatGPTAuth.Tokens
        switch result {
        case .failure(let problem): return finish(problem.signInAgain ? "ChatGPT didn’t accept that sign-in. Try again." : problem.words)
        case .success(let t): tokens = t
        }
        guard tokens.scopes.contains(ChatGPTAuth.planScope) else { return finish(ChatGPTAuth.notAllowed) }
        guard let refresh = tokens.refresh, !refresh.isEmpty else { return finish("ChatGPT sent no refresh token. Try again.") }
        let who: (email: String?, subject: String?)
        switch ChatGPTAuth.identity(tokens.idToken, a) {
        case .failure(let problem): return finish(problem.words)
        case .success(let w): who = w
        }
        var record = load() ?? ChatGPTRecord(hostID: a.hostID)
        record.clientID = clientID
        record.subject = who.subject
        record.email = who.email
        keep(tokens, in: &record)
        record.idToken = tokens.idToken
        guard store(record) else { return finish("Signed in, but macOS wouldn’t let me save it. Unlock this Mac’s keychain and try again.") }
        finish(nil)
    }

    private func keep(_ t: ChatGPTAuth.Tokens, in record: inout ChatGPTRecord) {
        record.accessToken = t.access
        if let r = t.refresh, !r.isEmpty { record.refreshToken = r }
        record.expiresAt = now() + t.expiresIn
        if !t.scopes.isEmpty { record.scopes = t.scopes }
        if t.idToken != nil { record.idToken = t.idToken }
    }

    private func finish(_ problem: String?) {
        loopback?.stop()
        loopback = nil
        attempt = nil
        let done = finishing
        finishing = nil
        done?(problem)
    }

    /// Stops waiting for the browser.
    func cancel() {
        generation += 1
        loopback?.stop()
        loopback = nil
        attempt = nil
        finishing = nil
    }

    /// An access token good for at least `minimumLife` seconds, refreshed when needed: `done(token, nil)`,
    /// or `done(nil, sentence)`. A refresh OpenAI refuses for good signs out; a network failure doesn't.
    func freshToken(minimumLife: Double = 60, done: @escaping (String?, String?) -> Void) {
        guard let record = load(), record.isSignedIn, let clientID = record.clientID, let refresh = record.refreshToken else {
            return done(nil, ChatGPTAuth.signInAgain)
        }
        if let access = record.accessToken, record.expiresAt - now() > minimumLife { return done(access, nil) }
        waiting.append(done)
        guard waiting.count == 1 else { return }  // one refresh at a time: the old refresh token works once
        let now = generation
        post(ChatGPTAuth.tokenURL, ChatGPTAuth.form(ChatGPTAuth.refresh(refresh, clientID: clientID))) { [weak self] data, status in
            guard let self else { return }
            let callers = self.waiting
            self.waiting = []
            guard now == self.generation, var record = self.load(), record.refreshToken == refresh else {
                return callers.forEach { $0(nil, "ChatGPT’s sign-in changed meanwhile. Try again.") }
            }
            switch ChatGPTAuth.tokens(data, status: status) {
            case .success(let t):
                self.keep(t, in: &record)
                _ = self.store(record)
                callers.forEach { $0(t.access, nil) }
            case .failure(let problem):
                if problem.signInAgain {
                    record.forgetTokens()
                    _ = self.store(record)
                }
                callers.forEach { $0(nil, problem.words) }
            }
        }
    }

    /// Signs out here at once, then asks OpenAI to end the session. `done` gets nil when OpenAI
    /// confirmed, or a sentence saying it didn't.
    func signOut(done: @escaping (String?) -> Void = { _ in }) {
        cancel()
        waiting = []
        guard var record = load() else { return done(nil) }
        let refresh = record.refreshToken, clientID = record.clientID
        record.forgetTokens()
        _ = store(record)
        guard let refresh, let clientID else { return done(nil) }
        post(ChatGPTAuth.revokeURL, ChatGPTAuth.form(ChatGPTAuth.revoke(refresh, clientID: clientID))) { _, status in
            done(status == 200 ? nil : "Signed out on this Mac. ChatGPT didn’t confirm it; you can also disconnect TezDive in ChatGPT’s settings.")
        }
    }
}
