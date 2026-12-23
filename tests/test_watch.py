"""The live viewing page: complete log, no dice key, read-only, saved games can be shown again."""

import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from pactbreaker import watch


def _config(**settings):
    return {"settings": {"territories": 12, "regions": 3, **settings},
            "seats": [{"name": "Ann", "bot": "faker", "label": "Model A"}, {"name": "Bob", "bot": "greedy"},
                      {"name": "Cleo", "bot": "opportunist"}]}


@pytest.fixture()
def served(tmp_path):
    servers = []

    def start(show):
        server = watch.serve(show, "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_address[1]}"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as answer:
        return json.load(answer)


def test_a_whole_game_reaches_the_page_in_pieces_and_is_saved(tmp_path, served):
    show = watch.Show(_config(), tmp_path)
    url = served(show)
    show.runner.start()
    seen, after, deadline = {}, -1, time.time() + 20
    while time.time() < deadline:
        data = _get(f"{url}/data?after={after}")
        if data["board"]["phase"] != "over":  # the key is an event only after the end
            assert "dice_revealed" not in json.dumps(data["records"])
            assert show.game.dice.key.hex() not in json.dumps(data)
        seen.update({r["no"]: r for r in data["records"]})
        after = data["revision"]
        if data["status"].get("state") == "over":
            break
        time.sleep(0.01)
    seen.update({r["no"]: r for r in _get(f"{url}/data?after={after}")["records"]})
    assert [seen[n]["event"] for n in sorted(seen)] == json.loads(json.dumps(show.game.events))
    again = _get(served(watch.Replay(tmp_path / "game.json")) + "/data?after=-1")
    assert again["replay"] is True and again["board"]["labels"] == ["Model A", "bot: greedy", "bot: opportunist"]
    assert [r["event"] for r in again["records"]] == json.loads(json.dumps(show.game.events))


def test_pieces_of_a_thought_become_one_record_until_something_happens():
    log = watch.Log()
    for piece in ("I ", "wait."):
        log.publish("thinking", {"seat": 0, "turn_no": 1, "text": piece})
    first = log.since(-1)
    log.publish("text", {"seat": 0, "turn_no": 1, "text": "{}"})
    log.publish("event", {"type": "message", "data": {"text": "hi"}})
    log.publish("text", {"type": "message", "data": {"text": "hi"}})  # the runner sends talk twice: shown once
    log.publish("thinking", {"seat": 0, "turn_no": 1, "text": "Next."})
    assert [r["text"] for r in first["records"]] == ["I wait."]
    assert [(r["kind"], r.get("text")) for r in log.since(-1)["records"]] == [
        ("thinking", "I wait."), ("text", "{}"), ("event", None), ("thinking", "Next.")]
    assert [r["no"] for r in log.since(first["revision"])["records"]] == [1, 2, 3]
    assert log.since(log.revision)["records"] == []


def test_the_page_is_read_only_and_answers_bad_requests_cleanly(tmp_path, served):
    url = served(watch.Show(_config(), tmp_path))
    with urllib.request.urlopen(url + "/", timeout=5) as answer:
        assert b"<title>Pactbreaker</title>" in answer.read()
        assert "default-src 'none'" in answer.headers["Content-Security-Policy"]
    for path, method, code in (("/data?after=x", "GET", 400), ("/../runner.py", "GET", 404), ("/data", "POST", 501)):
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(urllib.request.Request(url + path, method=method), timeout=5)
        assert error.value.code == code


def test_model_text_is_never_put_into_the_page_as_html():
    page = watch.PAGE.read_text(encoding="utf-8")
    assert "innerHTML" not in page and "insertAdjacentHTML" not in page and "document.write" not in page


def test_an_existing_game_is_not_overwritten(tmp_path):
    (tmp_path / "game.json").write_text("{}")
    (tmp_path / "config.json").write_text(json.dumps(_config()))
    with pytest.raises(SystemExit):
        watch.main([str(tmp_path / "config.json"), "--folder", str(tmp_path), "--port", "0"])
    assert (tmp_path / "game.json").read_text() == "{}"
