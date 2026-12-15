import Foundation
import SwiftUI

/// The review queue is device-local. Accept uses the ordinary journaled session
/// write. Capture its identity before sending so a quit between the engine reply
/// and the review-state write can only replay the original request.
final class SuggestionsStore: ObservableObject {
    struct Draft {
        var subjectUID: String?
        var start: String?
        var end: String?
    }

    private struct Capture: Codable {
        let entry: SessionSuggestion
        let requestID: String
        let storeID: String
        let dbPath: String
        let params: [String: JSONValue]
    }

    private struct State: Codable {
        var chat: [String: SessionSuggestion] = [:]
        var reviewed: Set<String> = []
        var pending: Capture?
        var calendarEnabled = false
        var calendarID = ""
    }

    @Published private var state = State()
    @Published private(set) var calendar = CalendarSuggestions.Snapshot()
    @Published private(set) var refreshing = false
    @Published private(set) var submitting = false
    @Published private(set) var loaded = false
    @Published private(set) var subjects: [SubjectDTO] = []
    @Published var drafts: [String: Draft] = [:]
    @Published var message: String?

    private unowned let app: AppModel
    private let directory: URL?
    private let calendarSource = CalendarSuggestions()
    private let files = FileManager.default

    init(app: AppModel, directory: URL?) {
        self.app = app
        self.directory = directory
    }

    var entries: [SessionSuggestion] {
        var rows = state.chat
        for entry in calendar.entries where !state.reviewed.contains(entry.id) { rows[entry.id] = entry }
        if let pending = state.pending { rows[pending.entry.id] = pending.entry }
        return rows.values.sorted { ($0.start, $0.id) > ($1.start, $1.id) }
    }

    var calendarEnabled: Bool { state.calendarEnabled }
    var calendarID: String { state.calendarID }
    var pendingID: String? { state.pending?.entry.id }

    private func load() throws {
        guard !loaded else { return }
        guard let directory else { throw SuggestionError("The suggestions folder is unavailable.") }
        let file = directory.appendingPathComponent("review.json")
        do {
            state = try JSONDecoder().decode(State.self, from: Data(contentsOf: file))
        } catch let error as CocoaError where error.code == .fileReadNoSuchFile {
            // New review inbox.
        }
        loaded = true
    }

