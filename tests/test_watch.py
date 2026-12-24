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


def _finish(show, seconds=20):
    show.runner.start()
    deadline = time.time() + seconds
    while show.runner.status()["state"] != "over" and time.time() < deadline:
        time.sleep(0.01)
    assert show.runner.status()["state"] == "over", show.runner.status()


@pytest.mark.parametrize("page", ["as saved", "lost", "damaged"])
def test_a_stopped_game_goes_on_where_it_was(tmp_path, page):
    for again in range(5):  # 1 game in 1500 is won before round 3: then another game
        folder = tmp_path / str(again)
        first = watch.Show(_config(), folder)
        first.runner.start()
        deadline = time.time() + 20
        while first.game.state.round < 3 and first.game.state.winner is None and time.time() < deadline:
            time.sleep(0.001)
        first.runner.stop()  # and no save of the page, like after a kill
        if first.game.state.round >= 3:
            break
    assert first.game.state.round >= 3
    tmp_path = folder
    before = json.loads(json.dumps(first.game.events))
    if page == "lost":
        (tmp_path / "game.json").unlink()
    elif page == "damaged":
        (tmp_path / "game.json").write_text("{")
    second = watch.Show(_config(), tmp_path, resume=True)
    assert json.loads(json.dumps(second.game.events)) == before
    _finish(second)
    shown = [r["event"] for r in second.data(-1)["records"] if r["kind"] == "event"]
    assert json.loads(json.dumps(shown)) == json.loads(json.dumps(second.game.events)) and shown[: len(before)] == before
    revisions = [r["revision"] for r in second.data(-1)["records"]]
    assert revisions == sorted(set(revisions))


def test_thoughts_that_the_page_did_not_save_come_back_at_their_place():
    log = watch.Log()
    old = [{"no": 0, "revision": 1, "kind": "event", "time": 1, "until": 1, "event": {"no": 0}}]
    thoughts = [{"no": n, "seat": 1, "turn_no": 0, "kind": k, "text": f"{k} {n}"} for n in (0, 1, 2) for k in ("thinking", "diary")]
    log.restore(old, [{"no": 0}, {"no": 1}], thoughts)
    assert [r.get("text") or r["event"]["no"] for r in log.records] == [
        0, "thinking 1", '{"diary": "diary 1"}', 1, "thinking 2", '{"diary": "diary 2"}']


def test_resume_needs_the_same_players_and_a_save(tmp_path):
    config = tmp_path / "config.json"
    config.write_text(json.dumps(_config()))
    with pytest.raises(SystemExit):
        watch.main([str(config), "--folder", str(tmp_path / "empty"), "--resume", "--port", "0"])
    watch.Show(_config(), tmp_path)
    other = _config()
    other["seats"][0]["name"] = "Zoe"
    config.write_text(json.dumps(other))
    with pytest.raises(SystemExit):
        watch.main([str(config), "--folder", str(tmp_path), "--resume", "--port", "0"])


def test_a_model_keeps_its_diary_after_a_restart_but_a_new_player_does_not_get_it(tmp_path):
    from pretend_llm import PretendLLM

    with PretendLLM(delay=0) as pretend:
        config = _config(win_mode="round_limit", round_limit=4)
        config["seats"][0] = {"name": "Ann", "label": "Model A", "url": pretend.url, "model": "good", "effort": "low"}
        for again in range(5):  # now and then somebody has won before round 3: then another game
            folder = tmp_path / str(again)
            first = watch.Show(config, folder)
            first.runner.start()
            deadline = time.time() + 20
            while first.game.state.round < 3 and first.game.state.winner is None and time.time() < deadline:
                time.sleep(0.005)
            first.runner.stop()
            if first.game.state.round >= 3 or first.game.state.winner is None:
                break
        assert first.game.state.round >= 3
        noted = list(first.runner._llm[0].diary)
        second = watch.Show(config, folder, resume=True)
        saved = second.runner._saved_diary(0)
        assert saved and noted[: len(saved)] == saved and len(noted) - len(saved) <= 1  # an answer that came after stop()
        noted = saved
        assert 0 <= first.runner.stats[0]["questions"] - second.runner.stats[0]["questions"] <= 1
        asked = second.runner.stats[0]["questions"]
        _finish(second)
        if second.runner.stats[0]["questions"] > asked:  # else Ann was knocked out before her next turn
            assert second.runner._llm[0].diary[: len(noted)] == noted and len(second.runner._llm[0].diary) > len(noted)
        second.runner.replace(0, {"kind": "bot", "bot": "greedy"})
        third = watch.Show(config, folder, resume=True)
        assert third.runner._saved_diary(0) == []


def test_a_broken_rule_is_written_down_and_the_game_goes_on(tmp_path, monkeypatch):
    show = watch.Show(_config(), tmp_path)
    monkeypatch.setattr(watch.simulate, "check_invariants", lambda *a: (_ for _ in ()).throw(ValueError("armies vanished")))
    _finish(show)
    assert "armies vanished" in show.problems.read_text()


def test_a_normal_game_has_no_problems(tmp_path):
    show = watch.Show(_config(territories=18, regions=4), tmp_path)
    _finish(show)
    assert not show.problems.exists()


def test_why_an_answer_did_not_count_is_kept(tmp_path):
    from pretend_llm import PretendLLM

    with PretendLLM(delay=0) as pretend:
        config = _config(win_mode="round_limit", round_limit=1)
        config["seats"][0] = {"name": "Ann", "label": "Model A", "url": pretend.url, "model": "stubborn", "effort": "low"}
        show = watch.Show(config, tmp_path)
        _finish(show)
        reasons = [t["text"] for t in show.store.thoughts(show.game_id) if t["kind"] == "mistake"]
        assert len(reasons) >= 2 and all(reasons)
