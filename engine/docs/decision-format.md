# Recorded choices, format v1

One format for every source, so Forge games, mage-bench and transcribed videos can train the same model. Each game is one gzipped JSON Lines file, `<game id>.jsonl.gz`: a `game` line first, then one `choice` line per decision in the order they happened. Text is UTF-8. Leave out a field you don't know instead of guessing.

A Forge game has two files. This one holds only what the choosing seat could see, so it is safe to train a player on. The replay ([replay-format.md](replay-format.md)) holds the whole match, with every hand and library and what happened between the choices. `frame` links the two. Never give a player AI anything from the replay.

## `game` line

```json
{"type": "game", "v": 1, "id": "forge-000123", "source": "forge", "format": "commander",
 "seats": [{"name": "Seat1", "player": "heuristic", "deck": "Blood Rites", "commander": ["Clavileño, First of the Blessed"], "decklist": {"Sol Ring": 1}}],
 "winner": "Seat3", "turns": 48, "finished": true,
 "other_cards": {"Treasure Token": {"type": "Artifact - Treasure", "token": true, "color": "C", "text": "{T}, Sacrifice this token: Add one mana of any color."}}}
```

- `source`: `forge`, `mage-bench`, `youtube` and so on. Add `source_url` where there is one.
- `player`: who chose for that seat: a Forge AI id, an LLM model, or `human`.
- `ai`: the AI's id in the app, which can differ from `player`.
- `other_cards`: type and text of every card seen in the game that no decklist names: tokens, back faces, emblems, dungeons.
- `choices_lost`: how many choices could not be written, only when there were any.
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
| `choose` | `prompt`, `options` and `choose_kind`, see below | the option's `id`, a list of ids, a number for `amount`, or text for `name` |

Passing is always an explicit option in `play`, and passes are kept. `frame` is the number of the last replay frame before the choice, counted from 0 without the header; it is missing for choices made before the first frame, such as mulligans.

### `choose`: what a play or trigger still needs decided

| `choose_kind` | What is chosen |
|---|---|
| `target` | what a spell or ability is aimed at, one line for each part that has targets |
| `mode` | the modes of a modal spell or ability |
| `card` | a card to move, such as a tutor's pick; `from` and `to` name the zones |
| `amount` | a number, between `min` and `max` |
| `may` | yes (1) or no (0): optional triggers, paying a cost, casting for free |
| `sacrifice`, `discard` | permanents to sacrifice, cards to discard |
| `scry`, `surveil` | the cards that do not stay on top |
| `bottom` | cards to put back after a mulligan |
| `vote`, `color`, `name` | a vote, a color, a card name or a type (`type_of`) |
| `other` | anything else |

- `source` is the card that asks and `ability` its text. `play` is the `n` of the play it belongs to; triggers have none.
- `min` and `max` say how many may be chosen, and then `chosen` is a list. `about` names another player whose cards are chosen from.
- An option is `{"id", "text"}`, with `card`, `card_id` and `target` (see below) where it is a card or player.
- `state` is from the moment of the question, which can be in the middle of a resolution. The replay frame then still shows the table before it.
- Only real choices are written: nothing when there was one possibility.

Never store what the choosing seat could not see: opponents' hands become `hand_size`, even when the source shows them.

### `state`: the position just before the choice

```json
{"turn": 12, "phase": "MAIN1", "active": "Seat1", "day_night": "day",
 "stack": [{"id": "stack:7", "name": "Swords to Plowshares", "card_id": 79, "controller": "Seat2", "kind": "spell",
            "text": "Exile target creature...", "targets": [{"id": "card:9", "name": "Grizzly Bears", "controller": "Seat1"}]}],
 "hand": [{"id": 31, "name": "Sol Ring", "type": "Artifact", "cost": "{1}"}],
 "players": [{"name": "Seat1", "life": 37, "hand_size": 5, "library_size": 80, "commander_damage_taken": {},
              "commander_casts": {"Meren of Clan Nel Toth": 2}, "counters": {"Poison": 3}, "monarch": true,
              "mana_available": 4, "mana_colors": "BG", "lands_played": 0, "land_limit": 1,
              "battlefield": [{"id": 9, "name": "Grizzly Bears", "type": "Creature - Bear", "cost": "{1}{G}", "power": 3, "toughness": 3,
                               "counters": {"+1/+1": 1}, "tapped": false}],
              "graveyard": [], "exile": [], "command": []}]}
```

Everything after `commander_damage_taken` on a player, and after `toughness` on a card, was added on 2026-12-24. Apart from the zones, mana and land fields, a field is there only when it says something.

- **Stack:** top first. `kind` is `spell`, `ability` or `trigger`.
- **Players:** `counters` (poison, energy, experience and so on), `monarch`, `initiative`, `city_blessing`, `speed`, `ring_tempted`, `commander_casts` (times cast from the command zone, so the tax is twice that), `phased_out` (cards). Players who have lost are not listed.
- **Mana:** `mana_available` is Forge's estimate of how much the player could make now, `mana_colors` the colors (C is colorless), `mana_pool` what is floating.
- **Cards:** `counters`, `damage`, `attached_to` (`card:<id>` or `player:<id>`), `keywords` (creatures, gained ones included), `token`, `copy`, `owner` (only when someone else controls it), `chosen` (type, color, card name, number, player or mode picked for it), `summoning_sick`, `ring_bearer`, `saddled`, `monstrous`, `renowned`, `class_level`, `room` (dungeons). Power, toughness and type are the current ones.
- **Face-down cards** carry `face_down` and are called "Face-down card", unless the choosing seat may look at them.
- **Things to aim at** (`targets`, `target`, `source`, `defenders`) are `{"id", "name", "controller"}`, with `card:`, `player:` or `stack:` in front of the id.

Not recorded: how costs were paid (which lands were tapped, what was sacrificed as a cost) and how combat damage was divided. The replay shows the result of both. Cards that a seat saw earlier, such as an opponent's revealed hand or a card it left on top with scry, are not repeated in later states; the replay's `reveal` events say what was shown to whom.

Card ids only have to be unique within a game. Use full English Oracle names. A `play` option is `{"id", "card", "card_id", "kind", "text", "targets"}`, with `kind` one of `land`, `spell` or `ability`. Cards that are a commander carry `"commander": true`.

An outside player's `play` options carry more (see "External AIs" in the engine's README), one option per possible target. Its line may add `scores`: what it gave each option. The score-based AI writes `{"<option id>": {"<rule>": points}}`, so its rules can later be corrected from results.

## Sources that cannot see everything

A video rarely shows a hand or every legal play. Such records are still useful:

- `options_complete`: `false` when `options` holds only the play that was made, or a guess at the rest. Models that compare options skip these; models that judge a position still use them.
- `guessed`: `true` in a game rebuilt from a video when the list of plays did not say this choice, so Forge's AI made it up. Don't learn from these.
- `unknown`: the parts of `state` that could not be seen, such as `["hand", "library_size"]`.
- `confidence`: 0 to 1, for anything read by speech or image recognition.
- `at_seconds`: position in the video, so a person can check it.

The minimum worth keeping is a `game` line with commanders and winner, plus choices with `seat`, `decision`, `state.turn`, each player's life and battlefield, and `chosen`.
