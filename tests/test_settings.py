"""Tests for the settings part: SPECS, PRESETS, make(), check(), describe()."""
import dataclasses
import json
import math

import pytest
from hypothesis import given, settings as hypothesis_settings, strategies as st

from pactbreaker.settings import (
    SPECS,
    PRESETS,
    KINDS,
    SHAPE_CHOICES,
    WIN_MODE_CHOICES,
    make,
    check,
    describe,
)
from pactbreaker.model import Settings

ALL_FIELDS = [f.name for f in dataclasses.fields(Settings)]


def _settings(**changes):
    """A valid Settings object with the given fields replaced."""
    d = Settings().to_dict()
    d.update(changes)
    return Settings(**d)


def _problems(settings):
    return check(settings)


# ---------------------------------------------------------------- SPECS


class TestSpecs:
    def test_covers_every_settings_field_exactly_once(self):
        assert set(SPECS) == set(ALL_FIELDS)
        assert len(SPECS) == len(ALL_FIELDS)

    def test_order_matches_model_field_order(self):
        assert list(SPECS) == ALL_FIELDS

    def test_defaults_match_model_defaults(self):
        defaults = Settings()
        for name, spec in SPECS.items():
            assert spec.default == getattr(defaults, name), name

    def test_kind_is_known_and_help_is_plain(self):
        for spec in SPECS.values():
            assert spec.kind in KINDS
            assert spec.label.strip()
            assert spec.help.strip(), f"{spec.name} has no help"

    def test_choice_specs_have_their_choices_and_default_is_one_of_them(self):
        for spec in SPECS.values():
            if spec.kind == "choice":
                assert spec.choices and spec.default in spec.choices
            elif spec.choices is not None:
                pytest.fail(f"{spec.name}: choices only for choice settings")

    def test_limits_are_sane(self):
        for spec in SPECS.values():
            if spec.minimum is not None and spec.maximum is not None:
                assert spec.minimum <= spec.maximum, spec.name

    def test_choices_are_the_real_choices(self):
        assert set(SPECS["shape"].choices) == set(SHAPE_CHOICES)
        assert set(SPECS["win_mode"].choices) == set(WIN_MODE_CHOICES)


# ---------------------------------------------------------------- describe()


class TestDescribe:
    def test_json_roundtrip(self):
        described = describe()
        # JSON-ready means it serializes and reads back with the same content
        assert json.loads(json.dumps(described)) == described

    def test_one_entry_per_spec_in_order(self):
        assert [d["name"] for d in describe()] == ALL_FIELDS

    def test_entry_shape(self):
        for entry in describe():
            assert set(entry) == {
                "name", "group", "label", "help", "kind",
                "default", "minimum", "maximum", "choices", "advanced",
            }
            assert isinstance(entry["advanced"], bool)
            assert entry["choices"] is None or isinstance(entry["choices"], list)


# ---------------------------------------------------------------- PRESETS


class TestPresets:
    def test_all_known_presets_pass_check(self):
        assert set(PRESETS) == {"quick", "standard", "campaign", "pure_strategy", "snake_pit", "duel"}
        for name in PRESETS:
            assert make(name).to_dict() == make(name).to_dict()
            assert check(make(name)) == [], name

    def test_standard_is_the_default_settings(self):
        assert make("standard") == Settings()

    def test_pure_strategy_has_no_talking(self):
        s = make("pure_strategy")
        assert s.messages_per_turn == 0
        assert s.public_messages_per_turn == 0
        assert s.pacts is False

    def test_snake_pit_is_secret_and_handshakes_only(self):
        s = make("snake_pit")
        assert s.secret_pacts is True
        assert s.pacts is True
        assert s.stakes is False
        assert s.sweeteners is False

    def test_duel_is_a_small_two_player_map(self):
        s = make("duel")
        assert s.players == 2
        assert s.territories == 12

    def test_quick_ends_by_round_limit_not_plague(self):
        s = make("quick")
        assert s.win_mode == "round_limit"
        assert s.round_limit >= 1
        assert s.final_plague_round == 0

    def test_campaign_is_bigger_and_slower(self):
        s = make("campaign")
        assert s.territories > 24
        assert s.final_plague_round >= 30


