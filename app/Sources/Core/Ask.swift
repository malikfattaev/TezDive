import Foundation

/// What TezDive asks about before doing it. All of them to begin with; the user turns them off.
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
        get { !UserDefaults.standard.bool(forKey: key) }
        nonmutating set { UserDefaults.standard.set(!newValue, forKey: key) }
    }

    /// For the core: "send,delete".
    static var turnedOff: String { allCases.filter { !$0.isOn }.map(\.rawValue).joined(separator: ",") }
}
