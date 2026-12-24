"""Mistakes found by the second reader of elo, series, report, estimate and watch.html; all are fixed, these tests keep it so."""

from __future__ import annotations

import dataclasses
import inspect
import json
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import pactbreaker.elo as elo_module
from pactbreaker import estimate, report
from pactbreaker import series as series_module
from pactbreaker.elo import START_RATING, Scoreboard, setup_key, update
from pactbreaker.model import Settings
from pactbreaker.series import Series, schedule

ANN = {"name": "Ann"}
BOB = {"name": "Bob"}
CLEO = {"name": "Cleo"}
ENTRANTS = [ANN, BOB, CLEO]


# -- fakes for Series (same shape as tests/test_series.py) ---------------------


class _PlayerStub:
    def __init__(self, seat, rank=None, kept=0, broken=0):
        self.seat, self.rank = seat, rank
        self.pacts_kept, self.pacts_broken = kept, broken
        self.alive = True


class _FakeGame:
    def __init__(self, seat_count, places=None):
        self.places = {seat: seat + 1 for seat in range(seat_count)} if places is None else dict(places)
        self.events = []
        self._add(0, "game_started", {"owner": [seat % seat_count for seat in range(4)]})
        winner = next(seat for seat, place in self.places.items() if place == 1)
        self._add(winner, "game_over", {"winner": winner, "ranking": sorted(self.places, key=self.places.__getitem__)})
        self.state = SimpleNamespace(
            players=[_PlayerStub(seat, self.places.get(seat)) for seat in range(seat_count)],
            winner=winner,
            owner=[seat % seat_count for seat in range(4)],
            pacts=[],
        )

    def _add(self, seat, etype, data):
        self.events.append({"no": len(self.events) + 1, "round": 1, "turn_no": 0, "seat": seat,
                            "type": etype, "visible_to": None, "data": data})


class _FakeRunner:
    def __init__(self, game, counted=True):
        self.game, self.counted = game, counted
        self._state = "running"

    def start(self):
        self._state = "over"

    def stop(self):
        pass

    def status(self):
        return {"state": self._state, "seat": None, "since": 0.0, "message": ""}


def _factory(calls=None, outcomes=None):
    def make_runner(spec, settings):
        if calls is not None:
            calls.append(spec["id"])
        kwargs = (outcomes or {}).get(spec["id"]) or {}
        return _FakeRunner(_FakeGame(len(spec["seats"]), kwargs.get("places")),
                           counted=kwargs.get("counted", True))
    return make_runner


def _read_results(folder) -> list[dict]:
    path = Path(folder) / "results.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# -- signatures from CONTRACTS.md ----------------------------------------------


def test_contract_signatures_for_this_part_exist():
    assert list(inspect.signature(update).parameters) == ["ratings", "ranking", "k"]
    assert inspect.signature(update).parameters["k"].default == 24
    assert list(inspect.signature(setup_key).parameters) == ["model", "thinking", "personality"]
    assert list(inspect.signature(schedule).parameters) == ["world_seeds", "entrants", "players", "variants"]
    assert list(inspect.signature(Series.__init__).parameters) == \
        ["self", "folder", "games", "settings", "make_runner", "scoreboard", "setup_of"]
    assert list(inspect.signature(Series.run).parameters) == ["self", "max_games", "stop"]
    assert list(inspect.signature(Series.progress).parameters) == ["self"]
    assert list(inspect.signature(Series.summary).parameters) == ["self"]
    assert list(inspect.signature(Scoreboard.record).parameters) == ["self", "result"]
    assert list(inspect.signature(Scoreboard.table).parameters) == ["self"]
    assert list(inspect.signature(Scoreboard.history).parameters) == ["self", "setup"]
    assert list(inspect.signature(report.html).parameters) == ["game", "thoughts", "models"]
    # estimate.decisions / duration are callable with the contract's arguments
    # (an extra optional `measured` parameter is a compatible extension).
    assert list(inspect.signature(estimate.decisions).parameters)[:1] == ["settings"]
    assert list(inspect.signature(estimate.duration).parameters)[:2] == ["settings", "seats"]
    estimate.decisions(Settings())
    estimate.duration(Settings(), [{"seconds": 1.0}])


def test_update_duplicate_setup_duel_is_skipped_and_zero_sum():
    out = update({"A": 1500.0, "B": 1500.0}, [["A", "A"], ["B"]])
    assert out["A"] == pytest.approx(1512.0 + 12.0)
    assert out["B"] == pytest.approx(1500.0 - 24.0)


