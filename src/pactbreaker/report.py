"""Self-contained HTML report of a finished game.

    report.html(game, thoughts, models) -> one page

`game` is any object with `.events` (list of engine event dicts) and, for the
map and player list, `.state` (a model.GameState). `thoughts` is a list of
dicts, one per recorded thought, each `{"seat": int, "text": str,
"round": int?, "turn_no": int?}` (keys may be strings; extra keys ignored).
`models` maps seat -> model name string (for LLM players).

The page is one self-contained HTML document: the map drawn with glowing
vector lines on black, rounds and turns, public and private talk like a chat,
per-player thoughts that can be folded out, pacts with who broke them, and
who won. Every string coming from players (names, messages, thoughts, model
names, pact reasons) is HTML-escaped.
"""

from __future__ import annotations

import html as _htmllib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # engine.py may not exist yet; typing only
    from pactbreaker.engine import Game

_REASON_PRETTY = {
    "last_standing": "Last one standing",
    "domination": "Domination",
    "round_limit": "Round limit",
}

SEAT_COLORS = [
    "#22d3ee",  # cyan
    "#f472b6",  # pink
    "#a3e635",  # lime
    "#fbbf24",  # amber
    "#a78bfa",  # violet
    "#fb923c",  # orange
    "#34d399",  # emerald
    "#f87171",  # red
]

