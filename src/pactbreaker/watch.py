"""Watch one game live in a browser: board, talk, pacts, battles and what every model thinks.

python -m pactbreaker.watch game.json --folder DIR [--host 127.0.0.1] [--port 8140]
python -m pactbreaker.watch --replay DIR/game.json

A plain viewing page until the real front end exists. It is read-only: nobody can change the game with it. It shows
every secret of the game except the dice key, so it is only for games without people. The names in the game stay
neutral; which model plays a seat is shown on the page only, never told to the models.

game.json: {"settings": {...}, "world_code": "...", "seats": [{"name": "Ann", "label": "Model A", "url": "http://...",
"model": "...", "effort": "high", "max_tokens": 32000, "time_limit": 600} or {"name": "Bob", "bot": "greedy"}]}
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import settings as settings_module, views, worldgen
from .dice import SecretDice
from .engine import Game
from .llm.connect import ChatModel
from .runner import Runner

PAGE = Path(__file__).with_name("watch.html")


class Log:
    """Everything that happened, in order. Pieces of a thought grow one record until something else happens."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.records: list[dict[str, Any]] = []
        self.revision = 0
        self.status: dict[str, Any] = {}
        self._open: dict[int, dict[str, Any]] = {}

    def publish(self, kind: str, data: Any) -> None:
        with self._lock:
            if kind == "status":
                self.status = {"state": data["state"], "seat": data["seat"], "message": data["message"], "time": time.time()}
                self.revision += 1
            elif kind == "event":
                self._open.clear()
                self._add("event", {"event": data})
            elif kind in ("text", "thinking") and "type" not in data:  # talk events come a second time as "text"
                seat = data["seat"]
                record = self._open.get(seat)
                if record is None or record["kind"] != kind:
                    record = self._add(kind, {"seat": seat, "turn_no": data["turn_no"], "text": ""})
                    self._open[seat] = record
                record["text"] += data["text"]
                record["until"] = time.time()
                self.revision += 1
                record["revision"] = self.revision

    def _add(self, kind: str, fields: dict[str, Any]) -> dict[str, Any]:
        self.revision += 1
        now = time.time()
        record = {"no": len(self.records), "revision": self.revision, "kind": kind, "time": now, "until": now, **fields}
        self.records.append(record)
        return record

    def since(self, revision: int) -> dict[str, Any]:
        with self._lock:
            changed = [dict(r) for r in self.records if r["revision"] > revision]
            return {"revision": self.revision, "records": changed, "status": dict(self.status), "now": time.time()}


class Show:
    """One game with its runner, its log and its saved copy."""

    def __init__(self, config: dict[str, Any], folder: Path):
        seats = config["seats"]
        settings = settings_module.make("standard", **{**config.get("settings", {}), "players": len(seats)})
        world = worldgen.generate(settings, config.get("world_code"))
        names = [s["name"] for s in seats]
        self.labels = [s.get("label") or f"bot: {s.get('bot')}" for s in seats]
        self.game = Game.new(settings, world, SecretDice.fresh(), names)
        self.log = Log()
        self.log.publish("event", self.game.events[0])
        for event in self.game.events[1:]:
            self.log.publish("event", event)
        self.file = folder / "game.json"
        self.runner = Runner(self.game, [self._seat(s) for s in seats], None, None, publish=self._publish)

    @staticmethod
    def _seat(spec: dict[str, Any]) -> dict[str, Any]:
        if spec.get("bot"):
            return {"kind": "bot", "bot": spec["bot"]}
        model = ChatModel(spec["url"], spec["model"], effort=spec.get("effort", "xhigh"),
                          max_tokens=spec.get("max_tokens", 32000))
        return {"kind": "llm", "model": model, "personality": spec.get("personality"),
                "time_limit": spec.get("time_limit", 600)}

    def _publish(self, kind: str, data: Any) -> None:
        self.log.publish(kind, data)
        if kind == "event" and data["type"] in ("turn_ended", "dice_revealed"):
            self.save()

    def board(self) -> dict[str, Any]:
        board = views.spectator(self.game)
        del board["events"]  # they are in the log
        return dict(board, labels=self.labels, stats=self.runner.stats, error=self.runner.last_error)

    def data(self, revision: int) -> dict[str, Any]:
        return dict(self.log.since(revision), board=self.board())

    def save(self) -> None:
        part = self.file.with_suffix(".part")
        part.write_text(json.dumps(self.data(-1)), encoding="utf-8")
        os.replace(part, self.file)


class Replay:
    """A saved game, shown by the same page."""

    def __init__(self, file: Path):
        self._saved = json.loads(file.read_text(encoding="utf-8"))

    def data(self, revision: int) -> dict[str, Any]:
        records = [r for r in self._saved["records"] if r["revision"] > revision]
        return dict(self._saved, records=records, replay=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "Pactbreaker"
    sys_version = ""

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:  # noqa: N802
        parts = urllib.parse.urlsplit(self.path)
        if parts.path == "/":
            self._send(200, "text/html; charset=utf-8", PAGE.read_bytes())
        elif parts.path == "/data":
            after = urllib.parse.parse_qs(parts.query).get("after", ["-1"])[0]
            try:
                revision = int(after[:12])
            except ValueError:
                self._send(400, "text/plain", b"after must be a number")
                return
            self._send(200, "application/json", json.dumps(self.server.show.data(revision)).encode())
        else:
            self._send(404, "text/plain", b"not found")

    def _send(self, status: int, kind: str, body: bytes) -> None:
        self.send_response(status)
        for name, value in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                            ("X-Content-Type-Options", "nosniff"),
                            ("Content-Security-Policy", "default-src 'none'; connect-src 'self'; "
                                                        "style-src 'unsafe-inline'; script-src 'unsafe-inline'")):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


def serve(show: Any, host: str, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.show = show
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pactbreaker.watch")
    parser.add_argument("config", nargs="?", help="JSON file with settings and seats")
    parser.add_argument("--replay", help="a saved game.json")
    parser.add_argument("--folder", default=".", help="where game.json is saved after every turn")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8140)
    args = parser.parse_args(argv)
    if bool(args.config) == bool(args.replay):
        parser.error("give a config file or --replay")
    if args.replay:
        show: Any = Replay(Path(args.replay))
    else:
        folder = Path(args.folder)
        folder.mkdir(parents=True, exist_ok=True)
        show = Show(json.loads(Path(args.config).read_text(encoding="utf-8")), folder)
        if show.file.exists():
            parser.error(f"{show.file} exists already; choose another folder")
    server = serve(show, args.host, args.port)  # first the page: when the port is taken, no game starts
    if not args.replay:
        show.runner.start()
    print(f"watching on port {server.server_address[1]}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if not args.replay:
            show.runner.stop()
            show.save()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
