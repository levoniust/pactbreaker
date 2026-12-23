# Pactbreaker (working title)

A turn-based conquest game for people and LLMs in any mix. Each AI rival can be a different model, local or cloud.
They negotiate, sign pacts, keep secrets and betray each other, and you can read what they were thinking. Only one
player wins.

**Status: the back end plays.** Whole games run by themselves between LLMs and simple bots, with a live page to watch them
and read the talks. It is still being tested; people cannot join through a front end yet.

- [How to play](docs/HOW-TO-PLAY.md): the rules with a worked example
- [The game plan](docs/PLAN.md): rules, anti-cheat design, build phases and tests
- [Decisions and questions](docs/QUESTIONS.md): decisions made and still open

Build order: a back end that can play complete games by itself comes first. The visual front end starts only after
the back end passes its gate.
