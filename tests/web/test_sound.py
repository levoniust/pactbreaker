"""Sound and voice tests: offline rendering proves every kind, the fake speech service proves the voice.

Run with the project Python: python -m pytest tests/web/test_sound.py
"""

from __future__ import annotations

import http.server
import json
import math
import struct
import threading

KIND_LIMITS = {"plague": 2.5, "victory": 2.5}  # all others at most 0.8 s
KINDS = ["place", "dice", "hit", "conquer", "pact", "betrayal", "offer",
         "yourturn", "plague", "knockout", "victory", "click"]


def assert_clean_console(web):
    bad = [e for e in web.console_errors if "Failed to load resource" not in e]
    assert bad == [], web.console_errors
    assert web.page_errors == []


# -- a fake speech service: one short wav per request, like tests/test_speech.py --------------

def wav_sine(seconds=0.25, rate=44100, freq=440):
    n = int(rate * seconds)
    data = b"".join(struct.pack("<h", int(12000 * math.sin(2 * math.pi * freq * i / rate)))
                    for i in range(n))
    head = b"RIFF" + struct.pack("<I", 36 + len(data)) + b"WAVE"
    head += b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    head += b"data" + struct.pack("<I", len(data))
    return head + data


class _FakeSpeech:
    def __init__(self):
        self.body = wav_sine()
        self.count = 0
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(length)
                with outer_lock:
                    outer.count += 1
                self.send_response(200)
                self.send_header("Content-Type", "audio/wav")
                self.send_header("Content-Length", str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)

        self._httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever,
                                        kwargs={"poll_interval": 0.02}, daemon=True)
        self._thread.start()

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


outer_lock = threading.Lock()


# -- the sounds -------------------------------------------------------------------------------

RENDER_JS = """async (kinds) => {
  const sound = await import('/js/sound.js');
  const rate = 22050;
  const out = {};
  for (const kind of kinds) {
    const ctx = new OfflineAudioContext(1, rate * 3, rate);
    const dur = sound.renderSound(ctx, kind);
    const buf = await ctx.startRendering();
    const d = buf.getChannelData(0);
    const end = Math.floor(dur * rate);
    const tailStart = Math.floor((dur + 0.05) * rate);
    let body = 0, tail = 0, peak = 0;
    for (let i = 0; i < d.length; i++) {
      const a = Math.abs(d[i]);
      if (i < end) body = Math.max(body, a);
      if (i >= tailStart) tail = Math.max(tail, a);
      peak = Math.max(peak, a);
    }
    out[kind] = {dur, body, tail, peak};
  }
  return out;
}"""


def test_every_kind_is_audible_short_and_below_full_scale(web):
    got = web.page.evaluate(RENDER_JS, KINDS)
    assert set(got) == set(KINDS)
    for kind, r in got.items():
        limit = KIND_LIMITS.get(kind, 0.8)
        assert 0 < r["dur"] <= limit, f"{kind} lasts {r['dur']} s, at most {limit}"
        assert r["body"] > 0.005, f"{kind} is silent"
        assert r["tail"] < 0.002, f"{kind} still sounds after {r['dur']} s"
        assert r["peak"] <= 1.0, f"{kind} passes full scale: {r['peak']}"
    assert_clean_console(web)


def test_twenty_at_once_stay_below_full_scale(web):
    got = web.page.evaluate("""async () => {
      const sound = await import('/js/sound.js');
      const kinds = ['place','dice','hit','conquer','pact','betrayal','offer','yourturn','click'];
      const rate = 22050;
      const ctx = new OfflineAudioContext(1, rate * 3, rate);
      const limiter = sound.makeLimiter(ctx);
      for (let i = 0; i < 20; i++) sound.renderSound(ctx, kinds[i % kinds.length], {t0: 0.05, out: limiter});
      const buf = await ctx.startRendering();
      const d = buf.getChannelData(0);
      let peak = 0, sum = 0;
      for (let i = 0; i < d.length; i++) { const a = Math.abs(d[i]); peak = Math.max(peak, a); sum += a; }
      return {peak, mean: sum / d.length};
    }""")
    assert got["peak"] <= 1.0, f"20 at once pass full scale: {got['peak']}"
    assert got["peak"] > 0.005
    assert_clean_console(web)


