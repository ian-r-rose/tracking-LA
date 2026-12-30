"""Capital projects and their contracts, from design through bids, award and completion.

Agendas show a project only when the Board of Public Works acts on it, so two sources
are read together, joined by the project's Work Order number (W.O., e.g. E1909492):

- The Bureau of Engineering's Uniform Project Reporting System (UPRS) lists every active
  capital project in a council district, with its phase (Pre-Design, Design, Right of
  Way/Approvals, Bid & Award, Construction), estimated cost and construction dates. A
  district's report is one page; each project's own page adds its Work Order, contractor,
  address and scope, but takes about ten seconds to serve, so it's read only when the
  project is new, when its row in the district report changes, or once in REREAD.
  A project leaves the report when it's finished (or dropped).
- Board of Public Works agenda items name the Work Order at each step of a contract:
  specifications adopted and bids advertised, bids received, contract award, change
  orders, revised budgets and amendments, and acceptance of the finished work. Many
  smaller packages (Sidewalk Repair Program packages) are never in UPRS, so those get a
  record from the Board's items alone.

data/projects/<id>.json, all written by the fetch (nothing is added by the routine):
id ("uprs-<k>" for a UPRS project, "wo-<work order>" for one known only from the
Board's agendas), title, work_orders, council_districts, first_seen, uprs (the latest
UPRS fields, for a UPRS project) and events: [{id, date, stage, text, source, seen}].
An event's `seen` is the day the fetch recorded it; events from a backfill of old
agendas are history, not news (see `news`).
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

from tracking_la.score import load_interests
from tracking_la.sources import primegov
from tracking_la.store import DATA

UPRS = "https://apps.engineering.lacity.gov/uprs/report"
PROJECTS = DATA / "projects"
PHASES = ("Pre-Design", "Design", "Right of Way/Approvals", "Bid & Award", "Construction")
# Re-read a project's own page at least this often (for its contractor and address).
REREAD = timedelta(days=30)
# At most this many project pages a run: the first run would otherwise take most of an hour.
MAX_PAGES = 120
# An event recorded more than this long after it happened is history (a backfill), not news.
NEWS_WINDOW = timedelta(days=14)

# A Work Order: a letter, then 5-9 letters or digits (E1909523, SZC14384, S33WMLRP, M0015817).
# Contract numbers (C-145655) have a hyphen and aren't Work Orders.
WORK_ORDER = r"(?:[A-Z][A-Z0-9]{5,9}|\d{7})\b(?!-)"
WORK_ORDERS = re.compile(rf"\bW\.?\s?O\.?\s*(?:No\.?|#)?\s*:?\s*#?\s*({WORK_ORDER}(?:\s*,\s*{WORK_ORDER})*)")


def district_report_url(cd: int) -> str:
    return f"{UPRS}/CouncilDistrictReport.cfm?a=2&c={cd}"


def project_url(k: int | str) -> str:
    return f"{UPRS}/ProjectInfoReport.cfm?k={k}"


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _date(text: str) -> str | None:
    return datetime.strptime(text, "%m/%d/%Y").date().isoformat() if re.fullmatch(r"\d\d/\d\d/\d{4}", text) else None


def _districts(text: str) -> list[int]:
    """Council district numbers from "1, 10, 13" or "4 - Nithya Raman, 13 - Hugo Soto-Martinez"."""
    return sorted({int(n) for n in re.findall(r"(?:^|,)\s*(\d{1,2})\b", text)})


def district_rows(html: str) -> list[dict]:
    """Each project in a district's Capital Improvement Programs report."""
    soup = BeautifulSoup(html, "html.parser")
    rows = []
    for link in soup.select("td.col-title a.project-link"):
        tr = link.find_parent("tr")
        group = tr.find_parent("table").find_previous("h3")
        cost = tr.select_one("td.col-cost")
        funding = cost.select_one(".funding-source")
        statuses = tr.select("td.col-status")
        dates = [_date(d) for d in tr.select_one("td.col-dates").get_text("\n", strip=True).split("\n") if d != "to"]
        number = tr.select_one(".project-number")
        rows.append({
            "k": int(re.search(r"k=(\d+)", link["href"]).group(1)),
            "title": _clean(link.get_text()),
            "project_number": _clean(number.get_text()) if number else None,
            "program": _clean(group.get_text()) if group else None,
            "phase": _clean(statuses[0].get_text()),
            "cost": _clean(cost.find(string=True, recursive=False) or ""),
            "funding": _clean(funding.get_text()) if funding else "",
            "council_districts": _districts(statuses[1].get_text()),
            "construction_start": dates[0] if dates else None,
            "construction_end": dates[1] if len(dates) > 1 else None,
        })
    return rows


