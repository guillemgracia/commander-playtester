# Forge simulation engine

Plays 4-player Commander games headless with [Forge](https://github.com/Card-Forge/forge) 2.0.16 and serves them over HTTP on port 8081. Keep it on the stack's internal network: it has no authentication.

| File | What it does |
|---|---|
| `src/PodRunner.java` | Plays pods in one warm JVM, with an AI per seat, and writes one event log per game |
| `src/parse_log.py` | Turns an event log into a JSON result |
| `src/engine.py` | HTTP service, game queue and worker pool; unfinished games restart after a reboot |
| `src/make_pods.py`, `src/run_shard.sh` | Batch runs outside the container, used for the bake-off |
| `src/ReplayWriter.java` | Writes a game down so it can be watched |
| `src/Reasons.java` | Puts into words why Forge's AI made a play, attack or block |
| `src/WeaveForge.java` | Build step that makes Forge's AI classes report their reasons |
| `src/Guide.java`, `src/GuidedController.java` | Play a game along a written list of plays, see [docs/rebuild.md](docs/rebuild.md) |
| `src/check_rebuild.py` | Measures how close a rebuilt game is to the real one |
| `src/check_replay.py` | Plays a replay back and checks that it is consistent |
| `src/check_records.py` | Checks recorded choices against `docs/decision-format.md` |
| `src/smoke_test.py` | End-to-end check: `python3 src/smoke_test.py http://host:8081 <folder with .dck files>` |
| `src/SeatPlayer.java` | Records a seat's choices, and lets a program outside Forge make them |
| `src/example_player.py` | A small outside player to copy |
| `src/score_player.py`, `scores.txt`, `combos.txt` | The score-based AI, its points and the combos it knows, see below |
| `src/get_combos.py` | Renews `combos.txt` |
| `tests/` | Tests of the score-based AI: `python3 -m pytest engine/tests` |
| `ais.json` | The AIs that come with the engine, with their labels |
| `profiles/` | The two of Forge's AI profiles that `ais.json` uses, plus `Heuristic` (Default with the Monte Carlo layer off) |

Environment: `WORKERS` (parallel games, default 2), `HEAP` (Java heap per worker, default `2500m`), `AIS` (which entries of `ais.json` to offer, the first is the default), `EXTERNAL_AIS` (see below), `DATA_DIR` (`/data`, mount a volume).

## API

- `GET /health`: `ok`, `forge_version`, `ais`, `ai_details` (`id`, `label`, `description`), `workers`, `busy`, `replays`, `rebuilds`. Returns 503 until Forge has loaded.
- `POST /check` `{"dck"}`: `{"unsupported": [...], "weak": [...]}`: the cards Forge lacks, and those its AI plays badly and mostly leaves in hand (Forge's own mark, minus the cards `hints.txt` frees, plus the ones it calls `Weak`).
- `POST /games` `{"id", "seed", "timeout_s", "seats": [{"name", "dck", "ai"} x4]}`: 202. Repeating an id starts nothing new.
- `GET /games/{id}`: `status` (`queued`, `running`, `done`, `failed`), `error`, `result`.
- `GET /games/{id}/log`: readable game log. `GET /games/{id}/replay`: the game as a gzipped replay, 404 when there is none. `DELETE /games/{id}`: cancels and forgets the game.
- `POST /rebuild`: plays a game from a written list of plays, such as one read from a video. See [docs/rebuild.md](docs/rebuild.md).
- `GET /records`: the `key` and `time` of every recorded game, deleted ones included. `GET /records/{key}`: its choices, gzipped. A game's result names its key in `record`, next to the `forge_version` and `engine_revision` (git commit) that played it.

A game that reaches `timeout_s` is `done` with `winner` null and `timed_out` true. Leave those out of win rates. `turns` counts every player's turn; `commander_cast_turn` and `lands_by_turn_5` use the seat's own turns; `eliminated_turn` uses the game's turn count. `mulligans` includes the free first one.

## Teaching the AI a card

What a card does comes from Forge's card files, which we leave as they are. When the AI should play it can be adjusted in `hints.txt`, a text file with one hint per line; its first lines explain the settings. A change takes effect with the next image, and a line that can't be applied stops the build.

`src/find_weak.py` looks through recorded games for cards the AI never casts or casts for nothing. Use it to find candidates for `Weak`.

## The score-based AI

`score` gives every legal play points and takes the highest; passing is 0. It answers every time Forge lets the seat act, so it also scores counterspells and other responses on opponents' turns. The points are in `scores.txt`, one rule per line with its meaning, and a play gets the sum of the rules that apply. A change takes effect with the next image, and a line that can't be read stops the build.

It runs inside the engine, as an outside player on `127.0.0.1:9100`. What it does not do yet:

- Forge decides its mulligans, attacks and blocks, and settles modes, payments, triggers, and targets of plays that take more or fewer than exactly one.
- It looks at one play at a time, not at what opponents may do next.
- Combos: it knows about 40,000 that win or lock the game, from `combos.txt` and the lists that come with Forge. `combos.txt` is a reduced copy of the list of [Commander Spellbook](https://commanderspellbook.com/); `python3 src/get_combos.py` renews it. The AI gives points for putting the pieces of its own deck's combos together, for breaking up a rival's, and for going round a complete one. It can't pick the targets of triggers, so a combo that depends on one, such as Kiki-Jiki with Zealous Conscripts, gets assembled but does not loop.
- Where no rule fits, it follows Forge's yes or no (`forge_agrees`, `forge_objects`).

## Patches to Forge

`patches/` holds the few changes we make to Forge's own code. The Docker build downloads the original file, checks it, applies the patch and compiles it. `GameCopier.patch` keeps the look-ahead AI working after the initiative changes hands or a player leaves the game; without it every simulated turn can fail for the rest of that game. `ComputerUtilCost.patch` stops a crash on costs that remove counters of any type (Moxite Refinery), which made the AI pass with playable cards in hand.

## Recording choices

The service keeps every choice of every game in `/data/records/`, 80 to 430 KB per game, as training data. Deleting a game keeps its record. Set `RECORD=0` to turn this off.

`RECORD=1 src/run_shard.sh pods.tsv out` also writes `<pod>.jsonl.gz` with every choice of every seat, small ones such as targets and tutor picks included, as described in [docs/decision-format.md](docs/decision-format.md). Recorded games can differ slightly from unrecorded ones with the same seed.

## Replays

Each game is also written as a replay, one frame per visible step, in the format of [docs/replay-format.md](docs/replay-format.md). Replays show every hand and library, so never train on them. `REPLAYS=0` turns them off.

### Why the AI did it

Frames carry a `why`. No language model is involved: Forge's AI computes a verdict for every card, scores for targets, facts about each fight and, with look-ahead, a score per trial run, and then throws them away. `WeaveForge` runs when the image is built and writes copies of those classes that hand the values to `Reasons`, which picks from fixed sentences. The copies go before Forge's jar on the class path. Two rules keep it honest:

- It only uses values from the decision itself. It never asks Forge again and never draws a random number, so a seeded game plays out the same with and without it.
- Where Forge keeps no reason, the text says so.

After a Forge update the build fails if a method it listens to is gone; fix the list in `WeaveForge.java`.

## External AIs

Any program can play a seat, in any language. Run it where the engine can reach it and list it in `EXTERNAL_AIS`:

```json
[{"id": "my-ai", "label": "My AI", "description": "What it does.", "url": "http://my-ai:9000/"}]
```

The engine POSTs one JSON question per decision and waits up to 60 seconds. Every question has:

- `decision`, `game`, `seat` and `state` (the table as this seat sees it, see [docs/decision-format.md](docs/decision-format.md)).
- `cards`: facts by name about the cards this seat can see: `text`, `mana` (what it makes) and `does` (Forge's names for its effects, such as `Draw`).
- `deck`: the names in this seat's own deck.
- `stack_items`: the stack, top first, with `id`, `controller`, `kind`, `effects` and `targets`.

| `decision` | Also sent | Answer |
|---|---|---|
| `mulligan` | `cards_to_bottom`, `going_first` | `{"keep": true}` |
| `play` | `options`: 0 is passing | `{"choice": 0}` |
| `attack` | `attackers` with their `can_attack`, `defenders` | `{"attacks": {"<attacker id>": "<defender id>"}}` |
| `block` | `attackers`, `blockers` with their `can_block` | `{"blocks": {"<blocker id>": "<attacker id>"}}` |

Each `play` option adds `source` (the card), `effects`, `used_this_turn`, `forge_would_play` and, when Forge would not, its reason in `forge_says`. A play with exactly one target is offered once per legal `target`, so your AI picks it; `forge_would_play` marks the one Forge would aim at. `combo_step` marks the next step of a combo that Forge can repeat until it wins, with its targets already set. An answer to `play` may add `"why": "<your reason>"`, which the replay shows, and `scores` (any JSON), which is kept in the record.

Answer `{"forge": true}` to leave a decision to Forge on purpose; it does not count as a fallback. Forge settles modes, payments, triggers and other targets, and offers plays with several targets only when it found some. If an answer is late, broken or illegal, Forge makes that decision. Each result reports `ai_decisions`, `ai_fallbacks` and `ai_problem` for the seat: with many fallbacks you are measuring Forge, not your AI.

## Replays and licence

Look-ahead AIs think against the clock, so their games do not replay exactly from a seed.

Forge is GPL-3.0, and `PodRunner` links to it, so the same licence applies if the engine is ever distributed.
