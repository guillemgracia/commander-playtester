# Rebuilding a game from a list of plays

A video gives a list of plays: who cast, attacked or activated what. `POST /rebuild` has Forge's rules engine play that list from start to end, so triggers, the stack, combat, mana, tokens and life totals follow from the rules. No AI chooses the plays.

The web app prepares the list (`web/app/rebuild.py`), queues every checked video game once, and shows the result as its replay.

## Request

`{"id", "seed": 1, "timeout_s": 300, "seats": [{"name", "dck"}], "turns": [...], "out": [...], "winner"}`

- `seats`: 2 to 6, in turn order. Seats are numbers from 0 everywhere else.
- `turns`: `{"number", "seat", "plays"}`, only those in which something happened. `seat` is -1 when nobody knows whose turn it was.
- A play: `index` (its place in the original list), `seat`, `action` (`land`, `cast`, `activate`, `attack`, `block`, `other`...), `cards`, `text`, `names` (cards the text mentions), `to` (players the text mentions), `life` (`{"seat", "life"}`), `changes` (`{"seat", "card", "count", "from", "to", "token", "controller"}`).
- `out`: `{"seat", "turn"}`, where `turn` is a place in `turns`. `winner` is a seat, or -1.

`rebuilds` in `GET /health` is a number. The app has every game rebuilt again when it goes up, and a failed one also when `revision` changes. Games with notes on their steps are left alone. When a rebuild fails, the app keeps Forge's whole error and game log in `rebuilt/<video>.json`.

The answer comes from the same addresses as a playtest: `GET /games/{id}`, `/replay` and `/log`, plus `/record` for the choices.

## How it follows the list

- The next card of the list is put in the player's hand if it isn't there, in exchange for another. Targets, modes and blocks come from the text and the changes when they say so.
- A card that *may* come into play from a hand stays there unless the list names it, because hands are guesses.
- What the list leaves open is guessed by Forge's AI: targets nobody named, blocks, payments.
- A land that the list mentions without a name is played as a land of that player's deck, one that helps to pay for what comes later. `notes` name it as a guess. When the list says that a land was sacrificed for another one, its search is used too.
- When a spell can't be paid for, a land was probably never mentioned. Forge then starts over with a land in an earlier turn. This stops when half of the time is used.
- After every play the table is compared with the list. **The list wins**: cards and life totals are corrected, and each correction is counted.
- Nobody loses or wins before the list says so.

## Report

`result` holds `status` (`ok`, `timeout`), `plays`, `remarks`, `guesses` and `corrections`.

| `state` of a play | Meaning |
|---|---|
| `played` | Done by the rules, as the list says |
| `adjusted` | Done, but something had to be put right; `notes` say what |
| `told` | Only described, because it names no card or no action |
| `failed` | Left out; `notes` say why |

`frame` is the play's step in the replay. `guesses` counts `lands` (that nobody mentioned), `unnamed_lands`, `targets`, `cards_placed`, `turns_added` and `without_mana`; `corrections` counts `life` and `cards`.

## Using it for training

The record has `source: "video"`, `options_complete: false`, and `unknown: ["hand", "library_size"]` in every state, because hands and libraries are guesses. A choice that the list did not make has `guessed: true`. These records are not listed under `/records`, so they don't mix with playtests.

## How well it works

`src/check_rebuild.py` turns finished Forge games into lists like those of a video, rebuilds them, and compares every turn with the real game.

Result on 5 games on 2026-12-25, averaged over all turns. "Plain" is the same list shown without Forge.

| List | Permanents right | Lands off by | Life totals right | Plays left out |
|---|---|---|---|---|
| Only what was cast and who attacked | 80% (plain 65%) | 0.1 (plain 4.2) | 61% (plain 37%) | 5 of 443 |
| The same, but half of the lands have no name | 80% (plain 65%) | 0.2 (plain 2.5) | 61% (plain 37%) | 5 of 443 |
| With zone changes and life, but a third of the lands and a tenth of the plays missing | 86% (plain 85%) | 0.4 (plain 3.2) | 71% (plain 73%) | 5 of 469 |
| Every play, zone change and life total | 93% (plain 99%) | 0.3 (plain 4.1) | 80% (plain 78%) | 2 of 563 |

So Forge helps most when the list is short. When a list is perfect, the plain list places cards more exactly, because random events (mill, votes, coin flips) come out differently. Permanents leave out lands.