_CSS = """
* { box-sizing: border-box }
body {
  margin: 0;
  background: #04060b;
  color: #e6e9f2;
  font: 16px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif;
  -webkit-text-size-adjust: 100%;
}
main { max-width: 840px; margin: 0 auto; padding: 14px 14px 48px }
header { padding: 6px 0 10px; border-bottom: 1px solid #1c2434; margin-bottom: 14px }
h1 { font-size: 1.15rem; letter-spacing: .22em; text-transform: uppercase; color: #9fb4d8; margin: 0 0 6px }
.win-banner {
  border: 1px solid #1f2937;
  border-radius: 14px;
  padding: 16px 14px;
  text-align: center;
  background: #0b0f1a;
}
.win-banner .winner { font-size: 1.9rem; font-weight: 700; margin: 4px 0 }
.win-banner .reason { color: #8fa0bd; font-size: .95rem }
.ranking { list-style: none; padding: 0; margin: 8px 0 0 }
.ranking li {
  padding: 5px 8px;
  border-radius: 8px;
  background: #0d1320;
  margin: 5px 0;
  display: flex;
  gap: 10px;
  align-items: baseline;
}
.ranking .place { color: #8fa0bd; min-width: 2.2em; font-weight: 700 }
.players { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0 0 }
.chip {
  border: 1px solid #222c42;
  border-radius: 999px;
  padding: 4px 10px;
  font-size: .8rem;
  color: #c9d4ea;
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
.chip i { width: 10px; height: 10px; border-radius: 50%; display: inline-block }
section { margin: 22px 0 }
h2 {
  font-size: 1rem;
  letter-spacing: .14em;
  text-transform: uppercase;
  color: #9fb4d8;
  margin: 0 0 10px;
  border-bottom: 1px solid #1c2434;
  padding-bottom: 6px;
}
.map-wrap { background: #000; border-radius: 14px; border: 1px solid #16202f; overflow: hidden }
svg.map { display: block; width: 100%; height: auto; min-width: 620px }
.map-scroll { overflow-x: auto; -webkit-overflow-scrolling: touch }
.map-edge { stroke: #164e63; stroke-width: 2; filter: drop-shadow(0 0 4px rgba(34,211,238,.8)) }
.map-poly { stroke-width: 2.5; filter: drop-shadow(0 0 6px rgba(34,211,238,.55)) }
.map-label { fill: #e6e9f2; font-size: 20px; font-family: inherit; text-anchor: middle; pointer-events: none }
.map-armies {
  fill: #dfe7ff;
  font-size: 22px;
  font-weight: 700;
  font-family: inherit;
  text-anchor: middle;
  pointer-events: none;
}
.map-legend { display: flex; flex-wrap: wrap; gap: 6px; padding: 10px 12px; border-top: 1px solid #16202f }
.timeline { display: flex; flex-direction: column }
.round-sep {
  align-self: flex-start;
  background: #0d1320;
  border: 1px solid #1c2434;
  color: #8fa0bd;
  border-radius: 999px;
  padding: 3px 12px;
  margin: 14px 0 6px;
  font-size: .78rem;
  letter-spacing: .12em;
  text-transform: uppercase;
  font-weight: 600;
}
.turn-head {
  color: #b7c3da;
  font-weight: 700;
  font-size: .92rem;
  margin: 12px 0 4px;
  padding: 6px 8px;
  background: #0d1320;
  border-left: 3px solid #38bdf8;
  border-radius: 6px;
}
.ev { color: #a8b4cb; font-size: .86rem; padding: 3px 2px 3px 12px; border-left: 1px solid #1c2434 }
.ev.subtle { color: #5f6d88; font-size: .8rem }
.ev.pact { color: #fbbf24; background: #171106; border-left: 3px solid #fbbf24; border-radius: 6px; margin: 3px 0 }
.ev.broken { color: #fca5a5; background: #1c0b0b; border-left: 3px solid #f87171; border-radius: 6px; margin: 3px 0 }
.ev.alive { color: #7ee2a8; background: #08130c; border-left: 3px solid #34d399; border-radius: 6px; margin: 3px 0 }
.chat { display: flex; flex-direction: column; gap: 10px }
.bubble {
  max-width: 88%;
  border-radius: 12px;
  padding: 8px 11px;
  margin: 0;
  background: #101623;
  border-left: 4px solid #22304c;
}
.bubble .meta {
  font-size: .74rem;
  color: #8296b4;
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  align-items: center;
  margin-bottom: 3px;
}
.bubble .who { font-weight: 700 }
.bubble .text { overflow-wrap: anywhere; white-space: pre-wrap }
.tag {
  font-size: .66rem;
  letter-spacing: .08em;
  text-transform: uppercase;
  border-radius: 5px;
  padding: 1px 6px;
  border: 1px solid #2b3750;
  color: #9db1d0;
}
.tag.priv { color: #fbbf24; border-color: #453512; background: #191005 }
.tag.pub { color: #7dd3fc; border-color: #17364a; background: #08131d }
.tag.offer { color: #f0abfc; border-color: #3b1c4a; background: #180a20 }
.tag.answer { color: #86efac; border-color: #1d3b24; background: #0a1a0e }
.bubble.offer { background: #180a20; border-left-color: #e879f9 }
.bubble.answer { background: #0a1a0e; border-left-color: #4ade80 }
.thoughts details {
  border: 1px solid #1c2434;
  border-radius: 10px;
  margin: 8px 0;
  background: #0b101c;
  overflow: hidden;
}
.thoughts summary {
  cursor: pointer;
  padding: 11px 12px;
  font-weight: 600;
  color: #c9d4ea;
  list-style: none;
  display: flex;
  gap: 9px;
  align-items: center;
}
.thoughts summary::-webkit-details-marker { display: none }
.thoughts summary::before { content: "▸"; color: #38bdf8; font-size: .85rem; transition: transform .15s }
.thoughts details[open] summary::before { transform: rotate(90deg) }
.thought { padding: 9px 12px; border-top: 1px solid #161d2b }
.thought .tmeta { font-size: .72rem; color: #64748b; margin-bottom: 3px }
.thought .ttext { white-space: pre-wrap; overflow-wrap: anywhere; color: #d5dcea; font-size: .92rem }
.pact {
  border: 1px solid #1f2937;
  border-left: 5px solid #a3e635;
  border-radius: 10px;
  background: #0b101c;
  padding: 10px 12px;
  margin: 9px 0;
}
.pact.broken { border-left-color: #f87171; background: #140c0c }
.pact.ended { border-left-color: #64748b }
.pact h3 { margin: 0 0 6px; font-size: .98rem; font-weight: 700 }
.pact .line { font-size: .86rem; color: #b7c3da; margin: 4px 0 }
.pact .status { font-size: .84rem; margin-top: 6px }
.pact .status.kept { color: #86efac }
.pact .status.broke { color: #fca5a5; font-weight: 600 }
.pact .status.mid { color: #fbbf24 }
.empty { color: #64748b; font-size: .9rem; padding: 8px 2px }
footer {
  color: #5f6d88;
  font-size: .78rem;
  text-align: center;
  margin-top: 26px;
  border-top: 1px solid #16202f;
  padding-top: 12px;
}
"""


