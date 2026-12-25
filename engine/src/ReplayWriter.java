import com.google.common.eventbus.Subscribe;
import com.google.common.collect.Multiset;
import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import forge.card.CardStateName;
import forge.game.*;
import forge.game.ability.ApiType;
import forge.game.card.*;
import forge.game.combat.Combat;
import forge.game.event.*;
import forge.game.phase.PhaseType;
import forge.game.player.*;
import forge.game.spellability.*;
import forge.game.zone.ZoneType;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.ConcurrentHashMap;
import java.util.zip.GZIPOutputStream;

/**
 * Writes what a person watching all four hands would see, one frame per visible step; see docs/replay-format.md.
 * It listens to the game's events and compares the table with the last frame. It only reads the game: an error in
 * here ends the replay, never the game. Look-ahead AIs think on copies of the game, which have their own events.
 */
public final class ReplayWriter {
    private static final Gson GSON = new GsonBuilder().disableHtmlEscaping().create();
    private static final List<ZoneType> ZONES = List.of(ZoneType.Hand, ZoneType.Library, ZoneType.Battlefield,
            ZoneType.Graveyard, ZoneType.Exile, ZoneType.Command);
    /** Changes nobody would stop to look at; they wait for the next real step. */
    private static final Set<String> QUIET = Set.of("attacking", "blocking", "sick", "damage");

    private static final Map<Game, ReplayWriter> OPEN = new ConcurrentHashMap<>();

    /** Lets go of the game. Writing the replay does it too. */
    void close() { OPEN.remove(game); }

    /** The number, from 0, of the last frame written for this game; null before the first, or without a replay. */
    static Integer lastFrame(Game game) {
        ReplayWriter w = OPEN.get(game);
        if (w == null) { return null; }
        synchronized (w) { return w.closed || w.frames.isEmpty() ? null : w.frames.size() - 1; }
    }

    private final Game game;
    private final Reasons reasons;
    private final List<Player> seats;
    private final List<String> frames = new ArrayList<>();
    private final Map<String, String> names = new HashMap<>();      // card id -> description already written
    private Map<String, List<Map<String, Object>>> zones = Map.of();
    private Map<String, Map<String, Object>> players = Map.of();
    private String kind, text = "";                                 // the step that is under way
    private int seat = -1;
    private List<String> focus = List.of();
    private PhaseType phase;                                        // where the step under way began
    private boolean searches;                                       // it is a resolution that searches a library
    private Map<String, Object> why;                                // the reason for the next frame, if the AI gave one
    private boolean restoring, closed;
    private List<Map<String, Object>> events = new ArrayList<>();    // what happened since the last frame
    private String dayNight;
    String problem;

    ReplayWriter(Game game, Reasons reasons) {
        this.game = game;
        this.reasons = reasons;
        this.seats = new ArrayList<>(game.getRegisteredPlayers());
        game.subscribeToEvents(this);
        OPEN.put(game, this);
    }

    // ---- which steps there are

    @Subscribe public void on(GameEventMulligan e) { guard(() -> now("other", index(e.player()), e.player().getName() + " takes a mulligan", List.of())); }

    @Subscribe public void on(GameEventGameStarted e) { guard(() -> now("start", -1, "The game starts", List.of())); }

    @Subscribe public void on(GameEventTurnPhase e) {
        guard(() -> {
            flush(null, true);
            String who = e.playerTurn().getName();
            int s = index(e.playerTurn());
            if (e.phase() == PhaseType.END_OF_TURN && s >= 0 && (why = reasons.takeHeld(seats.get(s))) != null) { now("pass", s, who + " holds back", List.of()); }
            if (e.phase() == PhaseType.UNTAP) { expect("turn", s, who + "'s turn", List.of()); }
            else if (e.phase() == PhaseType.DRAW) { expect("draw", s, who + " draws", List.of()); }
            else if (e.phase() == PhaseType.COMBAT_FIRST_STRIKE_DAMAGE || e.phase() == PhaseType.COMBAT_DAMAGE) { expect("damage", s, "Combat damage", List.of()); }
        });
    }

    @Subscribe public void on(GameEventLandPlayed e) {
        guard(() -> {
            int s = index(e.player());
            if (s >= 0) { why = reasons.take(seats.get(s), "land", e.land().getId()); }
            now("land", s, e.player().getName() + " plays " + e.land().getName(), List.of(String.valueOf(e.land().getId())));
        });
    }

