from datetime import date

from tracking_la import health

DAY1, DAY2 = date(2026, 11, 24), date(2026, 11, 25)


def test_failures_are_keyed_by_source_or_host():
    assert health.key("library: Client error '403 Forbidden'") == "library"
    assert health.key("https://ens.lacity.org/lapd/a.pdf: timed out") == "ens.lacity.org"
    assert health.key("lms.lacity.gov: its firewall challenged the fetch") == "lms.lacity.gov"


def test_only_a_new_failure_fails(tmp_path):
    path = tmp_path / "health.json"
    lines, new = health.update("fetch", ["library: 403"], DAY1, path)
    assert new and lines == ["library: 403"]
    lines, new = health.update("fetch", ["library: 403 again", "https://ens.lacity.org/x.pdf: 500"], DAY2, path)
    assert new  # ens.lacity.org is new
    assert lines == ["library: 403 again (failing since 2026-11-24)", "https://ens.lacity.org/x.pdf: 500"]
    lines, new = health.update("fetch", ["library: 403", "https://ens.lacity.org/y.pdf: 500"], DAY2, path)
    assert not new


def test_a_command_records_only_its_own(tmp_path):
    path = tmp_path / "health.json"
    health.update("fetch", ["library: 403"], DAY1, path)
    health.update("outcomes", [], DAY1, path)
    assert set(health.load(path)) == {"fetch"}
    health.update("fetch", [], DAY2, path)
    assert health.load(path) == {}
    assert health.report(path) == ""


def test_the_file_changes_only_when_a_failure_starts_or_clears(tmp_path):
    path = tmp_path / "health.json"
    health.update("fetch", ["library: 403"], DAY1, path)
    mtime = path.stat().st_mtime_ns
    health.update("fetch", ["library: a different 403 message"], DAY2, path)
    assert path.stat().st_mtime_ns == mtime


def test_report(tmp_path):
    path = tmp_path / "health.json"
    health.update("council-files", ["lms.lacity.gov: its firewall challenged the fetch"], DAY1, path)
    report = health.report(path)
    assert "| `council-files` | lms.lacity.gov | 2026-11-24 | its firewall challenged the fetch |" in report


def test_empty_agendas_are_listed_until_they_yield_items_or_age_out(tmp_path):
    path = tmp_path / "health.json"
    a, b = "https://ens.lacity.org/animal/a.pdf", "https://ens.lacity.org/ladot/b.pdf"
    health.note_empty([a, b], [], DAY1, path)
    health.update("fetch", [], DAY1, path)  # a command's own record leaves them alone
    assert "- https://ens.lacity.org/animal/a.pdf (since 2026-11-24)" in health.report(path)
    health.note_empty([], [a], DAY2, path)  # fixed: a now yields items
    assert list(health.load(path)[health.EMPTY]) == [b]
    health.note_empty([], [], DAY1 + health.EMPTY_DAYS + health.EMPTY_DAYS, path)
    assert health.load(path) == {} and health.report(path) == ""
