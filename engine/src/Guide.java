import com.google.gson.*;
import forge.ai.*;
import forge.game.*;
import forge.game.ability.AbilityKey;
import forge.game.ability.ApiType;
import forge.game.card.*;
import forge.game.combat.*;
import forge.game.event.GameEventPlayerLivesChanged;
import forge.game.phase.PhaseType;
import forge.game.player.Player;
import forge.game.replacement.ReplacementHandler;
import forge.game.spellability.*;
import forge.game.zone.*;
import forge.item.PaperCard;
import forge.model.FModel;
import forge.util.MyRandom;
import java.text.Normalizer;
import java.util.*;

/**
 * Leads a game along a written list of plays, such as one read from a video; see docs/rebuild.md.
 * Forge applies the rules, so triggers, the stack, combat and life happen by themselves. What the list doesn't say (hands,
 * lands nobody mentioned, unnamed targets) is guessed, and counted as such. Where the table then differs from the list, the
 * list wins: the table is corrected and the difference is reported.
 */
final class Guide {
    private static final Map<Game, Guide> OPEN = new java.util.concurrent.ConcurrentHashMap<>();

    static Guide of(Game g) { return OPEN.get(g); }

    /** The guide knows its game, so without this neither would ever leave the memory. */
    void close() { OPEN.remove(game); }

    /** One play of the list. */
    private static final class Step {
        int index, seat;
        String action, text;
        final List<String> cards = new ArrayList<>(), names = new ArrayList<>();
        final List<Move> moves = new ArrayList<>();
        final List<Integer> to = new ArrayList<>();                 // the players it is aimed at, or tells about
        final Map<Integer, Integer> life = new LinkedHashMap<>();
        boolean done, ready;
        String state = "played";
        final List<String> notes = new ArrayList<>();
        final Set<String> absent = new HashSet<>();
        Integer frame;

        String card() { return cards.isEmpty() ? "" : cards.get(0); }
    }

    private record Move(int seat, String card, int count, String from, String to, boolean token, int controller) { }

    private record Turn(int number, int seat, List<Step> steps) { }

    /** Lands that nobody mentioned but that had to be there, found while playing: seat -> which of its own turns. */
    final Map<Integer, TreeSet<Integer>> extraLands;
    /** The plays that needed them. */
    final Set<Integer> neededBy;
    /** This attempt found such lands: once it ends, play the game again from the start with them. */
    boolean again;
    private final Map<Integer, Integer> found = new HashMap<>();    // how many, by seat
    private final boolean mayStartAgain;

    private final List<Turn> turns = new ArrayList<>();
    private final List<Step> all = new ArrayList<>();
    private final Map<Integer, Integer> out = new HashMap<>();      // seat -> index of the turn in which it leaves
    private final int winner;
    private Game game;
    private List<Player> seats;
    private final Map<Player, Card> shields = new HashMap<>();
    private final Map<Integer, Set<Integer>> landTurns = new HashMap<>();
    private final int[] ownTurns;
    private int at = -1, engineTurn = 0;
    private boolean closed, over;
    private Turn active;                                            // null in a turn that the list doesn't have
    private Step acting;                                            // the last play made
    private final List<Step> unchecked = new ArrayList<>();
    private final Map<Move, Step> late = new LinkedHashMap<>();      // discards that may be the ones at the end of the turn
    private int arranged;                                            // the turn whose first cards are in place
    /** Whether the last question was answered by the list, not by a guess. */
    boolean told;

    private Card fetch;                                             // a land just played that the list also sacrifices
    private int inserted, placed, unnamedLands, freeMana, guessedTargets, lifeFixes, moveFixes;
    private final List<String> remarks = new ArrayList<>();

    Guide(JsonObject script, Map<Integer, TreeSet<Integer>> extraLands, Set<Integer> neededBy, boolean mayStartAgain) {
        this.neededBy = neededBy;
        this.mayStartAgain = mayStartAgain;
        this.extraLands = extraLands;
        for (JsonElement t : script.getAsJsonArray("turns")) {
            JsonObject o = t.getAsJsonObject();
            Turn turn = new Turn(o.get("number").getAsInt(), o.get("seat").getAsInt(), new ArrayList<>());
            for (JsonElement p : o.getAsJsonArray("plays")) { turn.steps.add(step(p.getAsJsonObject())); }
            all.addAll(turn.steps);
            turns.add(turn);
        }
        for (JsonElement e : script.getAsJsonArray("out")) {
            out.put(e.getAsJsonObject().get("seat").getAsInt(), e.getAsJsonObject().get("turn").getAsInt());
        }
        winner = script.get("winner").getAsInt();
        ownTurns = new int[script.getAsJsonArray("seats").size()];
    }

    private static Step step(JsonObject o) {
        Step s = new Step();
        s.index = o.get("index").getAsInt();
        s.seat = o.get("seat").getAsInt();
        s.action = o.get("action").getAsString();
        s.text = o.get("text").getAsString();
        o.getAsJsonArray("cards").forEach(c -> s.cards.add(c.getAsString()));
        o.getAsJsonArray("names").forEach(c -> s.names.add(c.getAsString()));
        o.getAsJsonArray("to").forEach(c -> s.to.add(c.getAsInt()));
        for (JsonElement e : o.getAsJsonArray("life")) { s.life.put(e.getAsJsonObject().get("seat").getAsInt(), e.getAsJsonObject().get("life").getAsInt()); }
        for (JsonElement e : o.getAsJsonArray("changes")) {
            JsonObject c = e.getAsJsonObject();
            s.moves.add(new Move(c.get("seat").getAsInt(), c.get("card").getAsString(), c.get("count").getAsInt(), c.get("from").getAsString(),
                    c.get("to").getAsString(), c.get("token").getAsBoolean(), c.get("controller").getAsInt()));
        }
        return s;
    }

    void lead(Game g) {
        game = g;
        seats = new ArrayList<>(g.getRegisteredPlayers());
        OPEN.put(g, this);
        for (Player p : seats) { ((GuidedController) p.getController()).follow(); }
    }

    Player first() { return seats.get(0); }

    // ---- names

    private static String fold(String s) {
        return Normalizer.normalize(s, Normalizer.Form.NFKD).replaceAll("\\p{M}", "").replace('’', '\'').toLowerCase().strip();
    }

    private static boolean same(String a, String b) {
        String x = fold(a), y = fold(b);
        if (x.equals(y)) { return true; }
        if (x.isEmpty() || y.isEmpty()) { return false; }
        for (String p : x.split(" // ")) { for (String q : y.split(" // ")) { if (p.equals(q)) { return true; } } }
        return false;
    }

    private static boolean is(Card c, String name) {
        if (same(c.getName(), name) || c.isToken() && same(c.getName().replaceFirst(" Token$", ""), name.replaceFirst(" Token$", ""))) { return true; }
        return c.getPaperCard() != null && !c.isToken() && same(c.getPaperCard().getName(), name);
    }

    private int seat(Player p) { return seats.indexOf(p); }

