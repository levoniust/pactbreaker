"""The time estimate uses what models really took in games played here."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pactbreaker.estimate import PACE_KEEP, PaceBook
from pactbreaker.server import GameServer

SEATS = [{"kind": "llm", "model_id": "m1", "effort": "low"}, {"kind": "bot", "bot": "greedy"}]


def test_needs_enough_answers_and_survives_a_restart(tmp_path):
    path = tmp_path / "pace.json"
    book = PaceBook(path)
    book.add("m1", "low", 9, 90)
    assert book.seconds("m1", "low") is None
    book.add("m1", "low", 11, 310)
    assert book.seconds("m1", "low") == pytest.approx(20)
    assert book.seconds("m1", "high") is None  # another thinking level is another pace
    assert PaceBook(path).seconds("m1", "low") == pytest.approx(20)
    assert [p.name for p in tmp_path.iterdir()] == ["pace.json"]


def test_old_answers_fade(tmp_path):
    book = PaceBook(tmp_path / "pace.json")
    book.add("m1", "low", 100_000, 100_000 * 60)
    for _ in range(6):
        book.add("m1", "low", PACE_KEEP, PACE_KEEP * 5)
    assert book.seconds("m1", "low") < 6


@pytest.mark.parametrize("text", ["", "[]", "{\"m1|low\": 3}", "{\"m1|low\": [\"a\", 2]}", "{\"m1|low\": [NaN, 2]}",
                                  "{\"m1|low\": [true, 2]}", "[" * 100_000])
def test_broken_file_and_odd_numbers_are_ignored(tmp_path, text):
    path = tmp_path / "pace.json"
    path.write_text(text)
    book = PaceBook(path)
    assert book.seconds("m1", "low") is None
    for questions, seconds in [(None, 5), (0, 5), (5, float("nan")), (20, -1), (float("inf"), 2), ("9", 9)]:
        book.add("m1", "low", questions, seconds)
    assert book.seconds("m1", "low") is None


def test_a_folder_that_cannot_be_written_is_no_trouble(tmp_path):
    (tmp_path / "file").write_text("x")
    book = PaceBook(tmp_path / "file" / "pace.json")
    book.add("m1", "low", 20, 40)
    assert book.seconds("m1", "low") == pytest.approx(2)


def test_a_game_is_noted_once_and_used_for_the_next_estimate(tmp_path):
    server = GameServer(("127.0.0.1", 0), str(tmp_path / "data"))
    try:
        mid = server.book.add("Fake", "http://127.0.0.1:9/v1", "m", effort="medium")
        record = SimpleNamespace(pace_noted=False, seats=[{"kind": "llm", "model_id": mid}, SEATS[1]],
                                 runner=SimpleNamespace(stats=[{"questions": 20, "seconds": 600.0},
                                                               {"questions": 0, "seconds": 0.0}]))
        server.note_pace(record)
        server.note_pace(record)
        assert list(json.loads((tmp_path / "data" / "pace.json").read_text()).values()) == [[20.0, 600.0]]
        seats = [{"kind": "llm", "model_id": mid, "seconds": 3}, {"kind": "llm", "model_id": mid, "effort": "low", "seconds": 3},
                 {"kind": "bot"}, {"model_id": ["odd"]}]
        timed, measured = server.with_pace(seats)
        assert measured == [0]  # no effort given: the level the model is set to
        assert [seat.get("seconds") for seat in timed] == [30.0, 3, None, None]
        assert seats[0]["seconds"] == 3  # the caller's list is not changed
    finally:
        server.server_close()


def test_only_the_admin_gets_measured_times(tmp_path):
    from test_attack_review_14b import Running

    server = Running(tmp_path / "data")
    try:
        mid = server.httpd.book.add("Fake", "http://127.0.0.1:9/v1", "m", effort="medium")
        server.httpd.pace_book.add(mid, "medium", 20, 600)
        body = {"preset": "quick", "changes": {"players": 2}, "seats": [{"kind": "llm", "model_id": mid, "seconds": 3}, {}]}
        _, guest = server.request("POST", "/api/settings/check", body)
        _, admin = server.request("POST", "/api/settings/check", body, token=server.httpd.admin_token)
        assert guest["estimate"]["measured"] == [] and admin["estimate"]["measured"] == [0]
        assert admin["estimate"]["expected"] == pytest.approx(10 * guest["estimate"]["expected"])
    finally:
        server.stop()