def _esc(value: Any) -> str:
    return _htmllib.escape(str(value), quote=True)


def _seat_color(seat: Any) -> str:
    try:
        i = int(seat)
    except (TypeError, ValueError):
        i = 0
    return SEAT_COLORS[i % len(SEAT_COLORS)]


def _seat_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _pct(value: Any) -> str:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return "?"
    return f"{f * 100:.0f}%"


class _Names:
    """Seat -> display name, from the game or its events."""

    def __init__(self, players: list[dict[str, Any]], events: list[dict[str, Any]]):
        self._by_seat: dict[int, str] = {
            p["seat"]: p.get("name") or f"Seat {p['seat']}" for p in players if "seat" in p
        }
        for ev in events:
            d = ev.get("data") or {}
            if ev.get("type") == "game_started" and isinstance(d.get("names"), list):
                for i, n in enumerate(d["names"]):
                    self._by_seat.setdefault(i, str(n))

    def name(self, seat: Any) -> str:
        s = _seat_int(seat)
        if s is None:
            return "?"
        return self._by_seat.get(s) or f"Seat {s}"


def _players(game: Game) -> list[dict[str, Any]]:
    state = getattr(game, "state", None)
    players = getattr(state, "players", None) if state is not None else None
    if players:
        out = []
        for p in players:
            seat = getattr(p, "seat", None)
            if seat is None:
                continue
            out.append(
                {
                    "seat": int(seat),
                    "name": getattr(p, "name", None) or f"Seat {seat}",
                    "alive": getattr(p, "alive", True),
                    "rank": getattr(p, "rank", None),
                    "pacts_kept": getattr(p, "pacts_kept", None),
                    "pacts_broken": getattr(p, "pacts_broken", None),
                }
            )
        if out:
            return out
    # Fall back to the game_started event.
    for ev in getattr(game, "events", None) or []:
        d = ev.get("data") or {}
        if ev.get("type") == "game_started" and isinstance(d.get("names"), list):
            return [{"seat": i, "name": n, "alive": None, "rank": None} for i, n in enumerate(d["names"])]
    # Last resort: seats present in the events.
    seats = sorted({
        _seat_int(ev.get("seat"))
        for ev in (getattr(game, "events", None) or [])
        if _seat_int(ev.get("seat")) is not None
    })
    return [{"seat": s, "name": f"Seat {s}", "alive": None, "rank": None} for s in seats]


def _game_over(game: Game, events: list[dict[str, Any]]) -> dict[str, Any]:
    for ev in reversed(events):
        if ev.get("type") == "game_over":
            d = ev.get("data") or {}
            winner = d.get("winner")
            return {
                "winner": int(winner) if winner is not None else None,
                "ranking": [int(s) for s in d.get("ranking") or []] if d.get("ranking") else [],
                "reason": d.get("reason"),
                "recorded": True,
            }
    state = getattr(game, "state", None)
    winner = getattr(state, "winner", None) if state is not None else None
    players = _players(game)
    ranked = sorted(
        players,
        key=lambda p: (p["rank"] if p.get("rank") else 10**6, p["seat"]),
    )
    return {
        "winner": int(winner) if winner is not None else None,
        "ranking": [p["seat"] for p in ranked if p["rank"] is not None],
        "reason": None,
        "recorded": False,
    }