    private static Card named(Iterable<Card> cards, String name) {
        for (Card c : cards) { if (is(c, name)) { return c; } }
        return null;
    }

    // ---- where we are

    private PhaseType phase() { return game.getPhaseHandler().getPhase(); }

    private boolean before(PhaseType p) { return phase() == null || phase().isBefore(p); }

    /** Follows Forge into a new turn, and finds the turn of the list that goes with it. */
    private void sync() {
        int now = game.getPhaseHandler().getTurn();
        if (now == engineTurn || now == 0) { return; }
        if (engineTurn > 0) { closeTurn(); }
        late.forEach((m, s) -> compare(s, m));
        late.clear();
        engineTurn = now;
        closed = false;
        acting = null;
        Player whose = game.getPhaseHandler().getPlayerTurn();
        ownTurns[seat(whose)]++;
        if (active != null || at < 0) { at++; }
        while (at < turns.size() && turns.get(at).seat >= 0 && seats.get(turns.get(at).seat).hasLost()) {
            for (Step s : turns.get(at).steps) { drop(s, "The player had already lost in the rebuilt game."); }
            at++;
        }
        active = at < turns.size() && (turns.get(at).seat < 0 || turns.get(at).seat == seat(whose)) ? turns.get(at) : null;
        if (active == null && at < turns.size()) { inserted++; }
        if (active != null && active.steps.stream().anyMatch(s -> s.action.equals("land") && s.seat == seat(whose))) { landTurn(seat(whose)).add(ownTurns[seat(whose)]); }
        shield();
    }

    private Set<Integer> landTurn(int seat) { return landTurns.computeIfAbsent(seat, k -> new HashSet<>()); }

    private Step next() {
        if (active == null) { return null; }
        for (Step s : active.steps) { if (!s.done) { return s; } }
        return null;
    }

    private void finish(Step s, String state) {
        s.done = true;
        s.state = state;
        s.frame = ReplayWriter.lastFrame(game);
        unchecked.add(s);
    }

    private void drop(Step s, String why) {
        if (s.done) { return; }
        s.done = true;
        s.state = "failed";
        s.frame = ReplayWriter.lastFrame(game);
        s.notes.add(why);
    }

    /** At the end of a turn: what is left over, who leaves the game, and whether the list ends here. */
    private void closeTurn() {
        if (closed) { return; }
        closed = true;
        check(true);
        if (active == null) { return; }
        for (Step s : active.steps) { drop(s, "There was no moment in this turn at which the rules allow it."); }
        shieldsOff();
        for (Map.Entry<Integer, Integer> e : out.entrySet()) {
            Player p = seats.get(e.getKey());
            if (e.getValue() <= at && !p.hasLost()) {
                remarks.add(p.getName() + " is out in turn " + active.number + " of the list, but still had " + p.getLife() + " life in the rebuilt game.");
                p.concede();
            }
        }
        if (at >= turns.size() - 1) { end(); }
    }

    private void end() {
        if (over) { return; }
        over = true;
        for (Player p : seats) { Card c = shields.remove(p); if (c != null) { p.getZone(ZoneType.Command).remove(c); } }
        List<Player> left = seats.stream().filter(p -> !p.hasLost()).toList();
        if (winner >= 0 && !seats.get(winner).hasLost()) {
            if (left.size() > 1) { remarks.add("The list ends with " + left.size() + " players alive in the rebuilt game. The others left it so that " + seats.get(winner).getName() + " wins."); }
            for (Player p : left) { if (seat(p) != winner) { p.concede(); } }
        } else if (left.size() > 1) {
            game.setGameOver(GameEndReason.Draw);
        }
    }

    // ---- players the list still needs can't lose

    private boolean needed(int seat) {
        if (over) { return false; }
        if (seat == winner) { return true; }
        if (out.containsKey(seat) && out.get(seat) > at) { return true; }
        for (int i = Math.max(0, at); i < turns.size(); i++) {
            for (Step s : turns.get(i).steps) { if (!s.done && s.seat == seat) { return true; } }
        }
        return false;
    }

    private void shield() {
        for (Player p : seats) {
            if (p.hasLost() || shields.containsKey(p) || !needed(seat(p))) { continue; }
            List<Card> any = new ArrayList<>(p.getCommanders());
            if (any.isEmpty()) { any.addAll(p.getCardsIn(ZoneType.Library)); }
            if (any.isEmpty()) { continue; }
            Card e = forge.game.ability.SpellAbilityEffect.createEffect(null, any.get(0), p, "The list goes on", null, game.getNextTimestamp());
            e.addReplacementEffect(ReplacementHandler.parseReplacement(
                    "Event$ GameLoss | ActiveZones$ Command | ValidPlayer$ You | Layer$ CantHappen | Description$ You can't lose the game.", e, true));
            p.getZone(ZoneType.Command).add(e);
            shields.put(p, e);
        }
        shieldsOff();
    }

    private void shieldsOff() {
        for (Player p : new ArrayList<>(shields.keySet())) {
            if (!needed(seat(p))) { p.getZone(ZoneType.Command).remove(shields.remove(p)); }
        }
    }

    // ---- the plays

    /** What this player does now, with everything about it settled, or null to pass. */
    SpellAbility next(Player p) {
        if (over) { return null; }
        sync();
        if (!game.getStack().isEmpty() && active == null) { return null; }
        if (game.getStack().isEmpty()) {
            SpellAbility search = crack(p);
            if (search != null) { return search; }
            check(false);
            if (phase() == PhaseType.END_OF_TURN) { closeTurn(); return null; }
        }
        if (before(PhaseType.MAIN1)) { return null; }
        if (arranged != engineTurn && active != null) { // triggers at the start of the main phase may already use the library
            arranged = engineTurn;
            if (next() != null) { arrange(next()); }
        }
        boolean mine = game.getPhaseHandler().getPlayerTurn() == p, main = phase() == PhaseType.MAIN1 || phase() == PhaseType.MAIN2;
        if (mine && main && game.getStack().isEmpty()) {
            SpellAbility land = guessedLand(p);
            if (land != null) { return land; }
        }
        for (Step s; (s = next()) != null; ) {
            if (s.action.equals("attack") || s.action.equals("block")) {
                if (phase() == PhaseType.MAIN1 || !main && before(PhaseType.COMBAT_END)) {
                    // without any creature that can fight Forge skips the question
                    if (game.getStack().isEmpty() && s.seat == seat(p) && !s.ready) { s.ready = true; ready(s, p); }
                    return null;
                }
                drop(s, "Forge had no " + (s.action.equals("attack") ? "attack" : "block") + " to declare here.");
                continue;
            }
            if (s.seat < 0 || seats.get(s.seat).hasLost()) { drop(s, "The player was not in the rebuilt game any more."); continue; }
            boolean empty = game.getStack().isEmpty();
            if (s.action.equals("other") || s.card().isEmpty() && !s.action.equals("land")) {
                if (!empty) { return null; }
                finish(s, "told");
                continue;
            }
            if (!empty && !answers(s)) { return null; }
            if (s.seat != seat(p)) { return null; }
            SpellAbility sa;
            try {
                sa = s.action.equals("land") ? land(s, p) : s.action.equals("cast") ? spell(s, p) : ability(s, p);
            } catch (RuntimeException e) {
                drop(s, "Forge could not do it: " + e);
                continue;
            }
            if (sa != null && mine && !main && empty && !forCombat(sa) && before(PhaseType.COMBAT_END)) { return null; } // it comes after the fight
            if (sa != null) {
                acting = s;
                finish(s, s.state);
                return sa;
            }
            if (s.done) { continue; }
            if (!empty || !main) {
                if (phase() == PhaseType.END_OF_TURN) { drop(s, "The rules don't allow it in this turn."); continue; }
                return null; // its moment may still come
            }
            if (s.action.equals("cast") && (sa = anyway(s, p)) != null) {
                acting = s;
                finish(s, "adjusted");
                return sa;
            }
            drop(s, "The rules don't allow it at this moment.");
        }
        return null;
    }

