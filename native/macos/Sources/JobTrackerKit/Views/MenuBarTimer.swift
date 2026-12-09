import AppKit
import Combine

/// Menu-bar timer (R9, 9 Dec 2026): the running subject's colour and elapsed
/// time, with Stop, Resume and Start/Switch for every active subject. It uses
/// the Subjects page's own timer calls, so engine rules (one timer, short
/// sessions discarded, quit refused while tracking) stay in one place. A menu
/// choice is deliberate, so switching here needs no extra confirmation.
@MainActor
final class MenuBarTimer: NSObject, NSMenuDelegate {
    private let model: AppModel
    private let openWindow: () -> Void
    private let item: NSStatusItem
    private var observers: Set<AnyCancellable> = []
    private var tick: Timer?

    init(model: AppModel, openWindow: @escaping () -> Void) {
        self.model = model
        self.openWindow = openWindow
        item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        super.init()
        let menu = NSMenu()
        menu.delegate = self
        menu.autoenablesItems = false
        item.menu = menu
        item.button?.setAccessibilityLabel("JobTracker timer")
        model.$timer.receive(on: RunLoop.main).sink { [weak self] _ in self?.refresh() }.store(in: &observers)
        refresh()
    }

    /// Minutes are enough in the menu bar; a 15 s tick keeps it current
    /// without per-second redraws. Idle shows only the icon and no timer runs.
    private func refresh() {
        guard let button = item.button else { return }
        let running = model.timer.active != nil
        if running {
            if tick == nil {
                let timer = Timer(timeInterval: 15, repeats: true) { [weak self] _ in Task { @MainActor in self?.refresh() } }
                RunLoop.main.add(timer, forMode: .common)
                tick = timer
            }
        } else {
            tick?.invalidate()
            tick = nil
        }
        button.image = NSImage(systemSymbolName: "timer", accessibilityDescription: "JobTracker")
        button.image?.isTemplate = true
        button.imagePosition = running ? .noImage : .imageOnly
        guard running else {
            button.attributedTitle = NSAttributedString(string: "")
            button.toolTip = "JobTracker: nothing tracking"
            return
        }
        let subject = model.timer.subject
        let colour = subject.map { RGBA(hex: $0.color).nsColor } ?? NSColor.controlAccentColor
        let font = NSFont.monospacedDigitSystemFont(ofSize: NSFont.systemFontSize, weight: .regular)
        let title = NSMutableAttributedString(string: "\u{25CF} ", attributes: [.foregroundColor: colour, .font: font])
        title.append(NSAttributedString(string: Self.menuClock(model.elapsed()), attributes: [.font: font]))
        button.attributedTitle = title
        button.toolTip = "Tracking \(subject?.name ?? "a subject")"
    }

    /// `0:07`, `1:05`: hours and minutes, like a clock face.
    nonisolated static func menuClock(_ seconds: Int) -> String {
        let seconds = max(0, seconds)
        return String(format: "%d:%02d", seconds / 3600, (seconds % 3600) / 60)
    }

    // MARK: menu

    func menuNeedsUpdate(_ menu: NSMenu) {
        menu.removeAllItems()
        let store = model.subjects
        if store.list == nil { Task { @MainActor in await store.reload() } }
        if let active = model.timer.active, let subject = model.timer.subject {
            let header = menu.addItem(withTitle: "Tracking \(subject.name) \u{00B7} \(DurationText.short(model.elapsed()))", action: nil, keyEquivalent: "")
            header.isEnabled = false
            menu.addItem(action("Stop", enabled: active.uid != nil) { await store.stop() })
        } else if let resume = store.resumeSubject {
            menu.addItem(action("Resume \(resume.name)", enabled: !store.busy.contains(resume.uid)) { await store.start(resume) })
        }
        let choices = (store.list?.archived == false ? store.subjects : []).filter { !$0.archived }
        if !choices.isEmpty {
            menu.addItem(.separator())
            let running = model.timer.subject?.uid
            let source = model.timer.active?.uid
            for subject in choices where subject.uid != running {
                let verb = running == nil ? "Start" : "Switch to"
                let entry = action("\(verb) \(subject.name)", enabled: !store.busy.contains(subject.uid)) {
                    if running == nil { await store.start(subject) } else { await store.switchTo(subject, from: source) }
                }
                entry.image = Self.dot(RGBA(hex: subject.color).nsColor)
                menu.addItem(entry)
            }
        } else if store.list == nil {
            menu.addItem(.separator())
            menu.addItem(withTitle: "Loading subjects\u{2026}", action: nil, keyEquivalent: "").isEnabled = false
        }
        menu.addItem(.separator())
        menu.addItem(action("Open JobTracker", enabled: true) { [openWindow] in openWindow() })
    }

    private func action(_ title: String, enabled: Bool, _ run: @escaping @MainActor () async -> Void) -> NSMenuItem {
        let entry = ClosureMenuItem(title: title, run: run)
        entry.isEnabled = enabled && model.engine.isReady
        return entry
    }

    private static func dot(_ colour: NSColor) -> NSImage {
        NSImage(size: NSSize(width: 10, height: 10), flipped: false) { rect in
            colour.setFill()
            NSBezierPath(ovalIn: rect.insetBy(dx: 1, dy: 1)).fill()
            return true
        }
    }
}

/// A menu item that runs an async main-actor closure.
private final class ClosureMenuItem: NSMenuItem {
    private let run: @MainActor () async -> Void

    init(title: String, run: @escaping @MainActor () async -> Void) {
        self.run = run
        super.init(title: title, action: #selector(fire), keyEquivalent: "")
        target = self
    }

    required init(coder: NSCoder) { fatalError("not used") }

    @objc private func fire() { Task { @MainActor in await run() } }
}