    private func save(_ revised: State) throws {
        guard loaded, let directory else { throw SuggestionError("The suggestions folder is unavailable.") }
        try files.createDirectory(at: directory, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let target = directory.appendingPathComponent("review.json")
        try JSONEncoder().encode(revised).write(to: target, options: .atomic)
        state = revised
    }

    /// The CLI only publishes complete files. Only remove an import after
    /// the merged review state is durable; re-reading the file is idempotent.
    private func readInbox() throws {
        guard let directory else { return }
        let inbox = directory.appendingPathComponent("inbox", isDirectory: true)
        guard files.fileExists(atPath: inbox.path) else { return }
        let keys: Set<URLResourceKey> = [.isRegularFileKey, .isSymbolicLinkKey, .fileSizeKey]
        let candidates = try files.contentsOfDirectory(at: inbox, includingPropertiesForKeys: Array(keys), options: .skipsHiddenFiles)
        var problem = false
        for file in candidates.sorted(by: { $0.lastPathComponent < $1.lastPathComponent }) where file.pathExtension == "json" {
            let attributes = try file.resourceValues(forKeys: keys)
            guard attributes.isRegularFile == true, attributes.isSymbolicLink != true,
                  (attributes.fileSize ?? Int.max) <= ChatSuggestionBatch.maxBytes,
                  let data = try? Data(contentsOf: file), let proposals = try? ChatSuggestionBatch.decode(data) else {
                problem = true
                continue
            }
            try merge(proposals)
            try files.removeItem(at: file)
        }
        if problem { message = "A chat batch could not be read and is still in the inbox." }
    }

    private func merge(_ proposals: [SessionSuggestion]) throws {
        var revised = state
        for entry in proposals where !revised.reviewed.contains(entry.id) && revised.chat[entry.id] == nil {
            revised.chat[entry.id] = entry
        }
        if revised.chat != state.chat { try save(revised) }
    }

    @MainActor
    func paste(_ text: String?) {
        do {
            try load()
            let proposals = try ChatSuggestionBatch.decode(Data((text ?? "").utf8))
            let before = state.chat.count
            try merge(proposals)
            let added = state.chat.count - before
            message = added > 0 ? "\(added) chat proposal\(added == 1 ? "" : "s") added." : "These proposals are already in the review history."
        } catch { message = error.localizedDescription }
    }

    @MainActor
    func refresh() async {
        guard !refreshing else { return }
        refreshing = true
        defer { refreshing = false }
        do {
            try load()
            try readInbox()
        } catch { message = error.localizedDescription }
        await refreshSubjects()
        if calendarEnabled { calendar = await calendarSource.fetch(calendarID: calendarID) }
    }

    @MainActor
    func refreshSubjects() async {
        if let result = try? await app.call("subjects.list", kind: .read).result(SubjectsListDTO.self) {
            subjects = result.subjects
        }
    }

    @MainActor
    func connectCalendar() async {
        guard loaded, !refreshing else { return }
        refreshing = true
        defer { refreshing = false }
        do {
            try await calendarSource.requestAccess()
            var revised = state
            revised.calendarEnabled = true
            try save(revised)
            calendar = await calendarSource.fetch(calendarID: calendarID)
            message = nil
        } catch { message = error.localizedDescription }
    }

    @MainActor
    func disconnectCalendar() {
        guard !refreshing else { return }
        var revised = state
        revised.calendarEnabled = false
        do {
            try save(revised)
            calendar = .init()
            message = nil
        } catch { message = error.localizedDescription }
    }

    @MainActor
    func chooseCalendar(_ id: String) async {
        guard calendarEnabled, !refreshing, id != calendarID else { return }
        refreshing = true
        defer { refreshing = false }
        var revised = state
        revised.calendarID = id
        do {
            try save(revised)
            calendar = await calendarSource.fetch(calendarID: id)
        } catch { message = error.localizedDescription }
    }

    @MainActor
    func decline(_ entry: SessionSuggestion) {
        guard pendingID != entry.id, entries.contains(where: { $0.id == entry.id }) else { return }
        do {
            try finish(entry.id)
            message = "Suggestion declined."
        } catch { message = error.localizedDescription }
    }

    private func finish(_ id: String) throws {
        var revised = state
        revised.reviewed.insert(id)
        revised.chat.removeValue(forKey: id)
        if revised.pending?.entry.id == id { revised.pending = nil }
        try save(revised)
        drafts.removeValue(forKey: id)
    }

    func draft(for entry: SessionSuggestion) -> Draft {
        if let pending = state.pending, pending.entry.id == entry.id {
            return Draft(subjectUID: pending.params["subject_uid"]?.stringValue, start: pending.params["start_time"]?.stringValue,
                         end: pending.params["end_time"]?.stringValue)
        }
        return drafts[entry.id] ?? Draft()
    }

    func subjectUID(for entry: SessionSuggestion) -> String {
        draft(for: entry).subjectUID ?? SessionSuggestion.matchingSubject(entry.subject, in: subjects)
    }

    @MainActor
    func accept(_ entry: SessionSuggestion) async {
        guard !submitting, entries.contains(where: { $0.id == entry.id }) else { return }
        guard let hello = app.engine.hello else { message = "Wait for JobTracker to finish opening."; return }
        let capture: Capture
        if let pending = state.pending {
            guard pending.entry.id == entry.id else { return }
            guard pending.storeID == hello.storeId && pending.dbPath == hello.dbPath else {
                message = "This save belongs to a different JobTracker store."
                return
            }
            capture = pending
        } else {
            let subject = subjectUID(for: entry)
            let draft = drafts[entry.id]
            guard subjects.contains(where: { $0.uid == subject }) else {
                message = "Choose an active subject before accepting."; return
            }
            guard let start = SessionSuggestion.timestamp(draft?.start ?? entry.start),
                  let end = SessionSuggestion.timestamp(draft?.end ?? entry.end), start < end else {
                message = "Enter valid local start and end times. The end must be later."; return
            }
            capture = Capture(entry: entry, requestID: UUID().uuidString.lowercased(), storeID: hello.storeId,
                              dbPath: hello.dbPath, params: ["subject_uid": .string(subject), "start_time": .string(start), "end_time": .string(end)])
            var revised = state
            revised.pending = capture
            do { try save(revised) } catch { message = error.localizedDescription; return }
        }
        message = nil
        submitting = true
        defer { submitting = false }
        let response = await app.mutate("session.add", capture.params, requestId: capture.requestID, quiet: true)
        resolve(capture.requestID, response: response)
    }

    @MainActor
    func resolve(_ requestID: String, response: EngineResponse) {
        // A journal replay after launch may settle before the review UI is open.
        if !loaded { try? load() }
        guard let capture = state.pending, capture.requestID == requestID,
              let hello = app.engine.hello, capture.storeID == hello.storeId, capture.dbPath == hello.dbPath else { return }
        do {
            if response.outcome.succeeded {
                try finish(capture.entry.id)
                message = "Session added."
            } else {
                if response.outcome.isSettled {
                    var revised = state
                    revised.pending = nil
                    try save(revised)
                }
                message = response.error ?? "The session is still awaiting confirmation."
            }
        } catch { message = error.localizedDescription }
    }
}
