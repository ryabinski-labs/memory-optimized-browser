import AppKit
import Foundation

// MemoryBrowser Shared launcher.
//
// Copies the default Google Chrome profile into a MemoryBrowser-owned profile,
// then launches the signed Chromium binary on that copy. The source profile is
// never modified. On later launches the user can keep the existing copy or
// refresh it from Chrome.

let env = ProcessInfo.processInfo.environment
let home = URL(fileURLWithPath: NSHomeDirectory())

let source = URL(
    fileURLWithPath: env["MB_LAUNCHER_SOURCE"]
        ?? home.appendingPathComponent("Library/Application Support/Google/Chrome").path
)
let dest = URL(
    fileURLWithPath: env["MB_LAUNCHER_DEST"]
        ?? home.appendingPathComponent("Library/Application Support/MemoryBrowser/ChromeProfile").path
)

let bundleDir = Bundle.main.bundleURL.deletingLastPathComponent()
let chromiumCandidates = [
    bundleDir.appendingPathComponent("MemoryBrowser.app"),
    URL(fileURLWithPath: "/Applications/MemoryBrowser.app"),
]
let chromiumApp = chromiumCandidates.first {
    FileManager.default.fileExists(
        atPath: $0.appendingPathComponent("Contents/MacOS/Chromium").path
    )
}

let noPrompt = CommandLine.arguments.contains("--no-prompt")
let forceRefresh = CommandLine.arguments.contains("--refresh")

let copyLog = home.appendingPathComponent("Library/Application Support/MemoryBrowser/copy-error.log")

func run(_ executable: String, _ arguments: [String], log: Bool = false) -> Int32 {
    let process = Process()
    process.executableURL = URL(fileURLWithPath: executable)
    process.arguments = arguments
    var handle: FileHandle?
    if log {
        FileManager.default.createFile(atPath: copyLog.path, contents: nil)
        handle = try? FileHandle(forWritingTo: copyLog)
        process.standardOutput = handle
        process.standardError = handle
    }
    do {
        try process.run()
        process.waitUntilExit()
        try? handle?.close()
        return process.terminationStatus
    } catch {
        if let handle {
            try? handle.write(contentsOf: Data("\(error)\n".utf8))
            try? handle.close()
        }
        return -1
    }
}

func copyErrorDetail() -> String {
    guard let text = try? String(contentsOf: copyLog, encoding: .utf8) else {
        return "No stderr was captured."
    }
    let lines = text.split(separator: "\n").suffix(6).joined(separator: "\n")
    return lines.isEmpty ? "No stderr was captured." : lines
}

func alert(_ title: String, _ message: String, _ buttons: [String]) -> String {
    let alert = NSAlert()
    alert.messageText = title
    alert.informativeText = message
    for button in buttons {
        alert.addButton(withTitle: button)
    }
    alert.alertStyle = .informational
    let response = alert.runModal()
    let index = response.rawValue - NSApplication.ModalResponse.alertFirstButtonReturn.rawValue
    return buttons.indices.contains(index) ? buttons[index] : "Cancel"
}

func chromeRunning() -> Bool {
    NSWorkspace.shared.runningApplications.contains {
        $0.bundleIdentifier == "com.google.Chrome"
    }
}

func quitChrome() -> Bool {
    for app in NSWorkspace.shared.runningApplications where app.bundleIdentifier == "com.google.Chrome" {
        app.terminate()
    }
    let deadline = Date().addingTimeInterval(12)
    while Date() < deadline {
        if !chromeRunning() { return true }
        RunLoop.current.run(until: Date().addingTimeInterval(0.2))
    }
    return !chromeRunning()
}

func removeSingletons(_ profile: URL) {
    for name in ["SingletonLock", "SingletonSocket", "SingletonCookie", "DevToolsActivePort"] {
        try? FileManager.default.removeItem(at: profile.appendingPathComponent(name))
    }
}

func stripLiveSessions(_ profile: URL) {
    // Copying live cookies/session storage into a second browser can make the
    // sites rotate or revoke the original Chrome session. Keep bookmarks,
    // history, passwords, extensions, preferences, and tabs; require a fresh
    // sign-in in MemoryBrowser.
    let relative = [
        "Default/Cookies",
        "Default/Cookies-journal",
        "Default/Network/Cookies",
        "Default/Network/Cookies-journal",
        "Default/Session Storage",
        "Default/Local Storage",
        "Default/IndexedDB",
        "Default/Service Worker",
    ]
    for path in relative {
        try? FileManager.default.removeItem(at: profile.appendingPathComponent(path))
    }
}

func pruneBackups(_ root: URL) {
    let fm = FileManager.default
    guard let names = try? fm.contentsOfDirectory(atPath: root.path) else { return }
    let ordered = names.sorted()
    for name in ordered.dropLast(3) {
        try? fm.removeItem(at: root.appendingPathComponent(name))
    }
}

