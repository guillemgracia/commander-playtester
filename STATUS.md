# Status

What the app does today, 2026-12-24. Update this file when that changes. Plans are in [TODO.md](TODO.md), and how to install and use the app is in [README.md](README.md).

Everything is in a testing phase. The match database format, the judge and the points of the score-based AI can still change.

## What works

| Part | What it does |
|---|---|
| Decks | Reads the public Commander decks of the Archidekt users in Settings, every day and on demand. The left panel shows the decks in use, by owner. You can also add a deck by link, as text, or as an EDHREC average |
| Deck page | Cards laid out like Archidekt, with prices, what you own, a mana curve, the bracket, and the share of the deck that the AI can play. Every version of a deck keeps its own results |
| Collections | Reads the public collection of each user you switch on |
| Playtests | 4-player games in Forge against decks you choose or random EDHREC averages. Random opponents are only decks the AI can play fully |
| Results | Win rate with its likely range, average winning turn, mulligans, and how often the deck was short on lands or flooded |
| Matches | A list of all matches and an animated table that plays them back, with every hand, library, graveyard, exile and token. It also shows why the AI made each play |
| Judge | Plain code that scores each match for broken rules: 0 good, 1 simple mistake, 2 invalid |
| AI play | Marks playtests in which the AI probably misplayed your deck, with the plays that show it. Plain code looks for four signs: a deadly attack it could have blocked, mana left with a playable card in hand, a commander not cast, and Station or a commander's ability left unused |
| My review | Your own score and notes, for a match or for one step of it |
| Training data | Every match in one database, `matches.db`, which you can download. A deleted playtest stays in it. The same page shows the YouTube channels, how far each video is, and its transcript |
| Deck chat and suggestions | A Claude chat per deck that sees the deck, its playtests and your collection, and writes suggestions you accept or dismiss |
| Video games | Turns the transcript of a recorded game into a checked list of plays, with the AI vendor you choose, and others that take over when its limit is reached. Works through whole YouTube channels by itself, from their first game to today, and then looks for new videos every day. Can be paused and stopped, and shows how far each video is. The AI is asked once per game; then the judge and Forge check it without an AI. Several games go through each stage at once |
| Second reading of failed video games | A game that does not pass is read once more in parts, up to three a day, and Forge and the judge say what is still missing. Plays that were worked out and not heard are marked |
| Rebuilt video games | Forge's rules engine plays every checked video game again from its list of plays, and fills in triggers, the stack, combat and mana. The replay then shows that game, with a panel that says what was guessed or corrected, and a switch to the plain list of plays. No AI chooses the plays |
| Prompts | What the AI is told when it reads transcripts can be edited in the app, as versions that are used from the next game on. New versions also come from `web/prompts` on GitHub, without a redeploy. Each game says which version read it |
| LLM gateway | Optional. With `GATEWAY_URL` a separate service, shared with other apps, picks the model that reads transcripts and the ones that take over. Tested together with the real gateway program, but with stand-ins for the AI vendors |
| Settings | In the app or in `docker-compose.yml`. Keys only as variables in Portainer |

An LLM is used in two places only: the deck chat with its suggestions, and reading transcripts.

## Who plays

| AI | How it decides |
|---|---|
| Forge standard | Forge's own rules. The default, and the fastest |
| Forge look-ahead | Tries out likely plays before it chooses |
| Score-based (first version) | Gives every legal play and response points by [engine/scores.txt](engine/scores.txt), knows the combos of Commander Spellbook, and takes the highest |
| Your own | Any program that answers over HTTP, see [engine/README.md](engine/README.md#external-ais) |

## How it is built

| Piece | Built with | Notes |
|---|---|---|
| `web` | Python (FastAPI), SQLite, plain JavaScript | The app, the judge and the databases |
| `engine` | Forge 2.0.16 (Java) with our own Java around it, and a small Python service | Plays the games, 2 at a time by default |
| `dataset` | JSON files, Python | 43 recorded mage-bench games, and the reader for `matches.db` |

Python and SQLite were reviewed on 2026-12-24 and stay. Nearly all the time goes into Forge, so another language would not make playtests faster. With 3,000 matches the pages answer in well under a second, except the game list of a playtest with over 1,000 games, which takes about one.

Your data is in two Docker volumes on your PC and survives an update:

- `data`: `playtester.db` (decks, playtests, chats, settings), `matches.db` (all matches and **your reviews, which exist nowhere else**), replays, video games and transcripts.
- `engine-data`: games in progress, and the recorded choices of every game.

Each push to `main` runs the tests and then publishes both images.

## Known limits

- **AI strength.** Forge plays combo and control poorly, so compare your decks with each other instead of reading win rates as absolute.
- **Score-based AI.** Forge still decides its attacks, blocks, mulligans and the targets of triggers. The points were corrected on 2026-12-24 after a look through recorded games. In a first test on random precons, two score-based against two Forge standard players per game, it won 16 of 24 finished games. That is a good sign from a small sample, and no proof for your decks.
- **AI %.** 100% means no card is known to cause trouble. The list of such cards is not complete.
- **Bracket 5.** No random opponents: no cEDH average deck is fully playable by the AI.
- **Judge.** Forge only allows legal plays, so playtests always score 0: that means legal, not well played. In video games it cannot check targets, colors of mana, triggers or blocks.
- **AI play mark.** A likely reason, not proof. Its limits were set on 20 games of one deck, the same ones it was compared with, so expect it to be less exact on other decks. It doesn't check attacks, targets, mulligans or most abilities, and can't read games recorded before 2026-12-24 15:07 UTC.
- **Rebuilt video games.** Hands and libraries are guesses, and so are targets, blocks and lands that nobody mentions. How exact it is was measured on 5 Forge games turned into lists, not on real videos, see [engine/docs/rebuild.md](engine/docs/rebuild.md).
- **Second reading of failed video games.** Built from 8 games that really failed, but the readings themselves were only tested with a stand-in for the AI.
- **Only tested against stand-ins.** The deck chat, reading a video, the transcript services, the AI vendors and the upload to GitHub were built and tested without real accounts, so the first real use is also their first real test.
- **Pasted decks.** A pasted deck with the same name as an earlier one becomes a new version of it.
- **Older playtests.** Games from before a feature existed lack its data, such as replays, the AI's reasons or the fuller match records.
