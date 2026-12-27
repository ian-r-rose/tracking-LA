"""Board of Zoo Commissioners (advisory).

Agendas come from ens.lacity.org, which keeps past ones too. The General Manager's
"Animal Updates" report (animals arriving, leaving, born and died) becomes an item of its
own. It's only on lazoo.org, linked from the Zoo Commission page, whose firewall refuses
scripts; the site's WordPress media listing isn't behind it, so the report is found there:
the newest "Animal Transaction" PDF uploaded in the weeks before the meeting (file names
vary month to month, and a corrected report is uploaded again with "-1" added).

When the report isn't up yet or lazoo.org refuses, the agenda items are still fetched, and
the report is tried again on later fetches until it comes through.

Since November 2026 the Zoo has stopped sending agendas to ENS: the agenda is only on the
Commission page, as HTML. So meetings are also found in the media listing, from the
commission's uploads, whose file names carry the meeting's date ("3-Zoo-Commission-Animal-
Report-11.17.2026.pdf"). Not always the right one (September's said 9.18 for the 15th), so
a date within a week of a meeting already known is taken to be that meeting. Such a
meeting's items are its agenda PDF's, when one was uploaded too, and the Animal Updates
report; with no agenda PDF, only the report.
"""

import re
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from tracking_la import http_client
from tracking_la.pdf import normalize_space, pdf_text
from tracking_la.sources import ens
from tracking_la.store import DATA, item_path

LISTING = ens.Format(body="zoo", listing_url="https://ens.lacity.org/zoo/ens_zoo_agenda.htm", item_start=re.compile(""))
MEDIA = "https://lazoo.org/wp-json/wp/v2/media"
# A meeting's report is uploaded about a week before it (sometimes revised the day before).
REPORT_UPLOADED = (timedelta(days=21), timedelta(days=3))  # before, after the meeting
# "Animal-Transaction-Report" until October 2026, "Animal-Report" since.
REPORT_FILE = re.compile(r"Zoo-Commission-Animal-(Transaction-)?Report", re.I)
AGENDA_FILE = re.compile(r"Zoo-Commission-Agenda", re.I)
# "-11.17.2026.pdf", "-10.20.2026-1.pdf" (a corrected upload)
FILE_DATE = re.compile(r"-(\d{1,2})\.(\d{1,2})\.(\d{4})(?:-\d+)?\.pdf$", re.I)
SAME_MEETING = timedelta(days=7)
CONTEXT = "[Los Angeles Zoo, 5333 Zoo Drive, in Griffith Park]"

# The agenda PDF has a sidebar (address, commissioners) left of the agenda; the agenda
# column starts where "1. CALL TO ORDER" does.
FIRST_ITEM = re.compile(r"^(.*?\s)1\.\s+CALL TO ORDER")
ITEM = re.compile(r"^\s{0,3}(\d{1,2})\.\s+(\S.*)$")
STANDING = re.compile(r"^(CALL TO ORDER|APPROVAL OF MINUTES|PUBLIC COMMENT|ADJOURNMENT)")


def list_meetings(start: date, end: date, client: httpx.Client, root: Path = DATA) -> list[dict]:
    meetings = ens.list_meetings(LISTING, start, end, client)
    try:
        uploads = commission_uploads(start - REPORT_UPLOADED[0], end + REPORT_UPLOADED[1], client)
    except httpx.HTTPError as e:
        print(f"  pending: zoo: lazoo.org's media listing refused the fetch ({e}); only ens.lacity.org agendas listed")
        uploads = []
    known = [m["date"] for m in meetings] + recorded_meetings(root)
    meetings += [m for m in media_meetings(uploads, known) if start <= m["date"] <= end]
    for m in meetings:
        if not item_path(animal_updates_item(m, "", ""), root).exists():
            m["refetch"] = True  # until its Animal Updates report comes through
    return meetings


def recorded_meetings(root: Path = DATA) -> list[date]:
    return sorted({date.fromisoformat(p.name[4:14]) for p in (root / "items" / "zoo").glob("*/zoo-*.json")})


def commission_uploads(after: date, before: date, client: httpx.Client) -> list[dict]:
    resp = client.get(MEDIA, params={
        "search": "zoo commission",
        "after": after.isoformat() + "T00:00:00",
        "before": (before + timedelta(days=1)).isoformat() + "T00:00:00",
        "per_page": 100,
        "_fields": "date,source_url",
    })
    resp.raise_for_status()
    return resp.json()