def _map_svg(game: Game, players: list[dict[str, Any]], names: _Names) -> str:
    state = getattr(game, "state", None)
    world = getattr(state, "world", None) if state is not None else None
    if world is None or not getattr(world, "territories", None):
        return '<div class="empty">No map data in this game.</div>'
    owner = getattr(state, "owner", None)
    armies = getattr(state, "armies", None)
    territories = world.territories
    parts = [
        '<svg class="map" viewBox="0 0 1000 1000" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Game map">',
        '<rect width="1000" height="1000" fill="#000"/>',
    ]
    by_id = {t.id: t for t in territories}
    for a, b in world.edges:
        ta, tb = by_id.get(a), by_id.get(b)
        if ta is None or tb is None:
            continue
        parts.append(
            f'<line class="map-edge" x1="{ta.x:.1f}" y1="{ta.y:.1f}" x2="{tb.x:.1f}" y2="{tb.y:.1f}"/>'
        )
    for t in territories:
        o = owner[t.id] if owner is not None else None
        color = _seat_color(o) if o is not None else "#3b4a63"
        fill = "#000" if o is None else color
        polygon = getattr(t, "polygon", ())
        if polygon:
            pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in polygon)
            parts.append(
                f'<polygon class="map-poly" points="{pts}" fill="{_esc(fill)}" fill-opacity="0.22" stroke="{color}"/>'
            )
        else:
            parts.append(
                f'<circle class="map-poly" cx="{t.x:.1f}" cy="{t.y:.1f}" r="42" '
                f'fill="{_esc(fill)}" fill-opacity="0.22" stroke="{color}"/>'
            )
        n = ""
        if armies is not None and t.id < len(armies):
            n = str(armies[t.id])
        parts.append(
            f'<text class="map-label" x="{t.x:.1f}" y="{t.y - 6:.1f}">{_esc(t.name)}</text>'
        )
        if n:
            parts.append(f'<text class="map-armies" x="{t.x:.1f}" y="{t.y + 22:.1f}">{_esc(n)}</text>')
    parts.append("</svg>")
    legend = "".join(
        f'<span class="chip"><i style="background:{_esc(_seat_color(p["seat"]))}"></i>{_esc(p["name"])}</span>'
        for p in players
    )
    return (
        f'<div class="map-wrap"><div class="map-scroll">{"".join(parts)}</div>'
        f'<div class="map-legend">{legend}</div></div>'
    )


def _fmt_event(ev: dict[str, Any], names: _Names) -> str:
    t = ev.get("type")
    d = ev.get("data") or {}
    seat = ev.get("seat")
    if t == "turn_started":
        return (
            f'<div class="ev subtle">Turn starts — armies due {_esc(d.get("armies_due"))}, '
            f'best chance {_esc(_pct(d.get("best_chance")))}</div>'
        )
    if t == "placed":
        placements = d.get("placements") or []
        parts = ", ".join(f"t{_esc(p.get('territory'))}×{_esc(p.get('armies'))}" for p in placements)
        return f'<div class="ev">{_esc(names.name(seat))} places: {_esc(parts)}</div>'
    if t == "attack_started":
        return (
            f'<div class="ev">{_esc(names.name(seat))} attacks #{_esc(d.get("from"))} → #{_esc(d.get("to"))} '
            f'(armies {_esc(d.get("armies"))} vs {_esc(d.get("defenders"))})</div>'
        )
    if t == "attack_ended":
        real = "yes" if d.get("real_try") else "no"
        return (
            f'<div class="ev">Attack ended — chance {_esc(_pct(d.get("chance")))}, needed '
            f'{_esc(_pct(d.get("needed")))}, real try so far (this turn) {_esc(real)}, '
            f'turn chance {_esc(_pct(d.get("turn_chance")))}</div>'
        )
    if t == "conquered":
        return f'<div class="ev alive">{_esc(names.name(seat))} took #{_esc(d.get("to"))}</div>'
    if t == "moved":
        return (
            f'<div class="ev">{_esc(names.name(seat))} moved {_esc(d.get("armies"))} armies '
            f'#{_esc(d.get("from"))} → #{_esc(d.get("to"))}</div>'
        )
    if t == "talked":
        return (
            f'<div class="ev subtle">{_esc(names.name(d.get("from")))} ⇄ '
            f'{_esc(names.name(d.get("to")))} (private talk)</div>'
        )
    if t == "pact_signed":
        terms = d.get("terms") or {}
        a, b = d.get("a"), d.get("b")
        return (
            f'<div class="ev pact">Pact #{_esc(d.get("pact_id"))} signed: '
            f'{_esc(names.name(a))} ⇄ {_esc(names.name(b))} — {_esc(_terms_summary(terms, names))}</div>'
        )
    if t == "pact_conflict":
        ids = d.get("pact_ids") or []
        ids_txt = _esc(", ".join(str(i) for i in ids))
        return f'<div class="ev subtle">Conflict warning (private): pact(s) {ids_txt}</div>'
    if t == "armies_left":
        return f'<div class="ev subtle">Armies left the board</div>'
    if t == "pact_broken":
        why = d.get("why")
        why_txt = f" — {_esc(why)}" if why else ""
        return (
            f'<div class="ev broken">Pact #{_esc(d.get("pact_id"))} BROKEN by '
            f'{_esc(names.name(d.get("by")))} — victim {_esc(names.name(d.get("victim")))}{why_txt}</div>'
        )
    if t == "pact_ended":
        kept = d.get("kept") or []
        kept_txt = f" — kept by {_esc(', '.join(names.name(k) for k in kept))}" if kept else ""
        return (
            f'<div class="ev pact">Pact #{_esc(d.get("pact_id"))} ended ({_esc(d.get("reason"))}){kept_txt}</div>'
        )
    if t == "black_death":
        name = _esc(names.name(d.get("seat") or seat))
        return f'<div class="ev">Black Death: {name} lost {_esc(d.get("loss"))} armies</div>'
    if t == "final_plague":
        losses = d.get("losses") or {}
        parts = ", ".join(f"{names.name(k)} {v}" for k, v in losses.items())
        return f'<div class="ev">Final Plague (round {_esc(d.get("round"))}): {_esc(parts)}</div>'
    if t == "eliminated":
        rank = d.get("rank")
        return f'<div class="ev">{_esc(names.name(d.get("seat") or seat))} eliminated (rank {_esc(rank)})</div>'
    if t == "fallback":
        name = _esc(names.name(d.get("seat") or seat))
        reason = _esc(d.get("reason"))
        return f'<div class="ev subtle">{name} fell back ({reason})</div>'
    if t == "turn_ended":
        idle = "idle" if d.get("idle") else "active"
        streak = _esc(d.get("idle_streak"))
        next_loss = _esc(d.get("next_loss"))
        return f'<div class="ev subtle">Turn ended — {idle} (streak {streak}, next loss {next_loss})</div>'
    if t == "round_ended":
        return ""
    if t == "game_over":
        reason = _esc(d.get("reason")) if d.get("reason") else ""
        if d.get("winner") is None:
            suffix = f" ({reason})" if reason else ""
            return f'<div class="ev pact">Game over — no single winner{suffix}</div>'
        who = _esc(names.name(d.get("winner")))
        return f'<div class="ev pact">Game over — {who} wins ({reason})</div>'
    return ""


