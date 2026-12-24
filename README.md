# Pactbreaker

A turn-based conquest game for people and AI models in any mix. Each rival can be a different language model, on your
own computer or in the cloud. They negotiate, sign pacts, keep secrets and betray each other, and afterwards you can
read what they were thinking. Only one player wins.

![A finished game between two models: the map, the course of the game and one player's thoughts](docs/replay.png)

It is a game and also a small test bench: how do different models think, keep their word and work together?

## Start

You need Python 3.12 or newer. The game itself uses nothing else.

```
git clone https://github.com/levoniust/pactbreaker.git
cd pactbreaker
pip install .
python -m pactbreaker.server
```

Open the address it prints, the whole line with `#admin=` in it, and press **Play now**. That is your host link: each
browser needs it once and remembers it. The game runs in the browser, so other computers and phones install nothing. Without a language model you play against simple bots. Under **AI
models** you connect any server that speaks the OpenAI chat format, such as llama.cpp, LM Studio, Ollama or vLLM, or a
cloud service with your own key.

To play with others in your home network, start it with `--host 0.0.0.0 --allow-host THE-COMPUTER'S-ADDRESS` and give
them the room code. It is meant for a network you trust. Please do not put it on the open internet.

## What is in it

- 2 to 6 players: people, language models and bots at one table
- talks, public and secret pacts, deposits that are lost when a pact is broken
- a new map for every game, or one you draw yourself
- fog of war, three ways to win, and a setting for nearly everything
- fair dice that can be checked after the game; nobody is told who is a person and who is a model
- games save themselves and can run over days
- replays with highlights and the thoughts of the models, tournaments, ratings
- messages read aloud by a speech program of your own

## More

- [How to play](docs/HOW-TO-PLAY.md): the rules with a worked example
- [The game plan](docs/PLAN.md): the design, how cheating is prevented, and the tests
- [Contracts](docs/CONTRACTS.md): how the parts fit together, for people who want to read the code

**Status:** playable. The rules engine and server came through two attack rounds in a row without a new finding (rounds 29 and 30); the pages are still being improved. Most of the code and tests were written by language models, checked by
another one. Expect rough edges.

Tests: `pip install pytest hypothesis pytest-xdist pytest-timeout playwright`, `playwright install chromium`, then
`python -m pytest`.

Licence: [MIT](LICENSE).