# ---------------------------------------------------------------- make()


class TestMake:
    def test_default_preset(self):
        assert make() == Settings()

    def test_changes_override_the_preset(self):
        assert make("duel", territories=16).territories == 16
        assert make("standard", players=3).players == 3
        assert make("standard", players=3).territories == 24

    def test_unknown_preset_raises(self):
        with pytest.raises(ValueError, match="unknown preset"):
            make("nope")

    def test_unknown_field_raises(self):
        with pytest.raises(ValueError, match="unknown setting"):
            make("standard", pizzas=3)

    def test_invalid_changes_raise(self):
        with pytest.raises(ValueError, match="too many players"):
            make("standard", players=6, territories=12)
        with pytest.raises(ValueError, match="invalid settings"):
            make("quick", territories=12, players=6)  # preset + changes still invalid

    def test_make_does_not_leak_into_defaults(self):
        before = Settings()
        make("standard", players=2)
        assert Settings() == before


# ---------------------------------------------------------------- check(): basics


class TestCheckBasics:
    def test_default_settings_are_fine(self):
        assert _problems(Settings()) == []

    def test_too_many_players_for_the_map(self):
        problems = _problems(_settings(players=6, territories=12))
        assert any("too many players" in p for p in problems)

    def test_exact_three_territories_per_player_is_fine(self):
        assert _problems(_settings(players=4, territories=12)) == []

    def test_no_final_plague_and_no_round_limit(self):
        problems = _problems(_settings(final_plague_round=0, round_limit=0))
        assert any("No Final Plague" in p or "no Final Plague" in p for p in problems)

    def test_round_limit_ending_counts_as_an_end_guarantee(self):
        s = _settings(final_plague_round=0, win_mode="round_limit", round_limit=8)
        assert _problems(s) == []

    def test_round_limit_ending_needs_a_real_round_limit(self):
        problems = _problems(_settings(win_mode="round_limit", round_limit=0))
        assert any("round_limit" in p for p in problems)

    def test_round_limit_field_unused_when_not_the_ending(self):
        s = _settings(final_plague_round=30, win_mode="last_standing", round_limit=20)
        assert _problems(s) == []

    def test_domination_share_unused_when_not_domination(self):
        s = _settings(domination_share=0.0)
        assert _problems(s) == []

    def test_domination_share_is_checked_in_domination_mode(self):
        assert any("domination_share" in p for p in _problems(_settings(win_mode="domination", domination_share=0.0)))
        assert any("domination_share" in p for p in _problems(_settings(win_mode="domination", domination_share=1.5)))
        assert _problems(_settings(win_mode="domination", domination_share=0.6)) == []

    def test_unknown_shape_and_win_mode(self):
        assert any("shape" in p for p in _problems(_settings(shape="desert")))
        assert any("way to win" in p for p in _problems(_settings(win_mode="yolo")))

    def test_players_bounds(self):
        assert any("players" in p for p in _problems(_settings(players=1)))
        assert any("players" in p for p in _problems(_settings(players=7)))

    def test_territories_bounds(self):
        assert any("territories" in p for p in _problems(_settings(territories=11)))
        assert any("territories" in p for p in _problems(_settings(territories=61)))

    def test_regions_bounds_and_regions_vs_territories(self):
        assert any("regions" in p for p in _problems(_settings(regions=0)))
        assert any("regions" in p for p in _problems(_settings(regions=25, territories=24)))

    def test_armies_are_positive(self):
        assert any("start_armies" in p for p in _problems(_settings(start_armies=0)))
        assert any("start_pool" in p for p in _problems(_settings(start_pool=-1)))
        assert any("late_bonus" in p for p in _problems(_settings(late_bonus=-1)))
        assert any("min_reinforcement" in p for p in _problems(_settings(min_reinforcement=0)))
        assert any("territory_divisor" in p for p in _problems(_settings(territory_divisor=0)))

    def test_escalation_is_sane(self):
        problems = _problems(_settings(escalation_start=10, escalation_amount=0))
        assert any("escalation" in p for p in problems)
        problems = _problems(_settings(escalation_start=10, escalation_every=0))
        assert any("escalation" in p for p in problems)
        # escalation_start = 0 (off) leaves the rest unused
        assert _problems(_settings(escalation_start=0, escalation_every=0, escalation_amount=0)) == []

    def test_dice_ranges(self):
        assert any("attack_dice" in p for p in _problems(_settings(attack_dice=0)))
        assert any("attack_dice" in p for p in _problems(_settings(attack_dice=4)))
        assert any("defend_dice" in p for p in _problems(_settings(defend_dice=0)))
        assert any("defend_dice" in p for p in _problems(_settings(defend_dice=3)))

    def test_messages_must_fit_together(self):
        assert any("public_messages_per_turn" in p for p in _problems(_settings(messages_per_turn=2, public_messages_per_turn=3)))
        assert any("messages_per_turn" in p for p in _problems(_settings(messages_per_turn=-1)))
        assert any("public_messages_per_turn" in p for p in _problems(_settings(public_messages_per_turn=-1)))
        assert any("message_length" in p for p in _problems(_settings(messages_per_turn=2, message_length=0)))
        # no talking at all: length is unused and not flagged
        assert _problems(_settings(pacts=False, messages_per_turn=0, public_messages_per_turn=0, message_length=0)) == []

    def test_pacts_need_messages(self):
        problems = _problems(_settings(pacts=True, messages_per_turn=0, public_messages_per_turn=0))
        assert any("pact" in p for p in problems)
        # pacts off needs nothing about messages; offers unused too
        assert _problems(_settings(pacts=False, messages_per_turn=0, public_messages_per_turn=0, offers_per_pact=0)) == []

    def test_pacts_need_offers(self):
        problems = _problems(_settings(pacts=True, offers_per_pact=0))
        assert any("offers_per_pact" in p for p in problems)

    def test_max_stake_is_not_negative(self):
        assert any("max_stake" in p for p in _problems(_settings(max_stake=-1)))

    def test_black_death_numbers(self):
        assert any("idle_turns" in p for p in _problems(_settings(idle_turns=0)))
        assert any("plague_first" in p for p in _problems(_settings(plague_first=0)))
        assert any("plague_growth" in p for p in _problems(_settings(plague_growth=1)))
        assert any("effort_share" in p for p in _problems(_settings(effort_share=0.0)))
        assert any("effort_share" in p for p in _problems(_settings(effort_share=1.5)))

    def test_final_plague_needs_growing_losses(self):
        assert any("plague_growth" in p for p in _problems(_settings(final_plague_round=10, plague_growth=1)))
        # Black Death off, Final Plague on: growth still checked
        assert any("plague_growth" in p for p in _problems(_settings(black_death=False, final_plague_round=10, plague_growth=1)))

    def test_black_death_off_leaves_numbers_unused(self):
        s = _settings(black_death=False, final_plague_round=0, win_mode="round_limit", round_limit=10,
                      idle_turns=0, plague_first=0, plague_growth=1, effort_share=0.0)
        assert _problems(s) == []

    def test_flag_letters_like_random_strings_are_not_broken_by_check(self):
        # the whole reason we want exceptions contained: check must never raise
        assert isinstance(_problems(_settings(players="four", final_plague_round="never")), list)

    def test_nan_and_infinity_are_caught(self):
        problems = _problems(_settings(effort_share=float("nan"), domination_share=float("inf"), win_mode="domination"))
        assert any("effort_share" in p for p in problems)
        assert any("domination_share" in p for p in problems)

    def test_bools_and_floats_as_ints_are_caught(self):
        assert any("players" in p for p in _problems(_settings(players=2.5)))
        assert any("players" in p for p in _problems(_settings(players=True)))
        assert any("territories" in p for p in _problems(_settings(territories="24")))
        assert any("players" in p for p in _problems(_settings(players="four")))

    def test_final_plague_off_with_no_round_limit_is_flagged_even_with_black_death(self):
        s = _settings(final_plague_round=0, round_limit=0)
        assert any("no final plague" in p.lower() for p in _problems(s))

    def test_final_plague_round_must_be_a_number_or_off(self):
        assert any("final_plague_round" in p for p in _problems(_settings(final_plague_round=-1)))
        assert any("final_plague_round" in p for p in _problems(_settings(final_plague_round="30")))


