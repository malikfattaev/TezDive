import AppKit
import CryptoKit
import Network

/// The parts of an OAuth sign-in that every provider shares: PKCE, request bodies, reading a
/// token endpoint's answer, and the loopback the browser comes back to. Used by "Continue with
/// ChatGPT" (ChatGPTSignIn.swift) and by provider plugins (ProviderPlugins.swift).
enum OAuth {
    static func base64url(_ data: Data) -> String {
        data.base64EncodedString().replacingOccurrences(of: "+", with: "-").replacingOccurrences(of: "/", with: "_")
            .replacingOccurrences(of: "=", with: "")
    }

    static func random(_ bytes: Int = 32) -> String {
        var data = Data(count: bytes)
        let ok = data.withUnsafeMutableBytes { SecRandomCopyBytes(kSecRandomDefault, bytes, $0.baseAddress!) }
        precondition(ok == errSecSuccess, "no random numbers")
        return base64url(data)
    }

    /// PKCE S256: base64url of SHA-256 of the verifier, without padding.
    static func challenge(_ verifier: String) -> String { base64url(Data(SHA256.hash(data: Data(verifier.utf8)))) }

    /// `application/x-www-form-urlencoded`, in the order given.
    static func form(_ fields: [(String, String)]) -> Data {
        var allowed = CharacterSet.alphanumerics
        allowed.insert(charactersIn: "-._~")
        let text = fields.map { "\($0)=\($1.addingPercentEncoding(withAllowedCharacters: allowed) ?? "")" }.joined(separator: "&")
        return Data(text.utf8)
    }

    /// The same fields as one JSON object of strings.
    static func json(_ fields: [(String, String)]) -> Data {
        let object = Dictionary(fields, uniquingKeysWith: { $1 })
        return (try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])) ?? Data("{}".utf8)
    }

    /// The query of a request target ("/callback?code=...&state=...") as name -> value.
    static func query(_ target: String) -> [String: String] {
        let items = URLComponents(string: "http://127.0.0.1" + target)?.queryItems ?? []
        return Dictionary(items.map { ($0.name, $0.value ?? "") }, uniquingKeysWith: { first, _ in first })
    }

    /// What a token endpoint sent: a JSON object, or a form-encoded body (some providers answer
    /// that way unless asked for JSON). Anything else is no fields at all.
    static func fields(_ data: Data?) -> [String: Any] {
        guard let data, !data.isEmpty else { return [:] }
        if let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] { return json }
        guard let text = String(data: data, encoding: .utf8), text.contains("="), !text.contains("<") else { return [:] }
        let items = URLComponents(string: "http://x/?" + text.trimmingCharacters(in: .whitespacesAndNewlines))?.queryItems ?? []
        return Dictionary(items.map { ($0.name, $0.value ?? "") as (String, Any) }, uniquingKeysWith: { first, _ in first })
    }

    struct Tokens: Equatable {
        let access: String
        let refresh: String?
        let expiresIn: Double?  // nil: the provider didn't say
        let scopes: [String]
        let idToken: String?
    }

    enum Answer: Equatable {
        case tokens(Tokens)
        case refused(String)  // the grant or refresh token is no good any more: sign in again
        case failed(Int)      // no answer, or not a usable one (HTTP status, 0: none): try again later
        case noToken          // an answer without an access token
    }

    /// Error codes that mean the sign-in is over (RFC 6749 5.2, and OpenAI's own).
    static let terminal: Set<String> = ["invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                                        "refresh_token_invalidated", "refresh_token_reused", "invalid_client", "unauthorized_client"]

    /// The token endpoint's answer. The body is never quoted: it may echo what was sent.
    static func answer(_ data: Data?, status: Int) -> Answer {
        let f = fields(data)
        let error = (f["error"] as? String) ?? ((f["error"] as? [String: Any])?["code"] as? String) ?? ""
        guard (200..<300).contains(status), error.isEmpty else {
            if terminal.contains(error) || status == 401 { return .refused(error) }
            return .failed(status)
        }
        guard let access = f["access_token"] as? String, !access.isEmpty else { return .noToken }
        let expires = (f["expires_in"] as? NSNumber)?.doubleValue ?? (f["expires_in"] as? String).flatMap(Double.init)
        let scope = (f["scope"] as? String) ?? ""
        let refresh = (f["refresh_token"] as? String).flatMap { $0.isEmpty ? nil : $0 }
        return .tokens(Tokens(access: access, refresh: refresh, expiresIn: expires,
                              scopes: scope.split(whereSeparator: { $0 == " " || $0 == "," }).map(String.init),
                              idToken: f["id_token"] as? String))
    }
}

