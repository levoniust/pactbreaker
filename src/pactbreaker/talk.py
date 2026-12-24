"""Talk: messages, pact offers, replies, answers and silence."""

from __future__ import annotations

import copy
import unicodedata
from typing import Any

from .model import Emit, GameState, Phase, RuleError


_DIRECTION = frozenset("\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _clean_text(state: GameState, text: Any, *, required: bool) -> str | None:
    if text is None:
        if required:
            raise RuleError("invalid_text", "text is required")
        return None
    if not isinstance(text, str):
        raise RuleError("invalid_text", "text must be a string")
    # control characters, half surrogates (they cannot be saved as UTF-8) and text-direction tricks
    cleaned = "".join(ch for ch in text if unicodedata.category(ch) not in ("Cc", "Cs") and ch not in _DIRECTION)
    limit = state.settings.message_length
    if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0:
        cleaned = cleaned[:limit]
    return cleaned


def _check_active(state: GameState, seat: Any) -> None:
    if not _is_int(seat) or not 0 <= seat < len(state.players):
        raise RuleError("invalid_seat", "seat is not a player")
    if not state.players[seat].alive:
        raise RuleError("dead_seat", "seat is not alive")
    if seat != state.turn.seat:
        raise RuleError("not_active", "only the active player can start talk")
    if state.phase not in (Phase.REINFORCE, Phase.ATTACK, Phase.MOVE):
        raise RuleError("wrong_phase", "talk is only allowed in REINFORCE, ATTACK or MOVE")
    if state.turn.open:
        raise RuleError("talk_open", "open talk must be answered before anything else")


def _check_recipient(state: GameState, seat: int, to: Any) -> None:
    if not _is_int(to) or not 0 <= to < len(state.players):
        raise RuleError("invalid_recipient", "recipient is not a player")
    if to == seat:
        raise RuleError("invalid_recipient", "cannot talk to oneself")
    if not state.players[to].alive:
        raise RuleError("invalid_recipient", "recipient is not alive")


def _check_message_budget(state: GameState, *, public: bool) -> None:
    if state.turn.messages >= state.settings.messages_per_turn:
        raise RuleError("message_limit", "message limit for this turn reached")
    if public and state.turn.public_messages >= state.settings.public_messages_per_turn:
        raise RuleError("public_message_limit", "public message limit for this turn reached")


def _check_offer_budget(state: GameState, other: int) -> None:
    limit = state.settings.offers_per_pact
    if _is_int(limit) and limit >= 1 and state.turn.offers_made.get(other, 0) >= limit:
        raise RuleError("offer_limit", "offer limit for this talk reached")


def _import_pacts() -> Any:
    try:
        from . import pacts
    except ImportError as exc:
        raise RuleError("pacts_unavailable", "pact rules are not available") from exc
    return pacts


def _normalise_sources(sources: Any) -> list[dict[str, int]]:
    if not isinstance(sources, list):
        raise RuleError("invalid_sources", "sources must be a list")
    normalised: list[dict[str, int]] = []
    for entry in sources:
        if not isinstance(entry, dict) or "territory" not in entry or "armies" not in entry:
            raise RuleError("invalid_sources", "each source needs territory and armies")
        extra = set(entry) - {"territory", "armies"}
        if extra:
            raise RuleError("unknown_field", f"a source has no field {sorted(map(str, extra))[0][:40]!r}")
        territory, armies = entry["territory"], entry["armies"]
        if not _is_int(territory) or not _is_int(armies) or armies < 0:
            raise RuleError("invalid_sources", "source territory and armies must be whole numbers")
        normalised.append({"territory": territory, "armies": armies})
    return normalised


def _check_terms_and_sources(
    state: GameState, seat: int, other: int, terms: Any, sources: Any
) -> tuple[dict[str, Any], list[dict[str, int]]]:
    if not isinstance(terms, dict):
        raise RuleError("invalid_terms", "terms must be a dict")
    normalised_sources = _normalise_sources(sources)
    pacts = _import_pacts()
    normalised_terms = pacts.check_terms(state, copy.deepcopy(terms), seat, other)
    if not isinstance(normalised_terms, dict):
        normalised_terms = copy.deepcopy(terms)
    pacts.check_sources(state, seat, copy.deepcopy(normalised_terms), copy.deepcopy(normalised_sources), other)
    return copy.deepcopy(normalised_terms), normalised_sources


def _find_entry(state: GameState, seat: Any, talk_id: Any, kind: str) -> dict[str, Any]:
    if not _is_int(seat) or not 0 <= seat < len(state.players):
        raise RuleError("invalid_seat", "seat is not a player")
    if not state.players[seat].alive:
        raise RuleError("dead_seat", "seat is not alive")
    if not _is_int(talk_id):
        raise RuleError("unknown_talk", "unknown talk id")
    by_id = [entry for entry in state.turn.open if entry.get("id") == talk_id]
    if not by_id:
        raise RuleError("unknown_talk", f"no open talk with id {talk_id}")
    matching_kind = [entry for entry in by_id if entry.get("kind") == kind]
    if not matching_kind:
        raise RuleError("invalid_talk", f"talk {talk_id} is a {by_id[0].get('kind')}, not a {kind}")
    for entry in matching_kind:
        if entry.get("to") == seat:
            return entry
    raise RuleError("wrong_seat", "only the addressed seat can answer this")


def _remove_entry(state: GameState, entry: dict[str, Any]) -> None:
    for index, candidate in enumerate(state.turn.open):
        if candidate is entry:
            del state.turn.open[index]
            return


def _visibility(state: GameState, entry: dict[str, Any]) -> list[int] | None:
    if entry.get("public"):
        return None
    return [entry["from"], entry["to"]]


def send_message(state: GameState, seat: int, to: int | str, text: str, emit: Emit) -> None:
    """Send a private or public message from the active player."""
    _check_active(state, seat)
    cleaned = _clean_text(state, text, required=True)
    if to == "all":
        public = True
        recipients = [p.seat for p in state.players if p.alive and p.seat != seat]
        if not recipients:
            raise RuleError("invalid_recipient", "no other living player to address")
    elif _is_int(to):
        _check_recipient(state, seat, to)
        public = False
        recipients = [to]
    else:
        raise RuleError("invalid_recipient", "recipient must be a seat or 'all'")
    _check_message_budget(state, public=public)
    talk_id = state.next_talk_id
    for recipient in recipients:
        state.turn.open.append(
            {
                "id": talk_id,
                "kind": "message",
                "from": seat,
                "to": recipient,
                "public": public,
                "text": cleaned,
                "terms": None,
                "sources": None,
            }
        )
    state.next_talk_id += 1
    state.turn.messages += 1
    if public:
        state.turn.public_messages += 1
        emit("message", {"id": talk_id, "from": seat, "to": "all", "text": cleaned}, None)
    else:
        emit("talked", {"from": seat, "to": to}, None)
        emit("message", {"id": talk_id, "from": seat, "to": to, "text": cleaned}, [seat, to])


def make_offer(state: GameState, seat: int, to: int, terms: dict, sources: list, text: str | None, emit: Emit) -> None:
    """Make a pact offer from the active player to one other living player."""
    _check_active(state, seat)
    if not state.settings.pacts:
        raise RuleError("pacts_disabled", "pacts are disabled")
    if not _is_int(to):
        raise RuleError("invalid_recipient", "an offer needs a single seat")
    _check_recipient(state, seat, to)
    cleaned = _clean_text(state, text, required=False)
    normalised_terms, normalised_sources = _check_terms_and_sources(state, seat, to, terms, sources)
    if normalised_terms.get("kind") == "end_pact" and any(n != 0 for n in (s["armies"] for s in normalised_sources)):
        raise RuleError("invalid_sources", "an end_pact offer takes no armies")
    _check_message_budget(state, public=False)
    _check_offer_budget(state, to)
    talk_id = state.next_talk_id
    state.turn.open.append(
        {
            "id": talk_id,
            "kind": "offer",
            "from": seat,
            "to": to,
            "public": False,
            "text": cleaned,
            "terms": copy.deepcopy(normalised_terms),
            "sources": copy.deepcopy(normalised_sources),
        }
    )
    state.next_talk_id += 1
    state.turn.messages += 1
    state.turn.offers_made[to] = state.turn.offers_made.get(to, 0) + 1
    emit("talked", {"from": seat, "to": to}, None)
    emit(
        "offer",
        {"id": talk_id, "from": seat, "to": to, "terms": copy.deepcopy(normalised_terms), "text": cleaned},
        [seat, to],
    )


def reply(state: GameState, seat: int, talk_id: int, text: str | None, emit: Emit) -> None:
    """Reply to a message; text None is silence."""
    entry = _find_entry(state, seat, talk_id, "message")
    cleaned = _clean_text(state, text, required=False)
    _remove_entry(state, entry)
    emit(
        "reply",
        {"id": talk_id, "from": seat, "to": entry["from"], "text": cleaned},
        _visibility(state, entry),
    )


def answer(
    state: GameState,
    seat: int,
    talk_id: int,
    answer: str,
    terms: dict | None,
    sources: list | None,
    text: str | None,
    emit: Emit,
) -> None:
    """Accept, refuse or counter an offer; only the addressed seat may answer."""
    entry = _find_entry(state, seat, talk_id, "offer")
    if answer not in ("accept", "refuse", "counter"):
        raise RuleError("invalid_answer", "answer must be accept, refuse or counter")
    cleaned = _clean_text(state, text, required=False)
    other = entry["from"]
    if answer == "refuse":
        _remove_entry(state, entry)
        emit(
            "answer",
            {"id": talk_id, "from": seat, "to": other, "answer": "refuse", "text": cleaned},
            [other, seat],
        )
        return
    if answer == "accept":
        if sources is None:
            raise RuleError("invalid_sources", "accepting needs sources")
        normalised_sources = _normalise_sources(sources)
        terms_now = entry.get("terms") or {}
        if terms_now.get("kind") == "end_pact":
            pact_id = terms_now.get("pact_id")
            if not _is_int(pact_id) or not any(p.id == pact_id and p.status == "active" for p in state.pacts):
                raise RuleError("unknown_pact", "end_pact offer names no active pact")
            if any(n != 0 for n in (s["armies"] for s in normalised_sources)):
                raise RuleError("invalid_sources", "ending a pact takes no armies")
        pacts = _import_pacts()
        if terms_now.get("kind") != "end_pact":
            pacts.check_sources(state, seat, copy.deepcopy(terms_now), copy.deepcopy(normalised_sources), other)
            proposer_sources = entry.get("sources") or []
            pacts.check_sources(state, other, copy.deepcopy(terms_now), copy.deepcopy(proposer_sources), seat)
        elif normalised_sources:
            # An end_pact with only zero-army entries still sums to nothing; delegate if present.
            pacts.check_sources(state, seat, copy.deepcopy(terms_now), copy.deepcopy(normalised_sources))
        if terms_now.get("kind") == "end_pact":
            pacts.end_early(state, terms_now["pact_id"], emit)
        else:
            pacts.sign(state, other, seat, copy.deepcopy(terms_now), copy.deepcopy(entry.get("sources") or []),
                       copy.deepcopy(normalised_sources), emit)
        _remove_entry(state, entry)
        emit(
            "answer",
            {"id": talk_id, "from": seat, "to": other, "answer": "accept", "text": cleaned},
            [other, seat],
        )
        return
    # counter
    if terms is None or sources is None:
        raise RuleError("invalid_terms", "a counter needs terms and sources")
    # The offers_made key is the non-active seat of the pair.
    pair_key = other if seat == state.turn.seat else seat
    _check_offer_budget(state, pair_key)
    if seat == state.turn.seat:
        _check_message_budget(state, public=False)
    normalised_terms, normalised_sources = _check_terms_and_sources(state, seat, other, terms, sources)
    if normalised_terms.get("kind") == "end_pact" and any(n != 0 for n in (s["armies"] for s in normalised_sources)):
        raise RuleError("invalid_sources", "an end_pact counter takes no armies")
    new_id = state.next_talk_id
    _remove_entry(state, entry)
    state.turn.open.append(
        {
            "id": new_id,
            "kind": "offer",
            "from": seat,
            "to": other,
            "public": False,
            "text": cleaned,
            "terms": copy.deepcopy(normalised_terms),
            "sources": copy.deepcopy(normalised_sources),
        }
    )
    state.next_talk_id += 1
    state.turn.offers_made[pair_key] = state.turn.offers_made.get(pair_key, 0) + 1
    if seat == state.turn.seat:
        state.turn.messages += 1
    emit(
        "answer",
        {"id": talk_id, "from": seat, "to": other, "answer": "counter", "text": cleaned},
        [other, seat],
    )
    emit("talked", {"from": seat, "to": other}, None)
    emit(
        "offer",
        {"id": new_id, "from": seat, "to": other, "terms": copy.deepcopy(normalised_terms), "text": cleaned},
        [other, seat],
    )


def awaiting(state: GameState) -> list[dict]:
    """Open talk entries as who must do what: [{"seat", "kind", "id"}]."""
    result = []
    for entry in state.turn.open:
        result.append(
            {
                "seat": entry["to"],
                "kind": "reply" if entry.get("kind") == "message" else "answer",
                "id": entry["id"],
            }
        )
    return result


def silence(state: GameState, seat: int, emit: Emit) -> None:
    """Answer everything open for `seat` with null (messages) or refuse (offers)."""
    pending = [entry for entry in state.turn.open if entry.get("to") == seat]
    for entry in pending:
        if entry.get("kind") == "message":
            _remove_entry(state, entry)
            emit(
                "reply",
                {"id": entry["id"], "from": seat, "to": entry["from"], "text": None},
                _visibility(state, entry),
            )
        elif entry.get("kind") == "offer":
            _remove_entry(state, entry)
            emit(
                "answer",
                {"id": entry["id"], "from": seat, "to": entry["from"], "answer": "refuse", "text": None},
                [entry["from"], seat],
            )
