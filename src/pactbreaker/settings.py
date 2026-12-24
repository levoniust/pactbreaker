"""Self-describing settings for Pactbreaker.

Every setting a game can use is described here, once: name, group, label, help text, kind,
default, minimum, maximum, choices and whether it is advanced. The setup screen can be built
from `describe()`, and `make()`/`check()` validate what it produces.

Help texts are short and plain, for somebody who never played. `check()` must be able to tell a
setup that cannot work (too many players for the map, no Final Plague and no round limit) from
one that is fine. A setting that is unused (e.g. pact settings with pacts off, or Black Death
numbers with the Black Death off) is not flagged, but anything nonsensical is.
"""

from __future__ import annotations

import math
from dataclasses import fields
from typing import Any

from pactbreaker.model import Settings

SHAPE_CHOICES = ("continent", "islands", "ring", "two_fronts")
WIN_MODE_CHOICES = ("last_standing", "domination", "round_limit")
KINDS = ("int", "float", "bool", "choice")


class Spec:
    """One setting, described. Stored in `SPECS` in the same order as the Settings fields."""

    __slots__ = ("name", "group", "label", "help", "kind", "default", "minimum", "maximum", "choices", "advanced")

    def __init__(
        self,
        name: str,
        group: str,
        label: str,
        help_text: str,
        kind: str,
        default: Any,
        minimum: Any = None,
        maximum: Any = None,
        choices: tuple[str, ...] | None = None,
        advanced: bool = False,
    ):
        if kind not in KINDS:
            raise ValueError(f"unknown kind: {kind!r}")
        if kind == "choice" and not choices:
            raise ValueError(f"a choice setting needs choices: {name}")
        if choices is not None and kind != "choice":
            raise ValueError(f"choices are only for choice settings: {name}")
        self.name = name
        self.group = group
        self.label = label
        self.help = help_text
        self.kind = kind
        self.default = default
        self.minimum = minimum
        self.maximum = maximum
        self.choices = choices
        self.advanced = advanced

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "group": self.group,
            "label": self.label,
            "help": self.help,
            "kind": self.kind,
            "default": self.default,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "choices": list(self.choices) if self.choices is not None else None,
            "advanced": self.advanced,
        }

    def __repr__(self) -> str:
        return f"Spec({self.name})"


