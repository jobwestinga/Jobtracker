import SwiftUI

/// Short answers about recorded time. More hours are not presented as better:
/// changes stay neutral in colour and missing dates are named.
struct InsightsPage: View {
    @ObservedObject var app: AppModel
    @ObservedObject var store: InsightsStore
    @Environment(\.theme) private var theme

    var body: some View {
        GeometryReader { area in
            ScrollView {
                VStack(alignment: .leading, spacing: 10) {
                    PageHeader("Insights") {
                        ChoiceRow(InsightsStore.periods, selection: store.weeks, compact: true) { store.setWeeks($0) }
                    }
                    if let view = store.view {
                        content(view, narrow: area.size.width < 470)
                    }
                }
                .padding(.bottom, 8)
                .frame(maxWidth: 860, alignment: .leading)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .task { await store.reloadIfStale() }
        .onReceive(Timer.publish(every: 60, on: .main, in: .common).autoconnect()) { _ in
            Task { @MainActor in await store.minuteTick() }
        }
    }

    @ViewBuilder
    private func content(_ view: InsightsDTO, narrow: Bool) -> some View {
        insightCard {
            if view.ready {
                ForEach(Array(view.summary.enumerated()), id: \.offset) { index, line in
                    Text(line)
                        .font(index == 0 ? TypeRole.body.font.weight(.semibold) : TypeRole.secondary.font)
                        .foregroundColor((index == 0 ? theme.textPrimary : theme.textSecondary).color)
                        .fixedSize(horizontal: false, vertical: true)
                }
            } else {
                Text(view.runningWeek == nil ? "Record a few sessions to start your insights."
                     : "Not enough full weeks recorded for this period yet.")
                    .font(TypeRole.body.font).foregroundColor(theme.textSecondary.color)
            }
        }
        pair(narrow || (view.current?.sessions ?? 0) == 0) {
            if let week = view.runningWeek { runningWeekCard(week) }
            if let current = view.current, current.sessions > 0 { sessionCard(current, before: view.previous) }
        }
        if !view.subjects.isEmpty { subjectsCard(view, narrow: narrow) }
        pair(narrow || view.quiet.isEmpty || view.weekdays == nil) {
            if let weekdays = view.weekdays { weekdayCard(weekdays) }
            if !view.quiet.isEmpty { quietCard(view.quiet) }
        }
        Text("Finished sessions only, counted on the day they start. Overlapping sessions count separately. Weeks run Monday to Sunday.")
            .font(TypeRole.caption.font).foregroundColor(theme.textDimmed.color)
            .fixedSize(horizontal: false, vertical: true)
            .padding(.horizontal, 4)
    }

    // MARK: cards

    /// Two equal cards side by side, or one column when there is no room or no second card.
    private func pair<Content: View>(_ single: Bool, @ViewBuilder _ content: () -> Content) -> some View {
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 10, alignment: .top), count: single ? 1 : 2),
                  alignment: .leading, spacing: 10, content: content)
    }

    private func insightCard<Content: View>(_ title: String? = nil, @ViewBuilder _ content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            if let title {
                Text(title).font(TypeRole.secondary.font.weight(.semibold)).foregroundColor(theme.textSecondary.color)
                    .accessibilityAddTraits(.isHeader)
            }
            content()
        }
        .padding(12)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .surface(radius: Radius.card)
        .accessibilityElement(children: .contain)
    }

    private func bigNumber(_ text: String) -> some View {
        Text(text).font(.system(size: 22, weight: .bold).monospacedDigit()).foregroundColor(theme.textPrimary.color)
    }

    private func note(_ text: String) -> some View {
        Text(text).font(TypeRole.caption.font).foregroundColor(theme.textSecondary.color).fixedSize(horizontal: false, vertical: true)
    }

    private func runningWeekCard(_ week: InsightRunningWeekDTO) -> some View {
        insightCard("This week so far") {
            bigNumber(DurationText.hours(week.recordedSeconds + week.runningSeconds))
            if week.runningSeconds > 0 { note("Includes \(DurationText.short(week.runningSeconds)) of the running timer.") }
            if let usual = week.usualSeconds, let low = week.usualLowSeconds, let high = week.usualHighSeconds, let total = week.usualTotalSeconds {
                note("Usually \(DurationText.hours(usual)) by this point, mostly between \(DurationText.hours(low)) and \(DurationText.hours(high)).")
                note("A full week is usually \(DurationText.hours(total)), from the last \(week.comparedWeeks) weeks.")
            } else {
                note("A usual week appears after four full weeks.")
            }
        }
    }

    private func sessionCard(_ current: InsightWindowDTO, before: InsightWindowDTO?) -> some View {
        insightCard("Typical session") {
            bigNumber(DurationText.short(current.medianSeconds ?? 0))
            if let low = current.q25Seconds, let high = current.q75Seconds {
                note("Half of your \(current.sessions) sessions took \(DurationText.short(low)) to \(DurationText.short(high)).")
            }
            if let long = current.longShare { note("\(InsightText.percent(long)) of the time was in sessions of an hour or longer.") }
            if let median = before?.medianSeconds { note("The period before: \(DurationText.short(median)).") }
        }
    }

    private func subjectsCard(_ view: InsightsDTO, narrow: Bool) -> some View {
        let top = max(1, view.subjects.map(\.seconds).max() ?? 1)
        return insightCard(view.weeks == 1 ? "Time by subject" : "Time by subject, hours a week") {
            VStack(spacing: 2) {
                ForEach(store.visibleSubjects) { row in
                    SubjectInsightRow(row: row, weeks: view.weeks, fraction: Double(row.seconds) / Double(top), barWidth: narrow ? 48 : 96) {
                        store.openHistory(uid: row.subjectUid, name: row.name, color: row.color)
                    }
                }
            }
            if view.subjects.count > InsightsStore.collapsedRows {
                Button(store.showAllSubjects ? "Show fewer" : "Show all \(view.subjects.count) subjects") { store.showAllSubjects.toggle() }
                    .actionStyle(.quiet, compact: true)
            }
            if view.previous != nil {
                note(view.weeks == 1 ? "The last column is the change from the week before."
                     : "The last column is the change from the \(view.weeks) weeks before.")
            }
        }
    }

    private func weekdayCard(_ data: InsightWeekdaysDTO) -> some View {
        let names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
        let top = max(1, data.seconds.max() ?? 1)
        return insightCard("Usual day") {
            HStack(alignment: .bottom, spacing: 6) {
                ForEach(Array(zip(names, data.seconds)), id: \.0) { name, seconds in
                    VStack(spacing: 3) {
                        Text(String(format: "%.1f", Double(seconds) / 3600))
                            .font(.system(size: 10, weight: .semibold).monospacedDigit()).foregroundColor(theme.textPrimary.color)
                        RoundedRectangle(cornerRadius: 3, style: .continuous).fill(theme.accent.color)
                            .frame(height: max(2, 54 * CGFloat(seconds) / CGFloat(top)))
                        Text(name).font(.system(size: 10)).foregroundColor(theme.textSecondary.color)
                    }
                    .frame(maxWidth: .infinity)
                    .accessibilityElement(children: .ignore)
                    .accessibilityLabel("\(name), usually \(DurationText.hours(seconds))")
                }
            }
            .frame(height: 86, alignment: .bottom)
            if let start = data.firstStartHour, let end = data.lastEndHour {
                note("First session usually starts around \(InsightText.clock(start)), the last ends around \(InsightText.clock(end)).")
            }
            note("Median hours over the last \(data.weeks) weeks.")
        }
    }

    private func quietCard(_ rows: [InsightQuietDTO]) -> some View {
        insightCard("Not recorded lately") {
            ForEach(rows) { row in
                Button { store.openHistory(uid: row.subjectUid, name: row.name, color: row.color) } label: {
                    HStack(alignment: .top, spacing: 7) {
                        Dot(row.color, size: 7).padding(.top, 4)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(row.name).font(TypeRole.secondary.font).foregroundColor(theme.textPrimary.color).lineLimit(1).truncationMode(.tail)
                            Text("Last \(LocalTime.format(row.lastDay, "d MMM")), usually \(DurationText.hours(row.usualWeekSeconds)) a week when active")
                                .font(TypeRole.caption.font).foregroundColor(theme.textSecondary.color)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        Spacer(minLength: 0)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("Open the history of \(row.name)")
                .accessibilityElement(children: .combine)
            }
            note("Regular subjects without a record for two weeks while others had one.")
        }
    }
}

private struct SubjectInsightRow: View {
    let row: InsightSubjectDTO
    let weeks: Int
    let fraction: Double
    let barWidth: CGFloat
    let action: () -> Void
    @Environment(\.theme) private var theme
    @StateObject private var hovering = ViewState(false)

    var body: some View {
        Button(action: action) {
            HStack(spacing: 8) {
                Dot(row.color, size: 8)
                Text(row.name + (row.archived ? " (archived)" : ""))
                    .font(TypeRole.secondary.font).lineLimit(1).truncationMode(.tail)
                    .foregroundColor((row.archived ? theme.textSecondary : theme.textPrimary).color)
                    .frame(maxWidth: .infinity, alignment: .leading)
                GeometryReader { area in
                    RoundedRectangle(cornerRadius: 3, style: .continuous).fill(RGBA(hex: row.color).color)
                        .frame(width: max(row.seconds > 0 ? 2 : 0, area.size.width * CGFloat(fraction)))
                }
                .frame(width: barWidth, height: 8)
                Text(InsightText.perWeek(row.seconds, weeks: weeks)).frame(width: 46, alignment: .trailing)
                    .foregroundColor(theme.textPrimary.color)
                Text(InsightText.percent(row.share)).frame(width: 34, alignment: .trailing).foregroundColor(theme.textSecondary.color)
                Text(InsightText.change(row, weeks: weeks)).frame(width: 50, alignment: .trailing).foregroundColor(theme.textSecondary.color)
            }
            .font(.system(size: 12, weight: .medium).monospacedDigit())
            .padding(.horizontal, 6)
            .frame(minHeight: 26)
            .background(RoundedRectangle(cornerRadius: 6, style: .continuous).fill(hovering.value ? theme.bgTertiary.color : .clear))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .onHover { hovering.value = $0 }
        .help("Open the history of \(row.name)")
        .accessibilityElement(children: .ignore)
        .accessibilityAddTraits(.isButton)
        .accessibilityLabel("\(row.name)\(row.archived ? ", archived" : ""), \(InsightText.perWeek(row.seconds, weeks: weeks))\(weeks == 1 ? "" : " a week"), \(InsightText.percent(row.share)) of recorded time, change \(InsightText.change(row, weeks: weeks))")
        .accessibilityAction(.default, action)
    }
}
