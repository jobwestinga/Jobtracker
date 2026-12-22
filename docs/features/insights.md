# Insights

The Mac app's **Insights** page answers four questions the graphs leave to the
reader: where the time went, what changed, how this week compares with a usual
one, and which regular subjects have gone quiet. It adds no data collection,
schema, setting or network call.

[`insights.build`](../../jobtracker/services/insights.py) computes every number
and sentence from finished sessions. The native engine exposes it as the
read-only command `insights.view` with `weeks` 1, 4 (default) or 12.
[`InsightsPage`](../../native/macos/Sources/JobTrackerKit/Views/InsightsPage.swift)
only displays the result. Clicking a subject opens its ordinary history.

## Definitions

| Item | Definition |
| --- | --- |
| Window | The last 1, 4 or 12 complete Monday weeks of logical days, half-open, against the equal window before it. The running week is never part of it |
| Counted sessions | Finished, ended by now, positive duration. Attributed whole to the logical day of their start, like the bar graph. Overlaps count separately. Planned and open sessions are left out |
| First week | The first recorded week counts only when recording started on its Monday |
| Change | Difference in hours a week. A subject without time in the earlier window shows `new`, never a percentage |
| Typical session | Median and middle half, with linear interpolation at sorted index `(n - 1) * p`. The long share is the share of time in sessions of at least one hour |
| This week so far | Finished sessions plus the running timer, against the median of up to 8 earlier weeks at the same weekday and time. A session running at that moment counts up to it. Needs 4 weeks |
| Usual day | Median hours per weekday over up to 12 weeks, dates without records counted as zero, and the median first start and last end of recorded dates. Needs 4 weeks |
| Not recorded lately | Active subjects with records in at least 5 of the last 12 weeks and none in the 14 days before the latest record of any subject. A general break therefore lists nothing |
| Recorded days | Named when the two windows differ by at least 10% of their days (minimum 2). Missing dates are offered as an explanation only when hours moved the same way |

## Limits

These describe recorded time. They do not measure productivity, focus or
unrecorded work, and changes keep a neutral colour for that reason. Goals are
absent because the store has no completion timestamps, and weight has its own
page. The phone and the Qt fallback do not show this page.

Tests: [Python rules](../../tests/test_insights.py) with independently written
totals and a cross-check against the weekly graph, and
[native checks](../../native/macos/Sources/JobTrackerChecks/InsightsChecks.swift).