def project_page(html: str) -> dict:
    """The fields of a project's Project Information Report."""
    soup = BeautifulSoup(html, "html.parser")
    fields = {_clean(th.get_text()): _clean(th.find_next_sibling("td").get_text(" ")) for th in soup.select("th[scope=row]")}
    page = {}
    if h1 := soup.find("h1"):
        page["title"] = re.sub(r"\s*\([A-Z0-9]+\)$", "", _clean(h1.get_text()))
    text = _clean(soup.get_text(" "))
    if m := re.search(rf"Work Order:\s*({WORK_ORDER})\s*\(([^)]*)\)", text):
        page["work_order"], page["work_order_status"] = m.group(1), m.group(2)
    contractor = fields.get("Contractor", "").strip(" -")
    page["contractor"] = None if not contractor or contractor.lower().startswith("no contractor") else contractor
    address = fields.get("Address", "")
    page["address"] = None if address in ("", "N/A") else address
    page["neighborhood_councils"] = [n.strip() for n in fields.get("Neighborhood(s)", "").split(",") if n.strip()]
    if scope := soup.find("h3", string=re.compile("Scope of Work")):
        page["scope"] = _clean(scope.find_next("p").get_text(" ")) if scope.find_next("p") else ""
    return page


# --- Board of Public Works items ---

# Checked in order, against the item's text: the first match is the item's stage.
STAGES = [
    ("terminated", r"\bTERMINAT(E|ION)\b.*\bCONTRACT"),
    ("completed", r"CONTRACT ACCEPTANCE|\bACCEPT this contract"),
    ("bids rejected", r"BID REJECTION|\bREJECT (all )?(the )?bids"),
    ("bids withdrawn", r"WITHDRAW BIDS"),
    ("awarded", r"CONTRACT AWARD|BUDGET AND AWARD|AWARD AND EXECUTE|\bAWARD\b.{0,80}\bcontract\b"),
    ("bids received", r"Bids will be received"),
    ("advertised", r"authorization to advertise|Invitation of Bids"),
    ("bid date changed", r"extension of the bid date|REVISED BID DATE|\bRE-?ADVERTISE"),
    ("change order", r"CHANGE ORDER"),
    ("consultant task order", r"TASK ORDER SOLICITATION|\bTOS\b"),
    ("solicitation or service contract", r"REQUEST FOR (QUALIFICATIONS|PROPOSALS)|PERSONAL SERVICES CONTRACT|SOLE SOURCE|SELECTION OF .*CONTRACTORS"),
    ("budget or contract change", r"REVISED (CONSTRUCTION )?BUDGET|CONSTRUCTION BUDGET|FUNDING TABLE|AMENDMENT|SUPPLEMENTAL AGREEMENT"),
]
# Stages that say where a contract is (shown as a project's status on the site).
STATUS_STAGES = ("advertised", "bid date changed", "bids received", "bids rejected", "bids withdrawn", "awarded", "terminated", "completed")


def item_work_orders(text: str) -> list[str]:
    """The Work Orders an item names. Engineering's are E and seven digits, and an item
    sometimes drops the E ("W.O.: 1909519"), so a bare seven-digit number gets it back."""
    found = []
    for m in WORK_ORDERS.finditer(text):
        for w in re.split(r"\s*,\s*", m.group(1)):
            w = f"E{w}" if w.isdigit() else w
            if w not in found:
                found.append(w)
    return found