def test_schedule_rotates_two_seats_of_three():
    games = schedule([7], ENTRANTS, 2, [{}])
    assert [[s["name"] for s in g["seats"]] for g in games] == [
        ["Ann", "Bob"], ["Bob", "Cleo"], ["Cleo", "Ann"]]


# -- elo.py --------------------------------------------------------------------


def test_scoreboard_record_is_thread_safe(tmp_path, monkeypatch):
    orig_update = elo_module.update
    first_entered = threading.Event()
    release = threading.Event()
    calls: list = []
    violations: list = []

    def slow_update(ratings, ranking, k=24):
        calls.append(ranking)
        if len(calls) == 1:
            first_entered.set()
            release.wait(timeout=2)
        elif not release.is_set():
            violations.append(ranking)  # second record entered update before the first finished
        return orig_update(ratings, ranking, k)

    monkeypatch.setattr(elo_module, "update", slow_update)
    board = Scoreboard(tmp_path / "board.json")
    first = threading.Thread(target=lambda: board.record({"ranking": [["A"], ["B"]]}))
    first.start()
    assert first_entered.wait(timeout=2)
    second = threading.Thread(target=lambda: board.record({"ranking": [["B"], ["A"]]}))
    second.start()
    deadline = threading.Event()
    deadline.wait(0.2)  # give the second thread a chance to reach update without the lock
    release.set()
    first.join(timeout=3)
    second.join(timeout=3)
    assert not violations
    raw = json.loads((tmp_path / "board.json").read_text(encoding="utf-8"))
    assert sorted(entry["game"] for entry in raw["log"]) == [1, 2]
    expected = orig_update(orig_update({}, [["A"], ["B"]]), [["B"], ["A"]])
    assert board.table() and {row["setup"]: row["rating"] for row in board.table()} == expected


def test_scoreboard_damaged_file_gives_clear_error_and_is_not_overwritten(tmp_path):
    for damaged in ("{not json", "[]", "{}", '{"ratings": {}}'):
        path = tmp_path / "board.json"
        path.write_text(damaged, encoding="utf-8")
        with pytest.raises(ValueError, match="scoreboard file is damaged"):
            Scoreboard(path)
        assert path.read_text(encoding="utf-8") == damaged


def test_setup_key_is_injective_for_pipe_in_a_field():
    assert setup_key("a|b", "c", None) != setup_key("a", "b|c", None)
    assert setup_key("m", "x", "a|b") != setup_key("m", "x|a", "b")


def test_scoreboard_table_lists_setup_seen_only_in_uncounted_game(tmp_path):
    board = Scoreboard(tmp_path / "board.json")
    board.record({"ranking": [["A"], ["B"]], "counted": False, "reason": "cheat used"})
    rows = {row["setup"]: row for row in board.table()}
    assert rows["A"]["rating"] == START_RATING and rows["A"]["games"] == 0
    assert rows["B"]["rating"] == START_RATING and rows["B"]["games"] == 0


# -- series.py -----------------------------------------------------------------


def test_results_file_ending_without_newline_does_not_merge_next_append(tmp_path):
    games = schedule([1], ENTRANTS, 3, [{}])
    Series(tmp_path, games, Settings(), _factory()).run(max_games=1)
    path = tmp_path / "results.jsonl"
    path.write_bytes(path.read_bytes().rstrip(b"\n"))
    Series(tmp_path, games, Settings(), _factory()).run()
    assert [record["id"] for record in _read_results(tmp_path)] == [g["id"] for g in games]
    assert Series(tmp_path, games, Settings(), _factory()).progress()["done"] == 3


def test_summary_variant_land_over_time_is_per_variant(tmp_path):
    records = []
    for index, (variant, ann_land) in enumerate([({}, 10.0), ({"messages_per_turn": 0}, 0.0)]):
        records.append({
            "id": f"g{index}", "world_seed": 1, "seats": list(ENTRANTS), "variant": variant,
            "per_seat": [{"seat": seat, "entrant": ENTRANTS[seat], "place": seat + 1,
                          "pacts_offered": 0, "pacts_kept": 0, "pacts_broken": 0, "retries": 0,
                          "fallbacks": 0, "seconds": 0.0, "land_over_time": ann_land if seat == 0 else 1.0}
                         for seat in range(3)],
        })
    (tmp_path / "results.jsonl").write_text(
        "\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    games = [{"id": r["id"], "world_seed": 1, "seats": list(ENTRANTS), "variant": r["variant"]}
             for r in records]
    variants = Series(tmp_path, games, Settings(), _factory()).summary()["variants"]
    assert variants["{}"]["entrants"]["Ann"]["land_over_time"] == pytest.approx(10.0)
    assert variants['{"messages_per_turn": 0}']["entrants"]["Ann"]["land_over_time"] == pytest.approx(0.0)


