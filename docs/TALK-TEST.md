# Gate A4: does talking make a difference?

Written on 2026-12-23, before the first game of this test was played. The rules below do not change after the start.

**Games.** 24 pairs. Both games of a pair use the same map, settings and models on the same seats. In one the players can talk and make
pacts, in the other messages, offers and pacts are switched off. 3 players (one each of three local models, little thinking), 15 lands,
4 regions, 6 rounds, winner by round limit. Each of the 6 ways to seat the models is used on 4 maps. Who starts and who owns what is drawn
new in every game, as always. A pair counts only when both games ended without a change of model; else both are played again.

**Measured per game** (`tests/gate_talk.py`)
1. *Land changing hands:* lands taken from another player, per turn.
2. *Focus:* the share of all attacks on players that goes to the player attacked most.
3. *Deals bite* (only games with talking): how often a player attacks a neighbour in a turn, with and without a ceasefire between them.

**Passed when** 1 or 2 differs between talking and silence by at least 15 % of the silent value, with p < 0.025 (sign-flip test over the
pairs, both directions count), **and** in 3 the rate with a ceasefire is at most half of the rate without one. Also every kept or broken pact
must be recorded correctly: `tests/gate_talk.py` works out from the attacks alone which ceasefires were broken and compares.

Otherwise the talking is decoration and has to be redesigned.

## What happened during the test

2026-12-23 11:08, before any result was judged: one of the three models was needed elsewhere. Pairs 0 to 7 were complete by then and stay.
Pairs 8 to 23 are played with another local model on its seats, both games of a pair with the same one; three halves of pairs 8, 9
and 10 that were already finished do not count. Rules, maps, number of pairs and the version of the program stay as they were.

Same day 12:10: the other model had to stop too, its computer ran out of memory. With it only pair 9 was finished; pairs 8 and 10 to 23 are
still to be played.

## Result, 2026-12-23: NOT passed

All 24 pairs counted (`tests/gate_talk.py`):

| Measured | Silent | Talking | Difference | p | Needed |
|---|---|---|---|---|---|
| Land changing hands, per turn | 1.035 | 0.913 | -11.8 % | 0.008 | 15 % and p < 0.025 |
| Focus on one victim | 0.428 | 0.477 | +11.4 % | 0.065 | 15 % and p < 0.025 |
| Attack on a neighbour under a ceasefire | | 20 of 175 (11 %) | | | at most half of |
| Attack on a neighbour without one | | 408 of 625 (65 %) | | | the free rate: fulfilled |

Every broken and kept pact was recorded correctly. So pacts are taken seriously and talking does change the war, but by less than was asked
for before the start. The bar stays where it was: the gate is not passed.

A look afterwards, a hint and no proof because nobody planned it: in the 12 games in which at least a fifth of the borders was under a
ceasefire 18 % less land changed hands, in the other 12 only 2 %. 81 of 142 offers were signed, about three pacts per game of 6 rounds. The
pacts work; they are too seldom worth signing.

**Next.** A rule that makes a kept pact worth something, as a setting (off until the owner decides), and the same test again with new maps,
its rules written down before the first game.
