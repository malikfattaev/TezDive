import Foundation
import Security

/// API keys in the user's login keychain, one item per key. The app that saved an item may read
/// it without a question; macOS asks before any other program can. "The app" means its code
/// signature, so a build signed with another certificate (or ad hoc) is asked about once.
enum Keychain {
    static let names = ["ANTHROPIC_API_KEY", "OPENAI_API_KEY", "OPENROUTER_API_KEY", "SONIOX_API_KEY"]
    static let service = "app.tezdive.TezDive"

    private static func item(_ name: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: name]
    }

    static func get(_ name: String) -> String? {
        var query = item(name)
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var found: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &found) == errSecSuccess,
              let data = found as? Data, let value = String(data: data, encoding: .utf8), !value.isEmpty
        else { return nil }
        return value
    }

    @discardableResult
    static func set(_ name: String, _ value: String) -> Bool {
        let data = [kSecValueData as String: Data(value.utf8)]
        var status = SecItemUpdate(item(name) as CFDictionary, data as CFDictionary)
        if status == errSecItemNotFound {
            var new = item(name).merging(data) { $1 }
            new[kSecAttrLabel as String] = "TezDive: \(name)"
            status = SecItemAdd(new as CFDictionary, nil)
        }
        if status == errSecSuccess { DeletedKeys.mark(name, false) }
        return status == errSecSuccess
    }

    static func delete(_ name: String) {
        SecItemDelete(item(name) as CFDictionary)
        DeletedKeys.mark(name, true)
    }
}

/// Names (never values) of the keys deleted in Settings: they stay deleted when secrets.env or the
/// environment still has one, until a new key is saved.
enum DeletedKeys {
    static func names(_ defaults: UserDefaults = .standard) -> Set<String> {
        Set(defaults.stringArray(forKey: "deletedKeys") ?? [])
    }

    static func mark(_ name: String, _ deleted: Bool, _ defaults: UserDefaults = .standard) {
        var all = names(defaults)
        if deleted { all.insert(name) } else { all.remove(name) }
        defaults.set(all.sorted(), forKey: "deletedKeys")
    }
}