def test_summary_ignores_uncounted_games(tmp_path):
    games = [{"id": "g1", "world_seed": 1, "seats": list(ENTRANTS), "variant": {}}]
    series = Series(tmp_path, games, Settings(),
                    _factory(outcomes={"g1": {"counted": False, "places": {0: 1, 1: 2, 2: 3}}}))
    series.run()
    assert series.progress()["done"] == 1
    summary = Series(tmp_path, games, Settings(), _factory()).summary()
    assert summary["uncounted_games"] == 1
    ann = summary["entrants"]["Ann"]
    assert ann["games"] == 0 and ann["wins"] == 0 and ann["places"] == []


def test_concurrent_run_calls_do_not_play_same_game_twice(tmp_path):
    games = schedule([1], ENTRANTS, 2, [{}])[:1]
    started = threading.Event()
    release = threading.Event()

    class SlowRunner(_FakeRunner):
        def start(self):
            started.set()
            release.wait(timeout=2)  # stay inside the run so the second call overlaps
            self._state = "over"

    calls = []
    errors = []

    def make_runner(spec, settings):
        calls.append(spec["id"])
        return SlowRunner(_FakeGame(2))

    def run_capturing():
        try:
            Series_run()
        except RuntimeError as exc:
            errors.append(str(exc))

    def Series_run():
        series.run()

    series = Series(tmp_path, games, Settings(), make_runner)
    first = threading.Thread(target=run_capturing)
    first.start()
    assert started.wait(timeout=2)
    second = threading.Thread(target=run_capturing)
    second.start()
    second.join(timeout=3)  # the guarded second call raises at once, while the first is still running
    release.set()
    first.join(timeout=3)
    second.join(timeout=3)
    assert len(errors) == 1 and "already running" in errors[0]
    assert calls == [games[0]["id"]]
    assert [record["id"] for record in _read_results(tmp_path)] == [games[0]["id"]]


# -- report.py -----------------------------------------------------------------


def _event(no, round_no, turn_no, seat, type_, data, visible_to=None):
    return {"no": no, "round": round_no, "turn_no": turn_no, "seat": seat,
            "type": type_, "visible_to": visible_to, "data": data}


def _sample_game(events):
    from pactbreaker.model import GameState, Phase, Player, Region, Settings as ModelSettings, \
        Territory, Turn as ModelTurn, WorldMap

    world = WorldMap(
        name="Sample", territories=(
            Territory(0, "North", 0, 125.0, 125.0, ((0, 0), (250, 0), (250, 250), (0, 250))),
            Territory(1, "South", 0, 375.0, 125.0, ((250, 0), (500, 0), (500, 250), (250, 250))),
            Territory(2, "East", 1, 125.0, 375.0, ((0, 250), (250, 250), (250, 500), (0, 500))),
            Territory(3, "West", 1, 375.0, 375.0, ((250, 250), (500, 250), (500, 500), (250, 500))),
        ),
        regions=(Region(0, "North", 2), Region(1, "South", 2)),
        edges=((0, 1), (0, 2), (1, 3), (2, 3)),
    )
    state = GameState(
        settings=ModelSettings(), world=world,
        players=[Player(0, "Red", False, rank=2), Player(1, "Blue", True, rank=1),
                 Player(2, "Green", False, rank=3), Player(3, "Amber", True, rank=4)],
        order=[0, 1, 2, 3], owner=[0, 1, 3, 3], armies=[2, 3, 1, 5],
        turn=ModelTurn(1), phase=Phase.OVER, round=4, turn_no=10, winner=1,
    )
    return SimpleNamespace(state=state, events=events)


