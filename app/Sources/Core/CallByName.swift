import Foundation

/// Whether Vocenna, while it is paused, listens for its name. Off to begin with: the microphone stays on for it.
enum CallByName {
    private static let key = "callByName"

    static var isOn: Bool {
        get { UserDefaults.standard.bool(forKey: key) }
        set { UserDefaults.standard.set(newValue, forKey: key) }
    }
}
