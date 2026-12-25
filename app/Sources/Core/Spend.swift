import Foundation

/// What the model has cost in all. The core keeps it in a file: {"anthropic": 13.69}.
struct Spend: Equatable {
    var anthropic = 0.0

    static let file = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/TezDive/spend.json")

    static var now: Spend {
        guard let data = try? Data(contentsOf: file),
              let spent = try? JSONDecoder().decode([String: Double].self, from: data) else { return Spend() }
        // (it was kept by day before, until the core first writes it anew)
        return Spend(anthropic: spent["anthropic"] ?? spent.values.reduce(0, +))
    }
}
