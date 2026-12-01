import json
from datetime import date
from pathlib import Path

import httpx

from tracking_la.sources import library

FIXTURES = Path(__file__).parent / "fixtures" / "library"


def test_index_skips_cancelled_meetings():
    meetings = dict(library.parse_index((FIXTURES / "meetings.html").read_text()))
    assert date(2026, 9, 10) in meetings
    assert date(2026, 9, 24) not in meetings  # cancellation notice
    assert meetings[date(2026, 9, 10)].endswith("/blc-meeting-2026-09-10")


def test_meeting_page_links_agenda_and_exhibits():
    agenda, exhibits = library.parse_meeting_page((FIXTURES / "meeting-2026-09-10.html").read_text(), library.INDEX)
    assert agenda.endswith("/2026-09/agenda.pdf")
    assert set(exhibits) == {"A", "B"}


def test_exhibits_are_the_items():
    exhibits = library.split_exhibits((FIXTURES / "agenda-2026-09-10.txt").read_text())
    assert [letter for letter, _ in exhibits] == ["A", "B"]
    assert exhibits[1][1].startswith("Recommendation to award contract to Sutherland Consulting Group")
    assert "Presentation" not in exhibits[1][1]



def test_refused_site_falls_back_to_ens_agendas(capsys, monkeypatch, tmp_path):
    folder = tmp_path / "items" / "library" / "2026"
    folder.mkdir(parents=True)
    (folder / "library-2026-10-22-A.json").write_text(json.dumps({"urls": [library.INDEX + "/blc-meeting-2026-10-22"]}))
    (folder / "library-2026-11-12-A.json").write_text(json.dumps({"urls": ["https://ens.lacity.org/lapl/agendas/a_11122026.pdf"]}))
    from_site = library.from_site
    monkeypatch.setattr(library, "from_site", lambda day: from_site(day, tmp_path))

    def respond(request):
        if request.url.host == "www.lapl.org":
            return httpx.Response(403, headers={"server": "cloudflare"})
        return httpx.Response(200, text='<a href="agendas/laplagendas1_10222026.pdf">Regular Meeting Agenda</a>'
                                        '<a href="agendas/laplagendas2_11122026.pdf">Regular Meeting Agenda</a>')

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        meetings = library.list_meetings(date(2026, 10, 1), date(2026, 12, 31), client)
    url = "https://ens.lacity.org/lapl/agendas/laplagendas2_11122026.pdf"
    # Oct 22 came from lapl.org and keeps its exhibit links; Nov 12 came from ENS, so it can be redone.
    assert meetings == [{"body": "library", "date": date(2026, 11, 12), "agenda_url": url, "page_url": url, "exhibits": {}}]
    assert "fallback: library refused" in capsys.readouterr().out


def test_fallback_items_link_the_agenda(monkeypatch):
    text = (FIXTURES / "agenda-2026-09-10.txt").read_text()
    url = "https://ens.lacity.org/lapl/agendas/x_09102026.pdf"
    meeting = {"body": "library", "date": date(2026, 9, 10), "agenda_url": url, "page_url": url, "exhibits": {}}
    monkeypatch.setattr(library, "pdf_text", lambda content: content.decode())
    items = library.meeting_items(meeting, text.encode())
    assert [i["id"] for i in items] == ["library-2026-09-10-A", "library-2026-09-10-B"]
    assert items[0]["urls"] == [url]
