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
| Personalities | Optional, including random. Default is the plain LLM with no added character |
| Purpose | A game and also a test of how LLMs work, think and cooperate |
| Spoken messages | Stretch goal (text-to-speech plugin) |
| Theme | Chosen in the start menu. Everything uses vector lines for now |
| Command line | No command-line player |

## Open
Each has a suggested answer, which is used if nothing else is decided.

1. **Game length?** A rough sum: 4 players x 15 rounds = 60 turns. With about 6 decisions per turn, replies included, that
   is 360 decisions. At 1 minute of thinking each, a game takes 6 hours. Real times come from A3. What is acceptable?
2. **How do you win?** Suggested: 60 % of the map or most points after round 15. Alternative: only the last one standing,
   which can take much longer.
3. **How long does the game wait for a person?** Suggested: without limit when one person plays; on the local network
   5 minutes per turn and 1 minute per reply, set by the host. No reply counts as silence.
4. **Do others see that two players talked privately?** Suggested: yes, but not what was said.
5. **Can you leave a pact early without betrayal?** Suggested: yes, if both agree, or with one full round of notice.
6. **Cloud models?** Suggested: supported, off by default, with a limit per game.
7. **Where do you play?** Suggested: PC browser first, tablet and phone later.
8. **Name?** *Pactbreaker* is a working title. A Pathfinder adventure already has that name.
9. **Public or private, and which licence?** Suggested: private until the back end works, then public under MIT.
