"""One LLM seat: asks the model, parses the answer, retries once.

`decide` returns actions for `Game.act`, or None so the caller uses
`Game.fallback`. With an `error` (the engine refused the previous
answer) it makes exactly one attempt. `Offline` propagates; `TooSlow`
and `Refused` count as failed attempts. After each call,
`last_thinking`, `last_diary` and `last_reply` hold what the model said.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .protocol import BadAnswer, _candidates, _diary, _strip_think, changed_term, instructions, parse, request
from .connect import Offline, Refused, Reply, TooSlow
from pactbreaker.views import facts as _facts, view as _view

if TYPE_CHECKING:  # pragma: no cover
    from pactbreaker.engine import Game
    from pactbreaker.llm.connect import ChatModel

_KINDS = ("placement", "turn", "attack", "move", "reply", "answer")

__all__ = ["LlmSeat"]


def _extract_diary(text: str) -> str:
    """Best-effort diary line from a refused answer, for `last_diary`."""
    if not isinstance(text, str):
        return ""
    found = ""
    for candidate in _candidates(_strip_think(text.lstrip("\ufeff"))):
        if isinstance(candidate, dict):
            try:
                found = _diary(candidate)
            except BadAnswer:
                continue
    return found


def _kind_for(game: Any, waiting: Any) -> str | None:
    if isinstance(waiting, dict):
        kind = waiting.get("kind")
        if kind is not None and kind not in _KINDS:
            return None
        if kind in ("reply", "answer") or (kind in _KINDS and kind != "turn"):
            return kind
        if kind == "turn":
            phase = str(getattr(game.state.phase, "value", game.state.phase)).lower()
            if phase == "over":
                return None
            return {"placement": "placement", "reinforce": "turn", "attack": "attack",
                    "move": "move"}.get(phase, "turn")
    phase = getattr(game.state.phase, "value", game.state.phase)
    return {"placement": "placement", "reinforce": "turn", "attack": "attack", "move": "move"}.get(str(phase).lower())


class LlmSeat:
    """An LLM player seat. Keeps its diary; one retry, then None."""

    def __init__(self, model: ChatModel, settings: Any, personality: str | None = None,
                 time_limit: float = 600, diary: list[str] | None = None):
        self.model = model
        self.settings = settings
        self.personality = personality
        self.time_limit = time_limit
        self.diary: list[str] = list(diary) if diary is not None else []
        self.last_thinking: str = ""
        self.last_diary: str = ""
        self.last_reply: Reply | None = None
        self.last_attempts: int = 0
        self._talk_turn: int | None = None  # the turn in which it was last asked whether it wants to talk
        self.last_mistakes: list[str] = []  # why answers of the last decide() did not count

    def decide(self, game: Game, seat: int, waiting: dict, error: str | None = None,
               on_text: Any = None, on_thinking: Any = None) -> list[dict] | None:
        self.last_thinking = ""
        self.last_diary = ""
        self.last_reply = None
        self.last_attempts = 0
        self.last_mistakes = []
        kind = _kind_for(game, waiting)
        if kind not in _KINDS:
            return None
        view = _view(game, seat)
        facts = _facts(game, seat)
        if isinstance(waiting, dict) and waiting:
            view = dict(view)
            facts = dict(facts)
            view.setdefault("waiting", waiting)
            facts.setdefault("waiting", waiting)
        said_no = ""  # thinking of "nothing to say", kept in front of the thinking of the turn itself
        if kind == "turn" and error is None and self._asks_to_talk(game):
            talk = self._ask_to_talk(view, facts, on_text, on_thinking)  # offline: asked again later
            self._talk_turn = game.state.turn_no
            if talk:
                return talk
            said_no = self.last_thinking
        expected_id = waiting.get("id") if isinstance(waiting, dict) and isinstance(waiting.get("id"), int) else None
        attempts = 1 if error is not None else 2
        attempt_error: str | None = error
        for _attempt in range(attempts):
            reply: Reply | None = None
            try:
                messages = [
                    {"role": "system", "content": instructions(self.settings, self.personality)},
                    {"role": "user", "content": request(view, facts, kind, self.diary, error=attempt_error)},
                ]
                self.last_attempts += 1
                reply = self.model.ask(messages, self.time_limit, on_text, on_thinking)
                self.last_reply = reply
                self.last_thinking = f"{said_no}\n\n{reply.thinking}" if said_no else reply.thinking
                actions, diary_line = parse(reply.text, kind)
            except BadAnswer as exc:
                attempt_error = exc.reason
                self.last_diary = _extract_diary(reply.text) if reply is not None else ""
                self.last_mistakes.append(attempt_error)
                continue
            except Offline:
                raise
            except (TooSlow, Refused) as exc:
                attempt_error = f"{type(exc).__name__}: {exc}" if str(exc).strip() else type(exc).__name__
                self.last_mistakes.append(attempt_error)
                continue
            if expected_id is not None and kind in ("reply", "answer"):
                if not actions or actions[0].get("id") != expected_id:
                    got = actions[0].get("id") if actions else None
                    attempt_error = f"id must be {expected_id}, got {got!r}"
                    self.last_mistakes.append(attempt_error)
                    continue
            if kind == "answer" and actions and actions[0].get("answer") == "accept" and "terms" in actions[0]:
                offered = next((e.get("terms") for e in game.state.turn.open
                                if e.get("id") == expected_id and e.get("to") == seat), None) or {}
                changed = changed_term(actions[0].pop("terms"), offered)
                if changed is not None:
                    attempt_error = (f"'accept' takes the offer exactly as it is, but your terms have another {changed!r}. "
                                     "Accept without 'terms', or answer 'counter' with your own terms")
                    self.last_mistakes.append(attempt_error)
                    continue
            if not actions:
                attempt_error = "no actions returned"
                self.last_mistakes.append(attempt_error)
                continue
            self.last_diary = diary_line
            self.diary.append(diary_line)
            return actions
        return None

    def _asks_to_talk(self, game: Game) -> bool:
        """Once per turn, before anything was said, and only while there is talk left."""
        turn, limit = game.state.turn, getattr(self.settings, "messages_per_turn", 0)
        return (bool(getattr(self.settings, "talk_question", False)) and limit > 0 and turn.messages == 0
                and self._talk_turn != game.state.turn_no)

    def _ask_to_talk(self, view: dict, facts: dict, on_text: Any, on_thinking: Any) -> list[dict]:
        """One short question, never repeated: a bad or late answer only means that nothing is said now."""
        try:
            reply = self.model.ask([
                {"role": "system", "content": instructions(self.settings, self.personality)},
                {"role": "user", "content": request(view, facts, "talk", self.diary)},
            ], self.time_limit, on_text, on_thinking)
            self.last_reply, self.last_thinking = reply, reply.thinking
            actions, diary_line = parse(reply.text, "talk")
        except BadAnswer as exc:
            self.last_mistakes.append(f"talk: {exc.reason}")
            return []
        except (TooSlow, Refused) as exc:
            self.last_mistakes.append(f"talk: {type(exc).__name__}: {exc}")
            return []
        if actions:
            self.last_diary = diary_line
            self.diary.append(diary_line)
            self.last_attempts = 1
        return actions  # none: the turn itself is asked next, and that is no retry