    private static final Set<ApiType> FIGHTING = EnumSet.of(ApiType.Pump, ApiType.PumpAll, ApiType.Regenerate, ApiType.PreventDamage, ApiType.Fog, ApiType.Protection,
            ApiType.Animate, ApiType.AddPhase, ApiType.RemoveFromCombat, ApiType.PutCounter);

    /** Whether the attacking player would do this before the damage. */
    private static boolean forCombat(SpellAbility sa) {
        for (SpellAbility part = sa; part != null; part = part.getSubAbility()) {
            if (part.usesTargeting() || part.getApi() != null && FIGHTING.contains(part.getApi())) { return true; }
        }
        return false;
    }

    /** Whether a play belongs on top of what is on the stack, instead of after it. */
    private boolean answers(Step s) {
        SpellAbilityStackInstance top = game.getStack().peek();
        if (top == null || top.getActivatingPlayer() == seats.get(s.seat) && !s.text.toLowerCase().contains("in response")) { return false; }
        if (s.text.toLowerCase().matches(".*\\b(?:in response|counters?|countering|responds?)\\b.*")) { return true; }
        Card c = seats.get(s.seat).getCardsIn(List.of(ZoneType.Hand, ZoneType.Library, ZoneType.Command)).stream().filter(x -> is(x, s.card())).findFirst().orElse(null);
        if (c == null || !s.action.equals("cast")) { return false; }
        for (SpellAbility sa : c.getSpellAbilities()) {
            for (SpellAbility part = sa; part != null; part = part.getSubAbility()) { if (part.getApi() == ApiType.Counter) { return true; } }
        }
        return false;
    }

    private String origin(Step s, String card) {
        for (Move m : s.moves) { if (same(m.card, card) && !m.from.equals("battlefield") && !m.from.equals("none")) { return m.from; } }
        return "hand";
    }

    private SpellAbility land(Step s, Player p) {
        if (s.card().isEmpty()) {
            if (game.getPhaseHandler().getPlayerTurn() != p) { finish(s, "told"); return null; }
            if (!phase().isMain() || !game.getStack().isEmpty()) { return null; }
            Card guess = likelyLand(p, searches(s) || s.text.toLowerCase().contains("fetch"));
            if (guess == null) { finish(s, "told"); return null; }
            s.cards.clear();
            s.cards.add(guess.getName());
            s.notes.add("The video doesn't name this land, so " + guess.getName() + " is a guess.");
            unnamedLands++;
        }
        Card c = bring(s, p, s.card(), origin(s, s.card()));
        if (c == null) { return null; }
        if (searches(s)) { fetch = c; }
        for (SpellAbility sa : c.getAllPossibleAbilities(p, false)) {
            sa.setActivatingPlayer(p);
            if (sa.isLandAbility() && sa.canPlay()) { return sa; }
        }
        if (game.getPhaseHandler().getPlayerTurn() != p || !phase().isMain() || !game.getStack().isEmpty()) { return null; }
        // One land too many, or a land from somewhere the rules don't see: it did happen, so it goes onto the table.
        put(c, ZoneType.Battlefield, p);
        s.notes.add("Forge allows no land play here, so the land was put onto the battlefield.");
        acting = s;
        finish(s, "adjusted");
        return null;
    }

    /** Whether the list says that the player also sacrificed this land to look for another. */
    private static boolean searches(Step s) {
        boolean gone = false, found = false;
        for (Move m : s.moves) {
            gone |= m.seat == s.seat && m.to.equals("graveyard") && (m.card.isEmpty() || same(m.card, s.card()));
            found |= m.seat == s.seat && m.from.equals("library") && m.to.equals("battlefield");
        }
        return gone && found;
    }

    private static boolean searches(SpellAbility sa) {
        return !sa.isManaAbility() && sa.getApi() == ApiType.ChangeZone && "Library".equals(sa.getParam("Origin")) && "Battlefield".equals(sa.getParam("Destination"));
    }

    /** The search of the land just played, before the table is compared with the list. */
    private SpellAbility crack(Player p) {
        Card c = fetch;
        if (c == null || c.getOwner() != p) { return null; }
        fetch = null;
        Card now = game.getCardState(c);
        if (acting == null || !now.isInPlay()) { return null; }
        arrange(acting);
        for (SpellAbility sa : now.getSpellAbilities()) {
            sa.setActivatingPlayer(p);
            if (searches(sa) && sa.canPlay() && ComputerUtilCost.canPayCost(sa, p, false)) { return sa; }
        }
        return null;
    }

    private SpellAbility spell(Step s, Player p) {
        String from = origin(s, s.card());
        Card c = bring(s, p, s.card(), from);
        if (c == null) { return null; }
        arrange(s);
        List<SpellAbility> can = new ArrayList<>();
        for (SpellAbility sa : ComputerUtilAbility.getOriginalAndAltCostAbilities(ComputerUtilAbility.getSpellAbilities(new CardCollection(c), p), p)) {
            if (sa.isSpell() && playable(sa, p)) { can.add(sa); }
        }
        if (can.isEmpty()) { return null; }
        String text = s.text.toLowerCase();
        can.sort(Comparator.comparingInt(sa -> special(sa, text, c)));
        return choose(s, p, can);
    }

    /** A spell that the rules forbid now, such as a creature in another player's turn. Something nobody mentioned must have allowed it. */
    private SpellAbility anyway(Step s, Player p) {
        Card c = bring(s, p, s.card(), origin(s, s.card()));
        if (c == null || c.isLand() && c.getFirstSpellAbility() == null) { return null; }
        for (SpellAbility sa : c.getSpellAbilities()) {
            if (!sa.isSpell()) { continue; }
            SpellAbility free = sa.copyWithNoManaCost();
            free.setActivatingPlayer(p);
            if (free.getApi() != ApiType.Charm && !aim(free, s, p) || !ComputerUtilCost.canPayCost(free, p, false)) { continue; }
            s.notes.add("The rules don't allow it at this moment, so something that is not in the list must have.");
            return free;
        }
        return null;
    }

