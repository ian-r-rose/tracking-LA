import json
from datetime import date
from pathlib import Path

import httpx

from tracking_la.sources import zoo

FIXTURES = Path(__file__).parent / "fixtures" / "zoo"
AGENDA_URL = "https://ens.lacity.org/zoo/zooagendas/zoozooagendas1504200801_10202026.pdf"
REPORT_URL = "https://lazoo.org/wp-content/uploads/2026/10/4-Zoo-Commission-Animal-Transaction-Report-10.20.2026-1.pdf"
OCTOBER = {"body": "zoo", "date": date(2026, 10, 20), "agenda_url": AGENDA_URL}


def test_agenda_items_skip_the_sidebar_and_standing_items():
    items = zoo.agenda_items(OCTOBER, (FIXTURES / "agenda-2026-10-20.txt").read_text())
    assert [i["title"] for i in items] == [
        "2027 Zoo Commission Proposed Meeting Dates",
        "Presentation - L.A. Zoo Marketing Plan - Fy 2026/27",
        "General Manager Reports",
        "Old Business",
    ]
    reports = items[2]
    assert reports["id"] == "zoo-2026-10-20-general-manager-reports"
    assert reports["text"].splitlines() == [zoo.CONTEXT, "GENERAL MANAGER REPORTS", "  a. Animal Updates", "", "  b. Zoo Director Updates"]
    assert reports["urls"] == [AGENDA_URL]


def test_agenda_items_with_a_sidebar_line_beside_an_item():
    august = OCTOBER | {"date": date(2026, 8, 18)}
    items = zoo.agenda_items(august, (FIXTURES / "agenda-2026-08-18.txt").read_text())
    assert [i["item_number"] for i in items] == [
        "election-of-officers",
        "presentation-duttenhaver-conservation-field-study-",  # cut at 50 characters
        "presentation-conservation-summer-internship-progra",
        "general-manager-reports",
        "old-business",
    ]
    assert "Chief Executive" not in items[3]["text"]


def test_animal_updates_url_is_the_newest_upload_around_the_meeting():
    media = json.loads((FIXTURES / "media-2026-10-20.json").read_text())  # the report, then its revision
    assert zoo.animal_updates_url(media, date(2026, 10, 20)) == REPORT_URL
    assert zoo.animal_updates_url(media, date(2026, 9, 15)) is None
    assert zoo.animal_updates_url(media, date(2026, 11, 17)) is None
    other = [{"date": "2026-10-14T09:00:00", "source_url": "https://lazoo.org/wp-content/uploads/2026/10/4-Zoo-Commission-Data-10.20.2026.pdf"}]
    assert zoo.animal_updates_url(other, date(2026, 10, 20)) is None


def mock_fetch(monkeypatch, respond):
    monkeypatch.setattr(zoo, "http_client", lambda **kw: httpx.Client(transport=httpx.MockTransport(respond)))
    texts = {b"agenda": (FIXTURES / "agenda-2026-10-20.txt").read_text(), b"report": (FIXTURES / "animal-updates-2026-10-20.txt").read_text()}
    monkeypatch.setattr(zoo, "pdf_text", lambda data: texts[data])


def test_animal_updates_report_becomes_its_own_item(monkeypatch):
    def respond(request):
        if request.url.path == "/wp-json/wp/v2/media":
            return httpx.Response(200, content=(FIXTURES / "media-2026-10-20.json").read_bytes())
        assert str(request.url) == REPORT_URL
        return httpx.Response(200, content=b"report")

    mock_fetch(monkeypatch, respond)
    item = zoo.meeting_items(OCTOBER, b"agenda")[-1]
    assert item["id"] == "zoo-2026-10-20-animal-updates"
    assert item["urls"] == [AGENDA_URL, REPORT_URL]
    assert "Chacoan peccary" in item["text"] and item["text"].startswith(zoo.CONTEXT)


def test_refused_report_leaves_the_agenda_items(monkeypatch, capsys):
    mock_fetch(monkeypatch, lambda request: httpx.Response(403))
    items = zoo.meeting_items(OCTOBER, b"agenda")
    assert len(items) == 4 and items[-1]["item_number"] == "old-business"
    assert "pending: zoo Animal Updates for 2026-10-20" in capsys.readouterr().out


def test_report_not_up_yet_is_pending(monkeypatch, capsys):
    mock_fetch(monkeypatch, lambda request: httpx.Response(200, json=[]))
    assert len(zoo.meeting_items(OCTOBER, b"agenda")) == 4
    assert "pending: zoo Animal Updates for 2026-10-20 isn't on lazoo.org yet" in capsys.readouterr().out


