"""Which sources are failing, and since when (data/health.json).

A City site that blocks us usually keeps blocking for days or weeks, and a Fetch run
that fails every time for a reason already known teaches everyone to ignore a red run.
So a command records each failing source here, and fails (exits 1) only for a failure
that's new: a source that was fine last run, or a crash. A known failure is still
printed on every run, with the day it started, and the Fetch workflow keeps an open
"Source health" issue listing them until they clear.

Failures are keyed by source: the part of a `failed:` line before the first colon,
reduced to its host when it's a URL (an agenda or page that couldn't be fetched), so
a site's pages count as one failure. The file changes only when a failure starts or
clears, so it doesn't make a commit of its own on every run.
"""

import json
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

from tracking_la.store import DATA

HEALTH = DATA / "health.json"

# Agendas that produced no items, by URL with the day first seen (`fetch` reports them as
# `empty:`). Not failures, since an agenda can hold nothing but standing items, but a
# changed format looks the same (Animal Services' in December 2026), so the issue lists
# them for a person to look at. Each stays listed for EMPTY_DAYS unless it yields items.
EMPTY = "empty agendas"
EMPTY_DAYS = timedelta(days=30)


def key(failure: str) -> str:
    head = failure.split(": ", 1)[0]
    if head.startswith("http"):
        return urlsplit(head).hostname or head
    return head


def load(path: Path | None = None) -> dict:
    path = path or HEALTH
    return json.loads(path.read_text()) if path.exists() else {}


def update(command: str, failed: list[str], today: date | None = None, path: Path | None = None) -> tuple[list[str], bool]:
    """Record this run of `command`'s failures; return them as lines to print, each
    known one with the day it started, and whether any is new."""
    path = path or HEALTH
    today = today or date.today()
    health = load(path)
    before = health.get(command, {})
    now = {}
    lines, new = [], False
    for failure in failed:
        k = key(failure)
        if k in before:
            now[k] = before[k]
            lines.append(f"{failure} (failing since {before[k]['since']})")
        else:
            now.setdefault(k, {"since": today.isoformat(), "first": failure})
            lines.append(failure)
            new = True
    if now:
        health[command] = dict(sorted(now.items()))
    else:
        health.pop(command, None)
    if health != load(path):
        path.write_text(json.dumps(dict(sorted(health.items())), indent=1) + "\n")
    return lines, new


def note_empty(empty: list[str], with_items: list[str], today: date | None = None, path: Path | None = None) -> None:
    path = path or HEALTH
    today = today or date.today()
    health = load(path)
    noted = {
        url: since for url, since in health.get(EMPTY, {}).items()
        if url not in with_items and today - date.fromisoformat(since) <= EMPTY_DAYS
    }
    for url in empty:
        noted.setdefault(url, today.isoformat())
    if noted:
        health[EMPTY] = dict(sorted(noted.items()))
    else:
        health.pop(EMPTY, None)
    if health != load(path):
        path.write_text(json.dumps(dict(sorted(health.items())), indent=1) + "\n")


def report(path: Path | None = None) -> str:
    """Markdown for the Source health issue; empty when nothing is failing."""
    health = load(path)
    empty = health.pop(EMPTY, {})
    rows = [
        f"| `{command}` | {k} | {v['since']} | {v['first'][len(k) + 2:] if v['first'].startswith(k + ': ') else v['first']} |"
        for command, failures in health.items() for k, v in failures.items()
    ]
    lines = []
    if rows:
        lines += [
            "Sources the Fetch workflow can't read. Each run reports them, but only a new failure fails the run;"
            " this issue closes when all of them clear.",
            "",
            "| Command | Source | Failing since | First error |",
            "|---|---|---|---|",
            *(r.replace("\n", " ") for r in rows),
            "",
        ]
    if empty:
        lines += [
            "Agendas that produced no items. That's right for an agenda of standing items only, but a changed"
            " format looks the same: open each, and fix the parser if it has real items.",
            "",
            *(f"- {url} (since {since})" for url, since in empty.items()),
            "",
        ]
    if lines:
        lines.append("The latest run's lines are in the newest `Fetch` commit message.")
    return "\n".join(lines)