    @Subscribe public void on(GameEventSpellAbilityCast e) {
        guard(() -> {
            SpellAbilityStackInstance top = game.getStack().peek();
            if (top == null) { return; }
            if (kind != null) { flush(top, false); } // finish the step before this one; paying for this one belongs to it
            String who = top.getActivatingPlayer().getName(), card = top.getSourceCard().getName();
            String did = top.isSpell() ? " casts " + card : top.isTrigger() ? ": " + card + " triggers" : " activates " + card;
            String kind = top.isSpell() ? "cast" : "ability";
            why = top.isTrigger() ? reasons.takeTrigger(top.getSpellAbility()) : reasons.take(top.getActivatingPlayer(), kind, top.getSourceCard().getId());
            now(kind, seats.indexOf(top.getActivatingPlayer()), who + did, List.of(stackId(top)));
        });
    }

    @Subscribe public void on(GameEventSpellResolved e) {
        // The card leaves the stack just after this event, so the frame is written at the next step.
        guard(() -> {
            SpellAbilityStackInstance top = game.getStack().peek();
            if (top == null) { return; }
            String card = top.getSourceCard().getName();
            String what = top.isSpell() ? card : card + "'s ability";
            expect("resolve", seats.indexOf(top.getActivatingPlayer()), what + (e.hasFizzled() ? " has no legal target left" : " resolves"),
                    List.of(String.valueOf(top.getSourceCard().getId())));
            searches = !e.hasFizzled() && searchesLibrary(top);
        });
    }

    private static boolean searchesLibrary(SpellAbilityStackInstance s) {
        for (SpellAbility part = s.getSpellAbility(); part != null; part = part.getSubAbility()) {
            if (part.getApi() == ApiType.ChangeZone && "Library".equals(part.getParam("Origin"))) { return true; }
        }
        return false;
    }

    @Subscribe public void on(GameEventAttackersDeclared e) {
        guard(() -> {
            if (e.attackersMap().isEmpty()) { return; }
            List<String> ids = new ArrayList<>();
            for (CardView c : e.attackersMap().values()) { ids.add(String.valueOf(c.getId())); }
            int s = index(e.player());
            if (s >= 0) { why = reasons.take(seats.get(s), "attack", 0); }
            now("attack", s, e.player().getName() + " attacks with " + count(ids.size()), ids);
        });
    }

    @Subscribe public void on(GameEventBlockersDeclared e) {
        guard(() -> {
            Set<String> ids = new LinkedHashSet<>();
            e.blockers().values().forEach(m -> m.values().forEach(c -> { if (c != null) { ids.add(String.valueOf(c.getId())); } }));
            int s = index(e.defendingPlayer());
            if (s >= 0) { why = reasons.take(seats.get(s), "block", 0); }
            if (!ids.isEmpty()) { now("block", s, e.defendingPlayer().getName() + " blocks with " + count(ids.size()), new ArrayList<>(ids)); }
        });
    }

    /** A player is about to act: whatever has changed by now is settled and can be shown. */
    @Subscribe public void on(GameEventPlayerPriority e) { guard(() -> flush(null, true)); }

    // ---- what happens inside a step

    private void event(String what, Object... fields) {
        guard(() -> {
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("event", what);
            for (int i = 0; i < fields.length; i += 2) { if (fields[i + 1] != null) { o.put((String) fields[i], fields[i + 1]); } }
            events.add(o);
        });
    }

    /** Cards were shown to a player who could not see them, or not all together. Several viewers of one showing share an event. */
    static void revealed(Game game, Player to, Player owner, ZoneType zone, List<Integer> cards) {
        ReplayWriter w = OPEN.get(game);
        if (w == null || cards.isEmpty()) { return; }
        w.guard(() -> {
            List<String> ids = new ArrayList<>();
            for (int c : cards) { ids.add(String.valueOf(c)); }
            int from = w.seats.indexOf(owner);
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("event", "reveal");
            o.put("seats", new ArrayList<>(List.of(w.seats.indexOf(to))));
            if (from >= 0) { o.put("owner", from); }
            if (zone != null) { o.put("zone", zone.name().toLowerCase()); }
            o.put("cards", ids);
            Map<String, Object> last = w.events.isEmpty() ? Map.of() : w.events.get(w.events.size() - 1);
            Map<String, Object> same = new LinkedHashMap<>(last);
            Object seen = same.put("seats", o.get("seats"));
            if (same.equals(o) && seen instanceof List<?> l && !l.contains(w.seats.indexOf(to))) {
                List<Object> both = new ArrayList<>(l);
                both.add(w.seats.indexOf(to));
                last.put("seats", both);
            } else {
                w.events.add(o);
            }
        });
    }

