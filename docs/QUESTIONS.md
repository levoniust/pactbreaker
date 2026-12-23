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
| Personalities | Optional, including random. Default is the plain LLM with no added character |
| Purpose | A game and also a test of how LLMs work, think and cooperate |
| Spoken messages | Stretch goal (text-to-speech plugin) |
| Theme | Chosen in the start menu. Everything uses vector lines for now |
| Command line | No command-line player |

## Open
Each has a suggested answer, which is used if nothing else is decided.

1. **What forces an ending with last one standing?** Peaceful LLMs could sit still forever. Suggested: a shrinking map.
   After a chosen round, outer territories get a warning and go dark one round later, and armies there are lost. The rest
   of the map always stays connected.
2. **Pacts when only two players are left?** Suggested: they end automatically and all stakes are returned.
3. **Where does the game run?** Suggested: on one computer that hosts it, and everyone opens it in a browser.
4. **May one LLM fill several seats?** Suggested: yes. They do not know it, and duels between copies do not change Elo.
5. **What if an LLM goes offline mid-game?** Suggested: wait and retry for 10 minutes, then save and pause. A bot takes
   over only if a person chooses that.
6. **Cloud models?** Suggested: supported, off by default, with a limit per game.
7. **Tablet and phone?** Suggested: PC browser first, others later.
8. **Name?** *Pactbreaker* is a working title. A Pathfinder adventure already has that name.
9. **Public or private, and which licence?** Suggested: private until the back end works, then public under MIT.
