# Recorded Commander games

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
2. Deletes it if the video isn't a Commander game.
3. Has the AI model chosen in the settings reduce it to the plays, in its own words, using the Archidekt lists linked in the video's description.
4. Checks every play against the decklists, the turn order and the eliminations. Without a decklist it checks that the card exists and fits the commander's colors.
5. Adds tags: the decks with their commander, list and bracket, and the source. If the creator set no bracket on Archidekt, it is the lowest one that the deck's Game Changers allow, marked `estimated minimum`.

Games that pass are uploaded. Doubtful ones wait in the app until you accept or remove them; accepted ones have `check.status` `accepted by hand`. Full transcripts stay on the PC, in the `data` volume.

Each play has `turn` (every player's turn counts), `seat`, `action`, `cards`, `text`, `sure`, and:

- `changes`: cards that changed zone, as `{"seat", "card", "count", "from", "to", "token", "controller"}`. `seat` is the owner. Zones are `library`, `hand`, `stack`, `battlefield`, `graveyard`, `exile`, `command` and `none` (a token that appears or is gone). `card` is empty for cards nobody named.
- `life`: new life totals that were said aloud.
- `issues`: what failed the checks, if anything.

What to know before training on them:

- They hold only what was said aloud: no hands, no alternatives, and no normal draws. They are not in the choices format yet.
- YouTube's terms restrict automatic collection and creators keep the rights to their videos, so ask them before you collect at scale, and keep this repository private.
