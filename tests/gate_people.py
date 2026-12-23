"""Gate A5: two scripted people and two LLMs play a whole game through the server; nobody learns another player's secrets.

    tests/gate_people.py URL=MODEL URL=MODEL      e.g. http://127.0.0.1:8080=some-model

The people use only what a front end has: their token, their view, their live stream. Every private word, deal and thought of
the game is then searched for in everything each player ever received; for the LLMs that is every request sent to their server.
"""
from __future__ import annotations

import http.client
import http.server
import json
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from pactbreaker.server import GameServer

SETTINGS = {"players": 4, "territories": 16, "regions": 4, "win_mode": "round_limit", "round_limit": 4, "messages_per_turn": 4}


def recorder(target: str, seen: list[str]) -> str:
    """Passes everything on to the model server and keeps what was asked. Returns its own address."""
    where = urllib.parse.urlsplit(target)

    class Pass(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _go(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append(body.decode("utf-8", "replace"))
            conn = http.client.HTTPConnection(where.hostname, where.port, timeout=900)
            conn.request(self.command, self.path, body or None, {"Content-Type": "application/json"} if body else {})
            answer = conn.getresponse()
            self.send_response(answer.status)
            self.send_header("Content-Type", answer.getheader("Content-Type") or "application/json")
            self.send_header("Connection", "close")
            self.end_headers()
            while piece := answer.read1(65536):
                self.wfile.write(piece)
                self.wfile.flush()
            self.close_connection = True

        do_GET = do_POST = _go

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pass)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"


class Person:
    """Knows only its token and the address of the server."""

    def __init__(self, base: str, game: str, seat: int, token: str):
        self.base, self.game, self.seat, self.token = base, game, seat, token
        self.got: list[str] = []
        self.done: set = set()
        self.refused: list[str] = []
        self.ended_it = False
        threading.Thread(target=self._listen, daemon=True).start()

    def call(self, path: str, body=None):
        request = urllib.request.Request(f"{self.base}/api/games/{self.game}{path}", None if body is None else json.dumps(body).encode(),
                                         {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as answer:
                text, status = answer.read().decode(), answer.status
        except urllib.error.HTTPError as error:
            text, status = error.read().decode(), error.code
        if '"game_over"' in text:
            self.ended_it = self.ended_it or path == "/act"  # the last move: its answer holds the end and the dice key, as it should
        else:
            self.got.append(text)
        return status, json.loads(text)

    def _listen(self):
        request = urllib.request.Request(f"{self.base}/api/games/{self.game}/live", headers={"Authorization": f"Bearer {self.token}"})
        try:
            with urllib.request.urlopen(request, timeout=900) as stream:
                for line in stream:
                    if b'"game_over"' in line:
                        return  # after the end everything may be seen
                    self.got.append(line.decode())
        except OSError:
            pass

    def step(self, others: list[int]) -> bool:
        """One look and at most one action; True when the game is over."""
        status, view = self.call("")
        assert status == 200, view
        if view["phase"] == "over":
            return True
        action = self.decide(view, others)
        if action:
            status, answer = self.call("/act", {"action": action, "number": view["number"]})
            if status != 200:
                self.refused.append(f"{action} -> {status} {answer}")
                self.done.add((view["turn_no"], action["type"], str(action.get("from"))))
        return False

    def decide(self, view: dict, others: list[int]) -> dict | None:
        me, turn = self.seat, view["turn"]
        for item in turn.get("open") or []:
            if item["to"] == me:
                offer = item.get("terms")
                if offer:
                    pay = offer.get("stakes", {}).get(str(me), 0) + offer.get("sweeteners", {}).get(str(me), 0)
                    return {"type": "answer", "id": item["id"], "answer": "refuse" if pay else "accept", **({} if pay else {"sources": []})}
                return {"type": "reply", "id": item["id"], "text": f"SECRET-REPLY-{me}-{item['id']}"}
        if turn["seat"] != me or turn.get("open"):
            return None
        mine = {t["id"]: t for t in view["territories"] if t["owner"] == me}
        land = {t["id"]: t for t in view["territories"]}
        near: dict[int, list[int]] = {t: [] for t in land}
        for a, b in list(view["world"]["edges"]) + list(view["world"]["sea_edges"]):
            if b not in near[a]:
                near[a].append(b)
                near[b].append(a)
        no = view["turn_no"]
        if view["phase"] in ("placement", "reinforce"):
            if view["phase"] == "reinforce":
                for other in others:
                    if (no, "talk", other) not in self.done and view["players"][other]["alive"]:
                        self.done.add((no, "talk", other))
                        if (no + other) % 2:
                            return {"type": "message", "to": other, "text": f"SECRET-WORD-{me}-{other}-{no}"}
                        return {"type": "offer", "to": other, "text": f"SECRET-OFFER-{me}-{other}-{no}", "sources": [], "terms": {
                            "kind": "ceasefire", "rounds": 1, "secret": True, "stakes": {str(me): 0, str(other): 0},
                            "sweeteners": {str(me): 0, str(other): 0}}}
            front = [t for t in mine if any(land[n]["owner"] != me for n in near[t])] or list(mine)
            return {"type": "place", "placements": [{"territory": front[0], "armies": turn["armies_due"]}] if turn["armies_due"] else []}
        if view["phase"] == "attack":
            for t, row in mine.items():
                free = row["armies"] - row.get("reserved", 0) - 1
                for n in near[t]:
                    if land[n]["owner"] not in (me, None) and free > land[n]["armies"] + 1 and (no, "attack", str(t)) not in self.done:
                        self.done.add((no, "attack", str(t)))
                        return {"type": "attack", "from": t, "to": n, "stop_when_armies_left": 1}
            return {"type": "end_attacks"}
        return {"type": "end_turn"}


def main(servers: list[str]) -> bool:
    folder = tempfile.mkdtemp()
    httpd = GameServer(("127.0.0.1", 0), folder)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    admin = open(folder + "/admin-token", encoding="utf-8").read().strip()

    def post(path, body):
        request = urllib.request.Request(base + path, json.dumps(body).encode(), {"Authorization": f"Bearer {admin}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=60) as answer:
            return json.load(answer)

    asked: dict[int, list[str]] = {}
    seats: list[dict] = [{"kind": "person", "name": "Pia"}, {"kind": "llm", "name": "Lea"}, {"kind": "person", "name": "Paul"}, {"kind": "llm", "name": "Leo"}]
    for seat, server in zip((1, 3), servers):
        url, model = server.rsplit("=", 1)
        asked[seat] = []
        seats[seat]["model_id"] = post("/api/models", {"name": seats[seat]["name"], "url": recorder(url, asked[seat]), "model": model, "effort": "low"})["id"]
    made = post("/api/games", {"settings": SETTINGS, "seats": seats})
    tokens = made["seat_tokens"]
    tokens = {int(k): v for k, v in (tokens.items() if isinstance(tokens, dict) else enumerate(tokens)) if v}
    people = {seat: Person(base, made["id"], seat, tokens[seat]) for seat in (0, 2)}
    begun = time.time()
    while not all([p.step([s for s in range(4) if s != seat]) for seat, p in people.items()]):
        if time.time() - begun > 1500:
            print("too slow, not finished")
            return False
        time.sleep(0.15)
    record = httpd.find(made["id"])
    events, thoughts = record.game.events, record.runner.thoughts
    received = {seat: "\n".join(p.got) for seat, p in people.items()} | {seat: "\n".join(texts) for seat, texts in asked.items()}
    problems, checked = [], 0
    last = max(thought["no"] for thought in thoughts)
    for seat, text in received.items():
        for event in events:
            who = event.get("visible_to")
            words = (event["data"] or {}).get("text")
            if who is not None and seat not in who and words and len(words) > 12:
                checked += 1
                if json.dumps(words)[1:-1] in text or words in text or json.dumps(words, ensure_ascii=False)[1:-1] in text:
                    problems.append(f"seat {seat} received the private words of event {event['no']}")
        for thought in thoughts:
            if thought["no"] == last:
                continue  # thought for the last move: may be sent once that move has ended the game, just before the end itself
            if thought["seat"] != seat and len(thought["text"]) > 40:
                checked += 1
                if thought["text"][:200] in text or json.dumps(thought["text"][:200])[1:-1] in text:
                    problems.append(f"seat {seat} received a thought of seat {thought['seat']}")
        if any(d["data"].get("key") and d["data"]["key"] in text for d in events if d["type"] == "dice_revealed"):
            problems.append(f"seat {seat} received the dice key")
        if any(token in text for other, token in tokens.items() if other != seat) or admin in text:
            problems.append(f"seat {seat} received a token")
    own = sum(f"SECRET-WORD-{s}-" in received[t] for s in (0, 2) for t in (1, 3))
    talk = {k: sum(e["type"] == k for e in events) for k in ("message", "reply", "offer", "answer", "pact_signed", "pact_broken", "fallback")}
    print("events", len(events), talk, f"| {time.time() - begun:.0f} s | LLM requests", {s: len(a) for s, a in asked.items()})
    print("refused actions of the people:", len(people[0].refused) + len(people[2].refused), people[0].refused[:2] + people[2].refused[:2])
    print(f"{checked} secrets looked for; words of people that did reach the LLM they were meant for: {own} of 4")
    print("the last move was made by a person:", [seat for seat, p in people.items() if p.ended_it])
    print("problems:", problems[:5] or "none", "| PASSED" if not problems and own and checked > 50 else "| FAILED")
    httpd.stop_games()
    httpd.shutdown()
    return not problems and own > 0 and checked > 50


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1:3]) else 1)
