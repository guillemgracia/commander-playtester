# Replay format v1

What the web app's table view plays back. One gzipped JSON Lines file per game: a header, then one frame per visible step. The viewer sees everything (all hands, libraries, exile), so a replay is **not** training data; keep it apart from the choice records.

## Header (first line)

```json
{"type": "replay", "v": 1, "seats": ["Seat1", "Seat2", "Seat3", "Seat4"],
 "winner": 2, "turns": 48, "unknown": []}
```

`winner` is a seat index or null. `unknown` lists what the source cannot see, out of `hand`, `library`, `graveyard`, `exile`, `command`, `stack`.

## Frames

```json
{"turn": 12, "phase": "MAIN1", "active": 0, "seat": 0, "kind": "cast", "text": "Seat1 casts Sol Ring", "focus": ["31"],
 "cards": {"31": {"name": "Sol Ring", "type": "Artifact"}},
 "zones": {"0/hand": [{"id": "44"}], "stack": [{"id": "31"}]},
 "players": {"0": {"life": 37}}}
```

- **Only changes.** A zone that is left out is as it was in the previous frame. A zone that is present is replaced by the full list. The same holds for each field in `players`. The first frame holds everything.
- `zones` keys: `<seat index>/<zone>` with zone `hand`, `library`, `battlefield`, `graveyard`, `exile` or `command`, plus one shared `stack`. The battlefield goes by controller, the other zones by owner.
- **Order.** `library`: top card first. `graveyard`, `exile` and `stack`: the newest (top) card last.
- A zone entry is `{"id"}` plus, only when true or present: `tapped`, `sick`, `pt` ("3/4"), `damage`, `counters` ({"+1/+1": 2}), `attached_to` (a card id), `attacking` (a seat index), `blocking` (a card id), `face_down`. Stack entries may add `text` and `targets`; an ability on the stack uses the id `a<n>` and `source` (a card id).
- `cards` introduces a card the first time its id appears, or when its name changes: `name`, `type`, `token` (true for tokens), `copy` (true for copies).
- `players` fields: `life`, `poison`, `commander_damage` ({"<card name>": 6}), `lost`, and `hand_size` / `library_size` only when the cards themselves are unknown.
- `kind`: `start`, `turn`, `draw`, `land`, `cast`, `ability`, `resolve`, `attack`, `block`, `damage`, `move`, `pass`, `end` or `other`. `seat` is who acted. A `pass` closes a main phase or a turn in which the AI turned down plays or an attack; nothing on the table changes.
- `why`: why the AI did it, only where the AI's own numbers say so:

```json
{"text": "Arcane Signet was the biggest threat of 6 targets (173 points), then Sol Ring (143).",
 "points": ["First play in the AI's ranking to pass its checks; 2 ranked above it were turned down."],
 "others": [{"name": "Vindicate", "why": "it saw no target worth it"}]}
```

  `text` is one or two sentences, `points` adds detail and `others` lists what it did not do. The last two may be missing. Seat names in it are the ones of the header.
- The `text` of a `resolve` frame ends with the cards it moved ("Diabolic Tutor resolves: Sol Ring to hand"), or says that a library search took no card.

## One step, one card

The viewer shows one frame per second at normal speed, so a frame should be one thing a person at the table would see: one land, one spell cast, one resolution, one attack declaration, one combat's damage, one untap step. Put everything that happens at once into one frame, and write no frame when nothing visible changed.
