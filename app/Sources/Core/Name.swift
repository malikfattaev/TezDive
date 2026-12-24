import Foundation

/// What the user calls TezDive; empty for its own name.
enum Name {
    private static let key = "assistantName"

    static var given: String {
        get { UserDefaults.standard.string(forKey: key) ?? "" }
        set { UserDefaults.standard.set(newValue, forKey: key) }
    }
}
