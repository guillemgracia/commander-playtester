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

`video_games.py` reads the newest videos of the channels in `creators.txt` and, for each one:

1. Gets the transcript from [transcriptapi.com](https://transcriptapi.com), the API of youtubetotranscript.com (the site itself blocks scripts).
2. Deletes it if the video isn't a Commander game. Those videos are not read again.
3. Has Claude reduce it to the plays, in its own words, using the Archidekt lists linked in the video's description.
4. Checks every play against the decklists, the turn order and the eliminations. Without a decklist it checks that the card exists and fits the commander's colors.
5. Adds tags: the decks with their commander, list and bracket, and the source. If the creator set no bracket on Archidekt, it is the lowest one that the deck's Game Changers allow, marked `estimated minimum`.

Games that pass go to `games/youtube/`. The rest wait in `work/review/` with the reasons. `work/` also holds the full transcripts and stays on your PC: only the reduced games go to GitHub.

Setup, with Python 3.11 or later, in the repository folder:

```
pip install -r web/requirements.txt
export TRANSCRIPT_API_KEY=...        # from transcriptapi.com: 1 credit per transcript, 100 free
export CLAUDE_CODE_OAUTH_TOKEN=...   # the same token as the deck chat, or ANTHROPIC_API_KEY
python dataset/video_games.py
python dataset/video_games.py --push
```

In Windows PowerShell, write `$env:NAME = "..."` instead of `export NAME=...`.

- Each run reads up to 10 videos (`--limit`). A channel's list holds its 15 newest videos.
- An older video: `--video <link> --description "<Archidekt links>"`.
- The checks catch wrong cards, players and order. They can't see plays that nobody said aloud, or hands.
- These logs are not in the training format yet: they hold no board position or alternatives.
- YouTube's terms restrict automatic collection and creators keep the rights to their videos, so ask them before you collect at scale, and keep this repository private.
