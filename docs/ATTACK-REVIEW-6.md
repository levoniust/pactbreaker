# Attack review, round 6

Subjects: what round 5 changed, copies of a game, replaced players, world codes, extreme settings, late and returning viewers, tokens
of another game, a long six-player game with the plague and pacts, and secrets in the stream. The proofs are in
`tests/test_attack_review_6.py`. The reader was stopped by a lack of memory on its PC after its whole test run (1816 passed, 2 skipped,
3 expected failures for the two findings) and before writing its report, so this summary was written from its tests.

## Findings, both fixed

1. **Good answers were thrown away because of thinking tags** (low). `_strip_think` knew the start of `<thinking>` but only the end
   `</think>`, so everything after `<thinking>...</thinking>` was lost. The word `<think>` inside a message did the same.
2. **A game's own world code could be refused** (low). With many changed settings the code is longer than the 200 characters the server
   accepted. The limit is now 2000; unpacking has its own limit.

## Checked and sound

Going on and asking for the status during a stuck save; copies carry state, pacts and thoughts, get new dice and leave the source alone;
replacing a player in the first phase and while an offer waits; a bad replacement changes nothing; tokens do not work on another game;
late and returning viewers see every event once; secret events reach only their parties; a six-player game with plague and pacts keeps
every rule.

## Not finished

Reading every error text for secrets, and pacts of a partner who is knocked out in the middle of a turn. This round found mistakes, so
gate A6 still needs two clean rounds in a row.