    private static String id(CardView c) { return c == null ? null : String.valueOf(c.getId()); }

    private Integer who(PlayerView p) { int i = index(p); return i < 0 ? null : i; }

    @Subscribe public void on(GameEventPlayerDamaged e) {
        event("damage", "source", id(e.source()), "to_seat", who(e.target()), "amount", e.amount(), "combat", e.combat(), "infect", e.infect() ? true : null);
    }

    @Subscribe public void on(GameEventCardDamaged e) {
        event("damage", "source", id(e.source()), "to_card", id(e.card()), "amount", e.amount(), "as", e.type().name().toLowerCase());
    }

    @Subscribe public void on(GameEventPlayerLivesChanged e) { event("life", "seat", who(e.player()), "from", e.oldLives(), "to", e.newLives()); }

    @Subscribe public void on(GameEventCardSacrificed e) { event("sacrifice", "card", id(e.card())); }

    @Subscribe public void on(GameEventFlipCoin e) {
        if (e.startingToss()) { event("starting_player", "seat", who(e.flipper())); }
        else { event("coin", "seat", who(e.flipper()), "result", e.heads() ? "heads" : "tails"); }
    }

    @Subscribe public void on(GameEventRollDice e) { event("dice", "sides", e.sides(), "results", new ArrayList<>(e.results())); }

    @Subscribe public void on(GameEventShuffle e) { event("shuffle", "seat", who(e.player())); }

    @Subscribe public void on(GameEventScry e) { event("scry", "seat", who(e.player()), "top", e.toTop(), "bottom", e.toBottom()); }

    @Subscribe public void on(GameEventSurveil e) { event("surveil", "seat", who(e.player()), "top", e.toLibrary(), "graveyard", e.toGraveyard()); }

    @Subscribe public void on(GameEventCardModeChosen e) { event("choice", "seat", who(e.player()), "card_name", e.cardName(), "chosen", e.mode(), "random", e.random() ? true : null); }

    @Subscribe public void on(GameEventRandomLog e) { event("note", "text", e.message()); }

    @Subscribe public void on(GameEventPlayerControl e) {
        if (e.newLobbyPlayerName() != null && !e.newLobbyPlayerName().equals(e.player().getName())) { event("control", "seat", who(e.player()), "by", e.newLobbyPlayerName()); }
    }

    @Subscribe public void on(GameEventSnapshotRestored e) { restoring = e.start(); }

    private static String count(int n) { return n == 1 ? "1 creature" : n + " creatures"; }

    private int index(PlayerView p) {
        for (int i = 0; i < seats.size(); i++) { if (p != null && seats.get(i).getId() == p.getId()) { return i; } }
        return -1;
    }

    private synchronized void guard(Runnable step) {
        if (closed || restoring) { return; }
        try {
            step.run();
        } catch (RuntimeException e) {
            closed = true;
            problem = e.toString();
        }
    }

    // ---- frames

    /** Names the step that the next change belongs to. The first name wins: a trigger does not rename a resolution. */
    private void expect(String kind, int seat, String text, List<String> focus) {
        if (this.kind != null) { flush(null, false); }
        this.kind = kind; this.seat = seat; this.text = text; this.focus = focus;
        searches = false;
        this.phase = game.getPhaseHandler().getPhase();
    }

    private void now(String kind, int seat, String text, List<String> focus) {
        this.kind = null;
        phase = game.getPhaseHandler().getPhase();
        frame(kind, seat, text, focus, null, false);
        why = null;
    }

    private void flush(SpellAbilityStackInstance ignore, boolean quietly) {
        boolean named = kind != null;
        if (!named) { phase = game.getPhaseHandler().getPhase(); }
        frame(named ? kind : "move", named ? seat : -1, named ? text : "", named ? focus : List.of(), ignore, quietly && !named);
        kind = null;
    }

