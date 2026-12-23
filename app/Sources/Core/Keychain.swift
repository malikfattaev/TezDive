import Foundation
import Security

/// The API key in the user's login keychain. The app that saved it may read it without a question;
/// macOS asks before any other program can.
enum Keychain {
    static let key = "ANTHROPIC_API_KEY"  // also the name of the variable the core reads it from
    private static let item: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "app.tezdive.TezDive",
        kSecAttrAccount as String: key]

    static func get() -> String? {
        let query = item.merging([kSecReturnData as String: true, kSecMatchLimit as String: kSecMatchLimitOne]) { $1 }
        var found: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &found) == errSecSuccess,
              let data = found as? Data, let value = String(data: data, encoding: .utf8), !value.isEmpty
        else { return nil }
        return value
    }

    static func set(_ value: String) -> Bool {
        let data = [kSecValueData as String: Data(value.utf8)]
        let status = SecItemUpdate(item as CFDictionary, data as CFDictionary)
        guard status == errSecItemNotFound else { return status == errSecSuccess }
        let new = item.merging(data) { $1 }.merging([kSecAttrLabel as String: "TezDive"]) { $1 }
        return SecItemAdd(new as CFDictionary, nil) == errSecSuccess
    }
}