def _terms_summary(terms: dict[str, Any], names: _Names | None = None) -> str:
    if not isinstance(terms, dict):
        return "?"
    kind = terms.get("kind") or "pact"
    bits = [str(kind).replace("_", " ")]
    if terms.get("rounds") is not None:
        bits.append(f"{terms['rounds']} round(s)")
    bits.append("secret" if terms.get("secret") else "public")

    def side(seat: Any) -> str:
        if names is not None:
            return names.name(seat)
        return f"seat {seat}"

    stakes = terms.get("stakes") or {}
    sweeteners = terms.get("sweeteners") or {}
    if stakes:
        st = ", ".join(f"{side(k)}: {v}" for k, v in stakes.items())
        bits.append(f"stakes ({st})")
    if sweeteners:
        sw = ", ".join(f"{side(k)}: {v}" for k, v in sweeteners.items())
        bits.append(f"sweeteners ({sw})")
    if terms.get("max_armies") is not None:
        bits.append(f"max {terms['max_armies']} armies")
    if terms.get("borders"):
        bits.append(f"borders {', '.join(str(b) for b in terms['borders'])}")
    if terms.get("target") is not None:
        bits.append(f"target {side(terms['target'])}")
    if terms.get("pact_id") is not None:
        bits.append(f"ends pact #{terms['pact_id']}")
    return " · ".join(bits)


