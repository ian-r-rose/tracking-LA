import argparse
import json
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

import httpx
import yaml

from tracking_la import http_client
from tracking_la import canary
from tracking_la import digested as digested_csv
from tracking_la import health
from tracking_la import projects
from tracking_la import reportbacks
from tracking_la.check import check_all
from tracking_la.outcomes import PROCESSED, normalize_status, record
from tracking_la.geo import Geocoder, Neighborhoods, Places, build_places
from tracking_la.score import candidates
from tracking_la.site import build as build_site
from tracking_la.sources import SOURCES, Source, council
from tracking_la.store import DATA, carry_over, upsert_item

# The Planning server takes ~9s per request regardless of size, so download a few at a time.
CONCURRENT_DOWNLOADS = 4

# Agenda URLs already processed, so past meetings aren't downloaded again.
AGENDAS = DATA / "agendas.json"

# How far ahead to look for posted agendas.
LOOKAHEAD = timedelta(days=60)


def describe(e: Exception) -> str:
    """For a `failed:` line, on one line. Any exception is reported there, not only HTTP
    errors: a site that changes shows up as whatever its parser raises, and one source's
    crash once stopped every source from being fetched for four days."""
    text = str(e) if isinstance(e, httpx.HTTPError) else f"{type(e).__name__}: {e}"
    return " ".join(text.split())


def gone_quiet(source: Source, meetings: list[dict], latest: dict, today: date) -> str | None:
    """A failure if the source has listed no meeting for longer than it normally goes
    without one: a listing that moved or stopped being updated looks like a quiet one,
    since an empty listing isn't an error. `latest` (data/last-meeting.json) keeps each
    source's newest meeting listed, since a fetch lists only the last few weeks."""
    if listed := max((m["date"] for m in meetings), default=None):
        if listed.isoformat() > latest.get(source.name, ""):
            latest[source.name] = listed.isoformat()
    if not (last := latest.get(source.name)):
        return None
    if (quiet := (today - date.fromisoformat(last)).days) > source.quiet_days:
        return (f"{source.name}: no meeting listed since {last}, {quiet} days ago (it normally has one at least every "
                f"{source.quiet_days} days); its listing may have moved or stopped being updated")
    return None


def fetch(since_days: int, refetch: bool = False, only: str | None = None) -> None:
    today = date.today()
    start, end = today - timedelta(days=since_days), today + LOOKAHEAD
    seen: dict = json.loads(AGENDAS.read_text()) if AGENDAS.exists() else {}
    latest_path = DATA / "last-meeting.json"
    latest: dict = json.loads(latest_path.read_text()) if latest_path.exists() else {}
    latest_before = dict(latest)
    counts = Counter()
    failed, empty, with_items = [], [], []
    with http_client(timeout=60) as client:
        todo = []
        for source in SOURCES:
            if only and source.name != only:
                continue
            try:
                meetings = source.list_meetings(start, end, client)
            except Exception as e:
                failed.append(f"{source.name}: {describe(e)}")
                continue
            if quiet := gone_quiet(source, meetings, latest, today):
                failed.append(quiet)
            # Upcoming agendas can still be revised, so always re-fetch those, and those a
            # source asks for again (one of their documents didn't come through).
            new = [m for m in meetings if refetch or m["date"] >= today or m.get("refetch") or m["agenda_url"] not in seen]
            counts["skipped"] += len(meetings) - len(new)
            todo += [(source, m) for m in new]

        def download(job):
            source, meeting = job
            try:
                resp = client.get(meeting["agenda_url"])
                resp.raise_for_status()
                return source, meeting, resp.content
            except Exception as e:
                failed.append(f"{meeting['agenda_url']}: {describe(e)}")
                return source, meeting, None

        try:
            with ThreadPoolExecutor(CONCURRENT_DOWNLOADS) as pool:
                for source, meeting, content in pool.map(download, todo):
                    if content is None:
                        continue
                    try:
                        items = source.meeting_items(meeting, content)  # some fetch linked documents
                    except Exception as e:
                        failed.append(f"{meeting['agenda_url']}: {describe(e)}")
                        continue
                    if not items and not source.canary_items:  # a filtering source can come up empty
                        empty.append(meeting["agenda_url"])
                    elif items:
                        with_items.append(meeting["agenda_url"])
                    for item in items:
                        counts[upsert_item(item)] += 1
                    seen[meeting["agenda_url"]] = meeting["date"].isoformat()
                    counts["fetched"] += 1
        finally:
            AGENDAS.write_text(json.dumps(seen, indent=1, sort_keys=True) + "\n")
            if latest != latest_before:
                latest_path.write_text(json.dumps(latest, indent=1, sort_keys=True) + "\n")
    print(", ".join(f"{k}: {v}" for k, v in counts.items() if v) or "nothing found")
    for url in empty:
        print(f"  empty: {url} produced no items (a format change, or nothing but standing items)")
    health.note_empty(empty, with_items, path=DATA / "health.json")
    # A run of one source, or of everything again, doesn't say how the others are doing.
    report_failures("fetch" if not (only or refetch) else None, failed)


