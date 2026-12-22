import Foundation

/// Insights page. The engine (`services/insights.py`) computes every number and
/// sentence; this store only holds the chosen period and the last answer.
public final class InsightsStore: ObservableObject {
    public static let periods = [(1, "Last week"), (4, "4 weeks"), (12, "12 weeks")]
    static let collapsedRows = 8

    @Published public private(set) var weeks = 4
    @Published public private(set) var view: InsightsDTO?
    @Published public var showAllSubjects = false

    private unowned let app: AppModel
    private var stale = true
    private var epoch = 0

    init(app: AppModel) { self.app = app }

    public func markStale() { stale = true }

    @MainActor
    public func reloadIfStale() async { if stale { await reload() } }

    @MainActor
    public func reload() async {
        epoch += 1
        let mine = epoch
        stale = false
        let response = await app.call("insights.view", ["weeks": .int(weeks)], kind: .read)
        guard mine == epoch else { return }
        if let result = try? response.result(InsightsDTO.self) { view = result } else { app.report(response) }
    }

    public func setWeeks(_ value: Int) {
        guard value != weeks, Self.periods.contains(where: { $0.0 == value }) else { return }
        weeks = value
        Task { @MainActor in await reload() }
    }

    /// The running week moves with the clock, so an open page follows it.
    @MainActor
    public func minuteTick() async {
        guard app.page == .insights else { return }
        await reload()
    }

    public var visibleSubjects: [InsightSubjectDTO] {
        let rows = view?.subjects ?? []
        return showAllSubjects ? rows : Array(rows.prefix(Self.collapsedRows))
    }

    /// The records behind a number: the ordinary history of that subject.
    public func openHistory(uid: String, name: String, color: String) {
        app.present(.sessions(SessionPanelModel(app: app, scope: .subject(uid: uid, name: name, color: color))))
    }
}

public enum InsightText {
    /// Hours a week over the chosen period; one week shows its plain total.
    public static func perWeek(_ seconds: Int, weeks: Int) -> String {
        DurationText.hours(Int((Double(seconds) / Double(max(1, weeks))).rounded()))
    }

    /// Signed difference in the same unit, or a word when there is no baseline.
    public static func change(_ row: InsightSubjectDTO, weeks: Int) -> String {
        guard let before = row.previousSeconds else { return "" }
        if before == 0 { return "new" }
        let hours = Double(row.seconds - before) / 3600 / Double(max(1, weeks))
        if abs(hours) < 0.05 { return "same" }
        return String(format: "%@%.1fh", hours > 0 ? "+" : "\u{2212}", abs(hours))
    }

    /// Agenda hour (24 and later is after midnight) as a clock time.
    public static func clock(_ hour: Double) -> String {
        let minutes = Int((hour * 60).rounded())
        return String(format: "%02d:%02d", (minutes / 60) % 24, minutes % 60)
    }

    public static func percent(_ share: Double) -> String { "\(Int((share * 100).rounded()))%" }
}