    private void frame(String kind, int seat, String text, List<String> focus, SpellAbilityStackInstance ignore, boolean quietly) {
        if (frames.isEmpty() && !kind.equals("start") && !kind.equals("other") && !kind.equals("turn")) { return; } // still dealing
        Map<String, Map<String, Object>> cards = new LinkedHashMap<>();
        Map<String, List<Map<String, Object>>> table = table(ignore, cards);
        Map<String, Map<String, Object>> people = people();
        Map<String, Object> changed = new LinkedHashMap<>();
        boolean loud = false;
        for (Map.Entry<String, List<Map<String, Object>>> z : table.entrySet()) {
            List<Map<String, Object>> before = zones.get(z.getKey());
            if (z.getValue().equals(before)) { continue; }
            changed.put(z.getKey(), z.getValue());
            loud = loud || before == null || !loud(z.getValue()).equals(loud(before));
        }
        Map<String, Object> stats = new LinkedHashMap<>();
        for (Map.Entry<String, Map<String, Object>> p : people.entrySet()) {
            Map<String, Object> before = players.getOrDefault(p.getKey(), Map.of()), diff = new LinkedHashMap<>(p.getValue());
            diff.entrySet().removeIf(f -> f.getValue().equals(before.get(f.getKey())));
            if (!diff.isEmpty()) { stats.put(p.getKey(), diff); }
        }
        if (stats.isEmpty() && (changed.isEmpty() || quietly && !loud)) {
            if (!kind.equals("turn") && !kind.equals("end") && !kind.equals("pass")) { return; }
        }
        Map<String, Object> f = new LinkedHashMap<>();
        f.put("turn", game.getPhaseHandler().getTurn());
        if (phase != null) { f.put("phase", phase.name()); }
        if (game.getPhaseHandler().getPlayerTurn() != null) { f.put("active", seats.indexOf(game.getPhaseHandler().getPlayerTurn())); }
        if (seat >= 0) { f.put("seat", seat); }
        f.put("kind", kind);
        f.put("text", words(kind, text, focus, table, cards));
        if (!focus.isEmpty()) { f.put("focus", focus); }
        if (why != null && Guide.of(game) == null) { f.put("why", why); }
        Map<String, Object> fresh = new LinkedHashMap<>();
        for (Map.Entry<String, Map<String, Object>> c : cards.entrySet()) {
            String now = c.getValue().toString();
            if (!now.equals(names.put(c.getKey(), now))) { fresh.put(c.getKey(), c.getValue()); }
        }
        if (!fresh.isEmpty()) { f.put("cards", fresh); }
        if (!changed.isEmpty()) { f.put("zones", changed); }
        if (!stats.isEmpty()) { f.put("players", stats); }
        String time = game.isDay() ? "day" : game.isNight() ? "night" : null;
        if (!Objects.equals(time, dayNight)) { f.put("day_night", time); dayNight = time; }
        if (!events.isEmpty()) { f.put("events", events); events = new ArrayList<>(); }
        frames.add(GSON.toJson(f));
        zones = table;
        players = people;
    }

    /** A resolution also says which cards it moved, so that a tutor shows what it found, or that it found nothing. */
    private String words(String kind, String text, List<String> focus, Map<String, List<Map<String, Object>>> table, Map<String, Map<String, Object>> cards) {
        if (text.isEmpty()) { return moves(table, cards, focus); }
        if (!kind.equals("resolve")) { return text; }
        String moved = moves(table, cards, focus);
        boolean nothing = searches;
        for (int i = 0; i < seats.size() && nothing; i++) {
            nothing = zones.getOrDefault(i + "/library", List.of()).size() == table.get(i + "/library").size();
        }
        return text + (nothing ? ", no card taken from the library" : "") + (moved.isEmpty() ? "" : ": " + moved);
    }

