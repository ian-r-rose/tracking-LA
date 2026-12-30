import json
from datetime import date
from pathlib import Path

import httpx

from tracking_la import projects

UPRS = Path(__file__).parent / "fixtures" / "uprs"
BPW = json.loads((Path(__file__).parent / "fixtures" / "projects" / "bpw-items.json").read_text())
ITEMS = {item["id"]: item for item in BPW}
DAY = date(2026, 12, 30)


def test_district_report_rows():
    rows = {r["k"]: r for r in projects.district_rows((UPRS / "district-4-report.html").read_text())}
    assert len(rows) == 65
    assert rows[8613] == {
        "k": 8613, "title": "Middle Zoo Adaptive Reuse", "project_number": "G1280",
        "program": "Municipal and Recreational Facilities", "phase": "Design", "cost": "$12,750,450.00",
        "funding": "Municipal Improvement Corp of Los Angeles", "council_districts": [4],
        "construction_start": "2027-11-06", "construction_end": "2028-09-23",
    }
    assert rows[6259]["council_districts"] == [4, 13]
    assert {r["phase"] for r in rows.values()} <= set(projects.PHASES)


def test_project_page():
    zoo = projects.project_page((UPRS / "project-8613.html").read_text())
    assert zoo["work_order"] == "E1909492" and zoo["contractor"] is None
    assert zoo["address"] == "5333 Zoo Dr, Los Angeles, CA 90027" and zoo["neighborhood_councils"] == ["Los Feliz NC"]
    assert "giraffe" in zoo["scope"]
    sewer = projects.project_page((UPRS / "project-6259.html").read_text())
    assert sewer["contractor"] == "Spiniello Companies" and sewer["address"] is None
    assert sewer["neighborhood_councils"] == ["Atwater Village NC", "Los Feliz NC"]


def test_board_items_stage_work_orders_and_amount():
    work_orders, e = projects.bpw_event(ITEMS["bpw-2026-11-04-2875-1"])
    assert work_orders == ["E1909523"] and e["stage"] == "advertised" and e["amount"] == "$3,156,769"
    assert "bids due Wednesday, December 9, 2026" in e["text"]
    assert projects.bpw_event(ITEMS["bpw-2026-12-09-2905-3"])[1]["stage"] == "bids received"
    work_orders, e = projects.bpw_event(ITEMS["bpw-2026-12-18-2928-8"])
    assert work_orders == ["E1909536"] and e["stage"] == "awarded" and e["amount"] == "$2,597,154.62"
    assert projects.item_project_title(ITEMS["bpw-2026-12-18-2928-8"]["text"]) == "Sidewalk Repair Program Package No. 85"
    assert projects.bpw_event(ITEMS["bpw-2026-12-04-2903-3"])[1]["stage"] == "terminated"
    # Contract numbers (C-139063) aren't Work Orders.
    assert projects.bpw_event(ITEMS["bpw-2026-09-14-2828-2"])[0] == ["S333HPLR", "SZC14544"]
    assert projects.bpw_event(ITEMS["bpw-2026-10-21-2850-3"]) is None  # Walk of Fame names: no Work Order
    assert projects.item_districts(ITEMS["bpw-2026-11-04-2875-1"]["text"]) == [1, 5, 8, 11, 12, 13, 14]


def uprs_client(report: str, pages: dict[int, str] | None = None, calls: list | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(request.url))
        if "CouncilDistrictReport" in str(request.url):
            return httpx.Response(200, text=report)
        k = int(request.url.params["k"])
        pages_ = {8613: (UPRS / "project-8613.html").read_text(), 6259: (UPRS / "project-6259.html").read_text(), **(pages or {})}
        # Other projects: a page with no Work Order or contractor.
        return httpx.Response(200, text=pages_.get(k, "<h1>Project</h1><table></table>"))
    return httpx.Client(transport=httpx.MockTransport(handler))


def run(tmp_path, report, day=DAY, items=(), districts=(4,), **kwargs):
    for item in items:
        path = tmp_path / "items" / "bpw" / "2026" / f"{item['id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(item))
    with uprs_client(report, **kwargs) as client:
        return projects.update(client, day, root=tmp_path, districts=list(districts))