    /** Low for the way of casting that the words suggest: the ordinary one, unless they name another. */
    private static int special(SpellAbility sa, String text, Card c) {
        String how = sa.getAlternativeCost() == null ? "" : sa.getAlternativeCost().name().toLowerCase();
        boolean said = !how.isEmpty() && text.contains(how.length() > 5 ? how.substring(0, 5) : how);
        if (said) { return 0; }
        String face = sa.getCardState() == null ? c.getName() : sa.getCardState().getName();
        return (how.isEmpty() ? 1 : 3) + (same(face, c.getName()) || text.contains(face.toLowerCase()) ? 0 : 1);
    }

    private static boolean playable(SpellAbility sa, Player p) {
        sa.setActivatingPlayer(p);
        Card host = sa.getHostCard();
        try {
            if (sa instanceof Spell sp) {
                Card face = sp.canPlayFromHost();
                if (face == null) { return false; }
                return true;
            }
            return sa.canPlay();
        } finally {
            if (sa.getHostCard() != host) { sa.setHostCard(host); }
        }
    }

    /** The first of these ways that has targets and can be paid. If none can be paid, mana that nobody mentioned must have been there. */
    private SpellAbility choose(Step s, Player p, List<SpellAbility> ways) {
        SpellAbility short_ = null;
        for (SpellAbility sa : ways) {
            announceX(sa, s, p);
            if (sa.getApi() != ApiType.Charm && !aim(sa, s, p)) { continue; }
            if (ComputerUtilCost.canPayCost(sa, p, false)) { return sa; }
            if (short_ == null) { short_ = sa; }
        }
        if (short_ == null) {
            if (!ways.isEmpty()) { s.notes.add("Nothing it could legally be aimed at."); }
            return null;
        }
        if (short_.getPayCosts() != null && short_.getPayCosts().hasManaCost()) { missingLands(s, short_, p); }
        SpellAbility free = short_.copyWithNoManaCost();
        free.setActivatingPlayer(p);
        if (!ComputerUtilCost.canPayCost(free, p, false)) {
            s.notes.add("Its other costs could not be paid.");
            return null;
        }
        freeMana++;
        s.state = "adjusted";
        s.notes.add("The mana for it was not on the table, so it was cast without paying mana.");
        return free;
    }

    private static final java.util.regex.Pattern X = java.util.regex.Pattern.compile("\\bx ?(?:=|is|equals|of|for) ?(\\d+)|\\bfor (\\d+)\\b");

    private void announceX(SpellAbility sa, Step s, Player p) {
        if (sa.getPayCosts() == null || !sa.getPayCosts().hasXInAnyCostPart()) { return; }
        var m = X.matcher(s.text.toLowerCase());
        if (m.find()) { sa.setXManaCostPaid(Integer.parseInt(m.group(1) != null ? m.group(1) : m.group(2))); }
        else { ComputerUtilCost.setMaxXValue(sa, p, false); }
    }

    private SpellAbility ability(Step s, Player p) {
        String name = s.card();
        arrange(s);
        List<Card> sources = new ArrayList<>();
        for (ZoneType z : List.of(ZoneType.Battlefield, ZoneType.Hand, ZoneType.Graveyard, ZoneType.Command, ZoneType.Exile)) {
            for (Card c : p.getCardsIn(z)) { if (is(c, name)) { sources.add(c); } }
        }
        String text = s.text.toLowerCase();
        if (sources.isEmpty() && text.matches(".*\\b(?:cycl|channel|discard|ninjutsu).*")) {
            Card c = bring(s, p, name, "hand");
            if (c != null) { sources.add(c); }
        }
        List<SpellAbility> can = new ArrayList<>();
        boolean any = false;
        for (Card c : sources) {
            for (SpellAbility sa : ComputerUtilAbility.getSpellAbilities(new CardCollection(c), p)) {
                if (sa.isSpell() || sa.isLandAbility() || sa.isManaAbility()) { continue; }
                any = true;
                sa.setActivatingPlayer(p);
                if (sa.canPlay()) { can.add(sa); }
            }
        }
        if (!any) { // a triggered ability, or tapping for mana: Forge does those by itself
            if (sources.isEmpty() && !anywhere(name)) { s.notes.add(name + " was not on the table in the rebuilt game."); s.state = "adjusted"; finish(s, s.state); }
            else { finish(s, "told"); }
            return null;
        }
        if (can.isEmpty()) {
            if (hasTrigger(sources)) { finish(s, "told"); }
            return null;
        }
        can.sort(Comparator.comparingDouble(sa -> -overlap(sa.getDescription(), s.text)));
        double best = overlap(can.get(0).getDescription(), s.text);
        for (Card c : sources) {
            for (var t : c.getTriggers()) {
                if (c.isInPlay() && overlap(t.toString(), s.text) > best) { finish(s, "told"); return null; }
            }
        }
        return choose(s, p, can);
    }

    private static boolean hasTrigger(List<Card> cards) { return cards.stream().anyMatch(c -> c.isInPlay() && !c.getTriggers().isEmpty()); }

    private boolean anywhere(String name) {
        for (Player p : seats) { if (named(p.getCardsIn(List.of(ZoneType.Battlefield, ZoneType.Graveyard, ZoneType.Exile, ZoneType.Command)), name) != null) { return true; } }
        return false;
    }

    private static final Set<String> SMALL = Set.of("the", "a", "an", "of", "to", "and", "with", "on", "in", "for", "from", "it", "its", "that", "this", "you", "your", "uses", "activates");

    /** How much of the ability's words the play's words share. */
    static double overlap(String ability, String text) {
        Set<String> a = words(ability), b = words(text);
        if (a.isEmpty() || b.isEmpty()) { return 0; }
        long both = a.stream().filter(b::contains).count();
        return both / Math.sqrt(a.size());
    }

    private static Set<String> words(String s) {
        Set<String> out = new HashSet<>();
        for (String w : fold(s).split("[^a-z0-9+]+")) {
            if (w.isEmpty() || SMALL.contains(w)) { continue; }
            out.add(w.length() > 4 ? w.replaceFirst("(?:ing|ed|es|s)$", "") : w);
        }
        return out;
    }

    // ---- cards that must be somewhere before they can be used

    private static ZoneType zone(String name) {
        return switch (name) {
            case "hand" -> ZoneType.Hand;
            case "library" -> ZoneType.Library;
            case "battlefield" -> ZoneType.Battlefield;
            case "graveyard" -> ZoneType.Graveyard;
            case "exile" -> ZoneType.Exile;
            case "command" -> ZoneType.Command;
            default -> null;
        };
    }

    /** The cards of this player that the list still plays from hand, so that a guess doesn't use them up. */
    private boolean later(Player p, Card c) {
        for (int i = Math.max(0, at); i < turns.size(); i++) {
            for (Step s : turns.get(i).steps) {
                if (s.done) { continue; }
                if (s.seat == seat(p)) { for (String n : s.cards) { if (is(c, n)) { return true; } } }
                for (Move m : s.moves) { if (m.seat == seat(p) && is(c, m.card)) { return true; } }
            }
        }
        return false;
    }