# ---------------------------------------------------------------- hypothesis

ANY_SETTINGS_STRATEGY = st.fixed_dictionaries({
    "players": st.one_of(st.integers(-100, 100), st.text(max_size=12), st.booleans(), st.none()),
    "territories": st.one_of(st.integers(-100, 100), st.text(max_size=12), st.none()),
    "regions": st.one_of(st.integers(-100, 100), st.text(max_size=12), st.none()),
    "shape": st.one_of(st.sampled_from(list(SHAPE_CHOICES)), st.text(max_size=12), st.none()),
    "start_armies": st.one_of(st.integers(-20, 20), st.none()),
    "start_pool": st.one_of(st.integers(-20, 20), st.none()),
    "late_bonus": st.one_of(st.integers(-20, 20), st.none()),
    "min_reinforcement": st.one_of(st.integers(-20, 20), st.none()),
    "territory_divisor": st.one_of(st.integers(-20, 20), st.none()),
    "escalation_start": st.one_of(st.integers(-20, 30), st.none()),
    "escalation_every": st.one_of(st.integers(-5, 20), st.none()),
    "escalation_amount": st.one_of(st.integers(-5, 20), st.none()),
    "attack_dice": st.one_of(st.integers(-5, 5), st.none()),
    "defend_dice": st.one_of(st.integers(-5, 5), st.none()),
    "messages_per_turn": st.one_of(st.integers(-5, 15), st.none()),
    "public_messages_per_turn": st.one_of(st.integers(-5, 15), st.none()),
    "message_length": st.one_of(st.integers(-5, 1000), st.none()),
    "offers_per_pact": st.one_of(st.integers(-5, 10), st.none()),
    "pacts": st.one_of(st.booleans(), st.text(max_size=10), st.none()),
    "secret_pacts": st.one_of(st.booleans(), st.none()),
    "stakes": st.one_of(st.booleans(), st.none()),
    "sweeteners": st.one_of(st.booleans(), st.none()),
    "max_stake": st.one_of(st.integers(-5, 50), st.none()),
    "black_death": st.one_of(st.booleans(), st.text(max_size=10), st.none()),
    "idle_turns": st.one_of(st.integers(-5, 20), st.none()),
    "plague_first": st.one_of(st.integers(-5, 20), st.none()),
    "plague_growth": st.one_of(st.integers(-5, 20), st.none()),
    "effort_share": st.one_of(st.one_of(st.floats(-5, 5, allow_nan=False, allow_infinity=False, width=64), st.just(float("nan")), st.just(float("inf")), st.just(float("-inf"))), st.none()),
    "final_plague_round": st.one_of(st.integers(-20, 100), st.none()),
    "win_mode": st.one_of(st.sampled_from(list(WIN_MODE_CHOICES)), st.text(max_size=12), st.none()),
    "domination_share": st.one_of(st.one_of(st.floats(-5, 5, allow_nan=False, allow_infinity=False, width=64), st.just(float("nan")), st.just(float("inf")), st.just(float("-inf"))), st.none()),
    "round_limit": st.one_of(st.integers(-20, 100), st.none()),
})


