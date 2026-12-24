import com.google.gson.Gson;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import forge.LobbyPlayer;
import forge.ai.*;
import forge.ai.simulation.ComboAssembly;
import forge.ai.simulation.LoopRunner;
import forge.card.mana.ManaCost;
import forge.game.*;
import forge.game.ability.ApiType;
import forge.game.card.*;
import forge.game.combat.*;
import forge.game.player.*;
import forge.game.spellability.*;
import forge.game.zone.ZoneType;
import java.net.URI;
import java.net.http.*;
import java.time.Duration;
import java.util.*;

/**
 * A seat whose main decisions (plays, attacks, blocks, mulligans) can be recorded for training, and can be made by
 * an outside program over HTTP. See docs/decision-format.md for the records and "External AIs" in the README.
 * Without a program, Forge's AI decides. With one, Forge's rule-based AI still settles the rest (targets, modes,
 * payment, triggers) and steps in whenever the program fails or gives an unusable answer.
 */
final class SeatPlayer extends LobbyPlayerAi {
    private static final Gson GSON = new Gson();
    private static final HttpClient HTTP = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(5)).build();
    private static final Duration ANSWER_TIME = Duration.ofSeconds(Integer.getInteger("remote.timeout", 60));
    /** Stops an endless loop of free activations: after this many plays in one turn the seat passes. */
    private static final int MAX_PLAYS_PER_TURN = 40;
    /** A combo that Forge knows how to repeat may need more: it stops by itself when the opponents are dead. */
    private static final int MAX_COMBO_PLAYS_PER_TURN = 400;
    private static final int MAX_CONSECUTIVE_FAILURES = 5;

    private final URI url; // null: Forge decides
    private final String gameId;
    private final List<String> records; // null: not recorded
    int asked, fellBack;
    private int failures;
    String lastProblem = "";

    SeatPlayer(String name, String url, String gameId, List<String> records) {
        super(name, null);
        this.url = url == null ? null : URI.create(url);
        this.gameId = gameId;
        this.records = records;
    }

    @Override
    public Player createIngamePlayer(Game game, int id) {
        Player p = new Player(getName(), game, id);
        p.setFirstController(new Controller(game, p, this));
        return p;
    }

    boolean isRemote() { return url != null; }

    private static Map<String, Object> question(String decision, Player me, Map<String, Object> extra) {
        Map<String, Object> q = new LinkedHashMap<>();
        q.put("decision", decision);
        q.put("seat", me.getName());
        q.put("state", state(me));
        q.putAll(extra);
        return q;
    }

    private void record(Map<String, Object> question, Object chosen) { record(question, chosen, null); }

    /** scores: what an outside player gave each option, if it said so. */
    private void record(Map<String, Object> question, Object chosen, JsonElement scores) {
        if (records == null) { return; }
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("type", "choice");
        o.put("n", records.size());
        o.putAll(question);
        o.put("chosen", chosen);
        if (scores != null) { o.put("scores", scores); }
        records.add(GSON.toJson(o));
    }

    /** Sends one question; null means Forge decides, also when the program leaves this decision to it. */
    private JsonObject ask(Map<String, Object> question, Player me) {
        if (url == null) { return null; }
        asked++;
        if (failures >= MAX_CONSECUTIVE_FAILURES) { fellBack++; return null; } // it is down: do not wait for it again
        Map<String, Object> q = new LinkedHashMap<>(question);
        q.put("game", gameId);
        q.put("stack_items", stackItems(me));
        q.put("cards", cardFacts(me));
        q.put("deck", deck(me));
        try {
            HttpRequest r = HttpRequest.newBuilder(url).timeout(ANSWER_TIME).header("Content-Type", "application/json")
                    .POST(HttpRequest.BodyPublishers.ofString(GSON.toJson(q))).build();
            HttpResponse<String> a = HTTP.send(r, HttpResponse.BodyHandlers.ofString());
            if (a.statusCode() != 200) { throw new IllegalStateException("HTTP " + a.statusCode()); }
            JsonObject o = GSON.fromJson(a.body(), JsonObject.class);
            if (o == null) { throw new IllegalStateException("empty answer"); }
            failures = 0;
            return o.has("forge") && o.get("forge").getAsBoolean() ? null : o;
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return null;
        } catch (Exception e) {
            failures++;
            return refuse(e.toString());
        }
    }

    private JsonObject refuse(String why) {
        fellBack++;
        lastProblem = why;
        return null;
    }

    // ---- what the program sees: only information this seat is allowed to have

    private static Map<String, Object> state(Player me) {
        Game g = me.getGame();
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("turn", g.getPhaseHandler().getTurn());
        s.put("phase", String.valueOf(g.getPhaseHandler().getPhase()));
        s.put("active", String.valueOf(g.getPhaseHandler().getPlayerTurn()));
        List<Object> stack = new ArrayList<>();
        for (SpellAbilityStackInstance i : g.getStack()) { stack.add(i.getStackDescription()); }
        s.put("stack", stack);
        List<Object> hand = new ArrayList<>();
        for (Card c : me.getCardsIn(ZoneType.Hand)) { hand.add(card(c, me)); }
        s.put("hand", hand);
        List<Object> players = new ArrayList<>();
        for (Player p : g.getPlayers()) {
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("name", p.getName());
            o.put("life", p.getLife());
            o.put("hand_size", p.getCardsIn(ZoneType.Hand).size());
            o.put("library_size", p.getCardsIn(ZoneType.Library).size());
            Map<String, Integer> dmg = new LinkedHashMap<>();
            for (Map.Entry<Card, Integer> e : p.getCommanderDamage()) { dmg.put(e.getKey().getName(), e.getValue()); }
            o.put("commander_damage_taken", dmg);
            for (ZoneType z : List.of(ZoneType.Battlefield, ZoneType.Graveyard, ZoneType.Command)) {
                List<Object> cards = new ArrayList<>();
                for (Card c : p.getCardsIn(z)) {
                    if (z != ZoneType.Command || !c.isImmutable()) { cards.add(card(c, me)); }
                }
                o.put(z.name().toLowerCase(), cards);
            }
            players.add(o);
        }
        s.put("players", players);
        return s;
    }

    private static Map<String, Object> card(Card c, Player viewer) {
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("id", c.getId());
        if (c.isFaceDown() && c.getController() != viewer) {
            o.put("name", "Face-down card");
        } else {
            o.put("name", c.getName());
            o.put("type", c.getType().toString());
            ManaCost cost = c.getManaCost();
            if (cost != null && !cost.isNoCost()) { o.put("cost", cost.toString()); }
        }
        if (c.isCommander()) { o.put("commander", true); }
        if (c.isCreature()) { o.put("power", c.getNetPower()); o.put("toughness", c.getNetToughness()); }
        if (c.isInPlay()) { o.put("tapped", c.isTapped()); if (c.isSick()) { o.put("summoning_sick", true); } }
        return o;
    }

    private static Map<String, Object> entity(GameEntity e) {
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("id", key(e));
        o.put("name", e.getName());
        if (e instanceof Card c) { o.put("controller", c.getController().getName()); }
        return o;
    }

    /** The names in the seat's own deck, which it may know; not their order. */
    private static Set<String> deck(Player me) {
        Set<String> names = new TreeSet<>();
        for (var section : me.getRegisteredPlayer().getDeck()) { section.getValue().forEach(e -> names.add(e.getKey().getName())); }
        return names;
    }

    /** The stack, top first, with who is behind each spell or ability and what it is aimed at. */
    private static List<Object> stackItems(Player me) {
        List<Object> out = new ArrayList<>();
        for (SpellAbilityStackInstance i : me.getGame().getStack()) {
            Map<String, Object> o = card(i.getSourceCard(), me);
            o.put("id", "stack:" + i.getId());
            o.put("controller", i.getActivatingPlayer().getName());
            o.put("kind", i.isSpell() ? "spell" : "ability");
            o.put("effects", effects(i.getSpellAbility()));
            List<Object> aimed = new ArrayList<>();
            for (SpellAbilityStackInstance part = i; part != null; part = part.getSubInstance()) {
                if (part.getTargetChoices() == null) { continue; }
                for (GameObject t : part.getTargetChoices()) { if (t instanceof GameEntity e) { aimed.add(entity(e)); } }
            }
            o.put("targets", aimed);
            out.add(o);
        }
        return out;
    }

    /** What an ability does, in Forge's terms: one entry per part, with the settings that matter for judging it. */
    private static List<Object> effects(SpellAbility sa) {
        List<Object> out = new ArrayList<>();
        for (SpellAbility part = sa; part != null; part = part.getSubAbility()) {
            if (part.getApi() == null) { continue; }
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("type", part.getApi().name());
            for (String[] p : EFFECT_PARAMS) { if (part.hasParam(p[0])) { o.put(p[1], part.getParam(p[0])); } }
            out.add(o);
        }
        return out;
    }

    private static final String[][] EFFECT_PARAMS = {{"Origin", "from"}, {"Destination", "to"}, {"NumDmg", "damage"}, {"NumCards", "cards"},
            {"ValidCards", "affects"}, {"ChangeType", "affects"}, {"Defined", "who"}, {"UnlessCost", "unless"}, {"NumAtt", "power"}, {"NumDef", "toughness"}};

    /** Printed facts, by name, about every card this seat can see. */
    private static Map<String, Object> cardFacts(Player me) {
        Map<String, Object> out = new TreeMap<>();
        List<Card> seen = new ArrayList<>();
        for (Player p : me.getGame().getPlayers()) {
            for (ZoneType z : List.of(ZoneType.Battlefield, ZoneType.Graveyard, ZoneType.Command)) {
                for (Card c : p.getCardsIn(z)) { if (z != ZoneType.Command || !c.isImmutable()) { seen.add(c); } }
            }
        }
        for (Card c : ComputerUtilAbility.getAvailableCards(me.getGame(), me)) { seen.add(c); } // the hand, and what it may play from elsewhere
        for (Card c : me.getCardsIn(ZoneType.Hand)) { seen.add(c); }
        for (SpellAbilityStackInstance i : me.getGame().getStack()) { seen.add(i.getSourceCard()); }
        for (Card c : seen) {
            if (c.isFaceDown() || out.containsKey(c.getName())) { continue; }
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("text", c.getOracleText());
            StringBuilder mana = new StringBuilder();
            for (SpellAbility sa : c.getManaAbilities()) {
                if (sa.getManaPart() != null) { mana.append(mana.length() > 0 ? " " : "").append(sa.getManaPart().getOrigProduced()); }
            }
            if (mana.length() > 0) { o.put("mana", mana.toString()); }
            Set<String> does = new TreeSet<>();
            for (SpellAbility sa : c.getSpellAbilities()) { addTypes(does, sa); }
            for (var t : c.getTriggers()) { addTypes(does, t.ensureAbility()); }
            o.put("does", does);
            out.put(c.getName(), o);
        }
        return out;
    }

    private static void addTypes(Set<String> to, SpellAbility sa) {
        for (; sa != null; sa = sa.getSubAbility()) { if (sa.getApi() != null) { to.add(sa.getApi().name()); } }
    }

    /** Players and cards have separate id ranges, so a defender's id says which it is. */
    private static String key(GameEntity e) { return (e instanceof Player ? "player:" : "card:") + e.getId(); }

    // ---- the decisions

    private static final class Controller extends PlayerControllerAi {
        private final SeatPlayer seat;
        private int turn = -1, plays;
        private AiPlayDecision verdict; // what Forge's AI last said about a play
        private final Map<String, Integer> usedThisTurn = new HashMap<>();

        Controller(Game game, Player p, SeatPlayer seat) {
            super(game, p, seat);
            this.seat = seat;
        }

        @Override
        public boolean mulliganKeepHand(Player firstPlayer, int cardsToReturn) {
            Map<String, Object> q = question("mulligan", player, Map.of("cards_to_bottom", cardsToReturn, "going_first", firstPlayer == player));
            Boolean keep = null;
            JsonObject a = seat.ask(q, player);
            if (a != null) {
                try {
                    keep = a.get("keep").getAsBoolean();
                } catch (RuntimeException e) { seat.refuse("mulligan: " + e); }
            }
            if (keep == null) { keep = super.mulliganKeepHand(firstPlayer, cardsToReturn); }
            seat.record(q, keep);
            return keep;
        }

        @Override
        public List<SpellAbility> chooseSpellAbilityToPlay() {
            Game g = player.getGame();
            int now = g.getPhaseHandler().getTurn();
            if (now != turn) { turn = now; plays = 0; usedThisTurn.clear(); }
            if (plays >= (seat.isRemote() ? MAX_COMBO_PLAYS_PER_TURN : MAX_PLAYS_PER_TURN)) { return null; }
            List<Map<String, Object>> options = new ArrayList<>();
            List<Play> legal = options(g, options);
            if (legal.isEmpty()) { return null; }
            Map<String, Object> q = question("play", player, Map.of("options", options));
            JsonObject a = seat.ask(q, player);
            if (a != null) {
                try {
                    int i = a.get("choice").getAsInt();
                    Play play = i == 0 ? null : legal.get(i - 1);
                    seat.record(q, i, a.get("scores"));
                    if (play == null) { return null; }
                    plays++;
                    SpellAbility pick = play.sa;
                    usedThisTurn.merge(useKey(pick), 1, Integer::sum);
                    if (play.target != null) { pick.resetTargets(); pick.getTargets().add(play.target); }
                    if (play.combo != null) { pick.setTargets(play.combo); }
                    Reasons told = Reasons.of(g);
                    if (told != null && a.has("why")) { told.told(player, pick, a.get("why").getAsString()); }
                    return new ArrayList<>(List.of(pick));
                } catch (RuntimeException e) { seat.refuse("play: " + e); }
            }
            Reasons why = Reasons.of(g);
            if (why != null) { why.begin(player, "play", null); }
            List<SpellAbility> forge = super.chooseSpellAbilityToPlay();
            if (why != null) { why.played(player, forge == null || forge.isEmpty() ? null : forge.get(0)); }
            if (forge == null || forge.isEmpty()) {
                seat.record(q, 0);
                return forge;
            }
            plays++;
            seat.record(q, idOf(forge.get(0), legal, options));
            return forge;
        }

        /** One option. target: what the outside player aims at, instead of Forge. combo: the targets of a combo step. */
        private record Play(SpellAbility sa, GameObject target, TargetChoices combo) { }

        /** The next step of a combo that Forge can repeat until it wins, or a spell that makes a rival draw their whole library. */
        private SpellAbility comboStep(List<SpellAbility> all) {
            java.util.function.Predicate<SpellAbility> possible = sa -> {
                sa.setActivatingPlayer(player);
                return !getAi().hasFailedToCast(sa) && sa.canPlay() && ComputerUtilCost.canPayCost(sa, player, false)
                        && player.getGame().getStack().hasLegalTargeting(sa);
            };
            SpellAbility step = LoopRunner.next(player, all, possible);
            return step != null ? step : ComboAssembly.finish(player, all, sa -> getAi().canPlaySa(sa) == AiPlayDecision.WillPlay && possible.test(sa));
        }

        private static String useKey(SpellAbility sa) { return sa.getHostCard().getId() + "|" + describe(sa); }

        /** Which option Forge took. A play the list missed is added to it, so the record always holds the choice. */
        private int idOf(SpellAbility took, List<Play> legal, List<Map<String, Object>> options) {
            int sameCard = 0;
            for (int i = 0; i < legal.size(); i++) {
                SpellAbility sa = legal.get(i).sa;
                if (sa == took) { return i + 1; }
                if (sa.getHostCard().getId() == took.getHostCard().getId() && describe(sa).equals(describe(took))) { sameCard = i + 1; }
            }
            if (sameCard > 0) { return sameCard; }
            Map<String, Object> o = option(options.size(), took);
            o.put("unlisted", true);
            options.add(o);
            return options.size() - 1;
        }

        private static String describe(SpellAbility sa) {
            return sa.isLandAbility() ? "Play " + sa.getHostCard().getName() : sa.toString();
        }

        private static Map<String, Object> option(int id, SpellAbility sa) {
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("id", id);
            o.put("card", sa.getHostCard().getName());
            o.put("card_id", sa.getHostCard().getId());
            o.put("kind", sa.isLandAbility() ? "land" : sa.isSpell() ? "spell" : "ability");
            o.put("text", describe(sa));
            if (sa.usesTargeting() && sa.getTargets() != null) {
                List<String> targets = new ArrayList<>();
                for (GameObject t : sa.getTargets()) { targets.add(String.valueOf(t)); }
                o.put("targets", targets);
            }
            return o;
        }

        /**
         * Option 0 is passing. A play that needs targets is offered only when Forge's AI found targets for it. To an
         * outside player, a play with exactly one target is offered once for each thing it can be aimed at.
         */
        private List<Play> options(Game g, List<Map<String, Object>> out) {
            out.add(Map.of("id", 0, "text", "Pass"));
            List<Play> legal = new ArrayList<>();
            List<SpellAbility> all = new ArrayList<>();
            CardCollection lands = ComputerUtilAbility.getAvailableLandsToPlay(g, player);
            if (lands != null) {
                for (Card land : lands) {
                    for (SpellAbility sa : land.getAllPossibleAbilities(player, true)) {
                        if (sa.isLandAbility()) { all.add(sa); }
                    }
                }
            }
            List<SpellAbility> abilities = ComputerUtilAbility.getSpellAbilities(ComputerUtilAbility.getAvailableCards(g, player), player);
            for (SpellAbility sa : abilities) {
                if (!sa.isLandAbility() && !sa.isManaAbility()) { all.add(sa); }
            }
            if (plays >= MAX_PLAYS_PER_TURN) { all.clear(); } // only a combo may go on
            for (SpellAbility sa : all) {
                boolean advised, aim = false;
                List<GameObject> targets = List.of();
                try {
                    sa.setActivatingPlayer(player);
                    if (seat.isRemote() && getAi().hasFailedToCast(sa)) { continue; }
                    if (sa.isLandAbility()) {
                        if (!sa.canPlay()) { continue; }
                        advised = true;
                    } else {
                        aim = seat.isRemote() && hasOneTarget(sa);
                        Boolean verdict = playable(sa, aim);
                        if (verdict == null) { continue; }
                        advised = verdict;
                        if (aim) { targets = targets(sa); }
                    }
                } catch (RuntimeException e) {
                    continue; // Forge cannot judge this one: leave it out
                }
                if (!aim) {
                    legal.add(new Play(sa, null, null));
                    Map<String, Object> o = option(legal.size(), sa);
                    o.put("forge_would_play", advised);
                    if (seat.isRemote()) { tellMore(o, sa); }
                    out.add(o);
                    continue;
                }
                GameObject forges = advised && !sa.getTargets().isEmpty() ? sa.getTargets().get(0) : null;
                sa.resetTargets();
                for (GameObject t : targets) {
                    legal.add(new Play(sa, t, null));
                    Map<String, Object> o = option(legal.size(), sa);
                    o.put("targets", List.of(String.valueOf(t)));
                    o.put("target", t instanceof SpellAbility s ? stackEntity(g, s) : entity((GameEntity) t));
                    o.put("forge_would_play", t == forges);
                    tellMore(o, sa);
                    out.add(o);
                }
            }
            if (seat.isRemote()) {
                SpellAbility step = null;
                try {
                    step = comboStep(abilities);
                } catch (RuntimeException e) { /* Forge cannot judge it: no combo step on offer */ }
                if (step != null) {
                    legal.add(new Play(step, null, step.getTargets()));
                    Map<String, Object> o = option(legal.size(), step);
                    o.put("combo_step", true);
                    o.put("forge_would_play", true);
                    tellMore(o, step);
                    out.add(o);
                }
            }
            return legal;
        }

        private void tellMore(Map<String, Object> o, SpellAbility sa) {
            o.put("source", card(sa.getHostCard(), player));
            o.put("effects", effects(sa));
            if (!sa.isLandAbility() && Boolean.FALSE.equals(o.get("forge_would_play")) && verdict != null) { o.put("forge_says", verdict.name()); }
            Integer used = usedThisTurn.get(useKey(sa));
            if (used != null) { o.put("used_this_turn", used); }
        }

        /** Whether the play takes exactly one target and nothing else about it depends on Forge's choice of target. */
        private static boolean hasOneTarget(SpellAbility sa) {
            if (!sa.usesTargeting() || sa.getApi() == ApiType.Charm || sa.isDividedAsYouChoose() || sa.hasParam("TargetingPlayer")
                    || sa.getPayCosts() != null && sa.getPayCosts().hasXInAnyCostPart()) { return false; }
            for (SpellAbility s = sa.getSubAbility(); s != null; s = s.getSubAbility()) { if (s.usesTargeting()) { return false; } }
            return sa.getMinTargets() == 1 && sa.getMaxTargets() == 1;
        }

        private static List<GameObject> targets(SpellAbility sa) {
            List<GameObject> out = new ArrayList<>();
            if (sa.getTargetRestrictions().getZone().contains(ZoneType.Stack)) {
                for (SpellAbilityStackInstance i : sa.getActivatingPlayer().getGame().getStack()) {
                    if (sa.canTargetSpellAbility(i.getSpellAbility())) { out.add(i.getSpellAbility()); }
                }
            } else {
                out.addAll(sa.getTargetRestrictions().getAllCandidates(sa));
            }
            return out;
        }

        private static Map<String, Object> stackEntity(Game g, SpellAbility s) {
            Map<String, Object> o = new LinkedHashMap<>();
            for (SpellAbilityStackInstance i : g.getStack()) { if (i.getSpellAbility() == s) { o.put("id", "stack:" + i.getId()); } }
            o.put("name", s.getHostCard().getName());
            o.put("controller", s.getActivatingPlayer().getName());
            return o;
        }

        /** null: cannot be offered. Otherwise whether Forge's AI would play it; its check also picks the targets.
         * aim: the outside player picks the target, so a play Forge found none for is offered too. */
        private Boolean playable(SpellAbility sa, boolean aim) {
            Card host = sa.getHostCard();
            try {
                if (sa instanceof Spell sp) {
                    Card face = sp.canPlayFromHost();
                    if (face == null) { return null; }
                    if (face != host) { sa.setHostCard(face); }
                    face.setCastSA(sa);
                } else if (!sa.canPlay()) {
                    return null;
                }
                verdict = getAi().canPlaySa(sa);
                boolean advised = verdict == AiPlayDecision.WillPlay;
                if (!advised && !aim) {
                    for (SpellAbility s = sa; s != null; s = s.getSubAbility()) {
                        if (s.usesTargeting()) { return null; }
                    }
                    if (sa.getPayCosts() != null && sa.getPayCosts().hasXInAnyCostPart()) { return null; }
                }
                return ComputerUtilCost.canPayCost(sa, player, false) ? advised : null;
            } finally {
                if (sa.getHostCard() != host) { sa.setHostCard(host); }
                if (sa.isSpell()) { host.setCastSA(null); }
            }
        }

        @Override
        public void declareAttackers(Player attacker, Combat combat) {
            List<Object> can = new ArrayList<>(), whom = new ArrayList<>();
            Map<String, Card> mine = new HashMap<>();
            Map<String, GameEntity> targets = new HashMap<>();
            for (GameEntity e : combat.getDefenders()) { targets.put(key(e), e); whom.add(entity(e)); }
            for (Card c : CombatUtil.getPossibleAttackers(attacker)) {
                List<String> legal = new ArrayList<>();
                for (GameEntity e : combat.getDefenders()) { if (CombatUtil.canAttack(c, e)) { legal.add(key(e)); } }
                if (legal.isEmpty()) { continue; }
                Map<String, Object> o = card(c, player);
                o.put("can_attack", legal);
                mine.put(String.valueOf(c.getId()), c);
                can.add(o);
            }
            if (mine.isEmpty()) { return; }
            Map<String, Object> q = question("attack", player, Map.of("attackers", can, "defenders", whom));
            JsonObject a = seat.ask(q, player);
            if (a != null) {
                try {
                    for (Map.Entry<String, JsonElement> e : a.getAsJsonObject("attacks").entrySet()) {
                        Card c = Objects.requireNonNull(mine.get(e.getKey()), "unknown attacker " + e.getKey());
                        GameEntity d = Objects.requireNonNull(targets.get(e.getValue().getAsString()), "unknown defender " + e.getValue());
                        if (!CombatUtil.canAttack(c, d)) { throw new IllegalArgumentException(c + " cannot attack " + d); }
                        combat.addAttacker(c, d);
                    }
                    if (CombatUtil.validateAttackers(combat)) { recordAttacks(q, combat); return; }
                    throw new IllegalArgumentException("illegal set of attackers");
                } catch (RuntimeException e) {
                    seat.refuse("attack: " + e);
                    for (Card c : new ArrayList<>(combat.getAttackers())) { combat.removeFromCombat(c); }
                }
            }
            Reasons why = Reasons.of(player.getGame());
            if (why != null) { why.begin(player, "attack", combat); }
            super.declareAttackers(attacker, combat);
            if (why != null) { why.attacked(player, combat, mine.values()); }
            recordAttacks(q, combat);
        }

        private void recordAttacks(Map<String, Object> q, Combat combat) {
            Map<String, String> chosen = new LinkedHashMap<>();
            for (Card c : combat.getAttackers()) { chosen.put(String.valueOf(c.getId()), key(combat.getDefenderByAttacker(c))); }
            seat.record(q, chosen);
        }

        @Override
        public void declareBlockers(Player defender, Combat combat) {
            List<Object> can = new ArrayList<>(), coming = new ArrayList<>();
            Map<String, Card> mine = new HashMap<>(), theirs = new HashMap<>();
            for (Card c : combat.getAttackers()) {
                if (combat.getDefenderPlayerByAttacker(c) != defender) { continue; }
                theirs.put(String.valueOf(c.getId()), c);
                Map<String, Object> o = card(c, player);
                o.put("attacking", key(combat.getDefenderByAttacker(c)));
                coming.add(o);
            }
            for (Card c : defender.getCreaturesInPlay()) {
                List<String> legal = new ArrayList<>();
                for (Card x : theirs.values()) { if (CombatUtil.canBlock(x, c, combat)) { legal.add(String.valueOf(x.getId())); } }
                if (legal.isEmpty()) { continue; }
                Map<String, Object> o = card(c, player);
                o.put("can_block", legal);
                mine.put(String.valueOf(c.getId()), c);
                can.add(o);
            }
            if (mine.isEmpty()) { return; }
            Map<String, Object> q = question("block", player, Map.of("attackers", coming, "blockers", can));
            JsonObject a = seat.ask(q, player);
            if (a != null) {
                try {
                    for (Map.Entry<String, JsonElement> e : a.getAsJsonObject("blocks").entrySet()) {
                        Card c = Objects.requireNonNull(mine.get(e.getKey()), "unknown blocker " + e.getKey());
                        Card x = Objects.requireNonNull(theirs.get(e.getValue().getAsString()), "unknown attacker " + e.getValue());
                        if (!CombatUtil.canBlock(x, c, combat)) { throw new IllegalArgumentException(c + " cannot block " + x); }
                        combat.addBlocker(x, c);
                    }
                    String problem = CombatUtil.validateBlocks(combat, defender);
                    if (problem == null) { recordBlocks(q, mine.values(), combat); return; }
                    throw new IllegalArgumentException(problem);
                } catch (RuntimeException e) {
                    seat.refuse("block: " + e);
                    for (Card c : mine.values()) { combat.undoBlockingAssignment(c); }
                }
            }
            Reasons why = Reasons.of(player.getGame());
            if (why != null) { why.begin(player, "block", combat); }
            super.declareBlockers(defender, combat);
            if (why != null) { why.blocked(player, combat); }
            recordBlocks(q, mine.values(), combat);
        }

        private void recordBlocks(Map<String, Object> q, Collection<Card> mine, Combat combat) {
            Map<String, String> chosen = new LinkedHashMap<>();
            for (Card c : mine) {
                for (Card x : combat.getAttackersBlockedBy(c)) { chosen.put(String.valueOf(c.getId()), String.valueOf(x.getId())); }
            }
            seat.record(q, chosen);
        }
    }
}