def _table() -> list[tuple]:
    """(name, group, label, help, kind, min, max, choices, advanced) in Settings field order."""
    return [
        ("players", "Players", "How many players",
         "How many people and AIs sit at the table, from 2 to 6. Higher: more players, and a bigger map is needed.",
         "int", 2, 6, None, False),
        ("territories", "World", "Lands on the map",
         "How many lands the map has, from 12 to 60. Higher: more lands, and a longer game.",
         "int", 12, 60, None, False),
        ("regions", "World", "Groups of lands",
         "How many groups the lands are split into. Holding every land in a group gives extra armies each round. Higher: more, smaller groups.",
         "int", 1, 60, None, False),
        ("shape", "World", "Map shape",
         "How the map is laid out. Pick a shape below.",
         "choice", None, None, SHAPE_CHOICES, False),
        ("start_armies", "Armies", "Armies on each land at the start",
         "Armies standing on every land when the game begins. Higher: every land starts stronger.",
         "int", 1, 50, None, False),
        ("start_pool", "Armies", "Armies to place yourself at the start",
         "For each land you own at the start, you place this many extra armies yourself before round 1. Higher: more armies to place.",
         "int", 0, 20, None, False),
        ("late_bonus", "Armies", "Extra armies for players who go later",
         "Players later in the turn order get extra starting armies: the 2nd player gets this many, the 3rd gets twice as many, and so on. Higher: later players start stronger.",
         "int", 0, 20, None, True),
        ("duel_handicap", "Armies", "Fewer starting armies for the first player in a duel",
         "Only with two players: the player who goes first places this many fewer starting armies, because going first is an advantage. Higher: the first player starts weaker.",
         "int", 0, 20, None, True),
        ("min_reinforcement", "Armies", "At least this many new armies each round",
         "The smallest number of new armies you get each round, even with few lands. Higher: small armies get more.",
         "int", 1, 50, None, False),
        ("territory_divisor", "Armies", "Lands needed for one new army",
         "One new army for every this many lands you hold, on top of the minimum. Higher: fewer new armies each round.",
         "int", 1, 60, None, False),
        ("escalation_start", "Armies", "Growing armies start in round",
         "From this round on, extra armies grow a little every few rounds. Higher: the extra armies start later. Off turns the growth off.",
         "int", 0, 1000, None, True),
        ("escalation_every", "Armies", "How often the extra armies grow",
         "How many rounds pass between each step where the extra armies grow. Higher: the extra armies grow less often.",
         "int", 1, 100, None, True),
        ("escalation_amount", "Armies", "Extra armies in a growing round",
         "How many extra armies you get in each growing round. Higher: more extra armies.",
         "int", 0, 100, None, True),
        ("attack_dice", "Combat", "Dice for the attacker",
         "How many dice the attacker rolls in each attack, from 1 to 3. Higher: attacks are stronger.",
         "int", 1, 3, None, False),
        ("defend_dice", "Combat", "Dice for the defender",
         "How many dice the defender rolls in each attack, from 1 to 2. Higher: defending is stronger.",
         "int", 1, 2, None, False),
        ("messages_per_turn", "Politics", "Messages in a turn",
         "How many messages the player whose turn it is may send. Higher: more talking. Off turns talking off.",
         "int", 0, 50, None, False),
        ("public_messages_per_turn", "Politics", "Messages everyone can see",
         "How many of those messages may be public, seen by everyone. Higher: more messages for everyone to see.",
         "int", 0, 50, None, False),
        ("message_length", "Politics", "Longest message",
         "The longest a message can be, in letters. Longer messages are cut. Higher: longer messages.",
         "int", 1, 5000, None, False),
        ("talk_question", "Politics", "Ask AIs if they want to talk",
         "Ask every AI at the start of its turn whether it wants to say or offer something first. It may say no. On: AIs talk much more often.",
         "bool", None, None, None, False),
        ("offers_per_pact", "Politics", "Offers about the same pact in a turn",
         "How many pact offers one player can make about the same pact in one turn. Higher: more tries to make the same pact.",
         "int", 1, 20, None, False),
        ("pacts", "Politics", "Pacts",
         "Whether players may make deals with each other. Off: no deals at all.",
         "bool", None, None, None, False),
        ("secret_pacts", "Politics", "Secret pacts",
         "Whether pacts can be secret, kept only between the two players. Off: every pact is public.",
         "bool", None, None, None, False),
        ("stakes", "Politics", "Armies held as security in a pact",
         "Whether players may put armies up as security in a pact. Off: no security armies.",
         "bool", None, None, None, False),
        ("sweeteners", "Politics", "Armies given to sweeten a pact",
         "Whether players may give armies to sweeten a pact. Off: no gifts in pacts.",
         "bool", None, None, None, False),
        ("max_stake", "Politics", "Most armies held as security in one pact",
         "The most armies one player may hold as security in a single pact. Higher: bigger security. No limit turns the cap off.",
         "int", 0, 1000, None, True),
        ("pact_yield", "Politics", "Armies for keeping a ceasefire",
         "Extra armies both partners get at the start of their turn while a public ceasefire between them lasts, from the "
         "round after they signed it. Higher: making peace pays more. Secret ceasefires bring none, or the others would "
         "notice them. 0 turns it off.",
         "int", 0, 3, None, False),
        ("black_death", "Black Death", "The Black Death",
         "Whether the Black Death punishes players who sit still and do not try to win. Off: sitting still costs nothing.",
         "bool", None, None, None, False),
        ("idle_turns", "Black Death", "Idle turns before the Black Death hits",
         "How many turns in a row you may sit still before the Black Death hits. Higher: you may sit still longer.",
         "int", 1, 20, None, False),
        ("plague_first", "Black Death", "Armies taken on the first hit",
         "How many armies the Black Death and the Final Plague take on the first hit. Higher: the first hit hurts more.",
         "int", 1, 1000, None, False),
        ("plague_growth", "Black Death", "How much each hit grows",
         "How many times bigger each further hit is than the one before. Higher: hits grow faster.",
         "int", 2, 10, None, False),
        ("effort_share", "Black Death", "How brave a try must be to count",
         "A turn counts as a real try when you risk close to the biggest risk available. Higher: you must take a bigger risk, so the Black Death hits sooner.",
         "float", None, None, None, True),
        ("final_plague_round", "Black Death", "The Final Plague starts in round",
         "From this round on, the Final Plague takes armies from every player each round. Higher: it starts later. Off turns it off.",
         "int", 0, 1000, None, False),
        ("win_mode", "Ending", "The way to win",
         "How the game ends: last one standing, holding most of the map, or after a fixed number of rounds.",
         "choice", None, None, WIN_MODE_CHOICES, False),
        ("domination_share", "Ending", "Share of the map to win by holding it",
         "The share of the map one player must hold at the end of a round to win by holding it. Higher: harder to win this way.",
         "float", None, None, None, False),
        ("round_limit", "Ending", "Rounds before the best score wins",
         "How many rounds the game lasts before the highest score wins. Higher: the game lasts longer.",
         "int", 0, 1000, None, False),
        ("fog", "World", "Fog of war",
         "You only see army counts on your own lands, lands touching your own, and lands of a pact partner. Everywhere else the count is hidden. On: less scouting, more surprises.",
         "bool", None, None, None, False),
        ("interviews", "Ending", "After-game interviews",
         "When the game is over, each AI at the table is asked once why it won or lost, whom it trusted, and what it would do differently. Off: no interviews are asked.",
         "bool", None, None, None, False),
    ]


