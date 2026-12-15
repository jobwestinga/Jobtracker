# Suggested time entries on Mac

Open **Graphs → Agenda → Suggested** to see proposals from chat and Calendar.
Each row shows the source and reason. Check the subject, start and end, then
choose **Accept** or **Decline**. Accept adds an ordinary closed session,
with the same offline and sync behavior as other manual entries. Decline
dismisses the proposal on this Mac. Click **Agenda** to return to the timeline.

## From chat

Describe what you did using ordinary language, for example “Queue this for
JobTracker. On 20 March I worked on Physics from 14:00 to 15:00.” A chat agent
with access to this Mac can queue the proposals for you. Open **Suggested**,
or press **Refresh** if it is already open. For a chat without Mac access,
ask for the JSON below and use **Paste chat proposals** in Suggested.

The chat agent should resolve relative dates using your local date, preserve
the times you gave, and clarify materially ambiguous dates or intervals before
queuing. Use an existing subject name when known. A missing or unmatched
subject can be chosen while reviewing. Keep the title and reason concise.

Pass a JSON array on standard input to
[`python3 scripts/queue_session_suggestions.py`](../../scripts/queue_session_suggestions.py).
The script stages only proposals. It never opens the tracking database. Run
from the repository root. Add `--support-directory` to target the support
folder of a pilot or isolated build.

```json
[
  {
    "title": "Practice problems",
    "subject": "Physics",
    "start": "2026-03-20T14:00",
    "end": "2026-03-20T15:00",
    "reason": "Reported these times in chat"
  }
]
```

Use absolute local dates and 24-hour times without offsets. The subject field
is optional. Readable titles and reasons are required. Reimporting the same
subject and interval from chat keeps one proposal.

## From Calendar

Choose **Connect Calendar** once and grant access in macOS. JobTracker reads
calendars already set up in the system Calendar app, including Google or iCloud
calendars configured there. Use the calendar picker to review a single calendar
or all available calendars. Suggested shows recent timed events that have ended
in the last seven days. It skips all-day, canceled, and declined events.

If the title matches one active subject, JobTracker preselects it. Review
attendance and the actual duration before accepting. As with other sessions,
overlaps are allowed. A calendar occurrence you accept or decline stays
dismissed as long as Calendar keeps its identity. **Refresh** fetches the
latest events. **Disconnect Calendar** stops reading events in JobTracker.
macOS Calendar permission is managed in **System Settings → Privacy &
Security → Calendars**.

Proposals, their sources, and the review history are local to the native Mac
app. Accepted sessions appear on synced devices through the existing sync path.