@st.composite
def valid_settings_strategy(draw):
    players = draw(st.integers(2, 6))
    territories = draw(st.integers(max(12, players * 3), 60))
    regions = draw(st.integers(1, territories))
    pacts = draw(st.booleans())
    black_death = draw(st.booleans())
    win_mode = draw(st.sampled_from(list(WIN_MODE_CHOICES)))
    escalation_start = draw(st.sampled_from([0, 1, 5, 10, 15]))
    messages_per_turn = draw(st.integers(1, 10) if pacts else st.integers(0, 10))
    final_plague_round = draw(st.integers(0, 60))
    round_limit = draw(st.integers(1, 40) if win_mode == "round_limit" else st.integers(0, 40))
    if final_plague_round == 0 and not (win_mode == "round_limit" and round_limit >= 1):
        final_plague_round = draw(st.integers(1, 60))
    plague_on = black_death or final_plague_round >= 1
    idle_turns = draw(st.integers(1, 6) if black_death else st.integers(0, 6))
    effort_share = draw(st.floats(0.01, 1.0, allow_nan=False, allow_infinity=False, width=64) if black_death else st.floats(0.0, 1.0, allow_nan=False, allow_infinity=False, width=64))
    domination_share = draw(st.floats(0.05, 1.0, allow_nan=False, allow_infinity=False, width=64) if win_mode == "domination" else st.floats(0.0, 1.0, allow_nan=False, allow_infinity=False, width=64))
    return Settings(
        players=players,
        territories=territories,
        regions=regions,
        shape=draw(st.sampled_from(list(SHAPE_CHOICES))),
        start_armies=draw(st.integers(1, 6)),
        start_pool=draw(st.integers(0, 4)),
        late_bonus=draw(st.integers(0, 3)),
        min_reinforcement=draw(st.integers(1, 10)),
        territory_divisor=draw(st.integers(1, 5)),
        escalation_start=escalation_start,
        escalation_every=draw(st.integers(1, 4)),
        escalation_amount=draw(st.integers(1, 4) if escalation_start > 0 else st.integers(0, 4)),
        attack_dice=draw(st.integers(1, 3)),
        defend_dice=draw(st.integers(1, 2)),
        messages_per_turn=messages_per_turn,
        public_messages_per_turn=draw(st.integers(0, messages_per_turn)),
        message_length=draw(st.integers(1, 800)),
        offers_per_pact=draw(st.integers(1, 6)),
        pacts=pacts,
        secret_pacts=draw(st.booleans()),
        stakes=draw(st.booleans()),
        sweeteners=draw(st.booleans()),
        max_stake=draw(st.integers(0, 10)),
        black_death=black_death,
        idle_turns=idle_turns,
        plague_first=draw(st.integers(1, 6)),
        plague_growth=draw(st.integers(2, 4) if plague_on else st.integers(1, 4)),
        effort_share=effort_share,
        final_plague_round=final_plague_round,
        win_mode=win_mode,
        domination_share=domination_share,
        round_limit=round_limit,
    )