def media_meetings(uploads: list[dict], known: list[date]) -> list[dict]:
    """Meetings that only the commission's uploads show: those with an agenda or an Animal
    Updates report dated more than a week from any known meeting. Each takes the newest
    upload of each."""
    found: dict[date, dict[str, tuple[str, str]]] = {}
    for upload in uploads:
        url = upload["source_url"]
        kind = "agenda" if AGENDA_FILE.search(url) else "report" if REPORT_FILE.search(url) else None
        if not kind or not (m := FILE_DATE.search(url)):
            continue
        when = date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        if any(abs(when - k) <= SAME_MEETING for k in known):
            continue
        files = found.setdefault(when, {})
        files[kind] = max(files.get(kind, ("", "")), (upload["date"], url))
    return [
        {
            "body": "zoo",
            "date": when,
            "agenda_url": (files.get("agenda") or files["report"])[1],
            "report_url": files["report"][1] if "report" in files else None,
            "from_media": True,
        }
        for when, files in sorted(found.items())
    ]


def agenda_items(meeting: dict, agenda_text: str) -> list[dict]:
    lines = agenda_text.splitlines()
    start = next((i for i, line in enumerate(lines) if FIRST_ITEM.match(line)), None)
    if start is None:
        return []
    column = len(FIRST_ITEM.match(lines[start]).group(1))
    sections: list[list[str]] = []
    for line in lines[start:]:
        line = line[column:]
        if m := ITEM.match(line):
            if m.group(2).startswith("ADJOURNMENT"):
                break
            sections.append([m.group(2).strip()])
        elif sections:
            sections[-1].append(line)
    items = []
    day = meeting["date"].isoformat()
    for heading, *body in sections:
        if STANDING.match(heading):
            continue
        number = re.sub(r"[^a-z0-9]+", "-", heading.lower()).strip("-")[:50]
        items.append(
            {
                "id": f"zoo-{day}-{number}",
                "body": "zoo",
                "meeting_date": day,
                "item_number": number,
                "title": heading.title(),
                "text": normalize_space("\n".join([CONTEXT, heading, *body])),
                "urls": [meeting["agenda_url"]],
            }
        )
    return items


def animal_updates_item(meeting: dict, url: str, text: str) -> dict:
    day = meeting["date"].isoformat()
    return {
        "id": f"zoo-{day}-animal-updates",
        "body": "zoo",
        "meeting_date": day,
        "item_number": "animal-updates",
        "title": "Animal Updates",
        "text": f"{CONTEXT}\n{text}",
        "urls": list(dict.fromkeys([meeting["agenda_url"], url])),
    }


def animal_updates_url(media: list[dict], when: date) -> str | None:
    """The Animal Updates report for the meeting on `when`, from lazoo.org's media listing:
    the newest upload of a transaction report around the meeting."""
    uploads = [
        (datetime.fromisoformat(m["date"]), m["source_url"]) for m in media
        if REPORT_FILE.search(m["source_url"]) and m["source_url"].lower().endswith(".pdf")
    ]
    near = [(at, url) for at, url in uploads if when - REPORT_UPLOADED[0] <= at.date() <= when + REPORT_UPLOADED[1]]
    return max(near)[1] if near else None


def report_uploads(when: date, client: httpx.Client) -> list[dict]:
    return commission_uploads(when - REPORT_UPLOADED[0], when + REPORT_UPLOADED[1], client)


def media_meeting_items(meeting: dict, content: bytes) -> list[dict]:
    report_url = meeting["report_url"]
    if meeting["agenda_url"] == report_url:
        print(f"  fallback: zoo {meeting['date']}: no agenda PDF on lazoo.org or ens.lacity.org; only the Animal Updates report")
        return [animal_updates_item(meeting, report_url, normalize_space(pdf_text(content)))]
    items = agenda_items(meeting, pdf_text(content))
    if not report_url:
        print(f"  pending: zoo Animal Updates for {meeting['date']} isn't on lazoo.org yet, tried again next fetch")
        return items
    try:
        with http_client(timeout=60) as client:
            resp = client.get(report_url)
            resp.raise_for_status()
        items.append(animal_updates_item(meeting, report_url, normalize_space(pdf_text(resp.content))))
    except httpx.HTTPError as e:
        print(f"  pending: zoo Animal Updates for {meeting['date']}, tried again next fetch ({e})")
    return items


def meeting_items(meeting: dict, agenda_pdf: bytes) -> list[dict]:
    if meeting.get("from_media"):
        return media_meeting_items(meeting, agenda_pdf)
    text = pdf_text(agenda_pdf)
    items = agenda_items(meeting, text)
    if not re.search(r"Animal Updates", text, re.I):
        return items
    try:
        with http_client(timeout=60) as client:
            if url := animal_updates_url(report_uploads(meeting["date"], client), meeting["date"]):
                resp = client.get(url)
                resp.raise_for_status()
                items.append(animal_updates_item(meeting, url, normalize_space(pdf_text(resp.content))))
            else:
                print(f"  pending: zoo Animal Updates for {meeting['date']} isn't on lazoo.org yet, tried again next fetch")
    except httpx.HTTPError as e:
        print(f"  pending: zoo Animal Updates for {meeting['date']}, tried again next fetch ({e})")
    return items