def item_districts(text: str) -> list[int] | None:
    """The districts on an item's "CD 1, 5, 8" line; None for "CD ALL" (or none given)."""
    m = re.search(r"^CD ([\d, ]+)$", text, re.M)
    return _districts(m.group(1)) if m else None


def item_stage(text: str) -> str:
    return next((stage for stage, pattern in STAGES if re.search(pattern, text)), "other")


def item_project_title(text: str) -> str:
    """The project's name: the line after "following Public Works project:" (bids) or after
    the districts line under "Invitation of Bids:" (specifications), else the item's heading."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.search(r"following Public Works projects?:$|Invitation of Bids:$", line):
            rest = [l for l in lines[i + 1:] if not re.match(r"CD |W\.?O\.?|Estimate", l)]
            if rest:
                return rest[0]
    if m := re.search(r"\bcontract for (?:the )?(.+?) for \$", text):
        return re.sub(r" Project$", "", m.group(1))
    heading = next((l for l in lines if " – " in l and l.upper() == l), None)
    if heading and (m := re.match(
        r"(?:REVISED |FINAL |SOLE SOURCE )*(?:FUNDING TABLE|BUDGET|CONTRACT ACCEPTANCE|CONTRACT AWARD|BID REJECTION|"
        r"TASK ORDER SOLICITATION(?: \(TOS\))? NO\. ?[\w-]+) – (.+)", heading)):
        return m.group(1)
    return heading or (lines[2] if len(lines) > 2 else lines[-1])


def item_amount(text: str, stage: str) -> str | None:
    patterns = {
        "advertised": r"Estimate: (\$[\d,.]+)", "bids received": r"Estimate: (\$[\d,.]+)",
        "awarded": r"(?:contract|AWARD)\b[^;]*? for (\$[\d,.]+\d)|construction budget of (\$[\d,.]+\d)",
    }
    if stage in patterns and (m := re.search(patterns[stage], text)):
        return next(g for g in m.groups() if g)
    return None


# Lines of an item that aren't its substance: the matter number, the bureaus ("BOE + BCA"),
# an advisement number and the districts. (Each alternative matches a line one way only:
# a looser bureaus pattern once backtracked for minutes on a long all-caps heading.)
BOILERPLATE_LINE = re.compile(r"[A-Z]{2,5}-\d{4}-\d{3,5}|[A-Z]{2,4}(?: \+ [A-Z]{2,4})*|ADVISEMENT ?#? ?\d+|CD .+")


def item_summary(text: str, stage: str) -> str:
    """A line for the event: the heading (or project) and the key recommendation."""
    lines = [l for l in text.splitlines()[1:] if not re.fullmatch(BOILERPLATE_LINE, l)]
    if stage in ("advertised", "bids received"):
        bid_date = re.search(r"Bid Receipt Date: (.+)", text)
        amount = item_amount(text, stage)
        what = "Specifications adopted; bids invited" if stage == "advertised" else "Bids received"
        return f"{what} for {item_project_title(text)}" + (f", estimate {amount}" if amount else "") + (
            f"; bids due {bid_date.group(1)}" if bid_date else "")
    heading = next((l for l in lines if " – " in l and l.upper() == l), "")
    action = next((l for l in lines if re.match(r"(AWARD|DECLARE\b.*AWARD|ACCEPT|AUTHORIZE|APPROVE|GRANT|REJECT)\b", l)), "")
    action = re.sub(r";? and$", "", action)
    return _clean(f"{heading}: {action}" if heading and action else heading or action or lines[0])[:500]


def bpw_event(item: dict) -> tuple[list[str], dict] | None:
    """The Work Orders a Board of Public Works item names, and the event it is for their
    project; None if it names none."""
    text = item["text"]
    work_orders = item_work_orders(text)
    if not work_orders:
        return None
    stage = item_stage(text)
    event = {
        "id": item["id"],
        "date": item["meeting_date"],
        "stage": stage,
        "text": item_summary(text, stage),
        "source": item["urls"][0],
    }
    if amount := item_amount(text, stage):
        event["amount"] = amount
    return work_orders, event


# --- Records ---

def record_path(project_id: str, root: Path = DATA) -> Path:
    return root / "projects" / f"{project_id}.json"


def load_all(root: Path = DATA) -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text()) for p in sorted((root / "projects").glob("*.json"))}


def save(record: dict, root: Path = DATA) -> None:
    path = record_path(record["id"], root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n")


def add_event(record: dict, event: dict, today: date) -> bool:
    """Add an event (once: events are keyed by id). Returns whether it was new."""
    events = record.setdefault("events", [])
    if any(e["id"] == event["id"] for e in events):
        return False
    events.append({**event, "seen": today.isoformat()})
    events.sort(key=lambda e: (e["date"], e["id"]))
    return True


WATCHED_FIELDS = {  # UPRS fields whose change is an event, and how to say it
    "phase": "Phase",
    "cost": "Estimated cost",
    "construction_start": "Construction start",
    "construction_end": "Construction end",
    "contractor": "Contractor",
}


def uprs_changes(old: dict, new: dict) -> list[str]:
    return [
        f"{label}: {old.get(field) or 'none'} → {new.get(field) or 'none'}"
        for field, label in WATCHED_FIELDS.items()
        if field in new and field in old and old[field] != new[field]
    ]


class Update:
    """One run: read the watched districts' UPRS reports and the projects' pages that are
    due, then link Board of Public Works items to the projects by Work Order."""

    def __init__(self, client: httpx.Client, today: date | None = None, root: Path = DATA, max_pages: int = MAX_PAGES):
        self.client, self.root, self.max_pages = client, root, max_pages
        self.today = today or date.today()
        self.records = load_all(root)
        self.changed: set[str] = set()
        self.failed: list[str] = []
        self.counts: dict[str, int] = {}

    def count(self, what: str, n: int = 1) -> None:
        self.counts[what] = self.counts.get(what, 0) + n

    def get(self, url: str) -> str:
        resp = self.client.get(url)
        resp.raise_for_status()
        return resp.text

    def by_work_order(self) -> dict[str, str]:
        index = {}
        for rid, r in self.records.items():
            for w in r.get("work_orders", []):
                # A UPRS project wins over a record from the Board's items alone.
                if w not in index or rid.startswith("uprs-"):
                    index[w] = rid
        return index

    def event(self, rid: str, event: dict) -> None:
        if add_event(self.records[rid], event, self.today):
            self.changed.add(rid)
            self.count("events recorded")

    def read_districts(self, districts: list[int]) -> None:
        rows: dict[int, dict] = {}
        read = set()
        for cd in districts:
            try:
                for row in district_rows(self.get(district_report_url(cd))):
                    rows.setdefault(row["k"], row)
                read.add(cd)
            except Exception as e:
                self.failed.append(f"{district_report_url(cd)}: {type(e).__name__}: {e}" if not isinstance(e, httpx.HTTPError) else f"{district_report_url(cd)}: {e}")
        if read and not rows:
            self.failed.append(f"UPRS: no projects listed for council districts {sorted(read)}; the report's format may have changed")
            return
        self.count("UPRS projects listed", len(rows))
        # Districts already followed: a project newly listed in one is news, but the first
        # read of a district lists every project it has.
        followed = {cd for r in self.records.values() if "uprs" in r for cd in r.get("council_districts", [])}
        pages = []
        for k, row in rows.items():
            rid = f"uprs-{k}"
            record = self.records.get(rid)
            if record is None:
                record = self.records[rid] = {
                    "id": rid, "title": row["title"], "work_orders": [], "council_districts": row["council_districts"],
                    "first_seen": self.today.isoformat(), "uprs": {}, "events": [],
                }
                if set(row["council_districts"]) & followed:
                    self.event(rid, {
                        "id": f"uprs-{k}-listed-{self.today}", "date": self.today.isoformat(), "stage": "listed",
                        "text": f"Listed in UPRS: {row['phase']} phase, estimated {row['cost']}",
                        "source": project_url(k),
                    })
            old = record["uprs"]
            if changes := uprs_changes(old, row):
                self.event(rid, {
                    "id": f"uprs-{k}-{self.today}", "date": self.today.isoformat(), "stage": "uprs update",
                    "text": "; ".join(changes), "source": project_url(k),
                })
            new = {**old, **row, "url": project_url(k), "listed": True}
            if new != old:
                record["uprs"] = new
                record["title"] = row["title"]
                record["council_districts"] = row["council_districts"]
                self.changed.add(rid)
            stale = not old.get("page_read") or date.fromisoformat(old["page_read"]) < self.today - REREAD
            if stale or any(old.get(f) != row.get(f) for f in WATCHED_FIELDS if f in row):
                pages.append((old.get("page_read") or "", rid))
        # Projects no longer listed, in districts read this run: finished, or dropped.
        for rid, record in self.records.items():
            u = record.get("uprs") or {}
            if u.get("listed") and u["k"] not in rows and set(record["council_districts"]) <= read:
                record["uprs"] = {**u, "listed": False}
                self.event(rid, {
                    "id": f"uprs-{u['k']}-delisted-{self.today}", "date": self.today.isoformat(), "stage": "no longer listed",
                    "text": f"No longer listed among active projects in UPRS (last phase: {u.get('phase')}); finished or dropped",
                    "source": u["url"],
                })
                self.changed.add(rid)
        pages.sort()  # never read first, then the longest ago
        self.read_pages([rid for _, rid in pages[: self.max_pages]])

    def read_pages(self, rids: list[str]) -> None:
        def job(rid):
            url = self.records[rid]["uprs"]["url"]
            try:
                return rid, project_page(self.get(url))
            except Exception as e:
                self.failed.append(f"{url}: {e}" if isinstance(e, httpx.HTTPError) else f"{url}: {type(e).__name__}: {e}")
                return rid, None

        with ThreadPoolExecutor(4) as pool:
            for rid, page in pool.map(job, rids):
                if page is None:
                    continue
                self.count("UPRS project pages read")
                record = self.records[rid]
                old = record["uprs"]
                # The contractor is only on the page; the other watched fields come from the district report.
                if "contractor" in old and old["contractor"] != page["contractor"]:
                    self.event(rid, {
                        "id": f"uprs-{old['k']}-contractor-{self.today}", "date": self.today.isoformat(), "stage": "uprs update",
                        "text": f"Contractor: {old['contractor'] or 'none'} → {page['contractor'] or 'none'}",
                        "source": old["url"],
                    })
                fields = {k: v for k, v in page.items() if k != "title"}
                record["uprs"] = {**old, **fields, "page_read": self.today.isoformat()}
                if (w := page.get("work_order")) and w not in record["work_orders"]:
                    record["work_orders"].append(w)
                self.changed.add(rid)

    def link_items(self, items: list[dict], districts: list[int]) -> None:
        """Attach Board of Public Works items to projects by Work Order. An item whose Work
        Order isn't a tracked project starts a record if it's in a watched district."""
        for item in items:
            if not (found := bpw_event(item)):
                continue
            work_orders, event = found
            index = self.by_work_order()
            if not (rid := next((index[w] for w in work_orders if w in index), None)):
                cds = item_districts(item["text"])
                if not cds or not set(cds) & set(districts) or event["stage"] == "other":
                    continue
                rid = f"wo-{work_orders[0]}"
                self.records[rid] = {
                    "id": rid, "title": item_project_title(item["text"]), "work_orders": [],
                    "council_districts": cds, "first_seen": self.today.isoformat(), "events": [],
                }
                self.count("projects found in Board items")
            record = self.records[rid]
            if rid.startswith("wo-"):
                # A Board-only project takes the Work Orders of all its items, and its
                # name from the bid items, which name the project rather than the contractor.
                record["work_orders"] += [w for w in work_orders if w not in record["work_orders"]]
                if event["stage"] in ("advertised", "bids received"):
                    record["title"] = item_project_title(item["text"])
                self.changed.add(rid)
            self.event(rid, event)

    def merge(self) -> None:
        """Move a Board-only record's events into the UPRS project that turns out to have its Work Order."""
        for rid in [r for r in self.records if r.startswith("wo-")]:
            ours = set(self.records[rid]["work_orders"])
            uprs = next((r for r in self.records.values() if r["id"].startswith("uprs-") and ours & set(r["work_orders"])), None)
            if uprs:
                for e in self.records[rid]["events"]:
                    if not any(x["id"] == e["id"] for x in uprs["events"]):
                        uprs["events"].append(e)
                uprs["events"].sort(key=lambda e: (e["date"], e["id"]))
                self.changed.add(uprs["id"])
                del self.records[rid]
                record_path(rid, self.root).unlink(missing_ok=True)
                self.changed.discard(rid)

    def save(self) -> None:
        for rid in sorted(self.changed):
            path = record_path(rid, self.root)
            new = json.dumps(self.records[rid], indent=2, ensure_ascii=False) + "\n"
            if not path.exists() or path.read_text() != new:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(new)
                self.count("project records updated")