    /** Changes places without the game noticing: only what nobody could see is arranged like this. */
    private void slip(Card c, Player p, ZoneType to, Integer index) {
        Zone from = game.getZoneOf(c);
        if (from != null) { from.remove(c); }
        Zone z = p.getZone(to);
        z.add(c, index == null ? null : Math.min(index, z.size()));
    }

    private Card spare(Player p) {
        List<Card> hand = new ArrayList<>(p.getCardsIn(ZoneType.Hand));
        Collections.shuffle(hand, MyRandom.getRandom());
        for (Card c : hand) { if (!later(p, c)) { return c; } }
        return null;
    }

    /** Makes sure the player has the card where the list takes it from. Hands are unknown, so a card in hand changes places with one of the library. */
    private Card bring(Step s, Player p, String name, String from) {
        ZoneType z = zone(from);
        if (z != null && z != ZoneType.Library) {
            Card c = named(p.getCardsIn(z), name);
            if (c != null) { return c; }
        }
        if (z != ZoneType.Hand && z != null) { // someone else's card, or one that Forge has somewhere else
            for (Player o : seats) { Card c = named(o.getCardsIn(z), name); if (c != null) { return c; } }
        }
        Card c = named(p.getCardsIn(ZoneType.Command), name);
        if (c != null) { return c; }
        c = named(p.getCardsIn(ZoneType.Library), name);
        if (c == null) {
            for (Card x : p.getCardsIn(List.of(ZoneType.Graveyard, ZoneType.Exile))) {
                if (is(x, name)) { c = x; s.notes.add(name + " was in the " + game.getZoneOf(x).getZoneType().name().toLowerCase() + " of the rebuilt game."); s.state = "adjusted"; break; }
            }
        }
        if (c == null) { c = create(p, name); }
        if (c == null) { drop(s, "Forge has no card called " + name + "."); return null; }
        Card away = spare(p);
        if (away != null) { slip(away, p, ZoneType.Library, MyRandom.getRandom().nextInt(p.getZone(ZoneType.Library).size() + 1)); }
        else if (p.getZone(ZoneType.Hand).isEmpty()) { s.notes.add("The hand was empty in the rebuilt game: a card drawn before may be missing from the list."); }
        slip(c, p, ZoneType.Hand, null);
        placed++;
        return c;
    }

    private Card create(Player p, String name) {
        PaperCard paper = null;
        for (String n : name.contains(" // ") ? List.of(name, name.split(" // ")[0]) : List.of(name)) {
            if (paper == null) { paper = FModel.getMagicDb().getCommonCards().getCard(n); }
        }
        if (paper == null) { return null; }
        Card c = Card.fromPaperCard(paper, p);
        c.setGameTimestamp(game.getNextTimestamp());
        return c;
    }

    /** Puts cards that this play and what follows from it take out of a library or hand where they can be found. */
    private void arrange(Step s) {
        List<Step> soon = window(s);
        List<Card> top = new ArrayList<>();
        for (Step t : soon) {
            for (Move m : t.moves) {
                if (m.card.isEmpty() || m.token || m.seat < 0 || t == s && s.cards.stream().anyMatch(n -> same(n, m.card))) { continue; }
                Player p = seats.get(m.seat);
                if (p.hasLost()) { continue; }
                if (m.from.equals("library")) {
                    Card c = p.getCardsIn(ZoneType.Library).stream().filter(x -> is(x, m.card) && !top.contains(x)).findFirst().orElse(null);
                    if (c == null && (c = named(p.getCardsIn(ZoneType.Hand), m.card)) != null) {
                        List<Card> lib = p.getCardsIn(ZoneType.Library).stream().filter(x -> !later(p, x)).toList();
                        if (!lib.isEmpty()) { slip(lib.get(MyRandom.getRandom().nextInt(lib.size())), p, ZoneType.Hand, null); }
                    }
                    if (c == null) { c = create(p, m.card); }
                    if (c != null) { top.add(c); }
                } else if (m.from.equals("hand") && named(p.getCardsIn(ZoneType.Hand), m.card) == null) {
                    if (named(p.getCardsIn(ZoneType.Library), m.card) != null) { bring(t, p, m.card, "hand"); }
                }
            }
        }
        Collections.reverse(top);
        for (Card c : top) { slip(c, c.getOwner(), ZoneType.Library, 0); }
    }

    /** A play with the ones after it that only tell what came of it. */
    private List<Step> window(Step s) {
        List<Step> out = new ArrayList<>();
        if (s == null) { return out; }
        out.add(s);
        int i = all.indexOf(s);
        for (int k = i + 1; k < all.size() && k <= i + 4; k++) {
            Step t = all.get(k);
            if (t.done && !t.state.equals("told") || active == null || !active.steps.contains(t) || !t.action.equals("ability") && !t.action.equals("other")) { break; }
            out.add(t);
        }
        return out;
    }

    // ---- lands nobody mentioned

    /** Finds turns in which the player could have played another land, for the next attempt. This one goes on, to find what else is missing. */
    private void missingLands(Step s, SpellAbility sa, Player p) {
        int seat = seat(p), missing = sa.getPayCosts().getTotalMana().getCMC() - ComputerUtilMana.getAvailableManaEstimate(p);
        TreeSet<Integer> extra = extraLands.computeIfAbsent(seat, k -> new TreeSet<>());
        List<Integer> free = new ArrayList<>();
        for (int t = 1; t <= ownTurns[seat]; t++) { if (!landTurn(seat).contains(t) && !extra.contains(t)) { free.add(t); } }
        int before = found.getOrDefault(seat, 0), more = Math.min(free.size(), Math.max(1, missing) - before);
        if (free.isEmpty() || !mayStartAgain) { return; }
        neededBy.add(s.index);
        again = true;
        for (int k = 0; k < more; k++) { extra.add(free.get(k)); }
        if (more > 0) { found.put(seat, before + more); }
    }

    private SpellAbility guessedLand(Player p) {
        int seat = seat(p);
        if (!extraLands.getOrDefault(seat, new TreeSet<>()).contains(ownTurns[seat]) || !landTurn(seat).add(ownTurns[seat])) { return null; }
        Card best = likelyLand(p, false);
        if (best == null) { return null; }
        for (SpellAbility sa : best.getAllPossibleAbilities(p, true)) { if (sa.isLandAbility()) { return sa; } }
        return null;
    }

