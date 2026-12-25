# Recorded Commander games

This folder holds recorded games from outside, and describes the database that brings every match together.

## The training database

The app keeps every finished match in one SQLite file, `matches.db`: playtests, video games and mage-bench. Download it in the app under **Training data**. The app fills it by itself (`web/app/library.py`), and a playtest you delete in the app stays in it.

| Table | One row for each | Holds |
|---|---|---|
| `matches` | match | source, playtest, date, seed, Forge version and engine commit, who started, winner, turns, cut off or timed out, `split`, what the source could not see (`unknown`), the source's own checks (`quality`) |
| `seats` | player in a match | who chose (AI, LLM or person), commander, deck, bracket and where it came from, won, mulligans, elimination, how much of the deck the AI can play (`ai_knows`, `ai_weak`), and all other statistics in `stats` |
| `decks`, `deck_cards` | version of a deck, card in it | the exact list that was played. A changed deck is a new row |
| `records` | match with its plays | the choices or plays, gzipped, with counts |
| `judgements` | judged match | `score`: 0 good, 1 simple mistake, 2 invalid. Playtests and mage-bench games are always 0, because their engines enforce the rules: that says the plays were legal, not that they were good. No row means not judged, or nothing the rules could be checked on |
| `misplays` | seat of a playtest | how well the AI played, by the fixed rules of `web/app/misplays.py`. `level`: 0 no mistake found, 1 mistakes that may not have decided it, 2 its play probably cost it the match. `signs` says which plays, with `turn`, `step` and `choice`. A match recorded by an engine from before 2026-12-24 has one row with seat -1 and no level. The reader gives them as `ai_level` and `ai_signs` of a seat |
| `reviews` | match you scored | your own `score` on the same scale. It goes before the judge's |
| `notes` | note you wrote | `kind` (`bad`, `illegal`, `missed`, `good`, `other`), your `text`, what would have been `better`, who it is about, and the moment: step, turn, cards, the AI's own reason, and the recorded `choice` it belongs to when that can be told |
| `cards` | card in a deck | cost, type, text, colors, power and toughness, Game Changer |
| `replays` | match with its full replay | everything that happened, step by step, with **every hand and library**. Only Forge playtests have one |

The view `training` lists the matches worth learning from: finished, with their plays, not scored as invalid, and each game once.

`load_matches.py` reads it with nothing but Python:

```python
from load_matches import Library

with Library("matches.db") as lib:
    for match in lib.matches(split="train", kind="choices", max_score=0):     # also: source, player, bracket, commander, engine_revision, judged
        for choice in match.choices(player="heuristic", real=True):
            print(choice["state"], choice["options"], choice["chosen"], choice["won"])
```