def bpw_items(root: Path = DATA) -> list[dict]:
    return [json.loads(p.read_text()) for p in sorted((root / "items" / "bpw").rglob("*.json"))]


def backfill_items(start: date, end: date, client: httpx.Client, failed: list) -> list[dict]:
    """Board of Public Works items from agendas between start and end, read for their
    contract events only (not stored as items: they'd all come up for a digest)."""
    items = []
    for meeting in primegov.list_meetings(start, end, client):
        if meeting["body"] != "bpw":
            continue
        try:
            resp = client.get(meeting["agenda_url"])
            resp.raise_for_status()
            items += primegov.meeting_items(meeting, resp.content)
        except Exception as e:
            failed.append(f"{meeting['agenda_url']}: {e}")
    return items


def watched_districts() -> list[int]:
    return list(load_interests()["council_districts"])


def update(client: httpx.Client, today: date | None = None, backfill_from: date | None = None, root: Path = DATA,
           districts: list[int] | None = None) -> Update:
    districts = districts or watched_districts()
    run = Update(client, today, root)
    run.read_districts(districts)
    run.merge()  # pages read may have given UPRS projects their Work Orders
    items = bpw_items(root)
    if backfill_from:
        earliest = min((date.fromisoformat(i["meeting_date"]) for i in items), default=run.today)
        backfilled = backfill_items(backfill_from, earliest - timedelta(days=1), client, run.failed)
        run.count("backfilled Board items", len(backfilled))
        items = backfilled + items
    run.link_items(sorted(items, key=lambda i: i["meeting_date"]), districts)
    run.merge()
    run.save()
    return run


