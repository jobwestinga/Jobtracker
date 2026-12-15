#!/usr/bin/env python3
"""Stage proposals from chat for local review in the native Mac Agenda."""

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import uuid


MAX_BYTES = 128 * 1024
LOCAL_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,6})?)?")


def validate(data: bytes) -> list:
    proposals = json.loads(data)
    if not isinstance(proposals, list) or not 1 <= len(proposals) <= 100:
        raise ValueError("Provide a JSON list of 1–100 proposals.")
    for number, row in enumerate(proposals, 1):
        try:
            if not isinstance(row, dict):
                raise ValueError
            if set(row) - {"title", "subject", "start", "end", "reason"}:
                raise ValueError
            if not all(isinstance(row.get(key), str) and row[key].strip() for key in ("title", "reason")):
                raise ValueError
            if row.get("subject") is not None and not isinstance(row["subject"], str):
                raise ValueError
            start, end = row.get("start"), row.get("end")
            if not all(isinstance(value, str) and LOCAL_TIME.fullmatch(value) for value in (start, end)):
                raise ValueError
            if datetime.fromisoformat(start) >= datetime.fromisoformat(end):
                raise ValueError
        except ValueError:
            raise ValueError(f"Proposal {number} needs a title, a reason and valid local start and end times in order.") from None
    return proposals


def queue(data: bytes, support_directory: Path) -> int:
    if len(data) > MAX_BYTES:
        raise ValueError("A chat batch must be at most 128 KB.")
    proposals = validate(data)
    directory = support_directory / "session-suggestions"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    inbox = directory / "inbox"
    inbox.mkdir(mode=0o700, exist_ok=True)
    # The app only sees final .json files, even if it refreshes during a write.
    with tempfile.NamedTemporaryFile(dir=inbox, prefix=".batch-") as staged:
        staged.write(data)
        staged.flush()
        os.fsync(staged.fileno())
        target = inbox / f"{uuid.uuid4()}.json"
        # Link to publish the complete file while leaving cleanup to the context manager.
        os.link(staged.name, target)
    return len(proposals)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--support-directory", type=Path,
                        default=Path.home() / "Library/Application Support/JobTracker",
                        help="Override the native App Support directory for a pilot or isolated store.")
    args = parser.parse_args()
    try:
        count = queue(sys.stdin.buffer.read(MAX_BYTES + 1), args.support_directory)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Could not queue suggestions. {error}\n")
    print(f"Queued {count} proposal(s). Open Graphs → Agenda → Suggested.")


if __name__ == "__main__":
    main()