@hypothesis_settings(max_examples=60, deadline=None)
@given(valid_settings_strategy())
def test_valid_settings_are_accepted(settings):
    # every combination we construct as valid must pass check()
    assert check(settings) == []
    assert make("standard", **settings.to_dict()) == settings


@hypothesis_settings(max_examples=80, deadline=None)
@given(ANY_SETTINGS_STRATEGY)
def test_check_never_raises(settings_dict):
    settings = Settings(**settings_dict)
    problems = check(settings)
    assert isinstance(problems, list)
    assert all(isinstance(p, str) and p.strip() for p in problems)


@hypothesis_settings(max_examples=80, deadline=None)
@given(st.integers(2, 6), st.integers(12, 60))
def test_too_many_players_is_always_caught(players, territories):
    if players * 3 <= territories:
        return
    settings = _settings(players=players, territories=territories)
    assert any("too many players" in p for p in check(settings))


@hypothesis_settings(max_examples=80, deadline=None)
@given(st.integers(2, 4), st.integers(12, 30), st.integers(0, 40))
def test_regions_never_more_than_territories_passes_or_fails_loudly(players, territories, regions):
    settings = _settings(players=players, territories=territories, regions=regions)
    problems = check(settings)
    if regions >= 1 and regions <= territories:
        assert not any("regions" in p for p in problems)
    else:
        assert any("regions" in p for p in problems)