    /** The land of the deck that helps most to pay for what the list casts later, now in the player's hand. Null when none is left. */
    private Card likelyLand(Player p, boolean fetch) {
        int seat = seat(p);
        Set<String> need = new HashSet<>();
        for (Step s : all) {
            if (s.done || s.seat != seat || !s.action.equals("cast")) { continue; }
            PaperCard c = FModel.getMagicDb().getCommonCards().getCard(s.card());
            if (c == null) { continue; }
            for (var color : c.getRules().getManaCost().getColorProfile() == 0 ? List.<forge.card.MagicColor.Color>of() : list(forge.card.ColorSet.fromMask(c.getRules().getManaCost().getColorProfile()))) {
                need.add(color.getShortName());
            }
        }
        Set<String> have = ComputerUtilCost.getAvailableManaColors(p, List.of());
        Card best = null;
        int most = Integer.MIN_VALUE;
        for (Card c : p.getCardsIn(List.of(ZoneType.Hand, ZoneType.Library))) {
            if (!c.isLand()) { continue; }
            boolean used = later(p, c) && !c.isBasicLand();
            if (used && playedLater(seat, c)) { continue; }
            int points = used ? 20 : c.isBasicLand() ? 1 : 0; // a land that the list uses without ever playing it is surely one of them
            if (fetch) { for (SpellAbility sa : c.getSpellAbilities()) { if (searches(sa)) { points += 50; break; } } }
            for (SpellAbility sa : c.getManaAbilities()) {
                String makes = sa.getManaPart() == null ? "" : sa.getManaPart().getOrigProduced();
                for (String color : need) { if (makes.contains(color) || makes.contains("Any")) { points += have.contains(color.toLowerCase()) ? 1 : 3; } }
            }
            if (points > most) { most = points; best = c; }
        }
        if (best == null) { return null; }
        if (!best.isInZone(ZoneType.Hand)) {
            Card away = spare(p);
            if (away != null) { slip(away, p, ZoneType.Library, MyRandom.getRandom().nextInt(p.getZone(ZoneType.Library).size() + 1)); }
            slip(best, p, ZoneType.Hand, null);
        }
        return best;
    }

    private boolean playedLater(int seat, Card c) {
        return all.stream().anyMatch(s -> !s.done && s.seat == seat && s.action.equals("land") && s.cards.stream().anyMatch(n -> is(c, n)));
    }

    private static List<forge.card.MagicColor.Color> list(forge.card.ColorSet set) {
        List<forge.card.MagicColor.Color> out = new ArrayList<>();
        set.forEach(out::add);
        return out;
    }

    // ---- choices along the way

    /** How strongly the list points at this card or player for what is going on now. */
    private int hint(Object o, Card source) {
        List<Step> steps = window(acting != null ? acting : next());
        int most = 0;
        for (Step s : steps) {
            int weight = s == acting ? 3 : 2;
            if (o instanceof Player p) { if (s.to.contains(seat(p))) { most = Math.max(most, weight * 2); } continue; }
            Card c = o instanceof Card x ? x : o instanceof SpellAbility sa ? sa.getHostCard() : null;
            if (c == null || c == source) { continue; }
            for (Move m : s.moves) {
                if (!m.card.isEmpty() && is(c, m.card) && !(s == acting && s.cards.contains(m.card) && !m.from.equals("battlefield"))) {
                    most = Math.max(most, weight * 2 + (seat(c.getOwner()) == m.seat ? 1 : 0));
                }
            }
            for (String n : s.names) { if (is(c, n) && !s.cards.contains(n)) { most = Math.max(most, weight * 2 - 1 + (s.to.contains(seat(c.getController())) ? 1 : 0)); } }
        }
        return most;
    }

    /** The things on offer that the list names, best first. */
    <T> List<T> wanted(Iterable<? extends T> from, SpellAbility sa) {
        sync();
        Card source = sa == null ? null : sa.getHostCard();
        List<T> out = new ArrayList<>();
        Map<T, Integer> points = new IdentityHashMap<>();
        for (T t : from) { int n = hint(t, source); if (n > 0) { points.put(t, n); out.add(t); } }
        out.sort(Comparator.comparingInt(t -> -points.get(t)));
        return out;
    }

    /** Whether the list has something to say about this card doing its thing now. */
    boolean mentions(Card c) {
        sync();
        for (Step s : window(acting != null ? acting : next())) { if (s != acting && s.cards.stream().anyMatch(n -> is(c, n))) { return true; } }
        return false;
    }

    String words() { return acting == null ? "" : String.join(" ", window(acting).stream().map(s -> s.text).toList()); }

    /** Cards that can go from a hand without the list missing them. */
    List<Card> spares(Player p, Iterable<Card> from) {
        List<Card> out = new ArrayList<>();
        for (Card c : from) { if (!later(p, c)) { out.add(c); } }
        return out;
    }

    /** Aims every part at what the list names, and leaves the rest to Forge's AI. False when it can't be aimed. */
    private boolean aim(SpellAbility sa, Step s, Player p) {
        boolean targets = false;
        for (SpellAbility part = sa; part != null; part = part.getSubAbility()) { targets |= part.usesTargeting(); }
        if (!targets) { return true; }
        Step had = acting;
        acting = s;
        try {
            for (SpellAbility part = sa; part != null; part = part.getSubAbility()) { if (part.usesTargeting()) { part.resetTargets(); } }
            if (retarget(sa)) { return true; }
            guessedTargets++;
            guess(sa, p);
            retarget(sa);
            return valid(sa);
        } finally { acting = had; }
    }

    private static boolean valid(SpellAbility sa) {
        for (SpellAbility part = sa; part != null; part = part.getSubAbility()) { if (part.usesTargeting() && !part.isTargetNumberValid()) { return false; } }
        return true;
    }

    private void guess(SpellAbility sa, Player p) {
        AiController ai = ((PlayerControllerAi) p.getController()).getAi();
        try { if (ai.canPlaySa(sa) == AiPlayDecision.WillPlay && valid(sa)) { return; } } catch (RuntimeException e) { /* the next way may work */ }
        try { ai.doTrigger(sa, true); } catch (RuntimeException e) { /* the last way is below */ }
        for (SpellAbility part = sa; part != null; part = part.getSubAbility()) {
            if (!part.usesTargeting() || part.isTargetNumberValid()) { continue; }
            List<Object> could = could(part);
            could.sort(Comparator.comparingInt(o -> o instanceof Card c && c.getController() != p || o instanceof Player q && q != p ? 0 : 1));
            for (Object o : could) { if (part.getTargets().size() < part.getMinTargets() && can(part, o)) { part.getTargets().add((GameObject) o); } }
        }
    }

    private static boolean can(SpellAbility part, Object o) {
        return o instanceof SpellAbility t ? part.canTargetSpellAbility(t) : o instanceof GameEntity e && part.canTarget(e) && !part.getTargets().contains(e);
    }

    private List<Object> could(SpellAbility part) {
        List<Object> out = new ArrayList<>();
        if (part.getTargetRestrictions().getZone().contains(ZoneType.Stack)) {
            for (SpellAbilityStackInstance i : game.getStack()) { if (part.canTargetSpellAbility(i.getSpellAbility())) { out.add(i.getSpellAbility()); } }
        }
        out.addAll(part.getTargetRestrictions().getAllCandidates(part));
        return out;
    }

