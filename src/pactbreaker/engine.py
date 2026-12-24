"""Game engine: ties odds, pacts, talk, plague and victory together.

Only this module changes state through actions. A refused action changes
nothing: work happens on a deep copy and is swapped in only on success.
"""

from __future__ import annotations

import copy
from collections import deque

from . import odds, pacts, plague, talk, victory
from .model import GameState, Phase, Player, RuleError, Settings, Turn, WorldMap
from .views import fog_clear_to


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def reinforcement(state: GameState, seat: int) -> int:
    """Armies due for `seat` from territories, regions, escalation and pact yield, without reserve."""
    if not _is_int(seat) or not 0 <= seat < len(state.players):
        raise RuleError("bad_seat", f"unknown seat {seat!r}")
    settings = state.settings
    owned = state.owned(seat)
    if settings.territory_divisor and settings.territory_divisor > 0:
        due = max(settings.min_reinforcement, len(owned) // settings.territory_divisor)
    else:
        due = settings.min_reinforcement
    for region in state.world.regions:
        members = state.world.region_members(region.id)
        if members and all(state.owner[t] == seat for t in members):
            due += region.bonus
    if settings.escalation_start and settings.escalation_start > 0 and state.round >= settings.escalation_start:
        every = settings.escalation_every if settings.escalation_every > 0 else 1
        due += settings.escalation_amount * ((state.round - settings.escalation_start) // every + 1)
    due += pacts.ceasefire_yield(state, seat)
    return due


_FIELDS = {
    "place": {"type", "placements"},
    "message": {"type", "to", "text"},
    "reply": {"type", "id", "text"},
    "offer": {"type", "to", "terms", "sources", "text"},
    "answer": {"type", "id", "answer", "sources", "terms", "text"},
    "attack": {"type", "from", "to", "stop_when_armies_left", "advance"},
    "end_attacks": {"type"},
    "move": {"type", "from", "to", "armies"},
    "end_turn": {"type"},
}


# event types that carry army numbers; with fog of war each is marked with the seats allowed to see them
_FOG_NUMBER_TYPES = frozenset({
    "game_started", "turn_started", "placed", "attack_started", "roll", "conquered", "attack_ended",
    "moved", "armies_left", "black_death", "final_plague",
})


def _fog_clear_to(type: str, data: dict, state: GameState, owners: list) -> list:
    """Who may see the army numbers of an event: one list of seats, or one per listed land where an event names several.
    `owners` is who held each land before the event: who has just lost the last one is as good as knocked out and sees
    everything, and who has lost a land to the plague sees that loss."""
    out = [p.seat for p in state.players if not p.alive or p.seat not in state.owner]
    if type == "turn_started":  # the active seat's own armies and chances, no land
        return sorted({state.turn.seat, *out})
    if type in ("attack_started", "roll", "conquered", "attack_ended", "moved"):
        return sorted({*fog_clear_to(state, [data["from"], data["to"]]), *out})
    if type == "game_started":
        lands = range(len(state.armies))
    elif type == "placed":
        lands = [p["territory"] for p in data["placements"]]
    else:  # armies_left, black_death, final_plague
        lands = [t for t, _ in data["territories"]]
    return [sorted({*fog_clear_to(state, [t]), *out, *([] if owners[t] is None else [owners[t]])}) for t in lands]


def _make_emit(state: GameState, events: list[dict]):
    fog = bool(getattr(state.settings, "fog", False))
    owners = list(state.owner)

    def emit(type, data, visible_to=None):  # noqa: A002 - contract name
        event = {
            "no": len(events) + 1,
            "round": state.round,
            "turn_no": state.turn_no,
            "seat": state.turn.seat,
            "type": type,
            "visible_to": list(visible_to) if isinstance(visible_to, list) else visible_to,
            "data": copy.deepcopy(data),
        }
        if fog and type in _FOG_NUMBER_TYPES:
            event["clear_to"] = _fog_clear_to(type, data, state, owners if len(owners) == len(state.owner) else state.owner)
        owners[:] = state.owner
        events.append(event)
        return event

    return emit


def _shuffle(values: list, dice) -> list:
    for i in range(len(values) - 1, 0, -1):
        j = dice.below(i + 1)
        values[i], values[j] = values[j], values[i]
    return values


def _living_in_order(state: GameState) -> list[int]:
    return [seat for seat in state.order if state.players[seat].alive]


def _next_living_after(state: GameState, seat: int) -> int | None:
    """The next living player of this round; `seat` itself may just have died of the plague."""
    later = state.order[state.order.index(seat) + 1:]
    return next((s for s in later if state.players[s].alive), None)


def _first_living(state: GameState) -> int | None:
    living = _living_in_order(state)
    return living[0] if living else None


class Game:
    def __init__(self, state: GameState, dice, events: list[dict] | None = None):
        self.state = state
        self.dice = dice
        self.events = list(events) if events else []

    @classmethod
    def new(
        cls,
        settings: Settings,
        world: WorldMap,
        dice,
        names: list[str],
        order: list[int] | None = None,
        owner: list[int | None] | None = None,
    ) -> Game:
        """Start a game. Deals territories with `dice` when `owner` is None."""
        if dice is None:
            raise RuleError("no_dice", "a dice object is required")
        if not names or not isinstance(names, (list, tuple)) or not all(isinstance(n, str) for n in names):
            raise RuleError("bad_names", "names must be a non-empty list of strings")
        if not world.territories:
            raise RuleError("bad_world", "world has no territories")
        for field in ("start_armies", "start_pool", "late_bonus", "duel_handicap"):
            value = getattr(settings, field)
            if not _is_int(value) or value < 0:
                raise RuleError("bad_settings", f"{field} must be a non-negative int")
        num_players = len(names)
        if num_players != settings.players:
            raise RuleError("bad_names", f"{settings.players} names needed, got {num_players}")
        n = len(world.territories)
        if order is not None:
            if (
                not isinstance(order, (list, tuple))
                or len(order) != num_players
                or not all(_is_int(s) for s in order)
                or set(order) != set(range(num_players))
            ):
                raise RuleError("bad_order", "order must be a permutation of the seats")
            order_list = list(order)
        else:
            order_list = _shuffle(list(range(num_players)), dice)
        if owner is not None:
            if (
                not isinstance(owner, (list, tuple))
                or len(owner) != n
                or not all(v is None or (_is_int(v) and 0 <= v < num_players) for v in owner)
            ):
                raise RuleError("bad_owner", "owner must have one entry per territory")
            if set(range(num_players)) - set(owner):
                raise RuleError("bad_owner", "every player needs at least one territory")
            owner_list = list(owner)
        else:
            base = n // num_players
            if base < 1:
                raise RuleError("bad_world", "not enough territories for every player")
            shuffled = _shuffle(list(range(n)), dice)
            owner_list: list[int | None] = [None] * n
            for pos, seat in enumerate(order_list):
                for k in range(base):
                    owner_list[shuffled[pos * base + k]] = seat
        armies = [settings.start_armies if o is not None else 0 for o in owner_list]
        players = [Player(seat=i, name=names[i]) for i in range(num_players)]
        state = GameState(
            settings=settings,
            world=world,
            players=players,
            order=order_list,
            owner=owner_list,
            armies=armies,
            turn=Turn(seat=order_list[0]),
            phase=Phase.PLACEMENT,
            round=1,
            turn_no=0,
        )
        game = cls(state, dice, [])
        emit = _make_emit(state, game.events)
        emit(
            "game_started",
            {"order": list(order_list), "owner": list(owner_list), "armies": list(armies), "names": list(names),
             "fingerprint": dice.fingerprint() if hasattr(dice, "fingerprint") else None},
            None,
        )
        game._placement_from(state, emit, 0, first=True)
        return game

    # -- internal turn helpers (operate on a working state) ----------------

    def _start_turn(self, state: GameState, emit, seat: int, phase: Phase, first: bool = False) -> None:
        if not first:
            state.turn_no += 1
        state.phase = phase
        if phase == Phase.PLACEMENT:
            due = self._pool_due(state, state.order.index(seat))
            state.turn = Turn(seat=seat, armies_due=due)
            emit("turn_started", {"armies_due": due, "best_chance": 0.0}, None)
        else:
            player = state.players[seat]
            due = player.reserve + reinforcement(state, seat)
            player.reserve = 0
            state.turn = Turn(seat=seat, armies_due=due)
            plague.start_turn(state, seat)
            emit("turn_started", {"armies_due": due, "best_chance": state.turn.best_chance}, None)

    @staticmethod
    def _pool_due(state: GameState, position: int) -> int:
        """Starting armies to place for the player at this position in the turn order."""
        rules = state.settings
        due = rules.start_pool * len(state.owned(state.order[position])) + rules.late_bonus * position
        if len(state.order) == 2 and position == 0:
            due -= rules.duel_handicap
        return max(0, due)

    def _placement_from(self, state: GameState, emit, position: int, first: bool = False) -> None:
        """The next starting placement from `position` in the order on, or round 1. Who has nothing to place is skipped."""
        for pos in range(position, len(state.order)):
            seat = state.order[pos]
            if self._pool_due(state, pos) > 0:
                self._start_turn(state, emit, seat, Phase.PLACEMENT, first=first)
                return
        self._start_turn(state, emit, state.order[0], Phase.REINFORCE, first=first)

    def _advance_after_placement(self, state: GameState, emit) -> None:
        self._placement_from(state, emit, state.order.index(state.turn.seat) + 1)

    def _end_turn_sequence(self, state: GameState, emit) -> bool:
        """plague, pacts, turn_ended, eliminations, check_end, then next turn/round."""
        seat = state.turn.seat
        plague.end_turn(state, seat, self.dice, emit)
        pacts.on_turn_end(state, seat, emit)
        emit(
            "turn_ended",
            {
                "idle": state.players[seat].idle_streak > 0,
                "idle_streak": state.players[seat].idle_streak,
                "next_loss": plague.next_loss(state, seat),
            },
            None,
        )
        for other in list(state.order):
            if state.players[other].alive and not state.owned(other):
                victory.eliminate_if_empty(state, other, None, emit)  # lost the last land to the plague
        if victory.check_end(state, emit, round_end=False):
            return True
        nxt = _next_living_after(state, seat)
        if nxt is not None:
            self._start_turn(state, emit, nxt, Phase.REINFORCE)
            return False
        pacts.on_round_end(state, emit)
        if victory.check_end(state, emit, round_end=True):
            return True
        settings = state.settings
        if settings.final_plague_round and settings.final_plague_round > 0 and state.round >= settings.final_plague_round:
            before = {s: (len(state.owned(s)), state.total_armies(s)) for s in state.alive()}
            plague.final_plague(state, self.dice, emit)
            victory.eliminate_many(state, before, emit)
            if victory.check_end(state, emit, round_end=False):
                return True
        emit("round_ended", {"round": state.round}, None)
        state.round += 1
        first = _first_living(state)
        if first is not None:
            self._start_turn(state, emit, first, Phase.REINFORCE)
        return False

    def _most_threatened(self, state: GameState, seat: int, due: int) -> int | None:
        """Where the fallback puts its armies: the own territory with the strongest foreign neighbour compared to
        itself, but not one where they would break a shared-border pact, unless there is no other."""
        capped: dict[int, int] = {}  # several pacts may name one land: the smallest number counts
        for p in state.active_pacts(seat):
            if p.terms.get("kind") == "shared_border":
                for t in pacts.border_lands(p):
                    capped[t] = min(p.terms["max_armies"], capped.get(t, p.terms["max_armies"]))

        def rank(t: int) -> tuple:
            gaps = [state.armies[n] - state.armies[t] for n in state.world.neighbours(t) if state.owner[n] != seat]
            breaks = t in capped and state.armies[t] + due > capped[t]
            return (breaks, not gaps, -max(gaps, default=0), t)

        return min(state.owned(seat), key=rank, default=None)

    # -- atomic wrapper -----------------------------------------------------

    def _dice_snapshot(self):
        try:
            return copy.deepcopy(self.dice)
        except Exception:
            return None

    def _restore_dice(self, snapshot) -> None:
        if snapshot is None:
            return
        try:
            self.dice.__dict__.clear()
            self.dice.__dict__.update(copy.deepcopy(snapshot.__dict__))
        except Exception:
            try:
                self.dice = copy.deepcopy(snapshot)
            except Exception:
                pass

    def checkpoint(self):
        """Remember the game as it is, so a failed save can put it back exactly.

        The engine replaces state and events (it never changes them in place), so keeping the two
        references is enough for those; the dice change in place, so their position is snapshotted."""
        return (self.state, self.events, self._dice_snapshot())

    def restore(self, mark) -> None:
        """Put the game back to what checkpoint() remembered: the same state, events and dice."""
        state, events, dice = mark
        self.state = state
        self.events = events
        self._restore_dice(dice)

    def _run_atomic(self, fn) -> list[dict]:
        old_len = len(self.events)
        fixed = {id(self.state.world): self.state.world, id(self.state.settings): self.state.settings}
        # a finished pact never changes again either; without this, every move would copy the whole history
        fixed.update({id(pact): pact for pact in self.state.pacts if pact.status != "active"})
        fixed[id(self.state.owner)], fixed[id(self.state.armies)] = list(self.state.owner), list(self.state.armies)
        working = copy.deepcopy(self.state, fixed)  # map, settings and finished pacts are shared
        tentative = list(self.events)
        emit = _make_emit(working, tentative)
        snapshot = self._dice_snapshot()
        try:
            fn(working, emit)
            if working.phase == Phase.OVER and hasattr(self.dice, "key"):
                # now everybody can check that every roll came from the key promised at the start
                emit("dice_revealed", {"key": self.dice.key.hex(), "fingerprint": self.dice.fingerprint()}, None)
        except Exception:
            self._restore_dice(snapshot)
            raise
        self.state = working
        self.events = tentative
        return copy.deepcopy(tentative[old_len:])  # a caller must not be able to change the history

    # -- public API ----------------------------------------------------------

    def act(self, seat: int, action: dict) -> list[dict]:
        """Apply one action, or raise RuleError with nothing changed."""
        return self._run_atomic(lambda state, emit: self._act(state, emit, seat, action))

    def _act(self, state: GameState, emit, seat: int, action: dict) -> None:
        if not _is_int(seat) or not 0 <= seat < len(state.players):
            raise RuleError("bad_seat", f"unknown seat {seat!r}")
        if not state.players[seat].alive:
            raise RuleError("dead", f"seat {seat} is eliminated")
        if not isinstance(action, dict) or not isinstance(action.get("type"), str):
            raise RuleError("bad_action", "action must be a dict with a string type")
        if state.phase == Phase.OVER:
            raise RuleError("game_over", "the game is over")
        kind = action["type"]
        extra = set(action) - _FIELDS.get(kind, set(action))
        if extra:  # say so instead of ignoring a mistyped field
            raise RuleError("unknown_field", f"{kind} has no field {sorted(map(str, extra))[0][:40]!r}")
        if state.turn.open:
            if kind not in ("reply", "answer"):
                raise RuleError("open_talk", "only reply and answer are allowed while talk is open")
            self._act_talk_reply(state, emit, seat, action)
            return
        if kind in ("reply", "answer"):
            raise RuleError("no_open_talk", "no open talk to answer")
        if seat != state.turn.seat:
            raise RuleError("not_active", "only the active player can act")
        if kind == "place":
            self._act_place(state, emit, seat, action)
        elif kind == "attack":
            self._act_attack(state, emit, seat, action)
        elif kind == "end_attacks":
            if state.phase != Phase.ATTACK:
                raise RuleError("bad_phase", "end_attacks is only allowed in ATTACK")
            state.phase = Phase.MOVE
        elif kind == "move":
            self._act_move(state, emit, seat, action)
        elif kind == "end_turn":
            if state.phase not in (Phase.ATTACK, Phase.MOVE):
                raise RuleError("bad_phase", "end_turn is only allowed in ATTACK or MOVE")
            self._end_turn_sequence(state, emit)
        elif kind == "message":
            self._act_message(state, emit, seat, action)
        elif kind == "offer":
            self._act_offer(state, emit, seat, action)
        else:
            raise RuleError("unknown_action", f"unknown action type {kind!r}")

    def _act_place(self, state: GameState, emit, seat: int, action: dict) -> None:
        if state.phase not in (Phase.PLACEMENT, Phase.REINFORCE):
            raise RuleError("bad_phase", "place is only allowed in PLACEMENT or REINFORCE")
        placements = action.get("placements")
        if not isinstance(placements, list):
            raise RuleError("bad_placements", "placements must be a list")
        seen: set[int] = set()
        total = 0
        normalised: list[dict] = []
        for entry in placements:
            if not isinstance(entry, dict) or not _is_int(entry.get("territory")) or not _is_int(entry.get("armies")):
                raise RuleError("bad_placements", "each placement needs int territory and armies")
            extra = set(entry) - {"territory", "armies"}
            if extra:
                raise RuleError("unknown_field", f"a placement has no field {sorted(map(str, extra))[0][:40]!r}")
            territory, armies = entry["territory"], entry["armies"]
            if not 0 <= territory < len(state.armies):
                raise RuleError("bad_territory", f"unknown territory {territory!r}")
            if armies < 1:
                raise RuleError("bad_placements", "placement armies must be at least 1")
            if territory in seen:
                raise RuleError("bad_placements", f"territory {territory} placed twice")
            if state.owner[territory] != seat:
                raise RuleError("not_owned", f"territory {territory} is not owned by seat {seat}")
            seen.add(territory)
            total += armies
            normalised.append({"territory": territory, "armies": armies})
        if not normalised and state.turn.armies_due == 0:
            pass
        elif total != state.turn.armies_due:
            raise RuleError("wrong_total", f"{total} armies placed, {state.turn.armies_due} due: the sum must be exactly {state.turn.armies_due}")
        for entry in normalised:
            state.armies[entry["territory"]] += entry["armies"]
        emit("placed", {"placements": normalised}, None)
        if state.phase == Phase.PLACEMENT:
            self._advance_after_placement(state, emit)
        else:
            state.phase = Phase.ATTACK

    def _act_attack(self, state: GameState, emit, seat: int, action: dict) -> None:
        if state.phase != Phase.ATTACK:
            raise RuleError("bad_phase", "attack is only allowed in ATTACK")
        src, dst = action.get("from"), action.get("to")
        if not _is_int(src) or not _is_int(dst):
            raise RuleError("bad_attack", "attack needs int from and to")
        if not (0 <= src < len(state.armies)) or not (0 <= dst < len(state.armies)):
            raise RuleError("bad_territory", "unknown territory in attack")
        stop_when = action.get("stop_when_armies_left", 1)
        if not _is_int(stop_when) or stop_when < 1:
            raise RuleError("bad_attack", "stop_when_armies_left must be an int >= 1")
        advance = action.get("advance")
        if advance is not None and (not _is_int(advance) or advance < 1):
            raise RuleError("bad_attack", "advance must be an int >= 1")
        if state.owner[src] != seat:
            raise RuleError("not_owned", f"territory {src} is not owned by seat {seat}")
        if dst not in state.world.neighbours(src):
            raise RuleError("not_adjacent", f"{dst} is not next to {src}")
        if state.owner[dst] == seat:
            raise RuleError("own_target", "cannot attack a territory you own")
        if state.free_armies(src) < 1:
            raise RuleError("no_free_armies", self._stays(state, src))
        if state.armies[src] <= stop_when:
            raise RuleError("no_free_armies", "armies[from] is already at stop_when_armies_left")
        defender = state.owner[dst]
        free_before = state.free_armies(src)
        defenders_before = state.armies[dst]
        plague.before_attack(state, seat, defender)
        emit(
            "attack_started",
            {
                "from": src,
                "to": dst,
                "attacker": seat,
                "defender": defender,
                "armies": state.armies[src],
                "defenders": defenders_before,
            },
            None,
        )
        if defender is not None:
            pacts.on_attack(state, seat, defender, emit)
        if state.owner[dst] is None and defenders_before == 0:
            self._attack_empty(state, emit, seat, src, dst, stop_when, advance, free_before)
            return
        lost = killed = 0
        captured = False
        last_dice = 0
        while state.owner[dst] == defender and defender is not None:
            if state.armies[src] <= stop_when or state.free_armies(src) <= 0 or state.armies[dst] <= 0:
                break
            a_count = min(state.settings.attack_dice, state.free_armies(src))
            d_count = min(state.settings.defend_dice, state.armies[dst])
            if a_count <= 0 or d_count <= 0:
                break
            # where in the dice stream this roll starts: with the key, revealed at the end, everybody can check it
            place = {"position": self.dice.position} if hasattr(self.dice, "position") else {}
            attack_rolls = sorted(self.dice.roll(a_count), reverse=True)
            defend_rolls = sorted(self.dice.roll(d_count), reverse=True)
            attack_loss = defend_loss = 0
            for a_die, d_die in zip(attack_rolls, defend_rolls):
                if a_die > d_die:
                    defend_loss += 1
                else:
                    attack_loss += 1
            state.armies[src] -= attack_loss
            state.armies[dst] -= defend_loss
            lost += attack_loss
            killed += defend_loss
            last_dice = a_count
            emit(
                "roll",
                {"from": src, "to": dst, "attack": attack_rolls, "defend": defend_rolls,
                 "attack_loss": attack_loss, "defend_loss": defend_loss, **place},
                None,
            )
            if state.armies[dst] == 0:
                free_after = state.free_armies(src)
                minimum = min(last_dice, free_after)
                if advance is None:
                    advance_n = free_after
                else:
                    # moved into the allowed range, never refused: a refusal after the dice would tell the player
                    # that the attack is going to succeed
                    advance_n = max(minimum, min(advance, free_after))
                state.owner[dst] = seat
                state.armies[src] -= advance_n
                state.armies[dst] = advance_n
                captured = True
                emit("conquered", {"from": src, "to": dst, "armies": advance_n, "previous_owner": defender}, None)
                break
        self._finish_attack(state, emit, seat, src, dst, defender, free_before, defenders_before, lost, killed, captured)

    def _attack_empty(self, state: GameState, emit, seat: int, src: int, dst: int, stop_when: int, advance, free_before: int) -> None:
        if state.armies[src] <= stop_when:
            raise RuleError("no_free_armies", "armies[from] is already at stop_when_armies_left")
        free_now = state.free_armies(src)
        if free_now < 1:
            raise RuleError("no_free_armies", self._stays(state, src))
        if advance is None:
            advance_n = free_now
        else:
            advance_n = min(advance, free_now)
        state.owner[dst] = seat
        state.armies[src] -= advance_n
        state.armies[dst] = advance_n
        emit("conquered", {"from": src, "to": dst, "armies": advance_n, "previous_owner": None}, None)
        self._finish_attack(state, emit, seat, src, dst, None, free_before, 0, 0, 0, True)

    def _finish_attack(self, state, emit, seat, src, dst, defender, free_before, defenders_before, lost, killed, captured):
        chance = plague.record_attack(state, defender, free_before, defenders_before, lost, captured)
        if captured:
            pacts.on_captured(state, dst)
            plague.record_reach(state, seat)  # the new land may lie beside the target of a pact
        emit(
            "attack_ended",
            {
                "from": src,
                "to": dst,
                "lost": lost,
                "killed": killed,
                "captured": captured,
                "chance": chance,
                "turn_chance": plague.turn_chance(state),
                "needed": plague.needed(state),
                "real_try": plague.real_try(state),
            },
            None,
        )
        if captured and defender is not None and not state.owned(defender):
            for pact in state.active_pacts(seat):  # whoever takes out the target has certainly tried
                if pact.terms.get("kind") == "joint_target" and pact.terms.get("target") == defender:
                    if seat not in pact.tried:
                        pact.tried.append(seat)
            victory.eliminate_if_empty(state, defender, seat, emit)
            victory.check_end(state, emit, round_end=False)

    @staticmethod
    def _stays(state: GameState, src: int) -> str:
        """Why no more armies can leave: a player (often a model) must be able to correct itself from this."""
        held = state.reserved(src)
        why = f" and {held} reserved for a pact" if held else ""
        return (f"territory {src} has {state.armies[src]} armies, 1 must always stay{why}, "
                f"so {max(0, state.free_armies(src))} can leave it")

    def _act_move(self, state: GameState, emit, seat: int, action: dict) -> None:
        if state.phase != Phase.MOVE:
            raise RuleError("bad_phase", "move is only allowed in MOVE")
        src, dst, armies = action.get("from"), action.get("to"), action.get("armies")
        if not _is_int(src) or not _is_int(dst) or not _is_int(armies):
            raise RuleError("bad_move", "move needs int from, to and armies")
        if not (0 <= src < len(state.armies)) or not (0 <= dst < len(state.armies)):
            raise RuleError("bad_territory", "unknown territory in move")
        if src == dst:
            raise RuleError("bad_move", "a move needs two different territories")
        if state.owner[src] != seat or state.owner[dst] != seat:
            raise RuleError("not_owned", "both move endpoints must be owned by you")
        if armies < 1 or armies > state.free_armies(src):
            raise RuleError("bad_move", self._stays(state, src))
        # Path through own territories (direct neighbours are the special case).
        seen = {src}
        queue = deque([src])
        reachable = False
        while queue and not reachable:
            current = queue.popleft()
            for neighbour in state.world.neighbours(current):
                if neighbour == dst:
                    reachable = True
                    break
                if state.owner[neighbour] == seat and neighbour not in seen:
                    seen.add(neighbour)
                    queue.append(neighbour)
        if not reachable:
            raise RuleError("no_path", "no path through own territories")
        state.armies[src] -= armies
        state.armies[dst] += armies
        emit("moved", {"from": src, "to": dst, "armies": armies}, None)
        self._end_turn_sequence(state, emit)  # the one move is the last thing in a turn

    def _act_message(self, state: GameState, emit, seat: int, action: dict) -> None:
        if state.phase not in (Phase.REINFORCE, Phase.ATTACK, Phase.MOVE):
            raise RuleError("bad_phase", "message is only allowed in REINFORCE, ATTACK or MOVE")
        to = action.get("to")
        text = action.get("text")
        if to != "all" and (not _is_int(to) or not 0 <= to < len(state.players) or to == seat):
            raise RuleError("bad_recipient", "message 'to' must be another seat or 'all'")
        if isinstance(to, int) and not state.players[to].alive:
            raise RuleError("bad_recipient", "recipient is eliminated")
        if not isinstance(text, str):
            raise RuleError("bad_message", "message text must be a string")
        talk.send_message(state, seat, to, text, emit)

    def _act_offer(self, state: GameState, emit, seat: int, action: dict) -> None:
        if state.phase not in (Phase.REINFORCE, Phase.ATTACK, Phase.MOVE):
            raise RuleError("bad_phase", "offer is only allowed in REINFORCE, ATTACK or MOVE")
        if not state.settings.pacts:
            raise RuleError("pacts_off", "pacts are disabled")
        to = action.get("to")
        if not _is_int(to) or not 0 <= to < len(state.players) or to == seat:
            raise RuleError("bad_recipient", "offer 'to' must be another seat")
        if not state.players[to].alive:
            raise RuleError("bad_recipient", "recipient is eliminated")
        if not isinstance(action.get("terms"), dict) or not isinstance(action.get("sources"), list):
            raise RuleError("bad_offer", "offer needs terms (dict) and sources (list)")
        text = action.get("text")
        if text is not None and not isinstance(text, str):
            raise RuleError("bad_offer", "offer text must be a string or null")
        talk.make_offer(state, seat, to, action["terms"], action["sources"], text, emit)

    def _act_talk_reply(self, state: GameState, emit, seat: int, action: dict) -> None:
        kind = action["type"]
        talk_id = action.get("id")
        if not _is_int(talk_id):
            raise RuleError("bad_talk", "reply/answer needs an int id")
        if kind == "reply":
            text = action.get("text")
            if text is not None and not isinstance(text, str):
                raise RuleError("bad_reply", "reply text must be a string or null")
            if not any(e.get("id") == talk_id and e.get("to") == seat and e.get("kind") == "message" for e in state.turn.open):
                raise RuleError("not_addressed", f"no open message {talk_id} addressed to seat {seat}")
            talk.reply(state, seat, talk_id, text, emit)
            return
        answer = action.get("answer")
        if answer not in ("accept", "refuse", "counter"):
            raise RuleError("bad_answer", "answer must be accept, refuse or counter")
        if action.get("terms") is not None and not isinstance(action.get("terms"), dict):
            raise RuleError("bad_answer", "answer terms must be a dict")
        if action.get("sources") is not None and not isinstance(action.get("sources"), list):
            raise RuleError("bad_answer", "answer sources must be a list")
        text = action.get("text")
        if text is not None and not isinstance(text, str):
            raise RuleError("bad_answer", "answer text must be a string or null")
        if not any(e.get("id") == talk_id and e.get("to") == seat and e.get("kind") == "offer" for e in state.turn.open):
            raise RuleError("not_addressed", f"no open offer {talk_id} addressed to seat {seat}")
        talk.answer(state, seat, talk_id, answer, action.get("terms"), action.get("sources"), text, emit)

    def awaiting(self) -> list[dict]:
        if self.state.phase == Phase.OVER:
            return []
        if self.state.turn.open:
            return talk.awaiting(self.state)
        return [{"seat": self.state.turn.seat, "kind": "turn"}]

    def allowed(self, seat: int) -> list[str]:
        state = self.state
        if state.phase == Phase.OVER or not _is_int(seat) or not 0 <= seat < len(state.players):
            return []
        if state.turn.open:
            result: list[str] = []
            for entry in state.turn.open:
                if entry.get("to") == seat:
                    wanted = "reply" if entry.get("kind") == "message" else "answer"
                    if wanted not in result:
                        result.append(wanted)
            return ["reply", "answer"] if "reply" in result and "answer" in result else result
        if seat != state.turn.seat:
            return []
        if state.phase == Phase.PLACEMENT:
            return ["place"]
        actions: list[str] = []
        if state.phase == Phase.REINFORCE:
            actions.append("place")
        elif state.phase == Phase.ATTACK:
            actions.extend(["attack", "end_attacks", "end_turn"])
        elif state.phase == Phase.MOVE:
            actions.extend(["move", "end_turn"])
        else:
            return []
        actions.append("message")
        if state.settings.pacts:
            actions.append("offer")
        return actions

    def attacks(self, seat: int) -> list[dict]:
        state = self.state
        if (
            state.phase not in (Phase.REINFORCE, Phase.ATTACK)
            or seat != state.turn.seat
            or state.turn.open
            or not _is_int(seat)
            or not 0 <= seat < len(state.players)
        ):
            return []
        result: list[dict] = []
        for src in sorted(state.owned(seat)):
            free = state.free_armies(src)
            if free < 1:
                continue
            for dst in sorted(state.world.neighbours(src)):
                if state.owner[dst] == seat:
                    continue
                defenders = state.armies[dst]
                result.append(
                    {
                        "from": src,
                        "to": dst,
                        "free": free,
                        "defenders": defenders,
                        "owner": state.owner[dst],
                        "chance": odds.capture_chance(
                            free, defenders, attack_dice=state.settings.attack_dice, defend_dice=state.settings.defend_dice
                        ),
                    }
                )
        return result

    def fallback(self, seat: int, reason: str) -> list[dict]:
        """Silence open talk for `seat`, else finish the turn with no attack."""
        if not isinstance(reason, str):
            reason = str(reason)
        return self._run_atomic(lambda state, emit: self._fallback(state, emit, seat, reason))

    def _fallback(self, state: GameState, emit, seat: int, reason: str) -> None:
        if not _is_int(seat) or not 0 <= seat < len(state.players) or not state.players[seat].alive:
            raise RuleError("bad_seat", f"unknown seat {seat!r}")
        if state.phase == Phase.OVER:
            raise RuleError("game_over", "the game is over")
        if state.turn.open:
            if any(e.get("to") == seat for e in state.turn.open):
                emit("fallback", {"seat": seat, "reason": reason}, None)
                talk.silence(state, seat, emit)
                return
            raise RuleError("open_talk", "talk is open for another seat")
        if seat != state.turn.seat:
            raise RuleError("not_active", "only the active player can fall back")
        emit("fallback", {"seat": seat, "reason": reason}, None)
        state.turn.fallback = True
        if state.phase == Phase.PLACEMENT:
            target = self._most_threatened(state, seat, state.turn.armies_due)
            if target is not None and state.turn.armies_due > 0:
                state.armies[target] += state.turn.armies_due
                emit("placed", {"placements": [{"territory": target, "armies": state.turn.armies_due}]}, None)
            self._advance_after_placement(state, emit)
            return
        if state.phase == Phase.REINFORCE:
            target = self._most_threatened(state, seat, state.turn.armies_due)
            if target is not None and state.turn.armies_due > 0:
                state.armies[target] += state.turn.armies_due
                emit("placed", {"placements": [{"territory": target, "armies": state.turn.armies_due}]}, None)
            state.phase = Phase.ATTACK
        if state.phase in (Phase.ATTACK, Phase.MOVE):
            self._end_turn_sequence(state, emit)

    def to_dict(self) -> dict:
        return {"state": self.state.to_dict(), "events": copy.deepcopy(self.events)}

    @classmethod
    def from_dict(cls, d: dict, dice) -> Game:
        return cls(GameState.from_dict(d["state"]), dice, copy.deepcopy(d.get("events", [])))