def test_throttle_mute_and_hidden_page(web):
    got = web.page.evaluate("""async () => {
      const sound = await import('/js/sound.js');
      const res = {};
      sound.play('place'); // warm-up: the first call wakes the audio context, which is slow
      res.first = sound.play('click');
      res.throttled = sound.play('click');
      await new Promise(r => setTimeout(r, 80));
      res.after = sound.play('click');
      res.unknown = sound.play('no_such_kind');
      sound.audioSettings.muted = true;
      res.muted = sound.play('place');
      sound.audioSettings.muted = false;
      Object.defineProperty(document, 'hidden', {configurable: true, get: () => true});
      res.hiddenOther = sound.play('place');
      res.hiddenAllowed = sound.play('yourturn');
      Object.defineProperty(document, 'hidden', {configurable: true, get: () => false});
      return res;
    }""")
    assert got["first"] is True
    assert got["throttled"] is False, "the same kind played twice within 60 ms"
    assert got["after"] is True
    assert got["unknown"] is False
    assert got["muted"] is False
    assert got["hiddenOther"] is False, "a hidden page played a sound that is not yourturn or offer"
    assert got["hiddenAllowed"] is True
    assert_clean_console(web)


# -- forEvent ----------------------------------------------------------------------------------

CASES = [
    ({"type": "turn_started", "seat": 0}, 0, "yourturn"),
    ({"type": "turn_started", "seat": 1}, 0, None),
    ({"type": "placed"}, 0, "place"),
    ({"type": "roll"}, 0, "dice"),
    ({"type": "conquered"}, 0, "conquer"),
    ({"type": "attack_ended", "data": {"killed": 2}}, 0, "hit"),
    ({"type": "attack_ended", "data": {"killed": 0}}, 0, None),
    ({"type": "pact_signed"}, 0, "pact"),
    ({"type": "pact_broken"}, 0, "betrayal"),
    ({"type": "offer"}, 0, "offer"),
    ({"type": "message", "data": {"to": 0}}, 0, "click"),
    ({"type": "message", "data": {"to": 1}}, 0, None),
    ({"type": "reply"}, 0, None),
    ({"type": "black_death"}, 0, "plague"),
    ({"type": "final_plague"}, 0, "plague"),
    ({"type": "eliminated"}, 0, "knockout"),
    ({"type": "game_over", "data": {"winner": 0}}, 0, "victory"),
    ({"type": "game_over", "data": {"winner": 1}}, 0, None),
    ({"type": "moved"}, 0, None),
    ({"type": "game_started"}, 0, None),
    (None, 0, None),
    ({"type": "turn_started", "seat": 2}, None, None),
]


def test_for_event(web):
    got = web.page.evaluate("""async (cases) => {
      const sound = await import('/js/sound.js');
      return cases.map(([event, seat]) => sound.forEvent(event, seat));
    }""", CASES)
    assert got == [want for *_ , want in CASES], list(zip(CASES, got))
    assert_clean_console(web)


# -- settings and panel ------------------------------------------------------------------------

def test_settings_defaults_and_remembered(web):
    got = web.page.evaluate("""async () => {
      const sound = await import('/js/sound.js');
      const first = {...sound.audioSettings};
      sound.audioSettings.sound = 0.2;
      sound.audioSettings.muted = true;
      return first;
    }""")
    assert got == {"sound": 0.5, "voice": 0.8, "autoSpeak": False, "muted": False}
    web.page.reload()
    web.page.wait_for_load_state("domcontentloaded")
    again = web.page.evaluate("""async () => {
      const sound = await import('/js/sound.js');
      return {...sound.audioSettings};
    }""")
    assert again["sound"] == 0.2 and again["muted"] is True
    assert_clean_console(web)


def test_audio_panel_has_the_controls(web):
    got = web.page.evaluate("""async () => {
      const sound = await import('/js/sound.js');
      const panel = sound.audioPanel();
      document.body.appendChild(panel);
      const sliders = panel.querySelectorAll('input[type=range]');
      const boxes = panel.querySelectorAll('input[type=checkbox]');
      const button = panel.querySelector('button');
      sliders[0].value = '0.3';
      sliders[0].dispatchEvent(new Event('input'));
      boxes[1].checked = true;
      boxes[1].dispatchEvent(new Event('change'));
      const s = {...sound.audioSettings};
      const labels = [...panel.querySelectorAll('label')].map(l => l.textContent);
      return {sliders: sliders.length, boxes: boxes.length, label: button.textContent, s, labels};
    }""")
    assert got["sliders"] == 2 and got["boxes"] == 2
    assert got["label"] == "Try it"
    assert got["s"]["sound"] == 0.3 and got["s"]["muted"] is True
    assert got["labels"] and all(isinstance(s, str) and s for s in got["labels"])
    assert_clean_console(web)


# -- the spoken voice -------------------------------------------------------------------------

def test_voice_without_a_service_is_quiet(web):
    got = web.page.evaluate("""async () => {
      const sound = await import('/js/sound.js');
      const available = await sound.voice.available();
      const spoken = await sound.voice.speak('nosuchgame', 1, {seat: 0, name: 'A'});
      return {available, spoken, playing: sound.voice.playing};
    }""")
    assert got == {"available": False, "spoken": False, "playing": False}
    assert_clean_console(web)


