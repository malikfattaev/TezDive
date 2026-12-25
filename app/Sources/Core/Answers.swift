import Foundation

/// How Vocenna answers: aloud, or in text over the flower.
enum Answers: String, CaseIterable {
    case voice, text

    private static let key = "answers"

    var title: String {
        switch self {
        case .voice: return "Voice"
        case .text: return "Text"
        }
    }

    static var chosen: Answers {
        get { UserDefaults.standard.string(forKey: key).flatMap(Answers.init) ?? .voice }
        set { UserDefaults.standard.set(newValue.rawValue, forKey: key) }
    }
}