# Journals and minutes can be revised shortly after a meeting; re-read them for this long.
OUTCOME_RECHECK = timedelta(days=14)
# Stop following a page once it shows a final decision, or when its item is this old.
FINAL = re.compile(r"Council action final", re.I)
FOLLOW_AT_MOST = timedelta(days=365)


def followed_outcomes(client: httpx.Client, counts: Counter, failed: list, lms: council.FilePages | None = None) -> None:
    """Decisions for items that each have a page to follow (Source.follow_url): a Planning
    case's PDIS page, a Council File's LMS page. Each page is fetched once per
    run, even when several items share it (a Council File on several agendas).

    The LMS's pages are read in a run of their own (`council-files`), since its firewall
    challenges most runs: with `lms`, only they are followed; without, the rest."""
    today = date.today()
    followers = [s for s in SOURCES if s.follow_url]
    pages: dict[str, tuple[Source, list[Path]]] = {}
    for path in sorted((DATA / "items").rglob("*.json")):
        item = json.loads(path.read_text())
        if date.fromisoformat(item["meeting_date"]) < today - FOLLOW_AT_MOST:
            continue
        for source in followers:
            if not (url := source.follow_url(item)):
                continue
            if url.startswith(council.LMS_FILE.format("")) != (lms is not None):
                break
            o = item.get("outcome")
            final = o and FINAL.search(o["text"])
            stale = o and date.fromisoformat(o["recorded"]) < today - timedelta(days=source.follow_days)
            if not (final or stale):
                pages.setdefault(url, (source, []))[1].append(path)
            break

    def fetch_page(url):
        try:
            if lms is not None:
                return url, lms.get(url)
            resp = client.get(url)
            resp.raise_for_status()
            return url, resp.text
        except council.Challenged:  # reported once, by lms.report
            return url, None
        except Exception as e:
            failed.append(f"{url}: {describe(e)}")
            return url, None

    with ThreadPoolExecutor(CONCURRENT_DOWNLOADS) as pool:
        for url, html in pool.map(fetch_page, list(pages)):
            counts["pages followed"] += 1
            source, paths = pages[url]
            for path in paths if html is not None else []:
                try:
                    outcome = source.follow_outcome(html, url, json.loads(path.read_text()))
                except Exception as e:  # e.g. an error page served with status 200
                    failed.append(f"{url}: {e if isinstance(e, council.NotAFilePage) else describe(e)}")
                    break
                if outcome and record(path, outcome):
                    counts["followed decisions recorded"] += 1