def _game_with_a_message(web, fake):
    """A game where the active seat has placed and sent one message; returns (id, no, token)."""
    status, data, _ = web.request("POST", "/api/speech",
                                  {"url": fake.url, "model": "tts-1", "voices": ["v0"]},
                                  token=web.admin_token)
    assert status == 200, data
    game = web.new_game(seats=[{"kind": "person", "name": "A"}, {"kind": "person", "name": "B"}])
    gid = game["id"]
    _, view, _ = web.request("GET", f"/api/games/{gid}", token=game["seat_tokens"]["0"])
    actor = view["turn"]["seat"]  # the first turn belongs to a seat chosen at random
    token = game["seat_tokens"][str(actor)]
    other = 1 - actor
    _, view, _ = web.request("GET", f"/api/games/{gid}", token=token)
    due = view["turn"]["armies_due"]
    mine = next(t["id"] for t in view["territories"] if t["owner"] == actor)
    status, data, _ = web.request("POST", f"/api/games/{gid}/act",
                                  {"action": {"type": "place",
                                             "placements": [{"territory": mine, "armies": due}]},
                                   "number": view["number"]}, token=token)
    assert status == 200, data
    # the other seat places too; then the turn comes back and messages are allowed
    other_token = game["seat_tokens"][str(other)]
    _, view, _ = web.request("GET", f"/api/games/{gid}", token=other_token)
    due = view["turn"]["armies_due"]
    theirs = next(t["id"] for t in view["territories"] if t["owner"] == other)
    status, data, _ = web.request("POST", f"/api/games/{gid}/act",
                                  {"action": {"type": "place",
                                             "placements": [{"territory": theirs, "armies": due}]},
                                   "number": view["number"]}, token=other_token)
    assert status == 200, data
    _, view, _ = web.request("GET", f"/api/games/{gid}", token=token)
    status, data, _ = web.request("POST", f"/api/games/{gid}/act",
                                  {"action": {"type": "message", "to": other, "text": "hello there"},
                                   "number": view["number"]}, token=token)
    assert status == 200, data
    _, view, _ = web.request("GET", f"/api/games/{gid}", token=token)
    event = next(e for e in view["events"] if e["type"] == "message")
    return gid, event["no"], token


def test_voice_plays_a_message_from_the_service(web):
    fake = _FakeSpeech()
    try:
        gid, no, token = _game_with_a_message(web, fake)
        web.page.evaluate("""async ([gid, token]) => {
          const {tokens} = await import('/js/api.js');
          tokens.save(gid, {seat: 0, token});
        }""", [gid, token])
        web.page.mouse.click(5, 5)  # the first gesture: the browser allows sound now
        got = web.page.evaluate("""async (gid_no) => {
          const [gid, no] = gid_no;
          const sound = await import('/js/sound.js');
          const changes = [];
          const off = sound.voice.onChange(() => changes.push(sound.voice.playing));
          const available = await sound.voice.available();
          const spoken = await sound.voice.speak(gid, no, {seat: 0, name: 'A'});
          const playingNow = sound.voice.playing;
          await new Promise(r => setTimeout(r, 900));
          off();
          return {available, spoken, playingNow, playingAfter: sound.voice.playing, changes};
        }""", [gid, no])
        assert got["available"] is True
        assert got["spoken"] is True
        assert got["playingNow"] is True
        assert got["playingAfter"] is False, "the line never finished"
        assert True in got["changes"] and False in got["changes"]
        assert fake.count >= 1
        assert_clean_console(web)
    finally:
        fake.close()


def test_voice_queue_drops_oldest_and_skips(web):
    fake = _FakeSpeech()
    try:
        gid, no, token = _game_with_a_message(web, fake)
        web.page.evaluate("""async ([gid, token]) => {
          const {tokens} = await import('/js/api.js');
          tokens.save(gid, {seat: 0, token});
        }""", [gid, token])
        web.page.mouse.click(5, 5)
        got = web.page.evaluate("""async (gid_no) => {
          const [gid, no] = gid_no;
          const sound = await import('/js/sound.js');
          const results = [];
          for (let i = 0; i < 8; i++) results.push(await sound.voice.speak(gid, no, {seat: 0}));
          const playing = sound.voice.playing;
          sound.voice.skip();
          await new Promise(r => setTimeout(r, 50));
          sound.voice.stop();
          await new Promise(r => setTimeout(r, 50));
          return {results, playing, after: sound.voice.playing};
        }""", [gid, no])
        assert all(got["results"])          # all eight were queued (five wait, the older drop)
        assert got["playing"] is True
        assert got["after"] is False        # stop() leaves nothing playing
        assert fake.count >= 1
        assert_clean_console(web)
    finally:
        fake.close()