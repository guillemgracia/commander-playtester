# To do later

Ideas we talked about that are not the focus now. Nothing here has been started unless it says so. Move a finished item to [STATUS.md](STATUS.md).

## Waiting for Guillem

- **Erase the test matches.** Once the database format, the judge and the action scoring are settled, erase all playtested matches. Only when Guillem says so. It has to cover the playtests in `playtester.db`, the engine's records and replays, and their rows in `matches.db`, or they are imported again. To decide then: whether the reviews and notes on those matches go too.
- **Own trained AI: agree on the plan.** Proposed: a small neural network that scores each legal play, first trained on recorded matches, then by playing against itself, then with search on top. Open questions: is that the plan, and which graphics card does the PC have?
- **Game theory material** for building that AI. Guillem has it and has not shared it yet.

## Playing better

- Hints for more cards that the AI plays badly (`engine/hints.txt`). On hold for the first version.
- More thinking time for Forge look-ahead. On hold for the first version, and its effect was never measured.
- Score-based AI: its own attacks, blocks and mulligans.
- Score-based AI: choosing the targets of triggers. Without it, combos like Kiki-Jiki with Zealous Conscripts are assembled but don't loop.
- Score-based AI: test the size of single points, one at a time. So far only clear mistakes were corrected. Holding creatures until after combat was tried and did not help (11 wins in 26 games), so it was left out.
- Score-based AI: using endless mana. Combos that only give mana are left out until then.
- Score-based AI: knowing how the opponents' decks usually play (the metagame).
- Measure the AIs against each other over a few hundred games. One comparison takes hours, so it has to run on the PC.
- Bracket 5 opponents.
- AI play mark: check it against games of other decks, and set its limits again. Big hits that don't kill, bad attacks and targets are not looked at yet.

## Data

- **Automatic backup of `matches.db`.** It holds the only copy of the reviews and notes, in a Docker volume on one PC. Until then, download it now and then under **Training data**.
- Clean up old engine records and game logs. Records of deleted games are kept forever, 80 to 430 KB per game.
- Read the first real video game from start to end, with a real transcript service and AI model, and check the result against the video.
- Bring the rebuilt video games into `matches.db`. Their choices are already in the same format as the others (`rebuilt/` in the `data` volume), with guesses marked.
- Rebuilding failed video games: check a few rebuilt games against the video, and see whether reading in parts should become the normal way.

## Upkeep

- **Update Forge for the next Magic set, due 5 February 2027.** The version and its checksums are in `engine/Dockerfile`. Check that the patch and `WeaveForge` still apply.
- Load the game list of very long playtests in parts.