def outcomes(since_days: int) -> None:
    today = date.today()
    start = today - timedelta(days=since_days)
    processed: dict = json.loads(PROCESSED.read_text()) if PROCESSED.exists() else {}
    counts = Counter()
    failed = []
    with http_client(timeout=60) as client:
        for source in SOURCES:
            if not source.meeting_outcomes:
                continue
            try:  # one unreachable site shouldn't stop the others
                for meeting in source.list_meetings(start, today - timedelta(days=1), client):
                    url = source.outcome_url(meeting)
                    if not url or (url in processed and meeting["date"] < today - OUTCOME_RECHECK):
                        continue
                    resp = client.get(url)
                    resp.raise_for_status()
                    for item_id, outcome in source.meeting_outcomes(meeting, resp.content).items():
                        path = DATA / "items" / meeting["body"] / item_id.split("-")[1] / f"{item_id}.json"
                        if not path.exists():
                            counts["no matching item"] += 1
                        elif record(path, {"status": normalize_status(outcome["text"]), **outcome}):  # a parser's own status wins
                            counts["recorded"] += 1
                        else:
                            counts["unchanged"] += 1
                    processed[url] = meeting["date"].isoformat()
                    counts["records read"] += 1
            except Exception as e:
                failed.append(f"{source.name}: {describe(e)}")
        followed_outcomes(client, counts, failed)
    PROCESSED.write_text(json.dumps(processed, indent=1, sort_keys=True) + "\n")
    finish("outcomes", counts, failed, "no new journals or minutes")


# How long the LMS's firewall can keep Council File pages back before it's a failure.
LMS_PATIENCE = timedelta(days=7)


def council_files() -> None:
    """Council Files' pages in the Clerk's LMS: Council's decisions on followed committee
    items, and report backs. Apart from `outcomes` so that both the Fetch workflow and the
    routine can run it: the LMS's firewall challenges most runs from either.

    A challenged run is the usual one, so it's reported (`challenged:`) without failing,
    as long as some run got through lately: data/lms-read.json has the last day one did."""
    counts = Counter()
    failed, challenged = [], []
    with http_client(timeout=60) as client:
        lms = council.FilePages(client)
        followed_outcomes(client, counts, failed, lms)
        reportbacks.update(client, counts, failed, pages=lms)
        lms.report(challenged)
    last_read = DATA / "lms-read.json"
    today = date.today()
    if not challenged:
        last_read.write_text(json.dumps({"read": today.isoformat()}) + "\n")
    else:
        last = date.fromisoformat(json.loads(last_read.read_text())["read"]) if last_read.exists() else None
        if not last or today - last > LMS_PATIENCE:
            failed.append(f"{challenged.pop()}; none have been read since {last or 'this started keeping track'}")
    finish("council-files", counts, failed, "no Council Files to read", challenged)


def finish(command: str, counts: Counter, failed: list, nothing: str, challenged: tuple | list = ()) -> None:
    print(", ".join(f"{k}: {v}" for k, v in counts.items()) or nothing)
    for challenge in challenged:
        print(f"  challenged: {challenge}")
    report_failures(command, failed)


def report_failures(command: str | None, failed: list) -> None:
    """Print `failed:` lines, and exit 1 if any failure is new (see tracking_la.health):
    a source that has been failing for days fails a run only the first time. With no
    command (a partial run), every failure counts and nothing is recorded."""
    lines, new = health.update(command, failed, path=DATA / "health.json") if command else (failed, bool(failed))
    for line in lines:
        print(f"  failed: {line}")
    if new:
        sys.exit(1)


def decisions(digest_date: str) -> None:
    """Outcomes not yet reported in a digest (or reported in the `digest_date` one, so a
    digest can be rewritten); items flagged in an earlier digest first."""
    found = []
    digested = digested_csv.load()
    for path in sorted((DATA / "items").rglob("*.json")):
        item = json.loads(path.read_text())
        if (o := item.get("outcome")) and digested.get((item["id"], o["recorded"]), digest_date) == digest_date:
            found.append((not item.get("flag"), item["meeting_date"], path, item, o))
    for _, _, path, item, o in sorted(found, key=lambda f: (f[0], f[1])):
        flagged = "*" if item.get("flag") else " "
        print(f"{flagged} {o['status']:10} {o.get('vote', ''):5} {path.relative_to(DATA.parent)}")
        print(f"     {item['meeting_date']}  {item.get('summary', item['title'])[:120]}  [{o['text']}]")
        print(f"     {o['source']}")
    print(f"{len(found)} unreported outcome(s); * = flagged in a digest")


