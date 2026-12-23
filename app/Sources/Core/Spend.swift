import Foundation

/// What the model has cost. The core keeps dollars per day in a file: {"2026-12-23": 0.42}.
struct Spend: Equatable {
    var today = 0.0
    var month = 0.0

    static let file = FileManager.default.homeDirectoryForCurrentUser
        .appendingPathComponent("Library/Application Support/TezDive/spend.json")

    private static let day: DateFormatter = {
        let format = DateFormatter()
        format.locale = Locale(identifier: "en_US_POSIX")
        format.dateFormat = "yyyy-MM-dd"
        return format
    }()

    static var now: Spend {
        guard let data = try? Data(contentsOf: file),
              let days = try? JSONDecoder().decode([String: Double].self, from: data) else { return Spend() }
        let today = day.string(from: Date())
        return Spend(today: days[today] ?? 0,
                     month: days.filter { $0.key.hasPrefix(today.prefix(7)) }.values.reduce(0, +))
    }
}
