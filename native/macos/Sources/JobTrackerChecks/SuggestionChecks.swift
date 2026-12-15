import Foundation
@testable import JobTrackerKit

struct SuggestionTests: CheckSuite {
    private let batch = """
        [
          {"title":"Practice problems","subject":"physics","start":"2026-03-20T14:00",
           "end":"2026-03-20T15:00:00.000","reason":"Reported in chat"},
          {"title":"Second block","start":"2026-03-20T16:00","end":"2026-03-20T16:30","reason":"Reported in chat"}
        ]
        """

    func acceptsAndDeclinesOnlyAfterReviewAndDoesNotReimport() throws {
        guard let live = LiveApp() else { expect(false, "live app"); return }
        let app = live.app!
        let support = live.harness.directory.appendingPathComponent("support")
        let directory = support.appendingPathComponent("session-suggestions")
        let store = SuggestionsStore(app: app, directory: directory)
        let subject = app.subjects.subjects.first { $0.name == "Physics" }!
        let panel = SessionPanelModel(app: app, scope: .subject(uid: subject.uid, name: subject.name, color: subject.color))
        live.harness.pump(5) { panel.loaded }
        let before = panel.total

        // Exercise the same stdin entry point a local chat uses.
        let cli = Process()
        cli.executableURL = URL(fileURLWithPath: ProcessInfo.processInfo.environment["JOBTRACKER_ENGINE_PYTHON"] ?? "/usr/local/bin/python3")
        cli.arguments = ["scripts/queue_session_suggestions.py", "--support-directory", support.path]
        cli.currentDirectoryURL = repositoryRoot
        let input = Pipe()
        cli.standardInput = input
        cli.standardOutput = FileHandle.nullDevice
        try cli.run()
        try input.fileHandleForWriting.write(contentsOf: Data(batch.utf8))
        try input.fileHandleForWriting.close()
        cli.waitUntilExit()
        expect(cli.terminationStatus == 0)
        live.run { await store.refresh(); await panel.refresh() }
        expect(store.entries.count == 2 && panel.total == before)
        guard let accepted = store.entries.first(where: { $0.title == "Practice problems" }),
              let declined = store.entries.first(where: { $0.title == "Second block" })
        else { expect(false, "both staged proposals were loaded"); return }
        expect(store.subjectUID(for: accepted) == subject.uid)
        expect(store.subjectUID(for: declined).isEmpty)
        expect(accepted.start == "2026-03-20T14:00:00" && accepted.end == "2026-03-20T15:00:00")
        live.run {
            await store.decline(declined)
            store.drafts[accepted.id] = .init(end: "2026-03-20 14:00:15")
            await store.accept(accepted)
            await panel.refresh()
        }
        expect(store.pendingID == nil && store.entries.map(\.id) == [accepted.id] && panel.total == before)
        expect(store.draft(for: accepted).end == "2026-03-20 14:00:15", "engine refusal preserves edits")
        live.run {
            store.drafts[accepted.id] = .init(end: "2026-03-20 14:45")
            await store.accept(accepted)
            await panel.refresh()
        }
        expect(store.entries.isEmpty && panel.total == before + 1)
        expect(panel.rows.contains { $0.startTime == accepted.start && $0.endTime == "2026-03-20T14:45:00" })
        let reopened = SuggestionsStore(app: app, directory: directory)
        live.run {
            await reopened.refresh()
            await reopened.paste(self.batch)
            await reopened.accept(accepted)
            await panel.refresh()
        }
        expect(reopened.entries.isEmpty && panel.total == before + 1)
        let inbox = directory.appendingPathComponent("inbox")
        expect(try FileManager.default.contentsOfDirectory(atPath: inbox.path).isEmpty)
    }

    func retryAfterLostConfirmationKeepsTheCapturedSession() {
        guard let live = LiveApp(requestTimeout: 0.4) else { expect(false, "live app"); return }
        let app = live.app!
        let subject = app.subjects.subjects.first { $0.name == "Physics" }!
        let directory = live.harness.directory.appendingPathComponent("retry-suggestions")
        let store = SuggestionsStore(app: app, directory: directory)
        let panel = SessionPanelModel(app: app, scope: .subject(uid: subject.uid, name: subject.name, color: subject.color))
        live.harness.pump(5) { panel.loaded }
        let before = panel.total
        live.run { await store.refresh(); await store.paste(self.batch) }
        guard let proposal = store.entries.first(where: { $0.title == "Practice problems" }) else {
            expect(false, "chat proposal"); return
        }
        store.drafts[proposal.id] = .init(end: "2026-03-20 14:45")
        let pid = pid_t(app.engine.hello!.pid)
        kill(pid, SIGSTOP)
        defer { kill(pid, SIGCONT) }
        live.run { await store.accept(proposal); await store.decline(proposal) }
        expect(store.pendingID == proposal.id && app.engine.unresolved.count == 1)
        kill(pid, SIGCONT)
        live.harness.pump(10) { app.engine.unresolved.isEmpty }

        // Recreate the UI after the engine has committed and lost the UI's
        // acknowledgement. The persisted review reuses the original receipt.
        let reopened = SuggestionsStore(app: app, directory: directory)
        live.run { await reopened.refresh() }
        expect(reopened.pendingID == proposal.id && reopened.draft(for: proposal).end == "2026-03-20T14:45:00")
        reopened.drafts[proposal.id] = .init(end: "2026-03-20 15:45")
        live.run { await reopened.accept(proposal); await panel.refresh() }
        expect(reopened.pendingID == nil && reopened.entries.count == 1 && panel.total == before + 1)
        expect(panel.rows.contains { $0.startTime == proposal.start && $0.endTime == "2026-03-20T14:45:00" })
    }

    func calendarOccurrencesKeepTheirIdentityAfterRescheduling() {
        let start = LocalTime.parse("2026-03-20T14:00:00")!
        let finish = start.addingTimeInterval(3600)
        let now = finish.addingTimeInterval(86400)
        func entry(start: Date, end: Date, occurrence: Date?) -> SessionSuggestion? {
            CalendarSuggestions.suggestion(calendarID: "calendar", calendarTitle: "Study",
                eventID: "weekly-seminar", originalOccurrence: occurrence,
                title: "Seminar", start: start, end: end, now: now)
        }
        let first = entry(start: start, end: finish, occurrence: start)
        let moved = entry(start: start.addingTimeInterval(60), end: finish, occurrence: start)
        let other = entry(start: start, end: finish, occurrence: start.addingTimeInterval(-604800))
        expect(first?.source == "Calendar · Study" && first?.reason.isEmpty == false)
        expect(moved?.id == first?.id && moved?.start != first?.start)
        expect(other?.id != first?.id)
        expect(entry(start: start, end: now.addingTimeInterval(1), occurrence: nil) == nil)
        expect(entry(start: start, end: start, occurrence: nil) == nil)
    }

    func rejectsInvalidChatBatchesWithoutGuessingTimes() {
        for invalid in ["2026-02-30T14:00", "2026-03-20", "2026-03-20T14:00+01:00"] {
            let replaced = batch.replacingOccurrences(of: "2026-03-20T14:00", with: invalid)
            expect((try? ChatSuggestionBatch.decode(Data(replaced.utf8))) == nil)
        }
    }
}
