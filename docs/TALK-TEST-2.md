# Gate A4, second test: does talking make a difference when keeping a ceasefire pays?

Written on 2026-12-23, before the first game of this test was played. The first test (docs/TALK-TEST.md) was not passed: pacts were
respected, but signed too seldom. Since then there is the setting `pact_yield`: a public ceasefire brings both sides extra armies from the
round after it was signed.

**What is new.** `pact_yield` is 1 in all games. New maps. The program is the version of the day the test starts, for all games. One sentence
of the rules for the models is clearer than before (new armies may all go to one land), in both games of a pair.

**What is the same.** 24 pairs; both games of a pair use the same map, settings and models on the same seats, one with messages, offers and
pacts, one without. 3 players (one each of three local models, little thinking), 15 lands, 4 regions, 6 rounds, winner by round limit. Each of
the 6 ways to seat the models is used on 4 maps. A pair counts only when both games ended without a change of model; else both are
played again.

**Measured** with the unchanged `tests/gate_talk.py`: land changing hands per turn, focus on one victim, attacks with and without a ceasefire.

**Passed when**, exactly as in the first test, land changing hands or focus differs by at least 15 % of the silent value with p < 0.025
(sign-flip test over the pairs, both directions count), **and** the rate of attacks under a ceasefire is at most half of the rate without one,
**and** every kept or broken pact is recorded correctly.

**Fair to say beforehand.** A ceasefire that pays also puts more armies on the board, and more armies can mean more fighting. So the number of
signed pacts and the armies on the board at the end are reported next to the result. This is the second try: a pass is the pass of a changed
game, it does not turn the first result around. No look at the result before all pairs are done; only faults and heat are watched.

Whether the setting is on in a normal game is for the owner to decide; until then it is off.

## Result, 2026-12-24: NOT passed

All 24 pairs counted, no change of model, no game cut short. The test was paused for two hours after 36 games, because one of the computers was
needed; the last 12 were played with the same copy of the program. Nobody looked at the result before the last game was over.

| Measured | Silent | Talking | Difference | p | Needed |
|---|---|---|---|---|---|
| Land changing hands, per turn | 1.144 | 1.072 | -6.3 % | 0.25 | 15 % and p < 0.025 |
| Focus on one victim | 0.439 | 0.485 | +10.5 % | 0.018 | 15 % and p < 0.025 |
| Attack on a neighbour under a ceasefire | | 41 of 234 (18 %) | | | at most half of |
| Attack on a neighbour without one | | 393 of 543 (72 %) | | | the free rate: fulfilled |

Every broken and kept pact was recorded correctly.

**Promised numbers.** Signed pacts: 100 of 141 offers, about four per game (first test: 81 of 142, about three). The armies on the board at the
end were promised too, but the recording did not keep them and the games are deleted, so this number is missing. Whether the extra armies led
to more fighting can therefore not be said.

**What it means.** The setting made pacts more frequent, but it did not make talking matter more: less land changed hands with talking in the
first test, and in this one the difference is too small to tell from chance. The focus on one victim rose by about the same in both tests
(+11.4 % and +10.5 %), below the bar both times. A guess, not shown by these tests: a ceasefire moves a war to another neighbour more than it
prevents it. The bar stays where it was. There is no third try with the same idea; what happens next is for the owner to decide.

**Decision, 2026-12-24.** The owner accepted the pacts as they are, although the test was not passed. `pact_yield` stays off.