func backupExistingProfile() {
    guard FileManager.default.fileExists(atPath: dest.path) else { return }
    let root = home.appendingPathComponent("Library/Application Support/MemoryBrowser/Backups")
    try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    let stamp = ISO8601DateFormatter().string(from: Date())
        .replacingOccurrences(of: ":", with: "-")
    let backup = root.appendingPathComponent("profile-\(stamp)")
    _ = run("/bin/cp", ["-cR", dest.path, backup.path])
    pruneBackups(root)
}

func backupSourceProfile() {
    guard FileManager.default.fileExists(atPath: source.path) else { return }
    let root = home.appendingPathComponent("Library/Application Support/MemoryBrowser/Backups")
    try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
    let stamp = ISO8601DateFormatter().string(from: Date())
        .replacingOccurrences(of: ":", with: "-")
    let backup = root.appendingPathComponent("source-\(stamp)")
    _ = run("/bin/cp", ["-cR", source.path, backup.path])
    pruneBackups(root)
}

func copyProfile() -> Bool {
    guard FileManager.default.fileExists(atPath: source.path) else {
        _ = alert(
            "Chrome profile not found",
            "Expected \(source.path). Open Chrome once, then try again.",
            ["OK"]
        )
        return false
    }
    if chromeRunning() {
        let choice = noPrompt
            ? "Quit Chrome and Copy"
            : alert(
                "Quit Google Chrome first",
                "Chrome must be closed so the copied profile is consistent. Save any open forms before continuing.",
                ["Quit Chrome and Copy", "Cancel"]
            )
        if choice != "Quit Chrome and Copy" { return false }
        if !quitChrome() {
            _ = alert("Chrome did not quit", "Quit Chrome manually, then reopen MemoryBrowser Shared.", ["OK"])
            return false
        }
    }
    try? FileManager.default.createDirectory(
        at: dest.deletingLastPathComponent(), withIntermediateDirectories: true
    )
    backupSourceProfile()
    backupExistingProfile()
    try? FileManager.default.removeItem(at: dest)
    var status = run("/bin/cp", ["-cR", source.path, dest.path], log: true)
    if status != 0 {
        status = run("/usr/bin/ditto", [source.path, dest.path], log: true)
    }
    guard status == 0, FileManager.default.fileExists(atPath: dest.path) else {
        _ = alert(
            "Profile copy failed",
            "Could not copy \(source.path) to \(dest.path).\n\n\(copyErrorDetail())",
            ["OK"]
        )
        return false
    }
    removeSingletons(dest)
    stripLiveSessions(dest)
    return true
}

func launchChromium() {
    guard let chromiumApp else {
        _ = alert(
            "MemoryBrowser.app not found",
            "Keep MemoryBrowser Shared.app and MemoryBrowser.app in the same folder, or install MemoryBrowser.app in /Applications.",
            ["OK"]
        )
        NSApp.terminate(nil)
        return
    }
    let binary = chromiumApp.appendingPathComponent("Contents/MacOS/Chromium")
    let process = Process()
    process.executableURL = binary
    process.arguments = [
        "--user-data-dir=\(dest.path)",
        "--restore-last-session",
        "--no-default-browser-check",
        "--no-first-run",
        "--disable-speech-api",
    ]
    do {
        try process.run()
    } catch {
        _ = alert("Could not launch MemoryBrowser", error.localizedDescription, ["OK"])
    }
    NSApp.terminate(nil)
}

let app = NSApplication.shared
app.setActivationPolicy(.regular)
app.activate(ignoringOtherApps: true)

if noPrompt || forceRefresh {
    if forceRefresh || !FileManager.default.fileExists(atPath: dest.path) {
        if !copyProfile() {
            NSApp.terminate(nil)
            exit(1)
        }
    }
    launchChromium()
} else {
    let exists = FileManager.default.fileExists(atPath: dest.path)
    if !exists {
        let choice = alert(
            "Copy your Chrome profile?",
            "MemoryBrowser will copy bookmarks, history, extensions, passwords, cookies, and the last session into its own profile. Chrome will be closed during the copy. The original profile is not modified.",
            ["Copy Chrome Profile", "Cancel"]
        )
        if choice == "Copy Chrome Profile", copyProfile() {
            launchChromium()
        } else {
            NSApp.terminate(nil)
        }
    } else {
        let choice = alert(
            "MemoryBrowser Shared",
            "Use the existing MemoryBrowser profile, or refresh it from Chrome now? Refreshing replaces the MemoryBrowser copy; Chrome will be closed.",
            ["Use Existing", "Refresh from Chrome", "Cancel"]
        )
        if choice == "Refresh from Chrome" {
            if copyProfile() { launchChromium() } else { NSApp.terminate(nil) }
        } else if choice == "Use Existing" {
            launchChromium()
        } else {
            NSApp.terminate(nil)
        }
    }
}