- **Good and faulty matches.** Nothing is thrown away. `matches()` leaves out score 2 unless you ask: `score=0` gives the clean ones, `score=[1, 2]` those with errors, `noted=True` those you wrote notes about. `match.info["score"]` is yours or else the judge's, and None when there is none.
- **Your notes.** `match.notes` has them all, and each choice carries the ones about it in `choice["notes"]`. A note on a trigger belongs to the choice of its target or mode. A note about something that was not done, or about a video game, has no choice, only its step and turn.
- **Splits.** One match in ten is `test` and one in ten `validation`. The split comes from the decks, AIs and seed, so it never changes and one game is never on two sides. To test on decks the model has never met, use `without_commander` for training and `commander` for the test.
- **Hidden cards.** Choices hold only what the choosing player could see. Replays show every hand, so they are in a table of their own, and only `match.replay()` reads it: it gives every step with the whole table, for an AI that has to understand or judge a match. Never train a player on it. A choice's `frame` is the `step` of the replay just before it.
- **Brackets.** `bracket_from` is `person` (set in the app), `source` (Archidekt, EDHREC or the video's creator), `estimated` (from Game Changers) or `unknown`.
- **Playtests from before the database.** Their choices were matched to them by decks, winner, turns and the spells cast. Records whose playtest had been deleted have an id starting with `forge-record:` and no brackets.
- **mage-bench** has no decklists or brackets. **Video games** have plays instead of choices, so `match.raw()` gives them and `match.choices()` gives none. Their decklists are only linked, in `deck_url`.

## mage-bench

Games from outside our own Forge runs, in the format of [`engine/docs/decision-format.md`](../engine/docs/decision-format.md), so one model can train on both.

| Source | Games | Choices | Players | Licence |
|---|---|---|---|---|
| [mage-bench](https://github.com/GregorStocks/mage-bench), commit `cbc30e4` | 43 | 10,714 | LLMs | MIT, in `games/mage-bench/LICENSE.txt` |

Rebuild: `python3 dataset/import_mage_bench.py <mage-bench checkout> dataset/games/mage-bench`. It prints what it kept and left out.

What to know before training on mage-bench:

- The players are LLMs of very mixed strength, so don't treat their play as good. `mistake` marks 1,560 choices that mage-bench's own LLM reviewer criticised (`minor`, `questionable`, `moderate` or `major`); the reviewer is sometimes wrong.
- The snapshots showed every hand. Only the choosing seat's hand is kept, and exile is left out because it can name face-down cards.
- About 2,000 `play` choices offer nothing but passing.
- Attacks and blocks come from the game log, because the players built them up in several steps. `can_attack` and `can_block` are not known, so they are absent. Attacks aimed at anything but a player are left out.
- `source_index` is the position in the original file's `decisions` list. Three games have no winner.

## Games from YouTube

The app makes these (`web/app/videos.py`) and uploads them to `games/youtube/`, one JSON file per game. Everything is set in the app under **Settings**. For each video it:

1. Gets the transcript from a transcript service, or takes the one you upload.
2. Leaves it out if the video isn't a Commander game.
3. Has the AI model chosen in the settings reduce it to the plays, in its own words, using the Archidekt lists linked in the video's description.
4. Checks every play against the decklists, the turn order and the eliminations. Without a decklist it checks that the card exists and fits the commander's colors.
5. Has the judge look for broken rules and gaps, and Forge's rules engine play the game, both without an AI. `check.forge` holds how many plays Forge tried and how many were `impossible`, with `notes` on them; `checked` is false when Forge could not say anything. `check.gaps` lists the signs of a skipped play, such as a player's turn missing from the order or an attack with a card that was never cast. They are gaps in the record, not mistakes of the players, so they don't change the judge's score. Games read before 2026-12-25 may have `check.judge` instead, with what an AI corrected.
6. Adds tags: the decks with their commander, list and bracket, and the source. If the creator set no bracket on Archidekt, it is the lowest one that the deck's Game Changers allow, marked `estimated minimum`.

Games that pass are uploaded. Doubtful ones wait in the app until you accept or remove them; accepted ones have `check.status` `accepted by hand`. Full transcripts stay on the PC, in the `data` volume.

Each play has `turn` (every player's turn counts), `seat`, `action`, `cards`, `text`, `sure`, and:

- `changes`: cards that changed zone, as `{"seat", "card", "count", "from", "to", "token", "controller"}`. `seat` is the owner. Zones are `library`, `hand`, `stack`, `battlefield`, `graveyard`, `exile`, `command` and `none` (a token that appears or is gone). `card` is empty for cards nobody named.
- `life`: new life totals that were said aloud.
- `issues`: what failed the checks, if anything.
- `basis`: missing when the play was heard. Only in rebuilt games: `unproven` when the words the AI quoted are not in the transcript, `deduced` when nobody says it but other plays need it. Leave these out if you only want what was said. A rebuilt game has `check.rebuilt`, with how many plays of each kind it holds.

What to know before training on them:

- They hold only what was said aloud: no hands, no alternatives, and no normal draws. They are not in the choices format yet.
- YouTube's terms restrict automatic collection and creators keep the rights to their videos, so ask them before you collect at scale, and keep this repository private.