def _chat(events: list[dict[str, Any]], names: _Names) -> str:
    by_id: dict[Any, bool] = {}  # talk id -> original public?
    rows = []
    for ev in events:
        t = ev.get("type")
        d = ev.get("data") or {}
        if t == "message":
            to = d.get("to")
            public = to == "all"
            by_id[d.get("id")] = public
            rows.append((t, d, public))
        elif t == "reply":
            public = by_id.get(d.get("id"), False)
            rows.append((t, d, public))
        elif t == "offer":
            by_id[d.get("id")] = False
            rows.append((t, d, False))
        elif t == "answer":
            public = by_id.get(d.get("id"), False)
            rows.append((t, d, public))
    if not rows:
        return '<div class="empty">No talk in this game.</div>'
    out = ['<div class="chat">']
    for t, d, public in rows:
        sender = _seat_int(d.get("from"))
        color = _seat_color(sender)
        meta = [f'<span class="who" style="color:{_esc(color)}">{_esc(names.name(sender))}</span>']
        text_bit = ""
        if t == "message":
            to = d.get("to")
            meta.append(f'→ {"everyone" if to == "all" else _esc(names.name(to))}')
            text_bit = d.get("text")
            tag = '<span class="tag pub">public</span>' if public else '<span class="tag priv">private</span>'
            tag = tag + '<span class="tag">message</span>'
        elif t == "reply":
            to = d.get("to")
            meta.append(f'→ {"everyone" if to == "all" else _esc(names.name(to))}')
            text_bit = d.get("text")
            if public:
                tag = '<span class="tag pub">public reply</span>'
            else:
                tag = '<span class="tag priv">private reply</span>'
        elif t == "offer":
            meta.append(f'→ {_esc(names.name(d.get("to")))}')
            terms = d.get("terms") or {}
            text_bit = d.get("text")
            terms_txt = _terms_summary(terms, names)
            tag = '<span class="tag offer">pact offer</span>'
            meta.append(f'<span class="tag">{_esc(terms_txt)}</span>')
            body = _esc(text_bit) if text_bit else '<span class="empty">(no words)</span>'
            out.append(
                f'<div class="bubble offer" style="border-left-color:{_esc(color)};">'
                f'<div class="meta">{"".join(meta)} {tag}</div>'
                f'<div class="text">{body}</div>'
                f'</div>'
            )
            continue
        else:  # answer
            meta.append(f'→ {_esc(names.name(d.get("to")))}')
            terms = d.get("terms")
            terms_txt = _terms_summary(terms, names) if terms else None
            answer = str(d.get("answer") or "?").upper()
            tag = f'<span class="tag answer">{_esc(answer)}</span>'
            text_bit = d.get("text")
            meta.append(f'<span class="tag">{_esc(terms_txt)}</span>' if terms_txt else "")
            # A counter's text follows as the next offer; do not print it twice.
            body = "" if str(d.get("answer") or "").lower() == "counter" else (_esc(text_bit) if text_bit else "")
            out.append(
                f'<div class="bubble answer" style="border-left-color:{_esc(color)};">'
                f'<div class="meta">{"".join(meta)} {tag}</div>'
                f'<div class="text">{body}</div>'
                f'</div>'
            )
            continue
        if text_bit:
            body = _esc(text_bit)
        elif t == "reply":
            body = '<span class="empty">(silence)</span>'
        else:
            body = '<span class="empty">(no words)</span>'
        out.append(
            f'<div class="bubble" style="border-left-color:{_esc(color)};">'
            f'<div class="meta">{"".join(meta)} {tag}</div>'
            f'<div class="text">{body}</div>'
            f'</div>'
        )
    out.append("</div>")
    return "".join(out)


def _thoughts_html(thoughts: list[dict], names: _Names, players: list[dict[str, Any]]) -> str:
    by_seat: dict[int, list[dict]] = {}
    for th in thoughts or []:
        if not isinstance(th, dict):
            continue
        seat = _seat_int(th.get("seat"))
        if seat is None:
            continue
        text = th.get("text") or th.get("thought") or th.get("content")
        if not text:
            continue
        by_seat.setdefault(seat, []).append({**th, "seat": seat, "text": str(text)})
    if not by_seat:
        return '<div class="empty">No thoughts recorded.</div>'
    out = ['<div class="thoughts">']
    for p in players:
        seat = p["seat"]
        rows = by_seat.get(seat)
        if not rows:
            continue
        out.append(
            f'<details><summary>'
            f'<i style="width:11px;height:11px;border-radius:50%;'
            f'background:{_esc(_seat_color(seat))};display:inline-block"></i>'
            f'{_esc(p["name"])} — {_esc(len(rows))} thought{"s" if len(rows) != 1 else ""}'
            f'</summary>'
        )
        for th in rows:
            meta = []
            if th.get("round") is not None:
                meta.append(f"round {_esc(th.get('round'))}")
            if th.get("turn_no") is not None:
                meta.append(f"turn {_esc(th.get('turn_no'))}")
            out.append(
                f'<div class="thought">'
                f'<div class="tmeta">{" · ".join(meta)}</div>'
                f'<div class="ttext">{_esc(th["text"])}</div>'
                f'</div>'
            )
        out.append("</details>")
    # Any thoughts recorded for a seat not in the player list.
    for seat, rows in by_seat.items():
        known = {p["seat"] for p in players}
        if seat in known:
            continue
        out.append(
            f'<details><summary>{_esc(names.name(seat))} — {_esc(len(rows))} '
            f'thought{"s" if len(rows) != 1 else ""}</summary>'
        )
        for th in rows:
            out.append(
                f'<div class="thought"><div class="tmeta"></div><div class="ttext">{_esc(th["text"])}</div></div>'
            )
        out.append("</details>")
    out.append("</div>")
    return "".join(out)


