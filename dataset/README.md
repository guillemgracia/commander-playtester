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