def _build_specs() -> dict[str, Spec]:
    specs: dict[str, Spec] = {}
    defaults = Settings()
    for name, group, label, help_text, kind, minimum, maximum, choices, advanced in _table():
        default = getattr(defaults, name)
        if kind in ("int", "float"):
            if not isinstance(default, int) and not isinstance(default, float):
                raise ValueError(f"default of {name} is not a number: {default!r}")
        if kind == "bool" and not isinstance(default, bool):
            raise ValueError(f"default of {name} is not a bool: {default!r}")
        if kind == "choice" and default not in (choices or ()):
            raise ValueError(f"default of {name} is not one of the choices: {default!r}")
        specs[name] = Spec(name, group, label, help_text, kind, default,
                           minimum, maximum, tuple(choices) if choices else None, advanced)
    if set(specs) != {f.name for f in fields(Settings)}:
        raise ValueError("SPECS must cover every Settings field exactly once")
    return specs


SPECS: dict[str, Spec] = _build_specs()


# Presets. Each preset is a dict of changes applied on top of the default settings, so they stay
# short. `standard` is the default settings, unchanged.
PRESETS: dict[str, dict[str, Any]] = {
    "quick": {
        "players": 2,
        "territories": 12,
        "regions": 3,
        "shape": "continent",
        "win_mode": "round_limit",
        "round_limit": 12,
        "final_plague_round": 0,
        "messages_per_turn": 3,
        "public_messages_per_turn": 1,
        "message_length": 400,
    },
    "standard": {},
    "campaign": {
        "players": 5,
        "territories": 30,
        "regions": 6,
        "final_plague_round": 40,
    },
    "pure_strategy": {
        "messages_per_turn": 0,
        "public_messages_per_turn": 0,
        "pacts": False,
        "secret_pacts": False,
        "stakes": False,
        "sweeteners": False,
        "max_stake": 0,
    },
    "snake_pit": {
        "secret_pacts": True,
        "stakes": False,
        "sweeteners": False,
        "max_stake": 0,
    },
    "duel": {
        "players": 2,
        "territories": 12,
        "regions": 3,
    },
}


def _settings_fields() -> set[str]:
    return {f.name for f in fields(Settings)}