# --- Reading the records ---

def news(record: dict, event: dict) -> bool:
    """Whether an event was recorded soon after it happened (not history from a backfill)."""
    return date.fromisoformat(event["seen"]) - date.fromisoformat(event["date"]) <= NEWS_WINDOW


def event_key(record: dict, event: dict) -> tuple[str, str]:
    """The event's row key in data/digested.csv: by event id alone, which stays the same
    when a Board-only record merges into its UPRS project."""
    return f"project:{event['id']}", "event"


def status(record: dict) -> str:
    """Where the project is: its UPRS phase, or the latest contract step from the Board."""
    steps = [e for e in record.get("events", []) if e["stage"] in STATUS_STAGES]
    latest = f"{steps[-1]['stage']} {steps[-1]['date']}" if steps else None
    u = record.get("uprs") or {}
    if u and not u.get("listed", True):
        return "no longer listed in UPRS" + (f"; {latest}" if latest else "")
    if u.get("phase"):
        return u["phase"] + (f"; {latest}" if latest else "")
    return latest or "unknown"


def check_record(path: Path) -> list[str]:
    try:
        record = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        return [f"invalid JSON: {e}"]
    problems = []
    if record.get("id") != path.stem:
        problems.append(f"id {record.get('id')!r} doesn't match the file name")
    for e in record.get("events", []):
        if not all(e.get(k) for k in ("id", "date", "stage", "text", "source", "seen")):
            problems.append(f"each event needs id, date, stage, text, source and seen: {e!r}")
    return problems
