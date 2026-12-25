import Foundation

/// What the models have cost in all. The core keeps it in a file: {"anthropic": 13.69, "jev": 0.04}.
struct Spend: Equatable {
    var anthropic = 0.0
    var jev = 0.0

    static let file = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/TezDive/spend.json")

    static var now: Spend {
        guard let data = try? Data(contentsOf: file),
              let spent = try? JSONDecoder().decode([String: Double].self, from: data) else { return Spend() }
        // (it was kept by day before, for Anthropic only, until the core first writes it anew)
        return Spend(anthropic: spent.filter { $0.key != "jev" }.values.reduce(0, +), jev: spent["jev"] ?? 0)
    }
}