def locate() -> None:
    interests = yaml.safe_load((DATA.parent / "config" / "interests.yaml").read_text())
    hoods = Neighborhoods()
    places = Places()
    counts = Counter()
    near_me = []
    with http_client(timeout=30) as client:
        geocoder = Geocoder(client)
        try:
            for path in sorted((DATA / "items").rglob("*.json")):
                item = json.loads(path.read_text())
                for loc in item.get("locations", []):
                    counts["locations"] += 1
                    if "lat" not in loc:
                        point = places.lookup(loc["text"])
                        if not point and (hit := geocoder.geocode(loc["text"])):
                            point = hit["lat"], hit["lon"]
                        if point:
                            loc.update(lat=point[0], lon=point[1], neighborhood=hoods.containing(*point))
                        path.write_text(json.dumps(item, indent=2, ensure_ascii=False) + "\n")
                    counts["located" if "lat" in loc else "unresolved"] += 1
                    if "lat" in loc and (hits := hoods.nearby(loc["lat"], loc["lon"], interests["neighborhoods"], interests["nearby_km"])):
                        near_me.append((item["id"], loc["text"], loc.get("neighborhood"), hits))
        finally:
            geocoder.save()
    print(", ".join(f"{k}: {v}" for k, v in counts.items()), f"(new lookups: {geocoder.lookups})")
    for item_id, text, hood, hits in near_me:
        print(f"  near {', '.join(hits)}: {item_id}  {text}  [{hood}]")


def carry() -> None:
    carried = 0
    for path in sorted((DATA / "items").rglob("*.json")):
        item = json.loads(path.read_text())
        if (new := carry_over(item)) is not item:
            path.write_text(json.dumps(new, indent=2, ensure_ascii=False) + "\n")
            carried += 1
    print(f"{carried} item(s) took the extraction of the item they follow")


def la_today() -> str:
    """Digests are dated in LA time; the routine's machine runs on UTC."""
    return datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()


def score(limit: int | None, digest_date: str) -> None:
    """One line per item for the digest, so the digest step can review all of them cheaply."""
    ranked = candidates(digest_date=digest_date)
    for c in ranked[:limit]:
        reasons = f" [{'; '.join(c['reasons'])}]" if c["reasons"] else ""
        print(f"{c['score']:2} {c['meeting_date']} {c['path']}{reasons} {c['summary']}")
    print(f"{len(ranked)} item(s) for the {digest_date} digest (not yet in a digest, or already in this one)")


def report_backs(digest_date: str) -> None:
    """Report backs that came in and aren't in a digest yet (or are in the `digest_date` one),
    how many are still pending, and the records with candidate reports still to check."""
    today = date.fromisoformat(digest_date)
    digested = digested_csv.load()
    found = [
        (rid, r, q, doc) for rid, r, q, doc in reportbacks.landed()
        if digested.get((rid, doc["date"]), digest_date) == digest_date
    ]
    for rid, r, q, doc in sorted(found, key=lambda f: f[3]["date"], reverse=True):
        when = reportbacks.due(r, q)
        late = f"{(date.fromisoformat(doc['date']) - when).days:+d} days vs due {when}" if when else "no deadline"
        print(f"{doc['date']}  {r['council_file']:12} {doc['title']} ({late}); adopted {r['adopted']}")
        print(f"     asked {', '.join(q['departments'])}: {q['asks']}")
        print(f"     {doc['url'] or reportbacks.council.council_file_url(r['council_file'])}")
    rows = reportbacks.table(today)
    pending = [(r, q) for r, q, doc, _ in rows if not doc]
    overdue = [rq for rq in pending if (d := reportbacks.due(*rq)) and d < today]
    print(f"{len(found)} report back(s) came in; {len(pending)} pending ({len(overdue)} overdue)")
    unreviewed = [r for r in reportbacks.records() if r.get("motion") and r.get("requests") is None]
    to_check = [r for r in reportbacks.records() if reportbacks.to_review(r)]
    if unreviewed:
        print(f"{len(unreviewed)} motion(s) not yet reviewed for requests")
    for r in to_check:
        print(f"to check: {reportbacks.record_path(r['council_file']).relative_to(DATA.parent)}"
              f" ({len(reportbacks.to_review(r))} document(s))")