def describe() -> list[dict[str, Any]]:
    """Every SPECS entry as a JSON-ready dict, in Settings field order."""
    return [spec.to_dict() for spec in SPECS.values()]


def make(preset: str = "standard", **changes: Any) -> Settings:
    """Build a validated Settings from a preset plus changes.

    Raises ValueError on an unknown preset or field name, or on any problem found by check().
    """
    if preset not in PRESETS:
        raise ValueError(f"unknown preset: {preset!r} (known: {', '.join(sorted(PRESETS))})")
    merged = dict(PRESETS[preset])
    merged.update(changes)
    unknown = set(merged) - _settings_fields()
    if unknown:
        raise ValueError(f"unknown setting(s): {', '.join(sorted(unknown))}")
    settings = Settings(**merged)
    problems = check(settings)
    if problems:
        raise ValueError(f"invalid settings ({preset}): {'; '.join(problems)}")
    return settings


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_float(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def check(settings: Settings) -> list[str]:
    """Problems with these settings, in plain words. Empty list means fine.

    A setting that is unused (e.g. pact settings with pacts off, Black Death numbers with the Black
    Death off) is not flagged, but anything nonsensical is.
    """
    problems: list[str] = []

    def add(message: str) -> None:
        problems.append(message)

    # ---- type and range sanity, field by field
    players = settings.players
    if not _is_int(players):
        add(f"players must be a whole number, got {players!r}")
    elif players < 2:
        add(f"players must be at least 2, got {players}")
    elif players > 6:
        add(f"players may not be more than 6, got {players}")

    territories = settings.territories
    territories_valid = _is_int(territories) and 12 <= territories <= 60
    if not _is_int(territories):
        add(f"territories must be a whole number, got {territories!r}")
    elif territories < 12:
        add(f"a map needs at least 12 territories, got {territories}")
    elif territories > 60:
        add(f"a map may not be more than 60 territories, got {territories}")

    regions = settings.regions
    regions_valid = _is_int(regions) and regions >= 1
    if not _is_int(regions):
        add(f"regions must be a whole number, got {regions!r}")
    elif regions < 1:
        add(f"regions must be at least 1, got {regions}")

    shape = settings.shape
    if not isinstance(shape, str) or shape not in SHAPE_CHOICES:
        add(f"unknown map shape {shape!r}; choose one of {', '.join(SHAPE_CHOICES)}")

    start_armies = settings.start_armies
    if not _is_int(start_armies):
        add(f"start_armies must be a whole number, got {start_armies!r}")
    elif start_armies < 1:
        add(f"start_armies must be at least 1, got {start_armies}")

    start_pool = settings.start_pool
    if not _is_int(start_pool):
        add(f"start_pool must be a whole number, got {start_pool!r}")
    elif start_pool < 0:
        add(f"start_pool may not be negative, got {start_pool}")

    if not _is_int(settings.duel_handicap):
        add(f"duel_handicap must be a whole number, got {settings.duel_handicap!r}")
    elif settings.duel_handicap < 0:
        add(f"duel_handicap may not be negative, got {settings.duel_handicap}")
    late_bonus = settings.late_bonus
    if not _is_int(late_bonus):
        add(f"late_bonus must be a whole number, got {late_bonus!r}")
    elif late_bonus < 0:
        add(f"late_bonus may not be negative, got {late_bonus}")

    min_reinforcement = settings.min_reinforcement
    if not _is_int(min_reinforcement):
        add(f"min_reinforcement must be a whole number, got {min_reinforcement!r}")
    elif min_reinforcement < 1:
        add(f"min_reinforcement must be at least 1, got {min_reinforcement}")

    territory_divisor = settings.territory_divisor
    if not _is_int(territory_divisor):
        add(f"territory_divisor must be a whole number, got {territory_divisor!r}")
    elif territory_divisor < 1:
        add(f"territory_divisor must be at least 1, got {territory_divisor}")

    esc_start = settings.escalation_start
    esc_start_valid = _is_int(esc_start)
    if not esc_start_valid:
        add(f"escalation_start must be a whole number, got {esc_start!r}")
    elif esc_start < 0:
        add(f"escalation_start may not be negative, got {esc_start}")

    esc_every = settings.escalation_every
    if not _is_int(esc_every):
        add(f"escalation_every must be a whole number, got {esc_every!r}")
    elif esc_every < 0:
        add(f"escalation_every may not be negative, got {esc_every}")
    elif esc_start_valid and esc_start > 0 and esc_every < 1:
        add(f"escalation is on, but escalation_every must be at least 1, got {esc_every}")

    esc_amount = settings.escalation_amount
    if not _is_int(esc_amount):
        add(f"escalation_amount must be a whole number, got {esc_amount!r}")
    elif esc_amount < 0:
        add(f"escalation_amount may not be negative, got {esc_amount}")
    elif esc_start_valid and esc_start > 0 and esc_amount < 1:
        add("escalation is on, but the escalation amount is 0 — the bonus would never grow")

    attack_dice = settings.attack_dice
    if not _is_int(attack_dice):
        add(f"attack_dice must be a whole number, got {attack_dice!r}")
    elif not 1 <= attack_dice <= 3:
        add(f"attack_dice must be between 1 and 3, got {attack_dice}")

    defend_dice = settings.defend_dice
    if not _is_int(defend_dice):
        add(f"defend_dice must be a whole number, got {defend_dice!r}")
    elif not 1 <= defend_dice <= 2:
        add(f"defend_dice must be between 1 and 2, got {defend_dice}")

    messages = settings.messages_per_turn
    messages_valid = _is_int(messages) and messages >= 0
    if not _is_int(messages):
        add(f"messages_per_turn must be a whole number, got {messages!r}")
    elif messages < 0:
        add(f"messages_per_turn may not be negative, got {messages}")

    public = settings.public_messages_per_turn
    if not _is_int(public):
        add(f"public_messages_per_turn must be a whole number, got {public!r}")
    elif public < 0:
        add(f"public_messages_per_turn may not be negative, got {public}")
    elif messages_valid and public > messages:
        add(f"public_messages_per_turn ({public}) cannot be more than messages_per_turn ({messages})")

    message_length = settings.message_length
    if messages_valid and messages > 0:
        if not _is_int(message_length):
            add(f"message_length must be a whole number, got {message_length!r}")
        elif message_length < 1:
            add(f"message_length must be at least 1, got {message_length}")

    offers = settings.offers_per_pact
    pacts = settings.pacts
    pacts_valid = isinstance(pacts, bool)
    if not pacts_valid:
        add(f"pacts must be on or off, got {pacts!r}")
    elif not _is_int(offers):
        add(f"offers_per_pact must be a whole number, got {offers!r}")
    elif pacts and offers < 1:
        add(f"offers_per_pact must be at least 1 with pacts on, got {offers}")

    for flag, what in ((settings.secret_pacts, "secret_pacts"), (settings.stakes, "stakes"), (settings.sweeteners, "sweeteners"),
                       (settings.talk_question, "talk_question"), (settings.fog, "fog"), (settings.interviews, "interviews")):
        if not isinstance(flag, bool):
            add(f"{what} must be on or off, got {flag!r}")

    max_stake = settings.max_stake
    if not _is_int(max_stake):
        add(f"max_stake must be a whole number, got {max_stake!r}")
    elif max_stake < 0:
        add(f"max_stake may not be negative, got {max_stake}")

    pact_yield = getattr(settings, "pact_yield", 0)
    if not _is_int(pact_yield):
        add(f"pact_yield must be a whole number, got {pact_yield!r}")
    elif pact_yield < 0:
        add(f"pact_yield may not be negative, got {pact_yield}")
    elif pact_yield > 3:
        add(f"pact_yield may not be more than 3, got {pact_yield}")

    black_death = settings.black_death
    black_death_valid = isinstance(black_death, bool)
    black_death_on = black_death_valid and black_death is True
    if not black_death_valid:
        add(f"black_death must be on or off, got {black_death!r}")

    idle_turns = settings.idle_turns
    idle_turns_valid = _is_int(idle_turns)
    if not idle_turns_valid:
        add(f"idle_turns must be a whole number, got {idle_turns!r}")
    elif idle_turns < 0:
        add(f"idle_turns may not be negative, got {idle_turns}")

    plague_first = settings.plague_first
    plague_first_valid = _is_int(plague_first)
    if not plague_first_valid:
        add(f"plague_first must be a whole number, got {plague_first!r}")

    plague_growth = settings.plague_growth
    plague_growth_valid = _is_int(plague_growth)
    if not plague_growth_valid:
        add(f"plague_growth must be a whole number, got {plague_growth!r}")

    effort_share = settings.effort_share
    effort_share_valid = _is_float(effort_share)
    if not effort_share_valid:
        add(f"effort_share must be a real number, got {effort_share!r}")

    final_plague_round = settings.final_plague_round
    final_plague_valid = _is_int(final_plague_round)
    if not final_plague_valid:
        add(f"final_plague_round must be a whole number, got {final_plague_round!r}")
    elif final_plague_round < 0:
        add(f"final_plague_round may not be negative, got {final_plague_round}")

    final_plague_on = final_plague_valid and final_plague_round >= 1
    plague_on = final_plague_on or black_death_on

    if plague_on and plague_first_valid and plague_first < 1:
        add(f"plague_first must be at least 1, got {plague_first}")
    if plague_on and plague_growth_valid and plague_growth < 2:
        add(f"plague_growth must be at least 2 to keep the plague growing, got {plague_growth}")
    if black_death_on and idle_turns_valid and idle_turns < 1:
        add(f"idle_turns must be at least 1 with the Black Death on, got {idle_turns}")
    if black_death_on and effort_share_valid and not 0 < effort_share <= 1:
        add(f"effort_share must be greater than 0 and at most 1, got {effort_share}")

    win_mode = settings.win_mode
    win_mode_valid = isinstance(win_mode, str) and win_mode in WIN_MODE_CHOICES
    if not win_mode_valid:
        add(f"unknown way to win {win_mode!r}; choose one of {', '.join(WIN_MODE_CHOICES)}")

    domination_share = settings.domination_share
    if not _is_float(domination_share):
        add(f"domination_share must be a real number, got {domination_share!r}")
    elif win_mode == "domination" and not 0 < domination_share <= 1:
        add(f"domination_share must be greater than 0 and at most 1, got {domination_share}")

    round_limit = settings.round_limit
    round_limit_valid = _is_int(round_limit)
    if not round_limit_valid:
        add(f"round_limit must be a whole number, got {round_limit!r}")
    elif round_limit < 0:
        add(f"round_limit may not be negative, got {round_limit}")
    elif win_mode == "round_limit" and round_limit < 1:
        add("round limit is a way to win, but round_limit is 0 — the game could never end by it")

    for spec in SPECS.values():  # huge numbers would only make the game slow or endless
        value = getattr(settings, spec.name)
        if spec.name not in ("players", "territories", "regions") and _is_int(value) and spec.kind == "int":
            if spec.maximum is not None and value > spec.maximum and spec.name not in ("attack_dice", "defend_dice"):
                add(f"{spec.name} may not be more than {spec.maximum}, got {value}")

    # ---- cross-field checks
    if regions_valid and territories_valid and regions > territories:
        add(f"regions ({regions}) may not be more than territories ({territories}); every region needs a territory")

    if _is_int(players) and _is_int(territories) and players >= 2 and territories >= 12 and players * 3 > territories:
        add(f"too many players for the map: {players} players need at least 3 territories each ({players * 3}), but the map has {territories}")

    if pacts_valid and pacts is True and messages_valid and messages <= 0:
        add("pacts are on but messages are off — offers are made by talk, so no pact could ever be made")

    round_limit_on = win_mode == "round_limit" and round_limit_valid and round_limit >= 1
    plague_on_now = final_plague_valid and final_plague_round >= 1
    if not plague_on_now and not round_limit_on:
        add(
            "no Final Plague and no round limit: the game could go on forever — "
            "set a Final Plague round, or choose the round-limit ending with a round limit"
        )

    return problems
