import EventKit
import Foundation

/// EventKit exposes the calendars already configured on the Mac. Only value
/// snapshots leave this actor, and it never saves or changes calendar events.
actor CalendarSuggestions {
    struct Choice: Equatable, Identifiable {
        let id: String
        let title: String
    }

    struct Snapshot {
        var calendars: [Choice] = []
        var entries: [SessionSuggestion] = []
        var message: String?
    }

    private lazy var store = EKEventStore()

    private var hasAccess: Bool {
        let status = EKEventStore.authorizationStatus(for: .event)
        if #available(macOS 14.0, *) { return status == .fullAccess }
        return status == .authorized
    }

    func requestAccess() async throws {
        if hasAccess { return }
        guard EKEventStore.authorizationStatus(for: .event) == .notDetermined else {
            throw SuggestionError("Allow Calendar access for JobTracker in System Settings → Privacy & Security → Calendars.")
        }
        let granted: Bool
        if #available(macOS 14.0, *) {
            granted = try await store.requestFullAccessToEvents()
        } else {
            granted = try await store.requestAccess(to: .event)
        }
        guard granted else { throw SuggestionError("Calendar access was declined. You can enable it in System Settings.") }
        store.reset()
    }

    func fetch(calendarID: String, now: Date = Date()) -> Snapshot {
        guard hasAccess else { return Snapshot(message: "Calendar access is off in System Settings.") }
        let available = store.calendars(for: .event)
        let calendars = available.map { Choice(id: $0.calendarIdentifier, title: $0.title) }
            .sorted { $0.title.localizedStandardCompare($1.title) == .orderedAscending }
        let selected = calendarID.isEmpty ? available : available.filter { $0.calendarIdentifier == calendarID }
        guard !selected.isEmpty, let start = Calendar.current.date(byAdding: .day, value: -7, to: now) else {
            return Snapshot(calendars: calendars, message: "No events calendar is available for this selection.")
        }
        let predicate = store.predicateForEvents(withStart: start, end: now, calendars: selected)
        let entries = store.events(matching: predicate).compactMap { event -> SessionSuggestion? in
            guard let eventStart = event.startDate, let eventEnd = event.endDate,
                  let calendar = event.calendar,
                  !event.isAllDay, event.status != .canceled,
                  event.attendees?.contains(where: { $0.isCurrentUser && $0.participantStatus == .declined }) != true
            else { return nil }
            return Self.suggestion(
                calendarID: calendar.calendarIdentifier, calendarTitle: calendar.title,
                eventID: event.calendarItemExternalIdentifier ?? event.calendarItemIdentifier,
                originalOccurrence: event.occurrenceDate, title: event.title, start: eventStart, end: eventEnd,
                now: now)
        }
        return Snapshot(calendars: calendars, entries: entries)
    }

    static func suggestion(calendarID: String, calendarTitle: String, eventID: String,
                           originalOccurrence: Date?, title: String?, start: Date, end: Date,
                           now: Date) -> SessionSuggestion? {
        guard end <= now, end > start else { return nil }
        let localStart = LocalTime.isoString(start, microseconds: false)
        let localEnd = LocalTime.isoString(end, microseconds: false)
        guard localStart < localEnd else { return nil }
        let occurrence = originalOccurrence.map { String($0.timeIntervalSinceReferenceDate) } ?? ""
        let name = title?.trimmingCharacters(in: .whitespacesAndNewlines)
        let knownTitle = name?.isEmpty == false ? name : nil
        return SessionSuggestion(
            id: SessionSuggestion.identity(["calendar", calendarID, eventID, occurrence]),
            title: knownTitle ?? "Untitled event", source: "Calendar · \(calendarTitle)",
            reason: "Timed calendar event that has ended.", subject: knownTitle, start: localStart, end: localEnd)
    }
}