def fetch_projects(backfill_from: str | None) -> None:
    """Capital projects in the watched districts: BOE's UPRS reports, and the Board of
    Public Works items that name their Work Orders (see tracking_la.projects)."""
    with http_client(timeout=60) as client:
        run = projects.update(client, backfill_from=date.fromisoformat(backfill_from) if backfill_from else None)
    print(", ".join(f"{k}: {v}" for k, v in run.counts.items()) or "nothing new")
    # A backfill reads agendas the daily run doesn't, so its failures say nothing about the sources' health.
    report_failures(None if backfill_from else "projects", run.failed)


def contract_events(digest_date: str) -> list[tuple[dict, dict]]:
    """(record, event) for each event that's news and not yet in a digest (or in this one)."""
    digested = digested_csv.load()
    return [
        (r, e) for r in projects.load_all().values() for e in r.get("events", [])
        if projects.news(r, e) and digested.get(projects.event_key(r, e), digest_date) == digest_date
    ]


def contracts(digest_date: str) -> None:
    """Contract and project events for the digest, by project, latest event first."""
    found = contract_events(digest_date)
    by_project: dict[str, list] = {}
    for r, e in found:
        by_project.setdefault(r["id"], []).append(e)
    records = projects.load_all()
    for rid in sorted(by_project, key=lambda rid: max(e["date"] for e in by_project[rid]), reverse=True):
        r = records[rid]
        u = r.get("uprs") or {}
        print(f"{rid}  {r['title']}  [CD {', '.join(map(str, r['council_districts']))}; {projects.status(r)}]")
        if u:
            where = u.get("address") or ", ".join(u.get("neighborhood_councils", [])) or "no address"
            print(f"     UPRS: {u.get('cost')} est.; construction {u.get('construction_start')} to {u.get('construction_end')};"
                  f" contractor {u.get('contractor') or 'none yet'}; {where}")
        for e in by_project[rid]:
            item = f" (item {e['id']})" if e["id"].startswith("bpw-") else ""
            print(f"  {e['date']}  {e['stage']}: {e['text'][:300]}{item}")
            print(f"     {e['source']}")
    print(f"{len(found)} contract event(s) on {len(by_project)} project(s)")


def mark_digested(digest_date: str) -> None:
    """Record in data/digested.csv that every extracted item, decision and report back not
    yet in a digest was covered by this one."""
    digested = digested_csv.load()
    rows = []
    for path in sorted((DATA / "items").rglob("*.json")):
        item = json.loads(path.read_text())
        if "summary" in item and (item["id"], "") not in digested:
            rows.append((digest_date, item["id"], ""))
        if (o := item.get("outcome")) and (item["id"], o["recorded"]) not in digested:
            rows.append((digest_date, item["id"], o["recorded"]))
    report_backs = [(digest_date, rid, doc["date"]) for rid, _, _, doc in reportbacks.landed() if (rid, doc["date"]) not in digested]
    events = [(digest_date, *projects.event_key(r, e)) for r, e in contract_events(digest_date)
              if projects.event_key(r, e) not in digested]
    digested_csv.append(rows + report_backs + events)
    items = sum(1 for r in rows if not r[2])
    print(f"marked {items} item(s), {len(rows) - items} outcome(s), {len(report_backs)} report back(s)"
          f" and {len(events)} contract event(s) as covered by the {digest_date} digest")


