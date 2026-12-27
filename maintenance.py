#!/usr/bin/env python3
"""Commit repository activity after each complete 55-day interval."""

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

INTERVAL = timedelta(days=55)


def format_time(value):
    return value.isoformat().replace("+00:00", "Z")


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def due_status(state, now):
    last_value = state.get("last_maintenance_at")
    if not last_value:
        return True, now
    next_due = parse_time(last_value) + INTERVAL
    return now >= next_due, next_due


def write_github_output(due, next_due):
    output_path = os.environ.get("GITHUB_OUTPUT")
    if not output_path:
        return
    with open(output_path, "a", encoding="utf-8") as output:
        output.write(f"due={'true' if due else 'false'}\n")
        output.write(f"next_due={format_time(next_due)}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path(".github/maintenance-state.json"))
    args = parser.parse_args()

    now = datetime.now(timezone.utc)
    state = json.loads(args.state.read_text()) if args.state.exists() else {}
    due, next_due = due_status(state, now)
    write_github_output(due, next_due)

    if not due:
        print(f"Maintenance is not due; next commit is due at {format_time(next_due)}.")
        return

    run_url = ""
    if os.environ.get("GITHUB_RUN_ID"):
        run_url = (
            f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}"
            f"/actions/runs/{os.environ['GITHUB_RUN_ID']}"
        )
    next_due = now + INTERVAL
    updated = {
        "last_maintenance_at": format_time(now),
        "next_due_at": format_time(next_due),
        "last_run_url": run_url,
    }
    args.state.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.state.with_suffix(".tmp")
    temporary.write_text(json.dumps(updated, indent=2) + "\n")
    temporary.replace(args.state)
    print(f"Maintenance status updated; next commit is due at {format_time(next_due)}.")


if __name__ == "__main__":
    main()