    /** Words for a change that no single event explains, such as creatures dying together. */
    private String moves(Map<String, List<Map<String, Object>>> table, Map<String, Map<String, Object>> cards, List<String> except) {
        List<String> said = new ArrayList<>();
        for (ZoneType z : List.of(ZoneType.Graveyard, ZoneType.Exile, ZoneType.Hand, ZoneType.Battlefield, ZoneType.Command)) {
            List<String> came = new ArrayList<>();
            for (int i = 0; i < seats.size(); i++) {
                String key = i + "/" + z.name().toLowerCase();
                Set<Object> before = new HashSet<>();
                for (Map<String, Object> c : zones.getOrDefault(key, List.of())) { before.add(c.get("id")); }
                for (Map<String, Object> c : table.get(key)) {
                    if (!before.contains(c.get("id")) && !except.contains(c.get("id"))) { came.add(String.valueOf(cards.get(c.get("id")).get("name"))); }
                }
            }
            if (came.isEmpty()) { continue; }
            String who = came.size() <= 3 ? String.join(", ", came) : came.size() + " cards";
            said.add(who + switch (z) {
                case Graveyard -> " to the graveyard";
                case Exile -> " to exile";
                case Hand -> " to hand";
                case Battlefield -> " onto the battlefield";
                default -> " to the command zone";
            });
        }
        return String.join("; ", said);
    }

    private static List<Map<String, Object>> loud(List<Map<String, Object>> cards) {
        List<Map<String, Object>> out = new ArrayList<>(cards.size());
        for (Map<String, Object> c : cards) {
            Map<String, Object> d = new LinkedHashMap<>(c);
            d.keySet().removeAll(QUIET);
            out.add(d);
        }
        return out;
    }

    // ---- reading the table

    private Map<String, List<Map<String, Object>>> table(SpellAbilityStackInstance ignore, Map<String, Map<String, Object>> cards) {
        Map<String, List<Map<String, Object>>> out = new LinkedHashMap<>();
        Combat combat = game.getCombat();
        for (int i = 0; i < seats.size(); i++) {
            Player p = seats.get(i);
            for (ZoneType z : ZONES) {
                List<Map<String, Object>> list = new ArrayList<>();
                if (!p.hasLost()) {
                    for (Card c : p.getCardsIn(z)) {
                        // The command zone also holds rules markers that no player would see as a card.
                        if (z == ZoneType.Command && c.isImmutable() && !c.isEmblem() && !c.getType().isDungeon()) { continue; }
                        list.add(entry(c, z, combat));
                        cards.put(String.valueOf(c.getId()), describe(c));
                    }
                }
                out.put(i + "/" + z.name().toLowerCase(), list);
            }
        }
        List<Map<String, Object>> stack = new ArrayList<>();
        for (Iterator<SpellAbilityStackInstance> it = game.getStack().reverseIterator(); it.hasNext(); ) {
            SpellAbilityStackInstance s = it.next();
            if (s == ignore) { continue; }
            Card c = s.getSourceCard();
            Map<String, Object> e = new LinkedHashMap<>();
            e.put("id", stackId(s));
            if (!s.isSpell()) { e.put("source", String.valueOf(c.getId())); }
            e.put("text", String.valueOf(s.getStackDescription()));
            List<String> targets = new ArrayList<>();
            for (SpellAbilityStackInstance part = s; part != null; part = part.getSubInstance()) {
                if (part.getTargetChoices() == null) { continue; }
                for (GameObject t : part.getTargetChoices()) {
                    targets.add(t instanceof Card x ? String.valueOf(x.getId()) : t instanceof Player x ? x.getName() : String.valueOf(t));
                }
            }
            if (!targets.isEmpty()) { e.put("targets", targets); }
            stack.add(e);
            cards.put(String.valueOf(c.getId()), describe(c));
        }
        out.put("stack", stack);
        return out;
    }

    private static String stackId(SpellAbilityStackInstance s) { return s.isSpell() ? String.valueOf(s.getSourceCard().getId()) : "a" + s.getId(); }

    private static Map<String, Object> describe(Card c) {
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("name", c.isFaceDown() ? c.getState(CardStateName.Original).getName() : c.getName());
        o.put("type", c.isFaceDown() ? c.getState(CardStateName.Original).getType().toString() : c.getType().toString());
        if (c.isToken()) { o.put("token", true); }
        if (c.getCopiedPermanent() != null) { o.put("copy", true); }
        return o;
    }