    /** Aims a spell, or a trigger that Forge has aimed already, at what the list names. True when that settled every target. */
    boolean retarget(SpellAbility sa) {
        boolean settled = true;
        for (SpellAbility part = sa; part != null; part = part.getSubAbility()) {
            if (!part.usesTargeting() || part.getActivatingPlayer() == null || part.isDividedAsYouChoose()) { settled &= !part.usesTargeting(); continue; }
            TargetChoices had = part.getTargets();
            part.resetTargets();
            List<Object> want = wanted(could(part), sa);
            int max = part.getMaxTargets(), min = part.getMinTargets();
            for (Object o : want) { if (part.getTargets().size() < max && can(part, o)) { part.getTargets().add((GameObject) o); } }
            // aimed at more than the list names: what it was aimed at fills up the rest
            if (had != null) { for (GameObject o : had) { if (part.getTargets().size() < min && can(part, o)) { part.getTargets().add(o); } } }
            if (part.getTargets().isEmpty() && had != null && !had.isEmpty()) { part.setTargets(had); }
            settled &= !want.isEmpty() && part.isTargetNumberValid();
        }
        told |= settled;
        return settled;
    }

    // ---- combat

    /** Declares the attack of the list, or none. False when the rules demand another one. */
    boolean attack(Player p, Combat combat) {
        sync();
        Step s = null;
        for (Step x : active == null ? List.<Step>of() : active.steps) {
            if (x.done || x.action.equals("other")) { continue; } // what only tells something may stand before the attack
            if (x.action.equals("attack") && x.seat == seat(p)) { s = x; }
            break;
        }
        if (s != null) {
            for (Step x : active.steps) { if (x == s) { break; } if (!x.done) { finish(x, "told"); } }
            acting = s;
            Set<Card> used = new HashSet<>();
            List<GameEntity> defenders = new ArrayList<>(combat.getDefenders());
            GameEntity main = defender(s, p, defenders);
            for (String name : s.cards) {
                Card c = null;
                for (Card x : p.getCreaturesInPlay()) { if (is(x, name) && !used.contains(x) && (c == null || !CombatUtil.canAttack(c))) { c = x; } }
                if (c == null) { c = missing(s, p, name); }
                if (c == null) { continue; }
                used.add(c);
                GameEntity whom = near(s, name, defenders, main);
                if (!CombatUtil.canAttack(c, whom)) { able(s, c); }
                if (CombatUtil.canAttack(c, whom)) { combat.addAttacker(c, whom); }
                else { s.notes.add(name + " could not attack in the rebuilt game."); s.state = "adjusted"; }
            }
            if (combat.getAttackers().isEmpty()) { drop(s, "None of the attackers could attack."); } else { finish(s, s.state); told = true; }
        }
        return CombatUtil.validateAttackers(combat);
    }

    /** An attacker or blocker that never came into play in the list. It must have been there. */
    private Card missing(Step s, Player p, String name) {
        if (s.absent.contains(name)) { return null; }
        s.absent.add(name);
        if (name.endsWith(" Token")) { s.notes.add("No " + name + " was there in the rebuilt game."); s.state = "adjusted"; return null; }
        Card c = named(p.getCardsIn(List.of(ZoneType.Hand, ZoneType.Library, ZoneType.Command, ZoneType.Graveyard, ZoneType.Exile)), name);
        if (c == null) { c = create(p, name); }
        if (c == null || !c.getType().isCreature()) { s.notes.add(name + " was not there in the rebuilt game."); s.state = "adjusted"; return null; }
        put(c, ZoneType.Battlefield, p);
        s.notes.add(name + " was not on the battlefield, so it was put there: the play that brought it is missing from the list.");
        s.state = "adjusted";
        Card now = named(p.getCreaturesInPlay(), name);
        if (now != null) { now.setSickness(false); }
        return now;
    }

    private void ready(Step s, Player p) {
        Set<Card> used = new HashSet<>();
        for (String name : s.cards) {
            Card c = p.getCreaturesInPlay().stream().filter(x -> is(x, name) && !used.contains(x)).findFirst().orElse(null);
            if (c == null) { c = missing(s, p, name); }
            if (c != null) { used.add(c); }
        }
        if (s.action.equals("attack") && !used.isEmpty() && !CombatUtil.canAttack(p)) {
            for (Card c : used) { able(s, c); }
        }
    }

    private void able(Step s, Card c) {
        if (!c.isTapped() && !c.hasSickness()) { return; }
        s.notes.add(c.getName() + (c.isTapped() ? " was tapped" : " had just come into play") + " in the rebuilt game.");
        s.state = "adjusted";
        c.setTapped(false);
        c.setSickness(false);
    }

    private GameEntity near(Step s, String name, List<GameEntity> defenders, GameEntity main) {
        if (s.to.size() < 2) { return main; }
        int from = s.text.indexOf(name), best = Integer.MAX_VALUE;
        GameEntity out = main;
        if (from < 0) { return main; }
        for (int i : s.to) {
            int k = s.text.indexOf(seats.get(i).getName(), from);
            if (k >= 0 && k < best && defenders.contains(seats.get(i))) { best = k; out = seats.get(i); }
        }
        return out;
    }

    private GameEntity defender(Step s, Player p, List<GameEntity> defenders) {
        for (int i : s.to) { if (defenders.contains(seats.get(i))) { return seats.get(i); } }
        for (GameEntity d : defenders) { if (d instanceof Card c && s.names.stream().anyMatch(n -> is(c, n))) { return d; } }
        for (int i : s.life.keySet()) { if (defenders.contains(seats.get(i)) && s.life.get(i) < seats.get(i).getLife()) { return seats.get(i); } }
        // not said: the one whose next known life total fits this attack best
        guessedTargets++;
        int power = 0;
        for (String n : s.cards) { Card c = named(p.getCreaturesInPlay(), n); if (c != null) { power += c.getNetCombatDamage(); } }
        GameEntity best = null;
        int least = Integer.MAX_VALUE;
        for (GameEntity d : defenders) {
            if (!(d instanceof Player o)) { continue; }
            Integer then = nextLife(seat(o));
            int lost = then == null ? 0 : o.getLife() - then;
            int off = lost > 0 ? Math.abs(lost - power) : 1000 - o.getLife();
            if (off < least) { least = off; best = d; }
        }
        return best != null ? best : defenders.get(0);
    }

    private Integer nextLife(int seat) {
        for (Step s : all) { if (!s.done && s.life.containsKey(seat)) { return s.life.get(seat); } }
        return null;
    }