def _pacts_html(events: list[dict[str, Any]], names: _Names) -> str:
    records: list[dict[str, Any]] = []
    by_id: dict[int, dict[str, Any]] = {}
    for ev in events:
        t = ev.get("type")
        d = ev.get("data") or {}
        pid = d.get("pact_id")
        if pid is None and t in ("pact_conflict",):
            continue
        if t == "pact_signed":
            rec = {
                "id": pid,
                "a": d.get("a"),
                "b": d.get("b"),
                "terms": d.get("terms") or {},
                "round": ev.get("round"),
                "breaks": [],
                "ended_reason": None,
                "kept": None,
            }
            records.append(rec)
            by_id[pid] = rec
        elif t == "pact_broken":
            rec = by_id.get(pid)
            if rec is None:
                rec = {"id": pid, "a": d.get("by"), "b": d.get("victim"),
                       "terms": d.get("terms") or {}, "breaks": []}
                records.append(rec)
                by_id[pid] = rec
            rec.setdefault("breaks", []).append(
                {"by": d.get("by"), "victim": d.get("victim"), "why": d.get("why")})
            rec["terms"] = rec.get("terms") or d.get("terms") or {}
        elif t == "pact_ended":
            rec = by_id.get(pid)
            if rec is None:
                rec = {"id": pid, "a": None, "b": None, "terms": {}, "breaks": []}
                records.append(rec)
                by_id[pid] = rec
            rec["ended_reason"] = d.get("reason")
            rec["kept"] = d.get("kept") or []
    if not records:
        return '<div class="empty">No pacts in this game.</div>'
    out = []
    for rec in records:
        terms = rec.get("terms") or {}
        a, b = rec.get("a"), rec.get("b")
        head = f'Pact #{_esc(rec.get("id"))} — {_esc(names.name(a))} ⇄ {_esc(names.name(b))}'
        inner = [
            f'<h3>{head}</h3>',
            f'<div class="line">{_esc(_terms_summary(terms, names))}</div>',
        ]
        breaks = rec.get("breaks") or []
        for brk in breaks:
            inner.append(
                f'<div class="status broke">BROKEN by {_esc(names.name(brk.get("by")))} — victim '
                f'{_esc(names.name(brk.get("victim")))}'
                + (f' — {_esc(brk["why"])}' if brk.get("why") else '')
                + '</div>'
            )
        if rec.get("ended_reason"):
            kept = rec.get("kept") or []
            if kept:
                kept_txt = ", ".join(names.name(k) for k in kept)
                inner.append(
                    f'<div class="status kept">Ended ({_esc(rec["ended_reason"])}) — kept by {_esc(kept_txt)}</div>'
                )
            else:
                inner.append(f'<div class="status mid">Ended ({_esc(rec["ended_reason"])})</div>')
        elif not breaks:
            inner.append('<div class="status mid">Active / unfinished (no end event)</div>')
        out.append(f'<div class="pact{" broken" if breaks else ""}">{"".join(inner)}</div>')
    return "".join(out)


