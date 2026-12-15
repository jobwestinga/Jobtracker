import AppKit
import SwiftUI

struct SuggestionsView: View {
    @ObservedObject var store: SuggestionsStore
    let engineReady: Bool
    @Environment(\.theme) private var theme

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 8) {
                Button("Paste chat proposals") { store.paste(NSPasteboard.general.string(forType: .string)) }
                    .actionStyle(.secondary)
                Button("Refresh") { Task { await store.refresh() } }
                    .actionStyle(.secondary)
                    .disabled(store.refreshing)
                Spacer()
                if store.calendarEnabled {
                    Button("Disconnect Calendar") { store.disconnectCalendar() }
                        .actionStyle(.secondary)
                        .disabled(store.refreshing)
                } else {
                    Button("Connect Calendar") { Task { await store.connectCalendar() } }
                        .actionStyle(.secondary)
                        .disabled(!store.loaded || store.refreshing)
                }
            }

            if store.calendarEnabled {
                Picker("Calendar", selection: Binding(get: { store.calendarID }, set: { id in
                    Task { await store.chooseCalendar(id) }
                })) {
                    Text("All calendars").tag("")
                    if !store.calendarID.isEmpty && !store.calendar.calendars.contains(where: { $0.id == store.calendarID }) {
                        Text("Unavailable calendar").tag(store.calendarID)
                    }
                    ForEach(store.calendar.calendars) { Text($0.title).tag($0.id) }
                }
                .frame(maxWidth: 250)
                .disabled(store.refreshing)
                detail(store.calendar.message ?? "Calendar shows timed events that ended in the past 7 days.")
            }
            if let message = store.message { detail(message) }

            if store.entries.isEmpty {
                VStack(alignment: .leading, spacing: 5) {
                    Text(store.refreshing ? "Checking for suggestions…" : "No suggestions to review")
                        .font(.headline)
                    detail("Ask in chat to queue time entries, or connect Calendar to find recent events.")
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .center)
                .surface()
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        ForEach(store.entries) { row($0) }
                    }
                }
            }
        }
        .task { await store.refresh() }
        .task(id: engineReady) { if engineReady { await store.refreshSubjects() } }
    }

    private func detail(_ string: String) -> some View {
        Text(verbatim: string).font(.system(size: 12)).foregroundColor(theme.textSecondary.color)
    }

    private func row(_ entry: SessionSuggestion) -> some View {
        let pending = store.pendingID == entry.id
        return VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: entry.title).font(.headline)
                    detail("\(entry.source) · \(entry.reason)")
                }
                Spacer()
                if !pending {
                    Button("Decline") { store.decline(entry) }
                        .actionStyle(.secondary)
                        .accessibilityLabel("Decline \(entry.title)")
                }
                Button(pending ? "Retry save" : "Accept") { Task { await store.accept(entry) } }
                    .actionStyle(.primary)
                    .disabled(!engineReady || store.submitting || (store.pendingID != nil && !pending)
                              || (!pending && !store.subjects.contains(where: { $0.uid == store.subjectUID(for: entry) })))
                    .accessibilityLabel(pending ? "Retry saving \(entry.title)" : "Accept \(entry.title)")
            }
            HStack(alignment: .bottom, spacing: 10) {
                Picker("Subject", selection: draft(entry, \.subjectUID, fallback: store.subjectUID(for: entry))) {
                    Text("Choose a subject").tag("")
                    ForEach(store.subjects) { Text($0.name).tag($0.uid) }
                }
                VStack(alignment: .leading, spacing: 3) {
                    detail("Start")
                    TextField("YYYY-MM-DD HH:MM", text: draft(entry, \.start, fallback: entry.start.replacingOccurrences(of: "T", with: " ")))
                        .accessibilityLabel("Start time for \(entry.title)")
                }
                VStack(alignment: .leading, spacing: 3) {
                    detail("End")
                    TextField("YYYY-MM-DD HH:MM", text: draft(entry, \.end, fallback: entry.end.replacingOccurrences(of: "T", with: " ")))
                        .accessibilityLabel("End time for \(entry.title)")
                }
            }
            .disabled(pending)
        }
        .padding(12)
        .surface()
    }

    private func draft(_ entry: SessionSuggestion, _ key: WritableKeyPath<SuggestionsStore.Draft, String?>, fallback: String) -> Binding<String> {
        Binding(get: { store.draft(for: entry)[keyPath: key] ?? fallback }, set: {
            store.drafts[entry.id, default: .init()][keyPath: key] = $0
        })
    }
}