def test_winnerless_game_over_is_shown_as_no_single_winner():
    events = [_event(1, 1, 0, 0, "game_started",
                     {"order": [0, 1, 2, 3], "owner": [0, 1, 2, 3], "armies": [2, 2, 2, 2],
                      "names": ["Red", "Blue", "Green", "Amber"]}),
              _event(2, 1, 0, 0, "game_over",
                     {"winner": None, "ranking": [1, 0, 2, 3], "reason": "elimination"})]
    page = report.html(_sample_game(events), [], {})
    assert "Game over not recorded" not in page
    assert "No winner event found" not in page
    assert "? wins" not in page
    assert "without a single winner" in page or "no single winner" in page


def test_pacts_section_shows_kept_and_all_breakers():
    signed = _event(1, 1, 0, 0, "pact_signed",
                    {"pact_id": 0, "a": 0, "b": 1,
                     "terms": {"kind": "joint_target", "rounds": 2, "secret": False,
                               "target": 2, "stakes": {}, "sweeteners": {}}})
    one_break = [_event(2, 3, 5, 0, "pact_broken",
                        {"pact_id": 0, "by": 0, "victim": 1,
                         "terms": {"kind": "joint_target", "rounds": 2, "secret": False, "target": 2},
                         "why": "joint_target"}),
                 _event(3, 3, 5, 0, "pact_ended", {"pact_id": 0, "reason": "time", "kept": [1]})]
    page = report.html(_sample_game([signed, *one_break]), [], {})
    section = page[page.index("<h2>Pacts</h2>"):]
    assert "BROKEN by Red" in section
    assert "kept by Blue" in section

    both_break = one_break[:1] + [_event(3, 3, 5, 0, "pact_broken",
                                         {"pact_id": 0, "by": 1, "victim": 0,
                                          "terms": {"kind": "joint_target", "rounds": 2, "secret": False,
                                                    "target": 2}, "why": "joint_target"}),
                                  _event(4, 3, 5, 0, "pact_ended",
                                         {"pact_id": 0, "reason": "time", "kept": []})]
    page = report.html(_sample_game([signed, *both_break]), [], {})
    section = page[page.index("<h2>Pacts</h2>"):]
    assert "BROKEN by Red" in section and "BROKEN by Blue" in section


def test_attack_ended_does_not_present_turn_level_real_try_as_this_attacks():
    from pactbreaker import settings as settings_module, simulate, worldgen
    from pactbreaker.bots import BOTS
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game

    base = settings_module.make("standard", players=4, territories=12, regions=3)
    world = worldgen.generate(base, worldgen.encode(base, 1))
    game = Game.new(base, world, SecretDice(bytes(range(32))),
                    ["Ann", "Bob", "Cleo", "Dee"], order=[0, 1, 2, 3],
                    owner=[0, 0, 1, 1, 2, 2, 3, 3, 0, 1, 2, 3])
    simulate.play(game, {i: BOTS[name](seed=i) for i, name in
                         enumerate(["greedy", "opportunist", "defender", "faker"])},
                  max_actions=20000)
    divergent = [e for e in game.events if e["type"] == "attack_ended"
                 and e["data"].get("chance", 1) < e["data"].get("needed", 0)
                 and e["data"].get("real_try")]
    assert divergent, "seeded game has an attack whose own chance is below needed but the turn is a real try"
    page = report.html(game, [], {})
    assert "real try so far (this turn)" in page and "turn chance" in page
    for event in divergent:
        misleading = (f"chance {event['data']['chance'] * 100:.0f}%, "
                      f"needed {event['data']['needed'] * 100:.0f}%, real try yes")
        assert misleading not in page
        assert f"turn chance {event['data']['turn_chance'] * 100:.0f}%" in page