def test_first_read_is_a_baseline_then_changes_are_events(tmp_path):
    report = (UPRS / "district-4-report.html").read_text()
    first = run(tmp_path, report)
    assert first.counts["UPRS projects listed"] == 65 and not first.failed
    zoo = json.loads((tmp_path / "projects" / "uprs-8613.json").read_text())
    assert zoo["events"] == [] and zoo["uprs"]["phase"] == "Design" and zoo["work_orders"] == ["E1909492"]
    assert zoo["uprs"]["page_read"] == "2026-12-30"

    # A week later the Zoo project goes to Bid & Award, and the library turf project is gone.
    zoo_row = report.find("k=8613")
    changed = report[:zoo_row] + report[zoo_row:].replace("<br>Design\n", "<br>Bid &amp; Award\n", 1)
    start = changed.find('<tr>', changed.find("k=6465") - 300)
    changed = changed[:start] + changed[changed.find("</tr>", start) + 5:]
    calls = []
    later = run(tmp_path, changed, date(2027, 1, 6), calls=calls)
    zoo = json.loads((tmp_path / "projects" / "uprs-8613.json").read_text())
    assert [e["text"] for e in zoo["events"]] == ["Phase: Design → Bid & Award"]
    assert zoo["events"][0]["id"] == "uprs-8613-2027-01-06"
    gone = json.loads((tmp_path / "projects" / "uprs-6465.json").read_text())
    assert gone["uprs"]["listed"] is False and gone["events"][0]["stage"] == "no longer listed"
    # Only the changed project's page is read again.
    assert [c for c in calls if "ProjectInfoReport" in c] == [projects.project_url(8613)]
    assert later.counts["events recorded"] == 2


def test_board_items_join_uprs_projects_or_start_their_own(tmp_path):
    zoo_award = {
        "id": "bpw-2027-03-01-3000-4", "body": "bpw", "meeting_date": "2027-03-01", "item_number": "4",
        "title": "BPW-2027-0100", "urls": ["https://example.org/agenda"],
        "text": "[JOINT REPORT(S)]\nBPW-2027-0100\nBOE + BCA\nCD 4\nCONTRACT AWARD – ACME BUILDERS\nRecommending the Board:\n"
                "AWARD Acme a contract for the Middle Zoo Adaptive Reuse Project for $11,900,000; and\n(W.O.: E1909492)",
    }
    package88 = [ITEMS["bpw-2026-11-04-2875-1"], ITEMS["bpw-2026-12-09-2905-3"]]
    elsewhere = ITEMS["bpw-2026-12-18-2928-5"]  # CD 2, 5, 9, 11: not watched
    run(tmp_path, (UPRS / "district-4-report.html").read_text(), items=[zoo_award, *package88, elsewhere],
        districts=(4, 13))  # the fixture's CD 4 report stands in for CD 13's too
    zoo = json.loads((tmp_path / "projects" / "uprs-8613.json").read_text())
    assert [(e["stage"], e.get("amount")) for e in zoo["events"]] == [("awarded", "$11,900,000")]
    sidewalks = json.loads((tmp_path / "projects" / "wo-E1909523.json").read_text())
    assert sidewalks["title"] == "Sidewalk Repair Program - Package No. 88 (LA 28)"
    assert [e["stage"] for e in sidewalks["events"]] == ["advertised", "bids received"]
    assert projects.status(sidewalks) == "bids received 2026-12-09"
    assert not (tmp_path / "projects" / "wo-E1909515.json").exists()


def test_backfilled_history_is_not_news():
    record = {"id": "wo-X"}
    assert projects.news(record, {"date": "2026-12-18", "seen": "2026-12-30"})
    assert not projects.news(record, {"date": "2026-03-04", "seen": "2026-12-30"})


def test_a_failed_district_doesnt_delist_its_projects(tmp_path):
    run(tmp_path, (UPRS / "district-4-report.html").read_text())

    def handler(request):
        return httpx.Response(503)
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = projects.update(client, date(2027, 1, 6), root=tmp_path, districts=[4])
    assert result.failed and json.loads((tmp_path / "projects" / "uprs-8613.json").read_text())["uprs"]["listed"]


def test_a_long_all_caps_heading_parses_quickly():
    # Its heading once made a regex backtrack for minutes.
    work_orders, e = projects.bpw_event(ITEMS["bpw-2026-10-21-2850-2"])
    assert e["stage"] == "change order" and e["text"].startswith("CONSTRUCTION BUDGET AND REVISED CONSTRUCTION ORDERS")


def test_a_work_order_without_its_letter_and_a_plural_bid_heading():
    award = "CD 1, 4\nCONTRACT AWARD – SIDEWALK REPAIR PROGRAM - PACKAGE NO. 81: ACCESS REQUEST SITES\nRecommending the Board:\n" \
            "DECLARE Axiom, first low bidder, and AWARD Axiom a contract for the Sidewalk Repair Program - Package No. 81: " \
            "Access Request Sites Project for $2,103,577.50; and\n(W.O.: 1909519)"
    assert projects.item_work_orders(award) == ["E1909519"]
    assert projects.item_project_title(award) == "Sidewalk Repair Program - Package No. 81: Access Request Sites"
    bids = "[BID(S)]\nBids will be received at 10:00 a.m. for the following Public Works projects:\n" \
           "Sidewalk Repair Program – Package No. 81: Access Request Sites\nW.O.: E1909519"
    assert projects.item_project_title(bids) == "Sidewalk Repair Program – Package No. 81: Access Request Sites"
