"""Notes of a model with names instead of numbers (words.js): only what cannot mean anything else."""
from tests.web.conftest import WEB_DIR

LANDS = [{"id": 0, "name": "Oak"}, {"id": 4, "name": "Elm"}, {"id": 7, "name": "Fir"}, {"id": 10, "name": "Ash"}, {"id": 11, "name": "Yew"}]
PLAYERS = [{"seat": 0, "name": "Ada"}, {"seat": 2, "name": "Cleo"}]
CASES = [
    ("Concentrate on Fir (7) to 4 to attack Elm (4, 2 defenders)", "Concentrate on Fir to 4 to attack Elm (2 defenders)"),
    ("Attack 11->10 (chance 0.47) then 10→4.", "Attack Yew → Ash (chance 0.47) then Ash → Elm."),
    ("I own 10 (Ash), 11 (Yew).", "I own Ash, Yew."),
    ("Move 7 armies from Ash 10 to Yew 11, leaving 10 with 4.", "Move 7 armies from Ash to Yew, leaving 10 with 4."),
    ("Joint target on Cleo (seat 2), then seat 0's territory 0.", "Joint target on Cleo, then Ada's Oak."),
    ("Attack 10 from 11 with 7 free", "Attack Ash from Yew with 7 free"),
    # these may be numbers of armies: they stay
    ("Give Elm 4 armies and Fir 7 new armies", "Give Elm 4 armies and Fir 7 new armies"),
    ("Fir has 7 vs 4", "Fir has 7 vs 4"),
    ("Elm 4 vs 1", "Elm 4 vs 1"),
    ("chance 0.4->0.7, 104->10, 4->99", "chance 0.4->0.7, 104->10, 4->99"),
    ("Attack 10 from 11 armies", "Attack 10 from 11 armies"),
    ("Yew 11.5 and Elm 40 and Welm 4", "Yew 11.5 and Elm 40 and Welm 4"),
    ("<b>Oak (0)</b>", "<b>Oak</b>"),
]


def run(browser, calls):
    page = browser.new_page()
    try:
        return page.evaluate("""async ([source, calls]) => {
          const mod = await import(URL.createObjectURL(new Blob([source], { type: "text/javascript" })));
          return calls.map((args) => mod.withNames(...args));
        }""", [(WEB_DIR / "js" / "words.js").read_text(encoding="utf-8"), calls])
    finally:
        page.close()


def test_notes_get_names(browser):
    got = run(browser, [[text, LANDS, PLAYERS] for text, _ in CASES])
    assert got == [want for _, want in CASES]


def test_odd_inputs(browser):
    odd = [{"id": 1, "name": "A.*(b"}, None, {"id": "x", "name": "Q"}, {"id": 2, "name": ""}, {"id": 3, "name": "$& $1"}]
    got = run(browser, [[None, None, None], ["A.*(b (1)", odd, [None]], ["3 ($& $1), territory 3", odd, []], ["seat 5, territory 9", LANDS, PLAYERS]])
    assert got == ["", "A.*(b", "$& $1, $& $1", "seat 5, territory 9"]