def _timeline(events: list[dict[str, Any]], names: _Names) -> str:
    out: list[str] = []
    last_round = None
    last_turn = None
    for ev in events:
        r = ev.get("round")
        if r is not None and r != last_round:
            out.append(f'<div class="round-sep">Round {_esc(r)}</div>')
            last_round = r
        turn = (ev.get("round"), ev.get("turn_no"))
        if turn != last_turn:
            seat = ev.get("seat")
            out.append(
                f'<div class="turn-head">Round {_esc(ev.get("round"))} · Turn {_esc(ev.get("turn_no"))} — '
                f'{_esc(names.name(seat))}</div>'
            )
            last_turn = turn
        body = _fmt_event(ev, names)
        if body:
            out.append(body)
    if not out:
        return '<div class="empty">No events recorded.</div>'
    return f'<div class="timeline">{"".join(out)}</div>'


def _html_players(players: list[dict[str, Any]], models: dict) -> str:
    chips = []
    for p in players:
        color = _seat_color(p["seat"])
        model = models.get(p["seat"]) or models.get(str(p["seat"]))
        model_bit = f" · {_esc(model)}" if model else ""
        alive = p.get("alive")
        alive_txt = "alive" if alive else "eliminated" if alive is False else "?"
        rank = p.get("rank")
        pact_txt = ""
        if p.get("pacts_kept") is not None or p.get("pacts_broken") is not None:
            pact_txt = f" · pacts kept {_esc(p.get('pacts_kept') or 0)} / broken {_esc(p.get('pacts_broken') or 0)}"
        rank_txt = f" · rank {_esc(rank)}" if rank is not None else ""
        chips.append(
            f'<span class="chip"><i style="background:{_esc(color)}"></i>{_esc(p["name"])}'
            f'{model_bit} · {_esc(alive_txt)}{rank_txt}{pact_txt}</span>'
        )
    return "".join(chips)


def html(game: Game, thoughts: list[dict] | None, models: dict[int, str] | None) -> str:
    """One self-contained HTML page for a finished game. All text escaped."""
    events = list(getattr(game, "events", None) or [])
    thoughts = list(thoughts or [])
    models_raw = models or {}
    models: dict[int, str] = {}
    for k, v in models_raw.items():
        s = _seat_int(k)
        if s is not None and v:
            models[s] = str(v)

    players = _players(game)
    names = _Names(players, events)
    game_over = _game_over(game, events)

    winner = game_over.get("winner")
    ranking = game_over.get("ranking") or []
    reason = game_over.get("reason")
    reason_pretty = _REASON_PRETTY.get(str(reason), reason) if reason else None

    if winner is not None:
        winner_name = names.name(winner)
        banner = (
            f'<div class="win-banner"><div class="winner" style="color:{_esc(_seat_color(winner))}">'
            f'{_esc(winner_name)} wins</div>'
            f'<div class="reason">{_esc(reason_pretty) if reason_pretty else "Final winner"}</div>'
        )
    elif game_over.get("recorded"):
        banner = '<div class="win-banner"><div class="winner">Game over without a single winner</div>'
        banner += f'<div class="reason">{_esc(reason_pretty) if reason_pretty else "No single winner"}</div>'
    else:
        banner = '<div class="win-banner"><div class="winner">Game over not recorded</div>'
        banner += '<div class="reason">No winner event found.</div>'

    if ranking:
        items = []
        for i, seat in enumerate(ranking, start=1):
            items.append(
                f'<li><span class="place">{i}.</span>'
                f'<span style="color:{_esc(_seat_color(seat))}">{_esc(names.name(seat))}</span></li>'
            )
        banner += f'<ul class="ranking">{"".join(items)}</ul>'
    banner += "</div>"

    map_html = _map_svg(game, players, names)
    timeline_html = _timeline(events, names)
    chat_html = _chat(events, names)
    thoughts_html = _thoughts_html(thoughts, names, players)
    pacts_html = _pacts_html(events, names)

    page = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<title>Pactbreaker — game report</title>
<style>{_CSS}</style>
</head>
<body>
<main>
<header>
<h1>Pactbreaker</h1>
{banner}
<div class="players">{_html_players(players, models)}</div>
</header>
<section>
<h2>Map</h2>
{map_html}
</section>
<section>
<h2>Rounds and turns</h2>
{timeline_html}
</section>
<section>
<h2>Talk</h2>
{chat_html}
</section>
<section>
<h2>Thoughts</h2>
{thoughts_html}
</section>
<section>
<h2>Pacts</h2>
{pacts_html}
</section>
<footer>Pactbreaker game report — all player text is shown as plain text.</footer>
</main>
</body>
</html>"""

    return page
