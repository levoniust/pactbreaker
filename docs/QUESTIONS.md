# Decisions and open questions

## Decided (2026-12-22)
| Topic | Decision |
|---|---|
| Betrayal | Negotiated in each pact: handshake (reputation), staked armies, sweeteners. Amounts may differ per side |
| Combat | Classic dice, with randomness nobody can predict |
| Pieces | Only armies at first |
| Rivals | Which model plays which seat is visible |
| Winning | Battle royale: one winner, no shared victory |
| Players | The host sets the number of seats and who or what fills each one |
| Watching | The AIs' discussions and thoughts can be viewed |
| Multiplayer | Local network first, online as a stretch goal |
| Thoughts while people play | Hidden, with a cheat code (hold I + L + M, as in Wolfenstein 3D) that opens each LLM's thoughts and chats for all people in the game |
| Reading window | Like a chatbot: newest at the bottom, scroll back, "To the bottom" button, pause between turns |
| Turns and talking | Only the active player acts or starts a talk. Others can only react |
| Memory between games | None. A scoreboard and running Elo for people and LLMs |
| Identity | LLMs are not told which model a rival is, or who is a person |
| Map view | Whole board by default, fog of war as a setting |
| Elimination | The player chooses: watch, fast-forward or leave |
| Thinking level | xhigh by default, chosen per LLM before the game |
| Test series | Yes, many LLM games in a row with results compared |
| Way to win | Picked before the game. Default: last one standing |
| Game length | Long games are fine. Map size, players and thinking level control it, and an estimate is shown first |
| Waiting for people | No limit alone; 5 minutes per turn and 1 per reply on the local network; adjustable |
| Private talks | Others see that two players talked, not what was said |
| Ending a pact early | Only if both agree. Otherwise it is a betrayal |
| Players who sit still | Black Death: from the second idle turn in a row 2, 4, 8... armies are lost. An attempt stops it, the level is remembered |
| What stops the Black Death | Taking a territory, losing 3 armies trying, or losing half (or all but one) of the attacking armies if no larger army could have attacked |
| What it takes | Last armies only when every territory of that player is down to one. Empty land belongs to nobody |
| Final Plague | From a round set before the game, the Black Death hits everyone until one is left. Dynamic default from test games |
| Knocking out a player | Only the land, no extra reward |
| Last two players | All pacts end, stakes are returned |
| Hosting | One computer hosts, the others use a browser |
| Same LLM in several seats | Allowed, also with different personalities |
| LLM goes offline | Save, pause, keep trying, resume by itself |
| Personalities | Optional, including random. Default is the plain LLM with no added character |
| Purpose | A game and also a test of how LLMs work, think and cooperate |
| Spoken messages | Stretch goal (text-to-speech plugin) |
| Theme | Chosen in the start menu. Everything uses vector lines for now |
| Command line | No command-line player |

## Open
Each has a suggested answer, which is used if nothing else is decided.

1. **Must a failed attack hurt the defender to stop the Black Death?** Now: your own losses are enough. Glimmer and Inkling
   want damage to the defender, Qwen4 wants to keep it. Suggested: keep it, because an honest failed attack should count
   and the Final Plague ends the game anyway.
   Smaller point: "lost half" should only count if the player has no larger army **anywhere**, not only at the border.
2. **Fog of war in the first version?** Suggested: later. It makes secrets harder to protect and LLMs guess more.
3. **Cloud models?** Suggested: supported, off by default, with a limit per game.
4. **Tablet and phone?** Suggested: PC browser first, others later.
5. **Name?** *Pactbreaker* is a working title. A Pathfinder adventure already has that name.
6. **Public or private, and which licence?** Suggested: private until the back end works, then public under MIT.
