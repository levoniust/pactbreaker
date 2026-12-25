# How to play Pactbreaker

A conquest game for people and AIs in any mix. Everyone fights for the map. Only one player can win — allies
cannot share a victory, so every alliance has to end. The fun is in the politics: deals made, bluffs, betrayals,
and watching the AIs talk and think.

This page tells you how a game works, step by step. If you never played before, start at the top and read in order.

---

## The setup

The host fills each seat with a person, an AI, or a simple bot. Two to six players, four by default. The map is
a random set of territories grouped into regions, with a default of 24 territories in 5 regions.

**Taking your starting land.** Territories are dealt out evenly. Leftovers stay empty and belong to nobody. Every
player must have at least 3 territories, so small maps limit the number of players. Each owned territory starts
with 2 armies.

**Taking the turn order.** The order in which players act is drawn at random at the start of the game. It never
changes during the game.

**Placing your first armies.** Placement goes in turn order, so the last player in the order places last and can
watch what everyone else did. Each player places 1 army per territory they own (a setting, default 1), plus an
extra army per position in the order (a setting, usually 0).

**The duel handicap.** With two players, whoever goes first places 2 starting armies fewer (a setting, default 2)
because going first is an advantage. Measured with bots, this brings first-mover wins down from about 64 % to
49 to 56 %. With three or more players, nothing is changed.

**Armies due every turn.** At the start of your turn you receive new armies: territories owned ÷ 3 (rounded down),
minimum 3, plus a bonus for each complete region (half the region's size, rounded up, e.g. 2 for a 4-territory
region), plus the escalation bonus from round 10 (1 extra army from round 10, 2 from round 12, and so on — see
below), plus any armies already waiting in your reserve (see *Where the armies go* below).

**Escalation.** From round 10, every player receives 1 extra army. Every 2 rounds after that, the bonus grows by
1: rounds 10–11 get 1, rounds 12–13 get 2, rounds 14–15 get 3. This is how games end instead of stalling.

**Rounds.** A round is one turn for every living player. After the last player's turn, the round ends.

---

## One complete example turn

This example uses a small map, 2 players, and fixed dice, so you can follow every number exactly. In a real
game the map, the turn order and the dice are all different — but the rules are the same.

**The map.** 12 territories in 3 regions of 4 each, 2-territory bonus for every complete region:

| Region | Territories | Bonus if fully yours |
|---|---|---|
| Northlands | 0–3 | 2 |
| Midlands | 4–7 | 2 |
| Southlands | 8–11 | 2 |

**The players.** Red (seat 1) and Blue (seat 2), starting land dealt as: Red has Northlands 0–3, Blue has Midlands
4–7, Southlands 8–11 stay empty. Both players have 4 territories.

**The starting armies.** 2 armies on every owned territory: Red has 2 armies on each of 0–3 (8 in total), Blue has
2 on each of 4–7 (8 in total).

**Placement.** Red is first in the order. Red owns 4 territories, so Red places 4 − 2 = 2 armies. Red puts 1 in
territory 1 and 1 in territory 2. Blue places 4 armies: 2 in territory 4 and 2 in territory 5.

| Territory | Owner | Before placement | After placement |
|---|---|---|---|
| 1 | Red | 2 | 3 |
| 2 | Red | 2 | 3 |
| 4 | Blue | 2 | 4 |
| 5 | Blue | 2 | 4 |

**Red's turn (round 1).** Red is due 3 armies (4 territories ÷ 3 → 1, but the minimum is 3) + 2 (Northlands is fully
Red's) = 5 armies. Red places 3 in territory 1 and 2 in territory 2.

| Territory | Owner | Armies |
|---|---|---|
| 1 | Red | 6 |
| 2 | Red | 5 |
| 4 | Blue | 4 |
| 5 | Blue | 4 |

The game shows Red the best single attack of the turn: 96.7 %. That is territory 2 attacking territory 6 — with
7 free armies and only 2 defenders, that attack takes territory 6 with that chance.

**Talking first.** Red sends a private message to Blue: *"Blue, stop hiding in Midlands. Come to the table."* Everyone
can see that Red talked to Blue, but not what was said. The game waits for Blue's reply before Red does anything
else. Blue answers: *"Come and see."*