    /** Declares the blocks of the list, or none. */
    void block(Player p, Combat combat) {
        sync();
        if (active == null) { return; }
        for (Step s : active.steps) {
            if (s.done) { continue; }
            if (s.action.equals("attack")) { break; }
            if (!s.action.equals("block") || s.seat != seat(p)) { continue; }
            boolean any = false;
            for (String name : s.cards) {
                Card c = null, x = null;
                for (Card b : p.getCreaturesInPlay()) { if (is(b, name) && combat.getAttackersBlockedBy(b).isEmpty() && (c == null || !CombatUtil.canBlock(c))) { c = b; } }
                if (c == null) { c = missing(s, p, name); }
                if (c == null) { continue; }
                if (c.isTapped()) { c.setTapped(false); s.notes.add(name + " was tapped in the rebuilt game."); s.state = "adjusted"; }
                for (Card a : combat.getAttackers()) {
                    if (combat.getDefenderPlayerByAttacker(a) != p || !CombatUtil.canBlock(a, c, combat)) { continue; }
                    if (x == null || named(s, a) && !named(s, x)) { x = a; }
                }
                if (x != null) { combat.addBlocker(x, c); any = true; }
                else { s.notes.add(name + " could not block in the rebuilt game."); s.state = "adjusted"; }
            }
            if (any) { finish(s, s.state); told = true; } else { drop(s, "None of the blocks was possible."); }
        }
        if (CombatUtil.validateBlocks(combat, p) != null) {
            for (Card c : p.getCreaturesInPlay()) { if (!combat.getAttackersBlockedBy(c).isEmpty()) { combat.undoBlockingAssignment(c); } }
        }
    }

    private static boolean named(Step s, Card c) { return s.names.stream().anyMatch(n -> is(c, n)); }

    // ---- comparing the table with the list

    /** Once a play is through, the table must look as the list says. */
    private void check(boolean all) {
        for (Iterator<Step> it = unchecked.iterator(); it.hasNext(); ) {
            Step s = it.next();
            boolean fight = (s.action.equals("attack") || s.action.equals("block")) && game.getPhaseHandler().inCombat() && before(PhaseType.COMBAT_END);
            if (fight && !all) { continue; }
            it.remove();
            boolean last = next() == null && !closed;
            for (int i = 0; i < s.moves.size(); i++) {
                Move m = s.moves.get(i);
                boolean on = false; // the card moves on in the same play, so only its last place counts
                for (Move n : s.moves.subList(i + 1, s.moves.size())) { on |= !m.card.isEmpty() && n.seat == m.seat && same(n.card, m.card); }
                if (on) { continue; }
                if (last && m.from.equals("hand") && m.to.equals("graveyard") && !s.cards.contains(m.card)) { late.put(m, s); } else { compare(s, m); }
            }
            for (Map.Entry<Integer, Integer> e : s.life.entrySet()) {
                Player p = seats.get(e.getKey());
                if (p.hasLost() || p.getLife() == e.getValue()) { continue; }
                s.notes.add(p.getName() + " had " + p.getLife() + " life in the rebuilt game, not " + e.getValue() + ".");
                if (s.state.equals("played") || s.state.equals("told")) { s.state = "adjusted"; }
                lifeFixes++;
                setLife(p, e.getValue());
            }
        }
    }

    private void compare(Step s, Move m) {
        ZoneType to = zone(m.to), from = zone(m.from);
        if (m.card.isEmpty() || m.seat < 0 || to == null || seats.get(m.seat).hasLost()) { return; }
        Player owner = seats.get(m.seat), side = m.controller >= 0 ? seats.get(m.controller) : owner;
        if (m.token) {
            if (named(side.getCardsIn(ZoneType.Battlefield), m.card) == null) { s.notes.add("No " + m.card + " came into play in the rebuilt game."); if (s.state.equals("played")) { s.state = "adjusted"; } }
            return;
        }
        for (Player p : to == ZoneType.Battlefield ? seats : List.of(owner)) {
            for (Card c : p.getCardsIn(to)) { if (is(c, m.card) && c.getOwner() == owner) { return; } }
        }
        if (named(owner.getCardsIn(ZoneType.Command), m.card) != null) { return; } // a commander may always go there instead
        Card c = null;
        List<ZoneType> look = new ArrayList<>(from == null ? List.of() : List.of(from));
        if (to == ZoneType.Battlefield) { look.addAll(List.of(ZoneType.Hand, ZoneType.Graveyard, ZoneType.Exile, ZoneType.Library)); }
        for (ZoneType z : look) {
            for (Player p : z == ZoneType.Battlefield ? seats : List.of(owner)) {
                for (Card x : p.getCardsIn(z)) { if (c == null && is(x, m.card) && x.getOwner() == owner) { c = x; } }
            }
        }
        if (c == null) {
            if (from == ZoneType.Battlefield) { s.notes.add(m.card + " was not on the battlefield of the rebuilt game."); if (s.state.equals("played")) { s.state = "adjusted"; } }
            return;
        }
        s.notes.add("Forge left " + m.card + " in the " + game.getZoneOf(c).getZoneType().name().toLowerCase() + ", so it was moved to the " + m.to + ".");
        s.state = "adjusted";
        moveFixes++;
        put(c, to, side);
    }

    private void put(Card c, ZoneType to, Player side) {
        Map<AbilityKey, Object> none = AbilityKey.newMap();
        if (to == ZoneType.Battlefield && c.getController() != side) { // a creature taken from someone's graveyard, say
            c.runChangeControllerCommands();
            c.setController(side, game.getNextTimestamp());
        }
        switch (to) {
            case Battlefield -> game.getAction().moveToPlay(c, side, null, none);
            case Hand -> game.getAction().moveToHand(c, null);
            case Library -> game.getAction().moveToBottomOfLibrary(c, null);
            default -> game.getAction().moveTo(to, c, null, none);
        }
        game.getAction().checkStateEffects(false);
    }

    private void setLife(Player p, int life) {
        try {
            int was = p.getLife();
            var f = Player.class.getDeclaredField("life");
            f.setAccessible(true);
            f.setInt(p, life);
            game.fireEvent(new GameEventPlayerLivesChanged(p, was, life));
        } catch (ReflectiveOperationException e) { throw new IllegalStateException(e); }
    }

    // ---- the report

    JsonObject report(String status) {
        JsonObject o = new JsonObject();
        o.addProperty("status", status);
        JsonArray plays = new JsonArray();
        for (Step s : all) {
            JsonObject p = new JsonObject();
            if (neededBy.contains(s.index)) { s.notes.add("It needed lands that the list doesn't mention, so they were played in earlier turns."); }
            p.addProperty("index", s.index);
            p.addProperty("state", s.done ? s.state : "failed");
            if (s.frame != null) { p.addProperty("frame", s.frame + (s.state.equals("told") || s.state.equals("failed") ? 0 : 1)); }
            if (!s.done) { s.notes.add("The rebuilt game ended before it."); }
            if (!s.notes.isEmpty()) { p.add("notes", new Gson().toJsonTree(s.notes)); }
            plays.add(p);
        }
        o.add("plays", plays);
        o.add("remarks", new Gson().toJsonTree(remarks));
        JsonObject guesses = new JsonObject();
        guesses.addProperty("lands", extraLands.values().stream().mapToInt(Set::size).sum());
        guesses.addProperty("unnamed_lands", unnamedLands);
        guesses.addProperty("targets", guessedTargets);
        guesses.addProperty("cards_placed", placed);
        guesses.addProperty("turns_added", inserted);
        guesses.addProperty("without_mana", freeMana);
        o.add("guesses", guesses);
        JsonObject fixes = new JsonObject();
        fixes.addProperty("life", lifeFixes);
        fixes.addProperty("cards", moveFixes);
        o.add("corrections", fixes);
        return o;
    }
}
