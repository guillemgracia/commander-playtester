# Recorded choices, format v1

One format for every source, so Forge games, mage-bench and transcribed videos can train the same model. Each game is one gzipped JSON Lines file, `<game id>.jsonl.gz`: a `game` line first, then one `choice` line per decision in the order they happened. Text is UTF-8. Leave out a field you don't know instead of guessing.

## `game` line

```json
{"type": "game", "v": 1, "id": "forge-000123", "source": "forge", "format": "commander",
 "seats": [{"name": "Seat1", "player": "heuristic", "deck": "Blood Rites", "commander": ["Clavileño, First of the Blessed"], "decklist": {"Sol Ring": 1}}],
 "winner": "Seat3", "turns": 48, "finished": true}
```

- `source`: `forge`, `mage-bench`, `youtube` and so on. Add `source_url` where there is one.
- `player`: who chose for that seat: a Forge AI id, an LLM model, or `human`.
- `winner` is a seat name, or null for a draw or an unknown result. `finished` is false when the game was cut off.
- `turns` counts every player's turn.

## `choice` line

```json
{"type": "choice", "n": 17, "seat": "Seat1", "decision": "play", "state": {}, "options": [], "chosen": 2}
```

| `decision` | Offered | `chosen` |
|---|---|---|
| `mulligan` | the hand, in `state.hand` | `true` to keep |
| `play` | `options`; id 0 is passing | the option's `id` |
| `attack` | `attackers` (with `can_attack`), `defenders` | `{"<attacker id>": "<defender id>"}`, empty for no attack |
| `block` | `attackers`, `blockers` (with `can_block`) | `{"<blocker id>": "<attacker id>"}`, empty for no block |
| `choose` | `prompt` (the question as text), `options`, and `choose_kind`: `target`, `mode`, `amount`, `may` or `other` | the option's `id`, a list of ids, or a number for `amount` |

Passing is always an explicit option in `play`, and passes are kept. `choose` covers what a play still needs decided; Forge games don't record it yet.

Never store what the choosing seat could not see: opponents' hands become `hand_size`, even when the source shows them.

`state` is the position just before the choice:

```json
{"turn": 12, "phase": "MAIN1", "active": "Seat1", "stack": [],
 "hand": [{"id": 31, "name": "Sol Ring", "type": "Artifact", "cost": "{1}"}],
 "players": [{"name": "Seat1", "life": 37, "hand_size": 5, "library_size": 80, "commander_damage_taken": {},
              "battlefield": [{"id": 9, "name": "Plains", "type": "Basic Land - Plains", "tapped": false}],
              "graveyard": [], "command": []}]}
```

Card ids only have to be unique within a game. Use full English Oracle names. A `play` option is `{"id", "card", "card_id", "kind", "text", "targets"}`, with `kind` one of `land`, `spell` or `ability`. Cards that are a commander carry `"commander": true`.

An outside player's `play` options carry more (see "External AIs" in the engine's README), one option per possible target. Its line may add `scores`: what it gave each option. The score-based AI writes `{"<option id>": {"<rule>": points}}`, so its rules can later be corrected from results.

## Sources that cannot see everything

A video rarely shows a hand or every legal play. Such records are still useful:

- `options_complete`: `false` when `options` holds only the play that was made, or a guess at the rest. Models that compare options skip these; models that judge a position still use them.
- `unknown`: the parts of `state` that could not be seen, such as `["hand", "library_size"]`.
- `confidence`: 0 to 1, for anything read by speech or image recognition.
- `at_seconds`: position in the video, so a person can check it.

The minimum worth keeping is a `game` line with commanders and winner, plus choices with `seat`, `decision`, `state.turn`, each player's life and battlefield, and `chosen`.
