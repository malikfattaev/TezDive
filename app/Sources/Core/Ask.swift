import Foundation

/// What TezDive asks about before doing it. To begin with it sends by itself, and asks about what
/// can't be taken back; the user changes that.
enum Ask: String, CaseIterable {
    case send, delete, pay

    var title: String {
        switch self {
        case .send: return "Отправкой"
        case .delete: return "Удалением"
        case .pay: return "Оплатой"
        }
    }

    private var key: String { "dontAsk.\(rawValue)" }

    var isOn: Bool {
        get { UserDefaults.standard.object(forKey: key) == nil ? self != .send : !UserDefaults.standard.bool(forKey: key) }
        nonmutating set { UserDefaults.standard.set(!newValue, forKey: key) }
    }

    /// For the core: "send,delete".
    static var turnedOff: String { allCases.filter { !$0.isOn }.map(\.rawValue).joined(separator: ",") }
}