    private Map<String, Object> entry(Card c, ZoneType zone, Combat combat) {
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("id", String.valueOf(c.getId()));
        if (c.isFaceDown()) { o.put("face_down", true); }
        if (!c.getCounters().isEmpty()) {
            Map<String, Object> n = new TreeMap<>();
            for (Multiset.Entry<CounterType> k : c.getCounters().entrySet()) { n.put(k.getElement().getName(), k.getCount()); }
            o.put("counters", n);
        }
        if (c.getType().isDungeon() && c.getCurrentRoom() != null) { o.put("room", c.getCurrentRoom()); }
        if (zone != ZoneType.Battlefield) { return o; }
        if (c.getOwner() != c.getController()) { o.put("owner", seats.indexOf(c.getOwner())); }
        Map<String, Object> chosen = TableState.chosen(c);
        if (!chosen.isEmpty()) { o.put("chosen", chosen); }
        if (c.isTapped()) { o.put("tapped", true); }
        if (c.isCreature()) {
            o.put("pt", c.getNetPower() + "/" + c.getNetToughness());
            if (c.isSick()) { o.put("sick", true); }
            if (c.getDamage() > 0) { o.put("damage", c.getDamage()); }
        }
        if (c.getAttachedTo() != null) { o.put("attached_to", String.valueOf(c.getAttachedTo().getId())); }
        if (combat != null && combat.isAttacking(c)) {
            Player d = combat.getDefenderPlayerByAttacker(c);
            if (d != null) { o.put("attacking", seats.indexOf(d)); }
        } else if (combat != null) {
            CardCollection blocked = combat.getAttackersBlockedBy(c);
            if (!blocked.isEmpty()) { o.put("blocking", String.valueOf(blocked.get(0).getId())); }
        }
        return o;
    }

    private Map<String, Map<String, Object>> people() {
        Map<String, Map<String, Object>> out = new LinkedHashMap<>();
        for (int i = 0; i < seats.size(); i++) {
            Player p = seats.get(i);
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("life", p.getLife());
            o.put("poison", p.getPoisonCounters());
            Map<String, Integer> dmg = new TreeMap<>();
            for (Map.Entry<Card, Integer> e : p.getCommanderDamage()) { dmg.merge(e.getKey().getName(), e.getValue(), Integer::sum); }
            o.put("commander_damage", dmg);
            o.put("lost", p.hasLost());
            // Kept in every frame's comparison, so that losing one of them shows as an empty value.
            Map<String, Object> standing = TableState.standing(p);
            o.put("counters", standing.getOrDefault("counters", Map.of()));
            for (String s : List.of("monarch", "initiative", "city_blessing")) { o.put(s, standing.containsKey(s)); }
            o.put("speed", p.getSpeed());
            o.put("ring_tempted", p.getNumRingTemptedYou());
            Map<String, Integer> casts = new TreeMap<>();
            for (Card c : p.getCommanders()) { if (p.getCommanderCast(c) > 0) { casts.put(c.getName(), p.getCommanderCast(c)); } }
            o.put("commander_casts", casts);
            List<String> phased = new ArrayList<>();
            for (Card c : TableState.phasedOut(p)) { phased.add(String.valueOf(c.getId())); }
            o.put("phased_out", phased);
            out.put(String.valueOf(i), o);
        }
        return out;
    }

    // ---- the file

    /** Writes the replay, or nothing when it is unusable. The game may still be running if it timed out. */
    void write(Path dest, String winner, int turns) throws IOException {
        List<String> all;
        synchronized (this) {
            guard(() -> {
                flush(null, false);
                now("end", -1, winner.isEmpty() ? "The game ends without a winner" : winner + " wins", List.of());
            });
            closed = true;
            close();
            all = new ArrayList<>(frames);
        }
        if (problem != null || all.isEmpty()) { return; }
        Map<String, Object> h = new LinkedHashMap<>();
        h.put("type", "replay");
        h.put("v", 1);
        List<String> who = new ArrayList<>();
        for (Player p : seats) { who.add(p.getName()); }
        h.put("seats", who);
        h.put("winner", who.contains(winner) ? who.indexOf(winner) : null);
        h.put("turns", turns);
        h.put("unknown", List.of());
        Path tmp = dest.resolveSibling(dest.getFileName() + ".tmp");
        try (Writer w = new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(tmp)), StandardCharsets.UTF_8)) {
            w.append(new GsonBuilder().serializeNulls().create().toJson(h)).append('\n');
            for (String f : all) { w.append(f).append('\n'); }
        }
        Files.move(tmp, dest, StandardCopyOption.ATOMIC_MOVE);
    }
}
