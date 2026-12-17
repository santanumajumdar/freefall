import AppKit
import Foundation

/// Background main-runloop watchdog and instant hot-restart helper.
final class Watchdog {
    static let shared = Watchdog()

    private let queue = DispatchQueue(label: "ai.freefall.watchdog")
    private var timer: DispatchSourceTimer?
    private let lock = NSLock()
    private var lastPong = Date()
    private var warnedStall = false

    private init() {}

    func start() {
        stop()
        lock.withLock {
            lastPong = Date()
            warnedStall = false
        }
        let t = DispatchSource.makeTimerSource(queue: queue)
        t.schedule(deadline: .now() + 3, repeating: 3.0)
        t.setEventHandler { [weak self] in
            guard let self else { return }
            let elapsed = self.lock.withLock { Date().timeIntervalSince(self.lastPong) }
            if elapsed > 12 {
                let shouldLog = self.lock.withLock {
                    if self.warnedStall { return false }
                    self.warnedStall = true
                    return true
                }
                if shouldLog {
                    NSLog("Freefall Watchdog: main runloop stalled for %.1f s (press Ctrl+Opt+Cmd+Esc to restart)", elapsed)
                }
            }
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.lock.withLock {
                    self.lastPong = Date()
                    self.warnedStall = false
                }
            }
        }
        timer = t
        t.resume()
    }

    func stop() {
        timer?.cancel()
        timer = nil
    }

    /// Cleanly terminate child brain and relaunch Freefall.app (safe from any thread).
    static func forceRestart() {
        let bundlePath = Bundle.main.bundleURL.path
        AppState.shared.brain.stop()
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        p.arguments = ["-n", bundlePath]
        try? p.run()
        exit(0)
    }
}
