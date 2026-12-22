import AppKit
import Foundation
@testable import JobTrackerKit

struct InsightsTests: CheckSuite {
    func sharedSampleDecodesEveryList() throws {
        let data = try Data(contentsOf: bridgeFixtures.appendingPathComponent("samples.json"))
        let samples = try JSONSerialization.jsonObject(with: data) as! [String: Any]
        let raw = try JSONSerialization.data(withJSONObject: samples["insights.view"]!)
        let view = try EngineResponse(header: JSONDecoder().decode(FrameHeader.self, from: raw), data: raw).result(InsightsDTO.self)
        expect(view.ready && view.weeks == 4 && !view.summary.isEmpty)
        expect(view.current?.q25Seconds != nil && view.previous != nil && view.weekdays?.seconds.count == 7)
        expect(view.runningWeek?.usualSeconds != nil && view.quiet.first?.name == "Choir")
        expect(view.subjects.contains { $0.archived } && view.subjects.allSatisfy { $0.previousSeconds != nil })
    }

    func labelsKeepUnitsAndNamesForMissingBaselines() {
        func row(_ seconds: Int, _ before: Int?) -> InsightSubjectDTO {
            InsightSubjectDTO(subjectUid: "u", name: "n", color: "#3B82F6", archived: false, seconds: seconds, share: 0, previousSeconds: before)
        }
        expect(InsightText.perWeek(36000, weeks: 4) == "2.5h" && InsightText.perWeek(36000, weeks: 1) == "10.0h")
        expect(InsightText.change(row(36000, 7200), weeks: 4) == "+2.0h")
        expect(InsightText.change(row(0, 36000), weeks: 4) == "\u{2212}2.5h")
        expect(InsightText.change(row(3600, 0), weeks: 4) == "new" && InsightText.change(row(3600, nil), weeks: 4) == "")
        expect(InsightText.change(row(36000, 36100), weeks: 4) == "same")
        expect(InsightText.clock(9.5) == "09:30" && InsightText.clock(25.25) == "01:15" && InsightText.clock(23.9999) == "00:00")
        expect(InsightText.percent(0.426) == "43%")
    }

    func pageFollowsPeriodRecordsAndHistory() {
        guard let live = LiveApp() else { expect(false, "live app"); return }
        let app = live.app!
        app.select(.weight)
        app.navigate(1)
        expect(app.page == .insights, "Insights follows Weight, so the older arrow order is unchanged")
        live.harness.pump(10) { app.insights.view != nil }
        guard let four = app.insights.view else { expect(false, "insights loaded"); return }
        expect(four.weeks == 4 && four.ready, "four full weeks by default")
        app.insights.setWeeks(2)
        expect(app.insights.weeks == 4, "unsupported periods are ignored")
        app.insights.setWeeks(1)
        live.harness.pump(10) { app.insights.view?.weeks == 1 }
        expect(app.insights.view?.current?.days == 7, "one full week")

        // A committed session refreshes the open page without another action.
        let before = app.insights.view?.current?.sessions ?? -1
        guard let subject = app.subjects.subjects.first, let end = app.insights.view?.current?.endDay else { expect(false, "subject"); return }
        live.run { _ = await app.mutate("session.add", ["subject_uid": .string(subject.uid), "start_time": .string("\(end)T10:00:00"), "end_time": .string("\(end)T11:00:00")]) }
        live.harness.pump(10) { app.insights.view?.current?.sessions == before + 1 }
        expect(app.insights.view?.current?.sessions == before + 1, "new record counted")

        guard let row = app.insights.view?.subjects.first(where: { $0.subjectUid == subject.uid }) else { expect(false, "subject row"); return }
        app.insights.openHistory(uid: row.subjectUid, name: row.name, color: row.color)
        guard case .sessions(let panel) = app.topPanel?.kind else { expect(false, "history panel"); return }
        live.harness.pump(10) { panel.loaded }
        expect(!panel.isDayScope && !panel.rows.isEmpty, "the records behind the number")
    }
}