**Attacking.** Red attacks territory 5 from territory 1. Territory 1 holds 6 armies, one stays behind, so 5 free armies attack. Five free armies roll up to 3 dice.
Territory 5 holds 4 armies, so Blue rolls up to 2 dice.

```
Attack: 6, 5, 4      (the highest dice are compared in pairs)
Defence: 2, 1        (only 2 pairs are compared — no more pairs than defence dice)

Pairs compared: (6, 2) and (5, 1)    → Red's dice are higher both times
Territory 5: loses 2 armies
Territory 1: loses 0 armies
```

Again:

```
Attack: 6, 5, 4
Defence: 2, 1

Pairs compared: (6, 2) and (5, 1)
Territory 5: loses 2 more armies → 0 armies
Territory 5 is Red's now.
```

Territory 5 is Red's now. Red has 6 armies in territory 1 and no losses, so 5 free armies move
into territory 5 (the default — all free armies). One army stays behind in territory 1.

```
Territory 1: 6 armies in the attack, no losses, 5 move out → 1 left behind
Territory 5: Red's, holding 5 armies
```

**Ending the attack, then moving.** Red ends the attack stage. One move is still possible: Red moves 2 armies
from territory 2 into territory 3 (they are neighbours, and territory 3 is Red's).

| Territory | Owner | Armies after the move |
|---|---|---|
| 1 | Red | 1 |
| 2 | Red | 3 |
| 3 | Red | 4 |
| 5 | Red | 5 |

The move ends Red's turn.

**The round is not over.** The round does not end until every living player has had a turn. Blue, still with
Midlands 4–7 minus 5, is due only 3 armies now (territory 5 changed hands, so Midlands no longer counts as fully
Blue's). Blue's turn starts with its own reinforcement, attack and move.

**Board after the turn.** Red: 5 territories, one complete region (Northlands) = score 7.
Blue: 3 territories, no complete region = score 3. Southlands 8–11 still empty.

---

## Your turn, step by step

Players take one turn each, in the order drawn at the start of the game. Only the player whose turn it is can act.
Other players can only answer a message or an offer that was sent to them.

**What you get at the start of your turn.** Armies due: territories owned ÷ 3 (rounded down), minimum 3, plus a
bonus for each complete region (half the region's size, rounded up), plus the escalation bonus from round 10
(1 extra army from round 10, then 1 more every 2 rounds), plus any armies waiting in your reserve.

**Reinforce.** Place the armies due, wherever you like on your own territories. Leftovers are not carried over — you
must place exactly the number of armies you are due.

**Attack.** You may attack any number of times in a turn, on territories next to yours that are not yours yet. Each
attack is checked again right before it starts. One army always stays behind in the attacking territory — never
attack with all of your armies, and never leave a territory empty. Empty land (no owner) next to you is taken
without any dice, with at least 1 army.

**Move.** One movement, after the attacks. One move between two connected territories you own. The number of armies
moved cannot exceed the free armies in the territory you leave (one army always stays behind). The move ends your
turn. (You do not have to move — you can end your turn right there, at the attack stage.)

**On your own turn you can talk at any moment.** Before an attack, as a threat, or afterwards to calm things down. Both private
messages and offers use your message budget (6 per turn, at most 1 public).

An AI player is asked once at the start of each of its turns whether it wants to say or offer something first; it may say no. Without
that question AIs hardly ever talk. The setting *Ask LLMs to talk* (`talk_question`) switches it off.

**The turn ends.** At the end of your turn, the game checks your Black Death loss (see below), collects staked
armies (see *Where the armies go*), checks your pacts, and moves to the next player.

### Combat and the odds of winning

The attacker rolls up to 3 dice (as many free armies as there are, never more than 3) and the defender rolls up
to 2 dice (never more than the defenders). The highest dice are compared in pairs — the top attacker die against
the top defender die, then the next pair, and so on — and the defender wins ties. The number of pairs is
the smaller of the two numbers of dice.

You always leave one army behind, and any armies reserved for a pact stay, too.

Exact chances per roll (attacker v defender):

| Dice (attacker v defender) | Defender loses all | Both lose 1 | Attacker loses all |
|---|---|---|---|
| 3 v 2 | 37.17 % | 33.58 % | 29.26 % |
| 2 v 2 | 22.76 % | 32.41 % | 44.83 % |
| 1 v 2 | 25.46 % | — | 74.54 % |
| 3 v 1 | 65.97 % | — | 34.03 % |
| 2 v 1 | 57.87 % | — | 42.13 % |
| 1 v 1 | 41.67 % | — | 58.33 % |

Chance of taking a whole territory when fighting to the end (attackers = free armies, the army that stays behind
is not counted):

| Defenders | 3 attackers | 5 attackers | 8 attackers | 10 attackers | 15 attackers |
|---|---|---|---|---|---|
| 2 | 65.6 % | 89.0 % | 98.0 % | 99.4 % | 100.0 % |
| 3 | 47.0 % | 76.9 % | 94.7 % | 98.1 % | 99.9 % |
| 5 | 20.6 % | 50.6 % | 81.8 % | 91.6 % | 99.0 % |
| 8 | 5.4 % | 22.4 % | 54.7 % | 72.4 % | 94.3 % |
| 10 | 2.1 % | 11.8 % | 38.0 % | 56.8 % | 87.7 % |

After a conquest, at least as many armies as the last roll rolled move into the target territory (unless fewer free
armies are left — then all free armies move in), and at most all free armies move in. By default, all free armies
move in. You can also send fewer — but never fewer than the dice of the last roll.

**The dice are unpredictable.** They come from cryptographic randomness, a new secret number for every game. Every
roll is independent and every face is equally likely, so there is no pattern to find. Players see results, never
the source. At the end of the game, everybody can check the rolls.

---

## Talking and pacts

### Messages

You can message one player privately, or everyone (public). Only the active player starts talk. A player who is
addressed may answer (with text, or silence). Replies to a public message are public; replies to a private one are
private. The game waits for replies before the active player does anything else, so a threat always arrives before
the attack. A reply that never comes counts as silence and the turn goes on.

Six messages per turn, at most one public, with one reply per addressed player.

### Pacts

A pact is an official deal the game records. It has a promise and what backs it.

**The promise.** Three kinds, always between two players (three allies need three pacts):

- **Ceasefire:** no attacks on each other for a number of rounds. The pact holds from the signing round until the
  end of round *signed round + rounds*.
- **Shared border:** both sides keep at most N armies on each of the border territories named in the pact (a list of
  territories owned by one side, next to land owned by the other, at least one apiece). The check happens at the
  end of your own turn, on land you own at that moment. It does not forbid attacks — it only limits how many armies
  you may leave on those territories.
- **Joint target:** both sides promise to attack the same third player within a number of rounds. Judged per
  player, using the same meaning of a real try as under the Black Death — but compared against the best chance
  against that target (if it came within reach only during your turn: the best chance just before your first attack on
  it). At the end of the pact, a side that really tried is kept; a side that was close enough to
  attack the target but did not get a real try breaks the pact; and a side whose target was eliminated before it
  tried, or who was never close enough, not even in the middle of a turn, is neither kept nor broken. If a target is eliminated before the pact reaches
  its end, the pact ends at once for its sides in the same way — with no break at all.

- **Ending a pact early** — if both sides agree, a fourth kind of deal ends an existing pact early. Stakes go back.

**Public or secret.** Both sides agree whether the pact is public or secret. With a secret pact, everyone else can
notice staked armies leaving the board, but not why.

**One deal of each kind per pair.** Only one active pact of each kind is allowed between a pair of players. Signing
a new ceasefire replaces the old ceasefire, with the new terms and the new end. The old one counts as neither kept
nor broken, its stakes come back, and an agreed sweetener is still paid. Different kinds can run side by side.

**What backs it.** Negotiated every time, on both sides, amounts may not match (one side may stake 6 while the other
gives only a handshake):

- **Handshake:** nothing but public reputation.
- **Stake:** armies put up as security. You get them back if you keep the pact. If you break it, they go to the
  player you betrayed. You name the territories your armies come from — at least one army must stay in each.
- **Sweetener:** armies handed over when the pact starts, to make the deal attractive. They are never returned.
  An agreed sweetener is paid as soon as the pact ends — even if the pact was replaced, torn up by agreement, or
  the target fell before it was collected.

Each side names its own. The offer carries the proposer's sources; the acceptor names its own at acceptance.

**How the armies work.** Each side names the territories its armies come from. At least one army must stay in each.
The armies leave the board at the **end of the turn** in which the pact is signed. Until then they still defend, but
cannot attack or move. If you break the pact, the betrayed player gets your whole stake and places it at their next
reinforcement. A stake
gives the betrayer less strength for as long as the pact lasts.

**Where the armies go.**

- Agreement or running out of time: both sides' stakes return to their owners' reserves — and the owner receives
  them at the start of their next reinforcement step. A sweetener is never returned. If the pact ends before it is
  collected (replaced, agreed early end, the target falling, or the last two players), the sweetener is paid at
  once, not at collection.
- Breaking in time before collection (e.g. attacking the partner in the same turn): the breaker's reserved stake
  and sweetener leave the board and go to the victim's reserve. The victim's reservation is lifted — its armies
  stay on the board. The betrayal is announced to everyone and goes on the breaker's public record.
- Breaking after collection: both stakes go to the victim's reserve. If the victim is eliminated before the next
  reinforcement, both stakes are destroyed.
- Elimination of a player while the pact is intact: their stake is lost (destroyed). Their partner's stake is
  returned to the partner.
- Two players left: all pacts end by themselves; all stakes return.
- Ending early by agreement: all stakes return; no kept or broken mark for either side.
- A joint target pact ending on its own: a side that really tried is kept — its stake goes back. A side that was
  within reach but did not get a real try breaks the pact: its stake goes to the partner if the partner tried,
  otherwise it is destroyed. A side that was never within reach is neither kept nor broken, and its stake goes
  back. (No break mark for the winners — only the breakers get one — and the betrayal is announced.)

### A kept pact, told with numbers

Red and Blue sign a 1-round public ceasefire with 2 armies as stake each. Red names its stake from territory 1
(6 armies there, enough that one stays behind). Blue names its stake from territory 5 (4 armies there, enough
that one stays behind).

At the end of the signing turn, both stakes leave the board. Territory 1 goes from 6 to 4; territory 5 goes from 4
to 2. Everyone can see 2 armies left each side, and a public ceasefire was signed.

Both sides play without breaking the pact. At the end of round 2 the pact runs out on its own. The old deal ends
with both sides marked "kept" (1 pact kept each). The stakes come back: 2 armies each to the two players' reserves.

**On the next reinforcement**, every player is due: the same base armies (3) plus the bonus for the complete
region (2) plus the 2 returning stake — 7 armies for each side. Both are armed again at full strength for the next
round.

### A broken pact, told with numbers

Red and Blue sign the same ceasefire in round 1: 2 armies as stake each, taken from territory 1 and territory 5.

In the **same turn**, Red attacks territory 5 — the very player promised to be spared. The ceasefire is broken at
the start of the attack, before any dice are rolled. Red's stake (2 armies from territory 1) leaves the board and is
handed to Blue's reserve. Blue's reservation is lifted — Blue's own 2 armies stay on the board.

The betrayal is announced to everyone and goes on Red's public record: 1 broken pact. Red continues the attack and
takes territory 5 — with 3 armies (one army stayed behind in territory 1, and territory 1 held 4 armies after the
stake went to Blue). When the turn ends, the pact is already broken — the stake was taken at once, and no collection
happens. At the start of Blue's next turn, Blue's due includes the 2 armies from the broken pact's stake
(3 base + 2 reserve = 5).

**Every break is announced, also for secret pacts.** The public record shows plain facts ("kept 3, broken 1") and
no judgement.

Promises made only in chat are not tracked. Read the wording carefully.

---

## The Black Death

A punishment for players who sit still. It keeps the game moving and puts pressure on comfortable alliances.

**A turn is idle** when the player neither takes a new territory nor really tries. A real try means that you took
a territory this turn — or that, adding up all your attacks, your combined chance of taking at least one of them
reached at least 50 % of the best single attack you could have had this turn — with all your new armies placed.
The best chance counts attacks that a pact forbids, and empty land next to you counts as 100 %.

Your chance for an attack is the exact chance of taking the territory before losing as many armies as you really
lost. Several attacks are combined: the chance that at least one succeeds.

At the end of the **second idle turn in a row**, the Black Death hits: you lose **2 armies**, picked at random.
Each further idle turn doubles the loss — 4, 8, 16, 32, 64 — with no upper limit.

The Black Death **never takes the last army** of a territory while the player still has a territory with more than
one army. It only takes single-army territories once every territory is down to a single army. Losing land is the
last thing that happens. A territory that empties belongs to nobody; anyone can walk in, which counts as taking a
new territory. A player who loses everything is out.

One real try stops the Black Death at once — but the level is remembered. After two new idle turns in a row it
continues where it left off.

Example for one player (all rules above, idle turns 2, first loss 2, growth × 2):

| Turn | What the player does | Armies lost |
|---|---|---|
| 1 | Nothing | 0 |
| 2 | Nothing | 2 |
| 3 | Nothing | 4 |
| 4 | Really tries (won or lost) | 0, it stops |
| 5 | Nothing | 0 |
| 6 | Nothing | 8 |

The game shows everyone each player's idle count and the next loss. Staking armies does not lower the number
lost — the full number comes from the armies on the board.

Being blocked in by your own pacts is no excuse: break a pact, agree to end it, or pay.

Setting: on or off, idle turns allowed (default 2), first loss (2), growth (× 2), share of the best chance needed
(50 %), round of the Final Plague. A paused or saved game does not count as idle. A person whose time runs out
counts as idle.

---

## The Final Plague

Two friendly players can still take turns giving each other weakly held land. So, from a chosen round on, the
Black Death hits **every** player at the end of **each** round, all at the same moment and whatever they do:
2, 4, 8, 16, 32, 64 — without limit.

The loss in round *r* is the first loss × growth^(*r* − the round the Final Plague starts). A player whose own
Black Death loss that round would be worse gets that instead. Victory is checked before any Final Plague losses.

If the last players fall together, the one with the most territories before the hit wins; the one with the most
armies is next. This guarantees an end.

The round is set before the game and announced from the start (a setting). The Final Plague or a round limit must
always be on. The setup screen shows how moving the round changes the time estimate.

---

## How the game ends and who wins

One winner only. Allies cannot share a victory.

The way to win is picked before the game:

- **Last one standing** (default): play until one player is left.
- **Domination:** hold a share of the map (60 % suggested) at the end of a round. If several players hold the share,
  the one with the most land wins, then the one with the most armies.
- **Round limit:** after a chosen number of rounds, the highest score wins — territories owned plus the bonus of
  every complete region. A tie is broken by most armies, then by extra rounds (the game goes on until there is no
  tie).

Knocking out a player gives you only the land you took, no extra reward. The order of elimination gives the
final ranking: the winner is rank 1, the last player eliminated is next, and the first eliminated takes
the lowest place. Players eliminated at the same moment are ranked by most territories before the hit, then
most armies (and then by seat).

An eliminated person chooses: keep watching, fast-forward to the result, or leave. Secrets are revealed only if
no one is still playing.

The game saves itself after every action and can be resumed after a stop or a crash. A game resumed after a long
time away continues from where it left off.

---

## If you started the game

Whoever starts a game runs it, also while playing in it. **Pause** is at the top of the screen, the rest is under
**Options**.

- **Pause.** The turn that is being played is finished first, then everything waits. The same button goes on.
- **Stop.** The game is saved and stops after the action that is under way. You can go on later from the same screen.
- **Replace a player.** An AI model or a simple bot takes over a seat, with all its lands, armies and pacts. The
  game then no longer counts for the ratings. Models that cost money are listed only when the game was started with
  a limit for paid questions. If you hand over your own seat, you stay and watch as the host.
- **Free a seat.** For a friend who has lost the browser or cannot go on. You get a link and a code. Whoever joins
  with it takes over the seat and sees everything that player knew. The old browser can no longer play.
- **Copy a link for watching.** Watchers see the map, public talk and public pacts. Private talk, secret pacts and
  thoughts stay hidden from them until the game is over. **End the watch link** shuts them out again.

**Playing with friends.** Start a game with seats for friends and send them the link or the code. They type a name
and are in. If two people want the same seat, the first one gets it, and the other is shown what is still free.

---

## One-page summary

**Setup:** 2–6 players (4 default), territories dealt evenly with the leftovers empty, starting armies of 2 per
territory. With two players, the first player places 2 fewer starting armies.

**Your turn:** receive and place new armies → attack (any number, or none) → move (one, or none). Talking is
allowed at any moment, but the game waits for replies before doing anything.

**Staying behind:** one army always stays behind (plus any armies reserved for a pact).

**Combat:** attacker rolls up to 3 dice, defender up to 2, highest compared in pairs, defender wins ties.
Attacking with more than 3 free armies does not add more dice.

**Pacts:** ceasefire, shared border, joint target. Public or secret. Each side stakes or sweetens what it likes.
Stakes leave the board at the end of the signing turn. One deal of each kind per pair; a new one replaces the old.
Breaking is recorded for everyone.

**The Black Death:** 2 armies from the 2nd idle turn in a row, then 4, 8, 16… — always double, never capped.
A real try stops it, but the level is remembered.

**The Final Plague:** from a chosen round on, every player loses armies at the end of each round — 2, 4, 8, 16 …
— all at once, whatever they do. A player whose own Black Death would be worse gets that instead. This guarantees
an end.

**Win:** last one standing (default), domination, or a round limit with a score — territories plus region bonuses.
One winner only.

**A game saves itself** and can be resumed after a stop or a crash.

---

## Questions people will ask

**Do I have to attack?** No. You attack only if you want. But a turn with no attack and no real try counts as idle
— and from the second idle turn in a row, the Black Death takes your armies.

**What is a "real try"?** Your chance of success that turn — at least half of the best attack you could have had.
Empty land counts as 100 %. Taking any new territory always counts; a failed attack counts only if its chance was good enough.

**What if I don't reply to a message?** The game waits, then counts the silence and the turn goes on.
Messages are how you press people — answer honestly.

**What is the difference between a stake and a sweetener?** The stake is security: if you keep the pact, the armies
come back to you. If you break it, they go to the person you betrayed. The sweetener is a gift: armies handed over
when the pact starts, never returned. They make the deal attractive.

**Can I break my own pact myself?** Yes. The game never blocks the breaking — it only records it. Every break is
announced to everyone and goes on your public record, also when the pact was secret.

**What happens to a secret pact?** Others see that staked armies left the board, but not why. A secret pact is
broken the same way as a public one — the break is public.

**Can two pacts of the same kind exist at once?** No. One pact of each kind per pair. Signing a new ceasefire
replaces the old ceasefire: the old one counts as neither kept nor broken, its stakes come back, and an agreed
sweetener is still paid. Different kinds can run side by side.

**What is the duel handicap?** In 2-player games, whoever goes first places 2 fewer starting armies (a setting).
Measured with bots, this brings first-mover wins down from about 64 % to 49–56 %.

**What is the escalation?** Starting in round 10, every player receives 1 extra army. Every 2 rounds after that,
the bonus grows by 1: rounds 12–13 get 2, rounds 14–15 get 3. This is how games end instead of stalling.

**Who wins a tie at the round limit?** The highest score wins. A tie is broken by most armies, then by extra
rounds — the game goes on until the tie is broken.

**What does "armies waiting in your reserve" mean?** Returned stakes, stakes you won and gifts are kept for you and
added to the armies you place at the start of your next turn.

**Does staking armies help me?** It makes your promise believable. The price: until the end of the turn those armies
can only defend, and then they leave the board, so you are weaker until the pact ends. Staking does not make the
Black Death milder: it takes its full number from the armies left on the board.

**What if the Final Plague decides who wins?** It is set before the game and announced from the start. If the last
players fall together, the one with the most territories before the hit wins.

**Can a game be resumed?** Yes. The game saves after every action. If the game stops or the game computer
crashes, the game is resumed from where it left off.
