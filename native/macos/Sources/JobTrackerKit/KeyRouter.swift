import AppKit
import SwiftUI

/// Window-level keys with the Qt window's ownership rules.
///
/// * Text input keeps its keys (digits, arrows, letters), date fields included.
/// * Escape closes the innermost panel, then weight fullscreen, then the
///   Completed/Archived views.
/// * With a panel open, only the topmost goal panel receives digits (toggling
///   its numbered milestones once per press); nothing below a panel reacts.
/// * Without a panel: Left/Right change pages, Up/Down choose the graph mode
///   and W/M/Y/A the graph range on Graphs, digits open goals on Goals.
///   Digits elsewhere pass through untouched.
/// * Held keys never repeat these actions, and key actions never animate.
final class KeyRouter {
    private weak var model: AppModel?
    private weak var window: NSWindow?
    private var monitor: Any?

    init(model: AppModel, window: NSWindow) {
        self.model = model
        self.window = window
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self else { return event }
            return self.handle(event) ? nil : event
        }
    }

    deinit { if let monitor { NSEvent.removeMonitor(monitor) } }

    private var textInputFocused: Bool { Self.isTextInput(window?.firstResponder) }

    /// Text fields, their field editors (`NSText`) and date fields keep their
    /// keys. SwiftUI's field-style `DatePicker` is an `NSDatePicker`, which is
    /// neither of the other two, so typing a weight date used to lose its
    /// digits and Left/Right changed the page instead of the date part.
    static func isTextInput(_ responder: NSResponder?) -> Bool {
        var view = responder as? NSView
        while let current = view {
            if current is NSText || current is NSTextField || current is NSDatePicker { return true }
            view = current.superview
        }
        return false
    }

    /// Keyboard actions land on the next frame: no fades, pulses or springs.
    /// `disablesAnimations` also stops `.animation(_:value:)` modifiers from
    /// adding their own animation back, as ReorderableCards does after a drop.
    private func instantly(_ action: () -> Void) {
        var transaction = Transaction(animation: nil)
        transaction.disablesAnimations = true
        withTransaction(transaction, action)
    }

    /// Returns true when the event was consumed.
    func handle(_ event: NSEvent) -> Bool {
        guard let model, let window, event.window === window || event.windowNumber == window.windowNumber else { return false }
        let modifiers = event.modifierFlags.intersection([.command, .control, .option])
        if !modifiers.isEmpty { return false }
        let key = event.charactersIgnoringModifiers?.lowercased() ?? ""

        if event.keyCode == 53 {  // Escape
            if event.isARepeat { return true }
            if NSEvent.pressedMouseButtons & 1 != 0 {
                NotificationCenter.default.post(name: .cancelCardDrag, object: nil)
                return true
            }
            if textInputFocused && model.panels.isEmpty {
                window.makeFirstResponder(nil)
                return true
            }
            instantly { model.escape() }
            return true
        }
        if textInputFocused { return false }

        let digit = Int(key).flatMap { (1...9).contains($0) ? $0 : nil }
        if let top = model.topPanel {
            if (event.keyCode == 125 || event.keyCode == 126), case .sessions(let panel) = top.kind {
                if !event.isARepeat { instantly { panel.selectAdjacent(event.keyCode == 125 ? 1 : -1) } }
                return true
            }
            guard let digit else { return false }
            if !event.isARepeat, case .goal(let goalModel) = top.kind { instantly { goalModel.toggleNumber(digit) } }
            return true
        }
        if case .ready = model.connection {} else { return false }

        switch event.keyCode {
        case 123, 124:  // Left, Right
            if !event.isARepeat { instantly { model.navigate(event.keyCode == 123 ? -1 : 1) } }
            return true
        case 126, 125:  // Up, Down
            guard model.page == .graphs else { return false }
            if !event.isARepeat { instantly { model.graphs.setMode(event.keyCode == 126 ? "bar" : "agenda") } }
            return true
        default:
            break
        }
        if let digit, model.page == .goals {
            if !event.isARepeat { instantly { model.goals.openByNumber(digit) } }
            return true
        }
        if model.page == .graphs, let preset = ["w": "weeks", "m": "months", "y": "year", "a": "all"][key] {
            if !event.isARepeat { instantly { model.graphs.setRange(preset) } }
            return true
        }
        return false
    }
}