def test_meetings_are_fetched_again_until_their_report_comes_through(tmp_path):
    def respond(request):
        if request.url.host == "lazoo.org":
            return httpx.Response(200, json=[])
        return httpx.Response(200, text='<a href="zooagendas/zoozooagendas1504200017_09152026.pdf">Zoo Commission Agenda - September 2026</a>'
                                        '<a href="zooagendas/zoozooagendas1504200801_10202026.pdf">Zoo Commission Agenda - October 2026</a>')

    folder = tmp_path / "items" / "zoo" / "2026"
    folder.mkdir(parents=True)
    (folder / "zoo-2026-09-15-animal-updates.json").write_text("{}")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        meetings = zoo.list_meetings(date(2026, 9, 1), date(2026, 10, 31), client, tmp_path)
    assert [(m["date"], m["agenda_url"], m.get("refetch")) for m in meetings] == [
        (date(2026, 9, 15), "https://ens.lacity.org/zoo/zooagendas/zoozooagendas1504200017_09152026.pdf", None),
        (date(2026, 10, 20), AGENDA_URL, True),
    ]


UPLOADS = "https://lazoo.org/wp-content/uploads/2026/"
MEDIA_FILES = [
    # September's report is misdated (the meeting was the 15th, listed on ENS).
    {"date": "2026-09-09T10:00:00", "source_url": UPLOADS + "09/3-Zoo-Commission-Animal-Transaction-Report-9.18.2026.pdf"},
    {"date": "2026-11-12T10:00:00", "source_url": UPLOADS + "11/3-Zoo-Commission-Animal-Report-11.17.2026.pdf"},
    {"date": "2026-11-13T10:00:00", "source_url": UPLOADS + "11/4-Zoo-Commission-Zoo-Data-11.17.2026.pdf"},
    {"date": "2026-12-08T10:00:00", "source_url": UPLOADS + "12/2-Zoo-Commission-MINUTES-11.17.2026.pdf"},
    {"date": "2026-12-08T10:00:00", "source_url": UPLOADS + "12/3-Zoo-Commission-Animal-Transaction-Report-12.15.2026.pdf"},
    {"date": "2026-12-10T10:00:00", "source_url": UPLOADS + "12/3-Zoo-Commission-Animal-Transaction-Report-12.15.2026-1.pdf"},
    {"date": "2027-01-12T10:00:00", "source_url": UPLOADS + "01/1-Zoo-Commission-Agenda-1.19.2027.pdf"},
]


def test_meetings_only_on_lazoo_org_are_found_in_its_uploads(tmp_path):
    def respond(request):
        if request.url.host == "lazoo.org":
            return httpx.Response(200, json=MEDIA_FILES)
        return httpx.Response(200, text='<a href="zooagendas/zoozooagendas1504200017_09152026.pdf">Zoo Commission Agenda - September 2026</a>')

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        meetings = zoo.list_meetings(date(2026, 9, 1), date(2027, 2, 28), client, tmp_path)
    assert [(m["date"], m["agenda_url"].rsplit("/", 1)[-1], (m.get("report_url") or "").rsplit("/", 1)[-1]) for m in meetings] == [
        (date(2026, 9, 15), "zoozooagendas1504200017_09152026.pdf", ""),  # from ENS; 9.18 is the same meeting
        (date(2026, 11, 17), "3-Zoo-Commission-Animal-Report-11.17.2026.pdf", "3-Zoo-Commission-Animal-Report-11.17.2026.pdf"),
        (date(2026, 12, 15), "3-Zoo-Commission-Animal-Transaction-Report-12.15.2026-1.pdf", "3-Zoo-Commission-Animal-Transaction-Report-12.15.2026-1.pdf"),
        (date(2027, 1, 19), "1-Zoo-Commission-Agenda-1.19.2027.pdf", ""),
    ]
    assert all(m.get("refetch") for m in meetings)  # none has its report recorded yet


def test_a_meeting_with_only_a_report_gets_the_report_as_its_item(monkeypatch, capsys):
    url = UPLOADS + "11/3-Zoo-Commission-Animal-Report-11.17.2026.pdf"
    meeting = {"body": "zoo", "date": date(2026, 11, 17), "agenda_url": url, "report_url": url, "from_media": True}
    monkeypatch.setattr(zoo, "pdf_text", lambda content: content.decode())
    items = zoo.meeting_items(meeting, b"ARRIVALS  Two Masai giraffes")
    assert [(i["id"], i["urls"]) for i in items] == [("zoo-2026-11-17-animal-updates", [url])]
    assert "Masai giraffes" in items[0]["text"]
    assert "fallback: zoo 2026-11-17: no agenda PDF" in capsys.readouterr().out


def test_a_refused_media_listing_still_lists_ens_agendas(tmp_path, capsys):
    def respond(request):
        if request.url.host == "lazoo.org":
            return httpx.Response(403)
        return httpx.Response(200, text='<a href="zooagendas/zoozooagendas1504200801_10202026.pdf">Zoo Commission Agenda - October 2026</a>')

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        meetings = zoo.list_meetings(date(2026, 9, 1), date(2026, 10, 31), client, tmp_path)
    assert [m["date"] for m in meetings] == [date(2026, 10, 20)]
    assert "pending: zoo: lazoo.org's media listing refused" in capsys.readouterr().out