/// Listens on 127.0.0.1 for the browser's one request to the callback path. Tries the ports in
/// order (0: any free one). Nothing else is served.
final class Loopback {
    private var listener: NWListener?
    private let queue = DispatchQueue(label: "dev.tezdive.oauth-callback")
    private let path: String
    private let page: String
    private let answer: (String) -> Void
    private var done = false

    /// `ready` gets the port (nil: none could be opened); `answer` gets the request target, once.
    /// Both run on the main queue. `name` is who answered, for the page the browser shows.
    init(ports: [UInt16], path: String, name: String, answer: @escaping (String) -> Void, ready: @escaping (UInt16?) -> Void) {
        self.path = path
        self.page = Loopback.page(name)
        self.answer = answer
        open(ports, ready)
    }

    private func open(_ ports: [UInt16], _ ready: @escaping (UInt16?) -> Void) {
        guard let port = ports.first else { return DispatchQueue.main.async { ready(nil) } }
        let parameters = NWParameters.tcp
        parameters.requiredLocalEndpoint = .hostPort(host: "127.0.0.1", port: port == 0 ? .any : NWEndpoint.Port(rawValue: port)!)
        guard let listener = try? NWListener(using: parameters) else { return open(Array(ports.dropFirst()), ready) }
        self.listener = listener
        listener.newConnectionHandler = { [weak self] in self?.serve($0) }
        listener.stateUpdateHandler = { [weak self, weak listener] state in
            switch state {
            case .ready: DispatchQueue.main.async { ready(listener?.port?.rawValue) }
            case .failed, .waiting:
                listener?.cancel()
                guard let self, self.listener === listener else { return }
                self.open(Array(ports.dropFirst()), ready)
            default: break
            }
        }
        listener.start(queue: queue)
    }

    private func serve(_ connection: NWConnection, _ seen: Data = Data()) {
        if seen.isEmpty { connection.start(queue: queue) }
        connection.receive(minimumIncompleteLength: 1, maximumLength: 16384) { [weak self] data, _, end, error in
            guard let self else { return connection.cancel() }
            let all = seen + (data ?? Data())
            guard let head = String(data: all, encoding: .utf8), head.contains("\r\n\r\n") else {
                if end || error != nil || all.count > 32768 { connection.cancel() } else { self.serve(connection, all) }
                return
            }
            let parts = head.split(separator: "\r\n").first?.split(separator: " ") ?? []
            let target = parts.count > 1 ? String(parts[1]) : ""
            let ours = parts.first == "GET" && (target == self.path || target.hasPrefix(self.path + "?"))
            let page = ours ? self.page : "Not here."
            let reply = "HTTP/1.1 \(ours ? "200 OK" : "404 Not Found")\r\nContent-Type: text/html; charset=utf-8\r\n"
                + "Content-Length: \(page.utf8.count)\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n" + page
            connection.send(content: Data(reply.utf8), completion: .contentProcessed { _ in connection.cancel() })
            guard ours, !self.done else { return }
            self.done = true
            DispatchQueue.main.async { self.answer(target) }
        }
    }

    static func page(_ name: String) -> String {
        let safe = name.replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
        return """
            <!doctype html><html><head><meta charset="utf-8"><title>TezDive</title></head>
            <body style="font: 15px -apple-system, sans-serif; margin: 4em auto; max-width: 30em; color: #1d1d1f">
            <h2>Back to TezDive</h2><p>TezDive has \(safe)’s answer. You can close this tab.</p></body></html>
            """
    }

    func stop() {
        done = true
        listener?.cancel()
        listener = nil
    }
}
