"""Offline tests for the Fortnite Radar collector (no network)."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from gametagger import fortnite_radar as fr

NOW = datetime(2026, 11, 12, 21, 0, tzinfo=UTC)


def _stamp(day: int) -> str:
    return f"2026-11-{day:02d}T00:00:00.000Z"


def _metrics(days: dict[int, float | None], *, d7: float | None = 0.4) -> dict:
    payload = {
        name: [{"value": value, "timestamp": _stamp(day)} for day, value in days.items()]
        for name in fr.VALUE_METRICS
    }
    payload["retention"] = [
        {
            "d1": None if value is None else 0.5,
            "d7": None if value is None else d7,
            "timestamp": _stamp(day),
        }
        for day, value in days.items()
    ]
    return payload


class FakeFortnite:
    """Answers the URLs the collector asks for; records what was asked."""

    def __init__(self, ranks: dict[str, list[str]], *, refuse_window: bool = False):
        self.ranks = ranks
        self.refuse_window = refuse_window
        self.tags: dict[str, list[str]] = {}
        self.metrics: dict[str, dict] = {}
        self.broken: set[str] = set()
        self.calls: list[str] = []

    def __call__(self, url: str):
        self.calls.append(url)
        path = url.removeprefix(fr.API)
        if path == "/genres":
            return {"data": [{"slug": slug, "displayName": slug.title()} for slug in self.ranks]}
        if path.endswith("/rankings"):
            slug = path.split("/")[2]
            codes = self.ranks[slug]
            return {
                "meta": {"total": 6695, "snapshot": "2026-11-12T17:00:00.000Z"},
                # Deliberately out of order: the collector must sort by rank.
                "data": [
                    {"islandCode": code, "rank": rank}
                    for rank, code in reversed(list(enumerate(codes, start=1)))
                ],
            }
        code = path.split("/")[2].split("?")[0]
        if code in self.broken:
            raise HTTPError(url, 404, "not found", None, None)
        if "/metrics/day" in path:
            if "?" in path and self.refuse_window:
                raise HTTPError(url, 400, "bad request", None, None)
            return self.metrics.get(code, _metrics({10: None, 11: 100.0, 12: 40.0}))
        return {
            "code": code,
            "creatorCode": "maker",
            "title": f"Island {code}",
            "createdIn": "UEFN",
            "tags": self.tags.get(code, ["tycoon"]),
        }


def _load(path):
    return json.loads(path.read_text())


def test_collects_ranks_details_and_numbers(tmp_path):
    api = FakeFortnite({"horror": ["A", "B", "C"], "shooter": ["D"]})
    report = fr.collect(api, tmp_path, now=NOW, top=2)

    assert report["ok"] and report["genres"] == 2
    assert report["islands_ranked"] == 4 and report["islands_collected"] == 3  # C is below top 2
    assert report["metrics_request"] == "seven-day window"

    ranks = _load(tmp_path / "rankings" / "2026-11-12.json")
    assert ranks["genres"]["horror"]["codes"] == ["A", "B", "C"]
    assert ranks["genres"]["horror"]["total"] == 6695

    islands = _load(tmp_path / "islands.json")
    assert islands["A"]["title"] == "Island A" and islands["A"]["tags"] == ["tycoon"]
    assert islands["A"]["best_rank"] == 1 and islands["A"]["genres"] == ["horror"]
    assert "title" not in islands["C"] and islands["C"]["best_rank"] == 3

    assert not (tmp_path / "metrics" / "C.json").exists()
    summary = _load(tmp_path / "summary.json")
    row = summary["genres"]["horror"]["top"][0]
    assert row["code"] == "A" and row["creator_tags"] == ["tycoon"]
    # The 12th is today and still filling, so the 11th is the latest finished day.
    assert row["latest_complete_day"] == _stamp(11) and row["latest"]["plays"] == 100.0
    assert (
        row["latest"]["d1"] == 0.5 and row["days_of_history"] == 2
    )  # the empty day is not counted
    assert (
        _load(tmp_path / "metrics" / "A.json")["days"][_stamp(12)]["plays"] == 40.0
    )  # still stored


def test_history_accumulates_and_empty_values_never_erase_reported_ones(tmp_path):
    api = FakeFortnite({"horror": ["A"]})
    api.metrics["A"] = _metrics({11: 80.0, 12: 100.0})
    fr.collect(api, tmp_path, now=NOW, top=1)

    # Next day: the window has moved on, the 12th is revised, and the 11th comes back empty.
    api.metrics["A"] = _metrics({11: None, 12: 110.0, 13: 120.0})
    fr.collect(api, tmp_path, now=NOW + timedelta(days=1), top=1)

    days = _load(tmp_path / "metrics" / "A.json")["days"]
    assert list(days) == [_stamp(11), _stamp(12), _stamp(13)]
    assert days[_stamp(11)]["plays"] == 80.0  # kept
    assert days[_stamp(12)]["plays"] == 110.0  # revised
    assert days[_stamp(13)]["plays"] == 120.0  # new
    assert _load(tmp_path / "summary.json")["longest_history_days"] == 3
    assert (tmp_path / "rankings" / "2026-11-13.json").exists()


def test_not_reported_stays_null_not_zero(tmp_path):
    api = FakeFortnite({"horror": ["A"]})
    api.metrics["A"] = _metrics({12: 100.0}, d7=None)
    fr.collect(api, tmp_path, now=NOW, top=1)
    bucket = _load(tmp_path / "metrics" / "A.json")["days"][_stamp(12)]
    assert bucket["d7"] is None and bucket["d1"] == 0.5


def test_falls_back_when_the_date_window_is_refused(tmp_path):
    api = FakeFortnite({"horror": ["A", "B"]}, refuse_window=True)
    report = fr.collect(api, tmp_path, now=NOW, top=2)
    assert report["ok"] and report["islands_collected"] == 2
    assert report["metrics_request"] == "default"
    windowed = [url for url in api.calls if "/metrics/day?" in url]
    assert len(windowed) == 1  # asked once, then stopped asking that way
    assert "from=2026-11-05" in windowed[0]


def test_one_bad_island_does_not_stop_the_run_or_change_the_request_form(tmp_path):
    api = FakeFortnite({"horror": ["A", "B", "C"]})
    api.broken.add("A")  # the very first island fails outright
    report = fr.collect(api, tmp_path, now=NOW, top=3)
    assert report["ok"] and report["islands_failed"] == 1 and report["islands_collected"] == 2
    assert report["metrics_request"] == "seven-day window"
    assert any("island A failed: HTTP 404" in note for note in report["notes"])


def test_stops_asking_after_a_long_run_of_failures(tmp_path):
    codes = [f"X{i:02d}" for i in range(40)]
    api = FakeFortnite({"horror": codes})
    api.broken.update(codes)
    report = fr.collect(api, tmp_path, now=NOW, top=40)
    assert not report["ok"] and report["islands_failed"] == fr.FAILURE_LIMIT
    assert _load(tmp_path / "last_run.json")["ok"] is False


def test_tag_changes_are_recorded_and_dropped_islands_stay_tracked(tmp_path):
    api = FakeFortnite({"horror": ["A", "B"]})
    fr.collect(api, tmp_path, now=NOW, top=2)

    api.ranks["horror"] = ["B", "Z"]  # A falls out of the ranking entirely
    api.tags["A"] = ["horror", "co-op"]
    later = NOW + timedelta(days=3)
    report = fr.collect(api, tmp_path, now=later, top=2)
    assert report["islands_tracked"] == 3  # B, Z and the recently ranked A

    islands = _load(tmp_path / "islands.json")
    assert islands["A"]["tag_changes"] == [
        {"date": "2026-11-15", "from": ["tycoon"], "to": ["horror", "co-op"]}
    ]
    assert islands["A"]["last_ranked"] == "2026-11-12" and islands["B"]["best_rank"] == 1

    # After the keep-tracking period, A is no longer collected.
    much_later = NOW + timedelta(days=fr.KEEP_TRACKING_DAYS + 1)
    assert fr.collect(api, tmp_path, now=much_later, top=2)["islands_tracked"] == 2


def test_islands_over_the_limit_are_reported_not_silently_skipped(tmp_path, monkeypatch):
    api = FakeFortnite({"horror": ["A", "B", "C"]})
    within = fr.collect(api, tmp_path, now=NOW, top=3)
    assert within["islands_tracked"] == 3 and within["islands_dropped"] == 0
    assert not within["notes"]

    monkeypatch.setattr(fr, "MAX_TRACKED", 2)
    over = fr.collect(api, tmp_path, now=NOW, top=3)
    assert over["islands_tracked"] == 2 and over["islands_dropped"] == 1
    assert over["notes"] == ["1 qualifying island(s) skipped: the limit is 2"]
    assert _load(tmp_path / "last_run.json")["islands_dropped"] == 1


def _ranks_file(tmp_path, day: str) -> dict:
    return _load(tmp_path / "rankings" / f"{day}.json")


def test_a_run_after_midnight_belongs_to_the_evening_before_and_replaces_nothing(tmp_path):
    api = FakeFortnite({"horror": ["A", "B"]})
    fr.collect(api, tmp_path, now=datetime(2026, 11, 12, 16, 0, tzinfo=UTC), top=2)
    api.ranks["horror"] = ["B", "A"]
    late = datetime(2026, 11, 13, 1, 21, tzinfo=UTC)  # the 21:17 run, started late by GitHub
    report = fr.collect(api, tmp_path, now=late, top=2)

    assert report["day"] == "2026-11-12" and report["slot"] == "evening"
    assert not (tmp_path / "rankings" / "2026-11-13.json").exists()
    saved = _ranks_file(tmp_path, "2026-11-12")
    assert saved["genres"]["horror"]["codes"] == ["A", "B"]  # the day still reads as it did
    assert saved["slot"] == "morning" and saved["day"] == "2026-11-12"
    assert [run["genres"]["horror"]["codes"] for run in fr.runs_in(saved)] == [
        ["A", "B"],
        ["B", "A"],
    ]
    # The daily numbers go by the real clock: the 12th is a finished day at 01:21 on the 13th.
    row = _load(tmp_path / "summary.json")["genres"]["horror"]["top"][0]
    assert row["latest_complete_day"] == _stamp(12)

    # The next morning gets its own file.
    fr.collect(api, tmp_path, now=datetime(2026, 11, 13, 16, 0, tzinfo=UTC), top=2)
    assert _ranks_file(tmp_path, "2026-11-13")["other_runs"] == []


def test_files_saved_the_old_way_still_read_and_lose_nothing(tmp_path):
    # The old collector filed the evening of the 12th under the 13th.
    old = {
        "collected_at": "2026-11-13T01:21:00+00:00",
        "genres": {"horror": {"codes": ["OLD"], "displayName": "Horror", "total": 5}},
    }
    (tmp_path / "rankings").mkdir()
    (tmp_path / "rankings" / "2026-11-13.json").write_text(json.dumps(old))
    assert fr.runs_in(old) == [old] and fr.runs_in(None) == []

    morning = datetime(2026, 11, 13, 16, 0, tzinfo=UTC)
    fr.collect(FakeFortnite({"horror": ["A"]}), tmp_path, now=morning, top=1)
    saved = _ranks_file(tmp_path, "2026-11-13")
    assert saved["genres"]["horror"]["codes"] == ["A"]  # the run that belongs to this day leads
    assert [run["genres"]["horror"]["codes"] for run in saved["other_runs"]] == [["OLD"]]


def test_time_since_the_previous_run_is_recorded_and_gaps_are_noted(tmp_path):
    api = FakeFortnite({"horror": ["A"]})
    # A data folder from before the log existed only has last_run.json.
    (tmp_path / "last_run.json").write_text(
        json.dumps({"collected_at": (NOW - timedelta(hours=12)).isoformat(), "ok": True})
    )
    first = fr.collect(api, tmp_path, now=NOW, top=1)
    assert first["hours_since_previous_run"] == 12.0 and not first["notes"]

    second = fr.collect(api, tmp_path, now=NOW + timedelta(hours=30), top=1)
    assert second["hours_since_last_good_run"] == 30.0
    assert "gap: 30.0 hours" in second["notes"][0] and "complete" in second["notes"][0]

    third = fr.collect(api, tmp_path, now=NOW + timedelta(days=9), top=1)
    assert "lost for good" in third["notes"][0]
    log = _load(tmp_path / "runs.json")
    assert [entry.get("hours_since_previous_run") for entry in log] == [None, 12.0, 30.0, 186.0]


def test_a_failed_run_is_logged_and_does_not_hide_the_gap(tmp_path, monkeypatch):
    api = FakeFortnite({"horror": ["A"]})
    fr.collect(api, tmp_path, now=datetime.now(UTC) - timedelta(hours=26), top=1)

    def broken(url: str):
        raise HTTPError(url, 503, "down", None, None)

    monkeypatch.setattr(fr, "http_json", broken)
    with pytest.raises(HTTPError):
        fr.main(["run", "--out", str(tmp_path), "--delay", "0"])
    last = _load(tmp_path / "last_run.json")
    assert last["ok"] is False and "503" in last["error"]
    log = _load(tmp_path / "runs.json")
    assert [entry["ok"] for entry in log] == [True, False]

    again = fr.collect(api, tmp_path, now=datetime.now(UTC), top=1)
    assert again["hours_since_previous_run"] < 1 and again["hours_since_last_good_run"] == 26.0


def test_an_island_epic_no_longer_serves_is_dated_and_cleared_when_it_returns(tmp_path):
    api = FakeFortnite({"horror": ["A", "B"]})
    api.broken.add("A")
    fr.collect(api, tmp_path, now=NOW, top=2)
    fr.collect(api, tmp_path, now=NOW + timedelta(days=1), top=2)
    islands = _load(tmp_path / "islands.json")
    assert islands["A"]["not_found_since"] == "2026-11-12" and "not_found_since" not in islands["B"]
    api.broken.clear()
    fr.collect(api, tmp_path, now=NOW + timedelta(days=2), top=2)
    assert "not_found_since" not in _load(tmp_path / "islands.json")["A"]


def test_restore_brings_back_runs_that_were_written_over(tmp_path):
    history, out = tmp_path / "history", tmp_path / "out"
    (history / "rankings").mkdir(parents=True)
    path = history / "rankings" / "2026-11-13.json"

    def git(*args: str) -> None:
        who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
        subprocess.run(["git", "-C", str(history), *who, *args], check=True, capture_output=True)

    git("init", "-q")
    for hour, code in ((1, "LATE"), (16, "DAY")):  # the second run wrote over the first
        run = {
            "collected_at": f"2026-11-13T{hour:02d}:00:00+00:00",
            "genres": {"horror": {"codes": [code], "displayName": "Horror", "total": 1}},
        }
        path.write_text(json.dumps(run))
        git("add", "-A")
        git("commit", "-q", "-m", code)
    (out / "rankings").mkdir(parents=True)
    (out / "rankings" / "2026-11-13.json").write_text(path.read_text())

    assert fr.main(["restore", "--out", str(out), "--history", str(history)]) == 0
    assert fr.restore_overwritten(out, history) == 0  # a second time adds nothing
    # The run from 01:00 belongs to the evening of the 12th, a day that had no file at all.
    assert _ranks_file(out, "2026-11-12")["genres"]["horror"]["codes"] == ["LATE"]
    assert _ranks_file(out, "2026-11-13")["genres"]["horror"]["codes"] == ["DAY"]


@pytest.mark.parametrize("damage", ['{"genres": {', '{"genres": {}}', "[1, 2]", '"text"'])
def test_a_damaged_file_never_stops_a_run(tmp_path, capsys, damage):
    ranks = tmp_path / "rankings" / "2026-11-12.json"
    ranks.parent.mkdir()
    for path in (ranks, tmp_path / "runs.json", tmp_path / "last_run.json"):
        path.write_text(damage)

    report = fr.collect(FakeFortnite({"shooter": ["A", "B"]}), tmp_path, now=NOW)

    assert report["ok"] and report["islands_collected"] == 2
    assert _load(ranks)["genres"]["shooter"]["codes"] == ["A", "B"]
    assert [entry["ok"] for entry in _load(tmp_path / "runs.json")] == [True]
    for name in ("rankings/2026-11-12.json", "runs.json"):
        assert (tmp_path / f"{name}.broken").read_text() == damage
    assert "runs.json is damaged" in capsys.readouterr().err


def test_a_run_that_passes_midnight_keeps_reading(tmp_path):
    start = datetime(2026, 12, 19, 23, 53, tzinfo=UTC)
    minutes = iter(range(0, 10_000, 5))
    time = {"now": start}

    def clock() -> datetime:
        time["now"] = start + timedelta(minutes=next(minutes))
        return time["now"]

    class Strict(FakeFortnite):
        """Refuses a window that starts on a day more than seven days back, as Epic does."""

        def __call__(self, url: str):
            if "from=" in url:
                first = datetime.fromisoformat(parse_qs(urlsplit(url).query)["from"][0])
                if (time["now"].date() - first.date()).days > fr.HISTORY_DAYS:
                    raise HTTPError(url, 400, "bad request", None, None)
            return super().__call__(url)

    codes = [f"I{number}" for number in range(40)]
    report = fr.collect(Strict({"horror": codes}), tmp_path, now=start, clock=clock)

    assert time["now"].date() > start.date()  # it did pass midnight
    assert report["islands_collected"] == 40 and report["islands_failed"] == 0
    assert report["day"] == "2026-12-19"