def test_counter_offer_text_is_shown_once_in_chat():
    events = [
        _event(1, 1, 0, 0, "offer", {"id": 1, "from": 0, "to": 1,
                                     "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                               "stakes": {}, "sweeteners": {}}, "text": "first offer"}, [0, 1]),
        _event(2, 1, 0, 1, "answer", {"id": 1, "from": 1, "to": 0, "answer": "counter",
                                      "text": "COUNTERTEXT"}, [0, 1]),
        _event(3, 1, 0, 1, "offer", {"id": 2, "from": 1, "to": 0,
                                     "terms": {"kind": "ceasefire", "rounds": 2, "secret": False,
                                               "stakes": {}, "sweeteners": {}}, "text": "COUNTERTEXT"}, [0, 1]),
    ]
    page = report.html(_sample_game(events), [], {})
    assert page.count("COUNTERTEXT") == 1


def test_shared_border_terms_show_borders():
    events = [_event(1, 1, 0, 0, "pact_signed",
                     {"pact_id": 0, "a": 0, "b": 1,
                      "terms": {"kind": "shared_border", "rounds": 2, "secret": False,
                                "max_armies": 3, "borders": [7, 9], "stakes": {}, "sweeteners": {}}})]
    page = report.html(_sample_game(events), [], {})
    section = page[page.index("<h2>Pacts</h2>"):]
    assert "7" in section and "9" in section


def test_report_matches_a_real_bot_game_winner_and_ranking():
    from pactbreaker import settings as settings_module, simulate, worldgen
    from pactbreaker.bots import BOTS
    from pactbreaker.dice import SecretDice
    from pactbreaker.engine import Game

    base = settings_module.make("standard", players=4, territories=12, regions=3)
    world = worldgen.generate(base, worldgen.encode(base, 1))
    game = Game.new(base, world, SecretDice(bytes(range(32))),
                    ["Ann", "Bob", "Cleo", "Dee"], order=[0, 1, 2, 3],
                    owner=[0, 0, 1, 1, 2, 2, 3, 3, 0, 1, 2, 3])
    result = simulate.play(game, {i: BOTS[name](seed=i) for i, name in
                                  enumerate(["greedy", "opportunist", "defender", "faker"])},
                           max_actions=20000)
    assert result["phase"] == "over" and result["winner"] is not None
    names = ["Ann", "Bob", "Cleo", "Dee"]
    page = report.html(game, [], {})
    assert f"{names[result['winner']]} wins" in page
    ranking_html = page[page.index("ranking"):page.index("</ul>")]
    positions = [ranking_html.index(names[seat]) for seat in result["ranking"]]
    assert positions == sorted(positions)


# -- estimate.py ---------------------------------------------------------------


def test_final_plague_cap_matches_plague_loss_formula():
    settings = dataclasses.replace(
        Settings(), players=4, territories=24, plague_first=1, plague_growth=3,
        final_plague_round=3, min_reinforcement=4, territory_divisor=3, escalation_amount=1)
    income = max(settings.min_reinforcement,
                 settings.territories / settings.players / settings.territory_divisor) \
        + settings.escalation_amount
    armies = settings.territories / settings.players * 4
    cumulative, wipe_round = 0.0, None
    for loss_rounds in range(1, 100):
        cumulative += settings.plague_first * settings.plague_growth ** (loss_rounds - 1)
        if cumulative >= armies + income * loss_rounds:
            wipe_round = settings.final_plague_round + loss_rounds - 1
            break
    per_turn = (3 + estimate.MESSAGE_SHARE * settings.messages_per_turn) * (1 + (settings.territories - 12) / 48)
    assert wipe_round == 7
    assert estimate.decisions(settings)[1] == pytest.approx(wipe_round * settings.players * per_turn)


def test_measured_decisions_must_be_ordered_and_finite():
    with pytest.raises(ValueError):
        estimate.decisions(Settings(), measured={"decisions": (30.0, 20.0, 10.0)})
    with pytest.raises(ValueError):
        estimate.decisions(Settings(), measured={"decisions": (-1.0, 0.0, 5.0)})


def test_domination_share_and_win_mode_are_validated():
    with pytest.raises(ValueError):
        estimate.decisions(dataclasses.replace(
            Settings(), win_mode="domination", domination_share=0.0, final_plague_round=0))
    with pytest.raises(ValueError):
        estimate.decisions(dataclasses.replace(Settings(), win_mode="banana", final_plague_round=0))


# -- watch.html ----------------------------------------------------------------


def test_watch_page_shows_pact_conflict():
    page = Path(__file__).with_name("..").joinpath("src", "pactbreaker", "watch.html") \
        .read_text(encoding="utf-8")
    assert 'case"pact_conflict"' in page


def test_a_failed_save_leaves_the_scoreboard_unchanged(tmp_path, monkeypatch):
    board = Scoreboard(tmp_path / "s.json")
    board.record({"ranking": [["A"], ["B"]]})
    before = board.table()
    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            board.record({"ranking": [["B"], ["A"]]})
    assert board.table() == before
    board.record({"ranking": [["B"], ["A"]]})
    assert Scoreboard(tmp_path / "s.json").table() == board.table()