def main() -> None:
    parser = argparse.ArgumentParser(prog="tracking-la")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("fetch", help="Fetch agendas for meetings since N days ago (and all upcoming)")
    p.add_argument("--since", type=int, default=30, metavar="DAYS")
    p.add_argument("--refetch", action="store_true", help="Re-download past agendas too (e.g. after a parser fix)")
    p.add_argument("--source", choices=[s.name for s in SOURCES], help="Fetch only this source")
    p = sub.add_parser("outcomes", help="Record decisions from journals and minutes of past meetings")
    p.add_argument("--since", type=int, default=60, metavar="DAYS")
    sub.add_parser("council-files", help="Record Council's decisions and report backs from Council Files' pages in the Clerk's LMS")
    p = sub.add_parser("decisions", help="List recorded outcomes not yet reported in a digest")
    p.add_argument("--date", default=la_today(), help="Digest date; outcomes already in it are listed too (default: today in LA)")
    sub.add_parser("check", help="Validate item files (run after extraction)")
    sub.add_parser("health", help="Print the sources failing and since when, as Markdown (nothing if none)")
    sub.add_parser("carry", help="Give items that follow an extracted item its extraction (run after extraction)")
    sub.add_parser("canary", help="Check against the live sites that every source still lists meetings and parses items")
    sub.add_parser("locate", help="Geocode item locations and assign neighborhoods")
    sub.add_parser("build-places", help="Refresh geo/places.json from Rec & Parks data on LA GeoHub")
    p = sub.add_parser("score", help="Rank items not yet in a digest")
    p.add_argument("--limit", type=int, help="Show only the top N (default: all)")
    p.add_argument("--date", default=la_today(), help="Digest date; items already in it are listed too (default: today in LA)")
    p = sub.add_parser("report-backs", help="List report backs that came in and aren't in a digest yet")
    p.add_argument("--date", default=la_today(), help="Digest date; report backs already in it are listed too (default: today in LA)")
    p = sub.add_parser("projects", help="Follow capital projects in the watched districts (BOE's UPRS and Board of Public Works items)")
    p.add_argument("--backfill-from", metavar="YYYY-MM-DD", help="Also read Board of Public Works agendas from this date for contract history")
    p = sub.add_parser("contracts", help="List contract and project events not yet in a digest")
    p.add_argument("--date", default=la_today(), help="Digest date; events already in it are listed too (default: today in LA)")
    p = sub.add_parser("mark-digested", help="Record that all undigested items were covered by a digest")
    p.add_argument("date", help="Digest date, YYYY-MM-DD")
    p = sub.add_parser("site", help="Build the static site")
    p.add_argument("--out", default="_site")
    args = parser.parse_args()
    if args.command == "fetch":
        fetch(args.since, args.refetch, args.source)
    elif args.command == "locate":
        locate()
    elif args.command == "build-places":
        with http_client(timeout=120) as client:
            print(f"{build_places(client)} places")
    elif args.command == "score":
        score(args.limit, args.date)
    elif args.command == "mark-digested":
        mark_digested(args.date)
    elif args.command == "outcomes":
        outcomes(args.since)
    elif args.command == "council-files":
        council_files()
    elif args.command == "decisions":
        decisions(args.date)
    elif args.command == "projects":
        fetch_projects(args.backfill_from)
    elif args.command == "contracts":
        contracts(args.date)
    elif args.command == "report-backs":
        report_backs(args.date)
    elif args.command == "site":
        print(f"built {args.out}/ with {build_site(Path(args.out))} digest(s)")
    elif args.command == "canary":
        with http_client(timeout=120) as client:
            problems = canary.run(client)
        print(f"{problems} source(s) with problems" if problems else "all sources OK")
        sys.exit(1 if problems else 0)
    elif args.command == "carry":
        carry()
    elif args.command == "health":
        if report := health.report(DATA / "health.json"):
            print(report)
    elif args.command == "check":
        bad = check_all()
        print(f"{bad} file(s) with problems" if bad else "all files OK")
        sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
