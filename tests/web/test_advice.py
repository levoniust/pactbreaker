import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "src" / "pactbreaker" / "web"

PAGE = """<!doctype html><html><head><meta charset="utf-8"></head><body>
<script type="module">
import { placeAdvice, attackAdvice } from "/js/advice.js";
window.__advice = { placeAdvice, attackAdvice };
</script></body></html>"""


@pytest.fixture
def advice_page(browser):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/":
                body, ctype = PAGE.encode(), "text/html"
            elif path == "/js/advice.js":
                body, ctype = (WEB / "js" / "advice.js").read_bytes(), "text/javascript"
            else:
                self._send(404, "text/plain", b"not found")
                return
            self._send(200, ctype, body)

        def _send(self, code, ctype, body):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    context = browser.new_context(viewport={"width": 800, "height": 600})
    page = context.new_page()
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(f"http://127.0.0.1:{server.server_address[1]}/")
    page.wait_for_function("window.__advice")
    yield page, errors
    context.close()
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def board():
    # 0 Matzoi (seat 0, 2 armies, 3 enemy neighbours) in region 0 with 1,2,3
    # 1 (seat 0), 4 enemy (region 0 missing only 4 -> near complete)
    # 2,3 seat 0 quieter; 5,6,7 enemies; 8 seat 1 with many enemies but region far
    return {
        "owner": [0, 0, 0, 0, 1, 1, 1, 1, 1],
        "armies": [2, 5, 3, 4, 3, 4, 3, 3, 2],
        "reserved": [0, 0, 0, 0, 0, 0, 0, 0, 0],
        "world": {
            "territories": [
                {"id": 0, "name": "Matzoi", "region": 1},
                {"id": 1, "name": "Utla", "region": 0},
                {"id": 2, "name": "Bedgoib", "region": 0},
                {"id": 3, "name": "Femmilcer", "region": 0},
                {"id": 4, "name": "Ode", "region": 0},
                {"id": 5, "name": "Enem1", "region": 1},
                {"id": 6, "name": "Enem2", "region": 1},
                {"id": 7, "name": "Enem3", "region": 1},
                {"id": 8, "name": "Enem4", "region": 1},
            ],
            "regions": [{"id": 0, "name": "North"}, {"id": 1, "name": "South"}],
            "edges": [[0, 5], [0, 6], [0, 7], [1, 5], [2, 6], [3, 7], [1, 2], [2, 3], [1, 4]],
        },
    }


def test_place_prefers_near_complete_region(advice_page):
    page, errors = advice_page
    result = page.evaluate("(b) => window.__advice.placeAdvice(b, 0, 3)", board())
    assert result["territory"] == 1  # near-complete North, threatened by Enem1
    assert "Utla" in result["reason"] and result["reason"].count(".") == 1
    assert errors == []


def test_place_most_threatened_when_no_region_near(advice_page):
    page, errors = advice_page
    b = board()
    b["owner"][4] = 0  # region complete, so near-complete no longer applies
    result = page.evaluate("(b) => window.__advice.placeAdvice(b, 0, 2)", b)
    assert result["territory"] == 0  # 3 enemies next to it, only 2 armies
    assert result["reason"] == "Matzoi: 3 enemies next to it, and only 2 armies."
    assert errors == []


def test_place_odd_inputs(advice_page):
    page, errors = advice_page
    out = page.evaluate("""() => {
      const b = """ + json.dumps(board()) + """;
      return {
        nullBoard: window.__advice.placeAdvice(null, 0, 1),
        zero: window.__advice.placeAdvice(b, 0, 0),
        negative: window.__advice.placeAdvice(b, 0, -1),
        badSeat: window.__advice.placeAdvice(b, "0", 1),
        noEnemy: window.__advice.placeAdvice({owner:[0,0], armies:[3,3], reserved:[0,0], world:{territories:[{id:0,name:"A",region:0},{id:1,name:"B",region:0}], regions:[{id:0,name:"R"}], edges:[[0,1]]}}, 0, 1),
        unknown: window.__advice.placeAdvice({owner:[0,1], armies:[null,3], reserved:[0,0], world:{territories:[{id:0,name:"A",region:0},{id:1,name:"B",region:0}], regions:[{id:0,name:"R"}], edges:[[0,1]]}}, 0, 1),
      };
    }""")
    assert out == {"nullBoard": None, "zero": None, "negative": None, "badSeat": None, "noEnemy": None, "unknown": None}
    assert errors == []


def test_attack_best_chance_and_sixty_floor(advice_page):
    page, errors = advice_page
    b = board()
    b["armies"] = [5, 5, 5, 5, 3, 3, 3, 3, 3]  # free 4 everywhere own
    odds = [{"from": 0, "to": 5, "chance": 0.59}, {"from": 0, "to": 6, "chance": 0.74}, {"from": 1, "to": 5, "chance": 0.61}]
    result = page.evaluate("([b, o]) => window.__advice.attackAdvice(b, 0, o)", [b, odds])
    assert result["from"] == 0 and result["to"] == 6 and "74%" in result["reason"]
    assert page.evaluate("([b, o]) => window.__advice.attackAdvice(b, 0, o.slice(0, 1))", [b, odds]) is None
    assert errors == []


def test_attack_completing_region_first(advice_page):
    page, errors = advice_page
    b = board()
    b["armies"] = [5, 5, 5, 5, 3, 3, 3, 3, 3]
    # 1 -> 4 completes North (only 4 missing); 0 -> 5 is a better chance but not completing
    odds = [{"from": 0, "to": 5, "chance": 0.95}, {"from": 1, "to": 4, "chance": 0.65}]
    result = page.evaluate("([b, o]) => window.__advice.attackAdvice(b, 0, o)", [b, odds])
    assert (result["from"], result["to"]) == (1, 4)
    assert "completes the North region" in result["reason"]
    assert errors == []


def test_attack_odd_inputs_and_forms(advice_page):
    page, errors = advice_page
    b = board()
    b["armies"] = [5, 5, 5, 5, 3, 3, 3, 3, 3]
    out = page.evaluate("""([b]) => ({
      nullOdds: window.__advice.attackAdvice(b, 0, null),
      mapForm: window.__advice.attackAdvice(b, 0, new Map([["0|6", 0.8]])),
      weakSource: window.__advice.attackAdvice({...b, armies: [2,5,5,5,3,3,3,3,3]}, 0, [{from: 0, to: 6, chance: 0.99}]),
      notNeighbour: window.__advice.attackAdvice(b, 0, [{from: 0, to: 4, chance: 0.99}]),
      unknownDefender: window.__advice.attackAdvice({...b, armies: [5,5,5,5,3,3,null,3,3]}, 0, [{from: 0, to: 6, chance: 0.99}]),
    })""", [b])
    assert out["nullOdds"] is None and out["mapForm"]["to"] == 6
    assert out["weakSource"] is None and out["notNeighbour"] is None
    # unknown defender armies do not disqualify an odds entry the caller gave (fog callers simply do not ask)
    assert out["unknownDefender"]["to"] == 6
    assert errors == []
