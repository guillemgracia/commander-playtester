import forge.ai.*;
import forge.ai.simulation.FlatMonteCarloPicker;
import forge.game.*;
import forge.game.ability.ApiType;
import forge.game.card.*;
import forge.game.combat.Combat;
import forge.game.phase.PhaseType;
import forge.game.player.Player;
import forge.game.spellability.SpellAbility;
import forge.game.zone.ZoneType;
import java.lang.reflect.*;
import java.util.*;
import java.util.stream.Collectors;

/**
 * Why an AI seat did what it did, in plain words, for the replay (see "why" in docs/replay-format.md).
 * Everything here comes from values that Forge's AI computed for that very decision: WeaveForge makes Forge's classes
 * report them to seen(). Nothing is asked twice and no random number is drawn, so games play out as they would without
 * it. Where Forge keeps no reason, the text says so. The words come from fixed sentences, not from a language model.
 */
public final class Reasons {
    private static final int MAX_OTHERS = 8;
    /** What FlatMonteCarloPicker gives a trial run that wins the game; a loss is the same below zero. */
    private static final long WIN = 20000;

    private static volatile Reasons current;

    private final Game game;
    String problem;

    // the decision under way
    private volatile Player thinking;
    private String deciding = "";
    private Combat combat;
    private Rule rule;
    private List<Pick> picks = new ArrayList<>();
    private final List<Verdict> verdicts = new ArrayList<>();
    private Card plannedLand;
    private final Map<Object, Runs> runs = new IdentityHashMap<>();
    private final List<Runs> runOrder = new ArrayList<>();
    private double[] board;                                         // how the trial run under way ended
    private Look look;
    private boolean assault;
    private int aggression;
    private Set<Integer> free;                                      // creatures not needed as blockers; null: not checked
    private final Map<Integer, Map<String, Object>> fights = new HashMap<>();
    private final Map<String, String> blocks = new LinkedHashMap<>();   // "attacker>blocker" -> the step that made it

    // what is waiting for its frame in the replay
    private final Map<Player, Ready> ready = new HashMap<>();
    private final Map<Player, Map<String, Object>> held = new HashMap<>();
    private final Map<Player, Map<String, Object>> noAttack = new HashMap<>();
    private final Map<SpellAbility, List<Pick>> triggers = new IdentityHashMap<>();

    private record Rule(SpellAbility sa, AiAbilityDecision decision) { }
    private record Pick(String how, Card chosen, List<Card> from) { }
    private record Verdict(SpellAbility sa, AiPlayDecision opinion, Rule rule, List<Pick> picks) { }
    private record Look(FlatMonteCarloPicker.Result result, List<Runs> runs) { }
    private record Ready(String kind, int card, Map<String, Object> why) { }

    /** The trial runs of one option. */
    private static final class Runs {
        final Object option;
        final List<Long> values = new ArrayList<>();
        final double[] ends = new double[BOARD.length];
        int ended;
        Runs(Object option) { this.option = option; }
        double mean() { return values.stream().mapToLong(v -> v).average().orElse(Double.NEGATIVE_INFINITY); }
        long wins() { return values.stream().filter(v -> v >= WIN).count(); }
        long losses() { return values.stream().filter(v -> v <= -WIN).count(); }
        /** Without the runs that ended the game: their value is a mark, not a measure of the board. */
        double points() { return values.stream().filter(v -> Math.abs(v) < WIN).mapToLong(v -> v).average().orElse(0); }
        boolean measured() { return values.stream().anyMatch(v -> Math.abs(v) < WIN); }
    }

    private static final String[] BOARD = {"life", "nonland permanents", "lands", "creature power", "cards in hand", "life for its opponents", "nonland permanents for its opponents"};

    Reasons(Game game) { this.game = game; }

    static void watch(Reasons r) { current = r; }
    static Reasons of(Game g) { Reasons r = current; return r != null && r.game == g ? r : null; }

    // ---- what Forge reports

    /** Called by Forge's own classes, see WeaveForge. It must never disturb the game. */
    public static void seen(Object result, String method, Object self, Object[] args) {
        Reasons r = current;
        if (r == null || r.problem != null) { return; }
        try {
            r.note(result, method, self, args);
        } catch (RuntimeException | ReflectiveOperationException e) {
            r.problem = method + ": " + e;
        }
    }

    private void note(Object result, String method, Object self, Object[] a) throws ReflectiveOperationException {
        switch (method) {
            case "canPlayWithSubs" -> {
                if (a[0] == thinking) { synchronized (this) { rule = new Rule((SpellAbility) a[1], (AiAbilityDecision) result); } }
            }
            case "doTriggerNoCostWithSubs" -> {
                if (thinking != null || ((Player) a[0]).getGame() != game) { return; }
                synchronized (this) {
                    if (!picks.isEmpty()) { triggers.put((SpellAbility) a[1], picks); }
                    picks = new ArrayList<>();
                }
            }
            case "canPlayAndPayFor" -> {
                SpellAbility sa = (SpellAbility) a[0];
                if (thinking == null || sa.getActivatingPlayer() != thinking) { return; }
                synchronized (this) {
                    Verdict v = new Verdict(sa, (AiPlayDecision) result, rule != null && rule.sa == sa ? rule : null, picks);
                    int i = 0;
                    while (i < verdicts.size() && verdicts.get(i).sa != sa) { i++; }
                    if (i < verdicts.size()) { verdicts.set(i, v); } else { verdicts.add(v); }
                    rule = null;
                    picks = new ArrayList<>();
                }
            }
            case "choose" -> { if (a[0] == thinking) { plannedLand = (Card) result; } }
            case "rollout" -> {
                if (a[0] != thinking) { return; }
                synchronized (this) {
                    Runs r = runs.get(a[1]);
                    if (r == null) { runs.put(a[1], r = new Runs(a[1])); runOrder.add(r); }
                    if (result != null) {
                        r.values.add((Long) result);
                        if (board != null) { r.ended++; for (int i = 0; i < board.length; i++) { r.ends[i] += board[i]; } }
                    }
                    board = null;
                }
            }
            case "valueAtSecondMain" -> { if (thinking != null) { board = count((Game) a[0], (Player) a[1]); } }
            case "chooseImpl" -> {
                if (a[0] != thinking) { return; }
                synchronized (this) {
                    look = new Look((FlatMonteCarloPicker.Result) result, new ArrayList<>(runOrder));
                    runs.clear();
                    runOrder.clear();
                }
            }
            case "doAssault", "notNeededAsBlockers", "declareAttackers" -> {
                if (!deciding.equals("attack") || field(self, "ai") != thinking || (Boolean) field(self, "nextTurn")) { return; }
                synchronized (this) {
                    if (method.equals("doAssault")) { assault = (Boolean) result; }
                    else if (method.equals("declareAttackers")) { aggression = (Integer) result; }
                    else if (method.equals("notNeededAsBlockers")) { free = ids((List<?>) result); }
                }
            }
            case "calculate" -> {
                Card c = (Card) field(self, "attacker");
                if (!deciding.equals("attack") || c.getGame() != game || c.getController() != thinking) { return; }
                Map<String, Object> f = new HashMap<>();
                for (String k : List.of("canBeKilled", "canBeKilledByOne", "canKillAll", "numberOfPossibleBlockers", "hasAttackEffect", "hasCombatEffect")) { f.put(k, field(self, k)); }
                synchronized (this) { fights.put(c.getId(), f); }
            }
            default -> {
                if (method.startsWith("get")) { pick(method, (Card) result, a); }
                else if (deciding.equals("block") && a[0] == combat && field(self, "ai") == thinking) { blocked(method); }
            }
        }
    }

    private void pick(String method, Card chosen, Object[] a) {
        if (chosen == null || chosen.getGame() != game) { return; }
        for (Object arg : a) {
            if (!(arg instanceof Iterable<?> list)) { continue; }
            List<Card> from = new ArrayList<>();
            for (Object c : list) { from.add((Card) c); }
            synchronized (this) { if (picks.size() < 60) { picks.add(new Pick(method, chosen, from)); } }
            return;
        }
    }

    /** The first step that makes a block gets the credit; a block that was undone loses it. */
    private synchronized void blocked(String step) {
        Set<String> now = new LinkedHashSet<>();
        for (Card x : combat.getAttackers()) { for (Card b : combat.getBlockers(x)) { now.add(x.getId() + ">" + b.getId()); } }
        blocks.keySet().retainAll(now);
        for (String pair : now) { blocks.putIfAbsent(pair, step); }
    }

    private static double[] count(Game g, Player me) {
        double[] n = new double[BOARD.length];
        for (Player p : g.getPlayers()) {
            boolean mine = p == me;
            if (!mine && !p.isOpponentOf(me)) { continue; }
            n[mine ? 0 : 5] += p.getLife();
            for (Card c : p.getCardsIn(ZoneType.Battlefield)) {
                if (!c.isLand()) { n[mine ? 1 : 6]++; } else if (mine) { n[2]++; }
                if (mine && c.isCreature()) { n[3] += c.getNetPower(); }
            }
            if (mine) { n[4] = p.getCardsIn(ZoneType.Hand).size(); }
        }
        return n;
    }

    private static final Map<String, Field> FIELDS = new java.util.concurrent.ConcurrentHashMap<>();

    private static Object field(Object o, String name) throws ReflectiveOperationException {
        String key = o.getClass().getName() + "." + name;
        Field f = FIELDS.get(key);
        if (f == null) {
            f = o.getClass().getDeclaredField(name);
            f.setAccessible(true);
            FIELDS.put(key, f);
        }
        return f.get(o);
    }

    private static Set<Integer> ids(Collection<?> cards) { return cards.stream().map(c -> ((Card) c).getId()).collect(Collectors.toCollection(HashSet::new)); }

    // ---- one decision, from SeatPlayer

    synchronized void begin(Player p, String what, Combat c) {
        clear();
        ready.remove(p);
        deciding = what;
        combat = c;
        thinking = p;
    }

    private void clear() {
        thinking = null;
        deciding = "";
        combat = null;
        rule = null;
        look = null;
        plannedLand = null;
        board = null;
        free = null;
        assault = false;
        aggression = 0;
        picks = new ArrayList<>();
        triggers.clear(); verdicts.clear(); runs.clear(); runOrder.clear(); fights.clear(); blocks.clear();
    }

    /** Runs one explanation. A mistake in here ends the explanations, never the game. */
    private synchronized void explain(Runnable r) {
        try {
            thinking = null; // from here on, nothing Forge computes belongs to the decision
            if (problem == null) { r.run(); }
        } catch (RuntimeException e) {
            problem = "explaining: " + e;
        } finally {
            clear();
        }
    }

    /** The AI took this play, or passed (null). */
    void played(Player p, SpellAbility sa) {
        explain(() -> {
            if (sa != null) {
                Map<String, Object> why = sa.isLandAbility() ? land(p, sa) : play(p, sa);
                ready.put(p, new Ready(sa.isLandAbility() ? "land" : sa.isSpell() ? "cast" : "ability", sa.getHostCard().getId(), why));
                held.remove(p);
            } else if (game.getPhaseHandler().is(PhaseType.MAIN2, p) && game.getStack().isEmpty()) {
                Map<String, Object> why = new LinkedHashMap<>();
                if (look != null && look.result.decidedByRollouts && look.result.hold) { compared(why, null, "Waiting"); }
                long n = verdicts.stream().filter(v -> refused(v, p)).map(v -> name(v.sa)).distinct().count();
                List<Map<String, String>> others = others(p, null);
                if (n > 0) { why.putIfAbsent("text", "It could pay for " + (n == 1 ? "one more play, but its checks turned it down." : n + " more plays, but its checks turned them down.")); }
                if (!others.isEmpty() && (n > 0 || !why.isEmpty() || !looksAhead(p))) {
                    why.putIfAbsent("text", "Cards it left in hand.");
                    why.put("others", others);
                }
                if (why.isEmpty()) { held.remove(p); } else { held.put(p, why); }
            }
        });
    }

    /** An outside program may give its own reason. */
    synchronized void told(Player p, SpellAbility sa, String text) {
        ready.put(p, new Ready(sa.isLandAbility() ? "land" : sa.isSpell() ? "cast" : "ability", sa.getHostCard().getId(), Map.of("text", text)));
    }

    // ---- for ReplayWriter: each reason is handed out once

    synchronized Map<String, Object> take(Player p, String kind, int card) {
        Ready r = ready.get(p);
        if (r == null || !r.kind.equals(kind) || r.card != card) { return null; }
        ready.remove(p);
        return r.why;
    }

    /** What the seat left undone this turn, or null. */
    synchronized Map<String, Object> takeHeld(Player p) {
        Map<String, Object> why = held.remove(p);
        Map<String, Object> attack = noAttack.remove(p);
        if (why == null || attack == null) { return why == null ? attack : why; }
        points(why, (String) attack.get("text"));
        List<Object> all = new ArrayList<>((List<?>) why.getOrDefault("others", List.of()));
        all.addAll((List<?>) attack.getOrDefault("others", List.of()));
        if (!all.isEmpty()) { why.put("others", all); }
        return why;
    }

    synchronized Map<String, Object> takeTrigger(SpellAbility sa) {
        for (SpellAbility part = sa; part != null; part = part.getSubAbility()) {
            List<Pick> how = triggers.remove(part instanceof forge.game.trigger.WrappedAbility w ? w.getWrappedAbility() : part);
            String text = how == null ? null : target(sa, how);
            if (text != null) { return Map.of("text", text); }
        }
        return null;
    }

    // ---- plays, in words

    private Map<String, Object> play(Player p, SpellAbility sa) {
        Map<String, Object> why = new LinkedHashMap<>();
        Verdict v = verdicts.stream().filter(x -> x.sa == sa).findFirst().orElse(null);
        String aimed = v == null ? null : target(sa, v.picks);
        boolean tried = look != null && look.result.decidedByRollouts;
        if (tried && look.result.choice == sa) {
            compared(why, sa, name(sa));
            points(why, aimed);
        } else if (v == null) {
            why.put("text", "A fixed combo or finishing rule chose this. Forge keeps no further reason for those.");
        } else {
            long before = verdicts.stream().takeWhile(x -> x != v).filter(x -> refused(x, p)).map(x -> name(x.sa)).distinct().count();
            String order = before == 0 ? "It ranked first among the plays it could make, and passed the AI's checks."
                    : "First play in the AI's ranking to pass its checks; " + (before == 1 ? "one" : before) + " ranked above it " + (before == 1 ? "was" : "were") + " turned down.";
            why.put("text", aimed != null ? aimed : order);
            if (aimed != null) { points(why, order); }
            if (tried) {
                points(why, look.result.hold ? "Trial runs favored waiting." : "Trial runs favored " + name(look.result.choice) + ", which could no longer be played as planned.");
            } else if (look != null) {
                points(why, switch (look.result.reason) {
                    case "single-candidate" -> "Look-ahead had nothing to compare it with.";
                    case "too-slow", "no-time", "deadline" -> "Look-ahead ran out of time, so the rule-based choice stood.";
                    default -> "Look-ahead could not test it, so the rule-based choice stood.";
                });
            }
        }
        if (sa.getApi() != ApiType.PermanentCreature && sa.getApi() != ApiType.PermanentNoncreature && sa.getApi() != ApiType.Attach) {
            points(why, "Forge's label for it: " + effect(sa) + ".");
        }
        List<Map<String, String>> others = others(p, sa);
        if (!others.isEmpty()) { why.put("others", others); }
        return why;
    }

    private Map<String, Object> land(Player p, SpellAbility sa) {
        Map<String, Object> why = new LinkedHashMap<>();
        Set<String> lands = new TreeSet<>();
        for (Card c : p.getCardsIn(ZoneType.Hand)) { if (c.isLand()) { lands.add(c.getName()); } }
        lands.remove(sa.getHostCard().getName());
        if (look != null && look.result.decidedByRollouts && look.result.choice == sa) { compared(why, sa, name(sa)); }
        else if (lands.isEmpty()) { why.put("text", "It was the only land it had to play."); }
        else if (plannedLand == sa.getHostCard()) {
            why.put("text", "Best land for casting the spells in its hand and deck over the next turns, by the AI's land planner.");
        } else {
            why.put("text", "Chosen by the AI's land rules: untapped when that helps now, then the most mana and the colors it lacks.");
        }
        if (!lands.isEmpty() && !why.containsKey("others")) { points(why, "Lands it kept: " + String.join(", ", lands) + "."); }
        return why;
    }

    /** The result of the trial runs. chosen is null for waiting. */
    private void compared(Map<String, Object> why, SpellAbility chosen, String called) {
        Runs mine = null, next = null;
        int tested = 0, total = 0;
        for (Runs r : look.runs) {
            total += r.values.size();
            if (!r.values.isEmpty()) { tested++; }
            if (mine == null && isChoice(r.option)) { mine = r; }
        }
        for (Runs r : look.runs) { if (r != mine && !r.values.isEmpty() && (next == null || r.mean() > next.mean())) { next = r; } }
        if (look.result.reason.equals("wins")) {
            why.put("text", "A trial run of this play won the game, so the AI stopped looking.");
        } else if (mine == null || next == null) {
            why.put("text", called + " came out best in trial runs.");
        } else if (mine.mean() >= next.mean()) {
            String by = ahead(mine, next);
            why.put("text", by == null ? called + " and " + label(next.option) + " came out level in trial runs, so the AI's usual pick stood."
                    : called + " came out best in trial runs, " + by + " " + label(next.option) + ".");
        } else {
            why.put("text", capital(label(next.option)) + " did better in trial runs, but not clearly enough to overrule the AI's usual pick.");
        }
        points(why, "It tried " + tested + " options in " + total + " trial runs and scored the table after each one.");
        if (mine != null && next != null) { points(why, difference(mine, next)); }
        List<Map<String, String>> others = new ArrayList<>();
        for (Runs r : look.runs) {
            if (r == mine) { continue; }
            others.add(other(label(r.option), r.values.isEmpty() ? "could not be tried out" : mine == null || mine.values.isEmpty() ? "tried out" : behind(r, mine)));
        }
        if (!others.isEmpty()) { why.put("others", others); }
    }

    private static String ahead(Runs mine, Runs next) {
        if (mine.wins() != next.wins() || mine.losses() != next.losses() || !mine.measured() || !next.measured()) { return "ahead of"; }
        long by = Math.round(mine.points() - next.points());
        return by <= 0 ? null : by + (by == 1 ? " point" : " points") + " ahead of";
    }

    private static String behind(Runs r, Runs mine) {
        List<String> said = new ArrayList<>();
        String of = " of " + r.values.size() + (r.values.size() == 1 ? " run" : " runs");
        if (r.wins() > 0) { said.add("won the game in " + r.wins() + of); }
        if (r.losses() > 0) { said.add("lost the game in " + r.losses() + of); }
        if (r.measured() && mine.measured()) {
            long by = Math.round(mine.points() - r.points());
            said.add(by == 0 ? "scored the same" : Math.abs(by) + (Math.abs(by) == 1 ? " point " : " points ") + (by > 0 ? "behind" : "ahead"));
        }
        return said.isEmpty() ? "tried out" : String.join(", ", said);
    }

    /** What was different on the table at the end of the trial runs. */
    private static String difference(Runs mine, Runs next) {
        if (mine.ended == 0 || next.ended == 0) { return null; }
        List<Integer> order = new ArrayList<>();
        double[] by = new double[BOARD.length];
        for (int i = 0; i < BOARD.length; i++) {
            by[i] = mine.ends[i] / mine.ended - next.ends[i] / next.ended;
            if (Math.abs(by[i]) >= 0.5) { order.add(i); }
        }
        if (order.isEmpty()) { return null; }
        return "On average its runs ended with " + order.stream().map(i -> amount(by[i], BOARD[i])).collect(Collectors.joining(", ")) + " than those of " + label(next.option) + ".";
    }

    private static String amount(double by, String what) {
        boolean mass = what.contains("life") || what.contains("power");
        String n = number(Math.abs(by));
        return n + (by > 0 ? " more " : mass ? " less " : " fewer ") + (n.equals("1") ? what.replace("permanents", "permanent").replace("lands", "land").replace("cards", "card") : what);
    }

    private static String number(double d) { 
        d = Math.round(d * 10) / 10.0;
        return d == Math.rint(d) ? String.valueOf((long) d) : String.format(Locale.ROOT, "%.1f", d);
    }

    private boolean isChoice(Object option) {
        FlatMonteCarloPicker.Result r = look.result;
        Object attackers = get(option, "attackers");
        if (r.attackers != null || attackers != null) { return r.attackers == attackers; }
        return get(option, "sa") == (r.hold ? null : r.choice) && get(option, "target") == r.target;
    }

    private static Object get(Object o, String name) {
        try { return field(o, name); } catch (ReflectiveOperationException e) { throw new IllegalStateException(e); }
    }

    private static String label(Object option) {
        if (get(option, "attackers") instanceof Map<?, ?> m) {
            return m.isEmpty() ? "not attacking" : "attacking with " + names(m.keySet());
        }
        SpellAbility sa = (SpellAbility) get(option, "sa");
        Object target = get(option, "target");
        return sa == null ? "waiting" : name(sa) + (target == null ? "" : " aimed at " + title(target));
    }

    private static String names(Collection<?> cards) {
        List<String> n = cards.stream().map(c -> ((Card) c).getName()).toList();
        return n.size() <= 3 ? String.join(", ", n) : String.join(", ", n.subList(0, 2)) + " and " + (n.size() - 2) + " more";
    }

    // ---- targets

    /** Why this target, when the AI picked it by score. */
    private String target(SpellAbility sa, List<Pick> how) {
        for (SpellAbility part = sa; part != null; part = part.getSubAbility()) {
            if (!part.usesTargeting() || part.getTargets() == null) { continue; }
            for (GameObject t : part.getTargets()) {
                if (!(t instanceof Card c)) { continue; }
                for (int i = how.size() - 1; i >= 0; i--) {
                    if (how.get(i).chosen == c) { return target(sa.getActivatingPlayer(), how.get(i)); }
                }
            }
        }
        return null;
    }

    private String target(Player ai, Pick k) {
        String name = k.chosen.getName();
        List<Card> rest = new ArrayList<>(k.from);
        rest.remove(k.chosen);
        if (rest.isEmpty()) { return name + " was the only target left after the AI's checks."; }
        String of = " of " + (rest.size() + 1) + " targets";
        java.util.function.ToIntFunction<Card> score = switch (k.how) {
            case "getBestRemovalTargetAI" -> c -> threat(ai, c);
            case "getBestLandToRemoveAI" -> c -> ComputerUtilCard.evaluateLandRemovalPriority(ai, c, null);
            case "getBestCreatureAI", "getWorstCreatureAI" -> c -> c.isCreature() ? ComputerUtilCard.evaluateCreature(c) : 0;
            default -> Card::getCMC;
        };
        boolean least = k.how.contains("Worst") || k.how.contains("Cheapest");
        Comparator<Card> by = Comparator.comparingInt(score);
        Card next = Collections.min(rest, least ? by : by.reversed());
        String then = ", then " + next.getName() + " (" + score.applyAsInt(next) + ").";
        int own = score.applyAsInt(k.chosen);
        if (own == score.applyAsInt(next)) { then = ", level with " + next.getName() + "."; }
        return switch (k.how) {
            case "getBestRemovalTargetAI" -> name + " was the biggest threat" + of + " (" + own + " points)" + then;
            case "getBestLandToRemoveAI" -> name + " was the land most worth removing" + of + " (" + own + " points)" + then;
            case "getBestCreatureAI" -> name + " was the strongest creature" + of + " (" + own + " points)" + then;
            case "getWorstCreatureAI" -> name + " was the weakest creature" + of + " (" + own + " points)" + then;
            case "getMostExpensivePermanentAI" -> name + " had the highest mana value" + of + " (" + own + ")" + then;
            case "getCheapestPermanentAI" -> name + " had the lowest mana value" + of + " (" + own + ")" + then;
            default -> name + " was the least useful permanent" + of + ".";
        };
    }

    private static Method threat;

    /** Forge's own score for what to remove: how good the card is, plus how strong its controller's board is. */
    private static int threat(Player ai, Card c) {
        try {
            if (threat == null) {
                threat = ComputerUtilCard.class.getDeclaredMethod("evaluateRemovalTargetPriority", Player.class, Card.class);
                threat.setAccessible(true);
            }
            return (Integer) threat.invoke(null, ai, c);
        } catch (ReflectiveOperationException e) { throw new IllegalStateException(e); }
    }

    // ---- the plays it did not make

    private List<Map<String, String>> others(Player p, SpellAbility chosen) {
        Map<String, String> out = new LinkedHashMap<>();
        if (look != null && look.result.decidedByRollouts) {
            Map<String, Object> tried = new HashMap<>();
            compared(tried, chosen, "");
            for (Object o : (List<?>) tried.getOrDefault("others", List.of())) { Map<?, ?> m = (Map<?, ?>) o; out.put((String) m.get("name"), (String) m.get("why")); }
        }
        List<Verdict> rest = new ArrayList<>(verdicts);
        rest.sort(Comparator.comparing(v -> !v.sa.isSpell())); // cards first, then abilities, each in the AI's order
        for (Verdict v : rest) {
            if (v.sa == chosen || chosen != null && name(v.sa).equals(name(chosen))) { continue; }
            if (refused(v, p)) { out.putIfAbsent(name(v.sa), no(v)); }
        }
        if (!looksAhead(p)) {
            int mana = ComputerUtilMana.getAvailableManaEstimate(p);
            for (Card c : p.getCardsIn(ZoneType.Hand)) {
                if (!c.isLand() && c.getCMC() <= mana && ComputerUtilCard.isCardRemAIDeck(c)) { out.putIfAbsent(c.getName(), "Forge marks this card as one its standard AI cannot play well, so it never casts it"); }
            }
        }
        for (Verdict v : chosen == null ? List.<Verdict>of() : rest) {
            if (v.opinion == AiPlayDecision.CantAfford && v.sa.isSpell() && !name(v.sa).equals(name(chosen))) { out.putIfAbsent(name(v.sa), "it wanted to, but could not pay for it"); }
        }
        return out.entrySet().stream().limit(MAX_OTHERS).map(e -> other(e.getKey(), e.getValue())).toList();
    }

    private static boolean looksAhead(Player p) {
        return p.getGame().AI_FLAT_MONTE_CARLO && p.getController() instanceof PlayerControllerAi c && c.getAi().getBoolProperty(AiProps.FLAT_MC_ENABLED);
    }

    /** Turned down by judgement: neither against the rules nor out of reach. */
    private static boolean refused(Verdict v, Player p) {
        if (v.sa.isManaAbility() || v.sa.getApi() == ApiType.Mana && !v.sa.isSpell()) { return false; }
        return switch (v.opinion) {
            case WillPlay, CantPlaySa, CantAfford, CantAffordX, TimingRestrictions -> false;
            default -> (v.rule == null || v.rule.decision.decision() != AiPlayDecision.CantPlaySa && v.rule.decision.decision() != AiPlayDecision.CantAfford
                    && v.rule.decision.decision() != AiPlayDecision.CantAffordX)
                    && (v.sa.getPayCosts() == null || v.sa.getPayCosts().getTotalMana().getCMC() <= ComputerUtilMana.getAvailableManaEstimate(p));
        };
    }

    private String no(Verdict v) {
        AiPlayDecision d = v.opinion;
        if (d == AiPlayDecision.CantPlayAi && v.rule != null) {
            d = v.rule.decision.decision();
            if (d.willingToPlay()) { return "the AI rated it too low (" + v.rule.decision.rating() + " of 100)"; }
        }
        boolean permanent = v.sa.getApi() == ApiType.PermanentCreature || v.sa.getApi() == ApiType.PermanentNoncreature;
        return switch (d) {
            case MissingPhaseRestrictions -> permanent && game.getPhaseHandler().is(PhaseType.MAIN1) ? "it saves this for after combat" : "it waits for a better moment in the turn";
            case WaitForMain2 -> "it saves this for after combat";
            case WaitForCombat -> "it waits for combat";
            case WaitForEndOfTurn -> "it waits for the end of the turn";
            case StackNotEmpty -> "it will not play this while something is on the stack";
            case AnotherTime, TimingRestrictions -> "it waits for a better moment";
            case TargetingFailed -> "it saw no target worth it";
            case StopRunawayActivations -> "it has used this enough for one turn";
            case CostNotAcceptable -> "it finds the extra cost (life, discard, sacrifice or counters) too high";
            case DoesntImpactCombat -> "it would not change combat";
            case DoesntImpactGame -> "it would change nothing";
            case MissingLogic -> "Forge has no playing rule for it";
            case MissingNeededCards -> "it lacks the cards that make this useful";
            case NeedsToPlayCriteriaNotMet -> "the card's own playing hint is not met yet";
            case ConditionsNotMet -> "the card's condition is not met";
            case IncreasesLifeInDanger -> "it would put its life in danger";
            case BadEtbEffects -> "what it does on entering would be wasted or hurt the AI";
            case CurseEffects -> "an effect in play would punish it";
            case WouldBecomeZeroToughnessCreature -> "the creature would die at once";
            case WouldDestroyLegend -> "it already has this legend in play";
            case WouldDestroyWorldEnchantment -> "it would destroy its own world enchantment";
            default -> "Never".equals(v.sa.getParam("AILogic")) ? "Forge tells its AI never to use this"
                    : "Forge's check for “" + effect(v.sa) + "” said no, without a finer reason";
        };
    }

    private static Map<String, String> other(String name, String why) {
        Map<String, String> o = new LinkedHashMap<>();
        o.put("name", capital(name));
        o.put("why", why);
        return o;
    }

    private static String name(SpellAbility sa) {
        Card c = sa.getHostCard();
        String n = c.getName().isEmpty() ? "a face-down card" : c.getName();
        return sa.isSpell() || sa.isLandAbility() ? n : n + " (ability)";
    }

    /** A target may be a card, a player, or a spell on the stack. */
    private static String title(Object target) {
        return target instanceof GameEntity e ? e.getName() : target instanceof SpellAbility s ? s.getHostCard().getName() : String.valueOf(target);
    }

    private static String effect(SpellAbility sa) {
        ApiType api = sa.getApi();
        if (api == null) { return "use its effect"; }
        return switch (api) {
            case PermanentCreature -> "put a creature into play";
            case PermanentNoncreature -> "put a permanent into play";
            case Attach -> "attach it to something";
            case Destroy -> "destroy a permanent";
            case DestroyAll -> "destroy many permanents";
            case DealDamage, DamageAll, EachDamage -> "deal damage";
            case Draw -> "draw cards";
            case Dig, DigMultiple, DigUntil -> "look for cards on top of the library";
            case ChangeZone, ChangeZoneAll -> {
                String from = String.valueOf(sa.getParam("Origin")), to = String.valueOf(sa.getParam("Destination"));
                yield from.contains("Library") ? "find a card in the library" : to.contains("Exile") ? "exile something"
                        : from.contains("Graveyard") ? "bring a card back from a graveyard" : from.contains("Battlefield") && to.contains("Hand") ? "return something to hand" : "move cards between zones";
            }
            case Counter -> "counter a spell";
            case Token -> "make tokens";
            case Pump, PumpAll -> "strengthen or weaken creatures";
            case PutCounter, PutCounterAll -> "put counters on something";
            case GainLife -> "gain life";
            case LoseLife -> "make a player lose life";
            case Discard -> "make a player discard";
            case Mill -> "put cards from a library into a graveyard";
            case Sacrifice, SacrificeAll -> "make a player sacrifice";
            case GainControl -> "take control of something";
            case CopyPermanent -> "copy a permanent";
            case CopySpellAbility -> "copy a spell";
            case Tap, TapAll -> "tap something";
            case Untap, UntapAll -> "untap something";
            case Mana -> "make mana";
            case Charm -> "choose one of its modes";
            case Fight -> "make creatures fight";
            case Animate, AnimateAll -> "change what a permanent is";
            case Play -> "play another card";
            default -> api.name().replaceAll("(?<=[a-z])(?=[A-Z])", " ").toLowerCase(Locale.ROOT);
        };
    }

    // ---- combat

    /** After attackers are declared. could holds every creature that was able to attack. */
    void attacked(Player p, Combat c, Collection<Card> could) {
        explain(() -> {
            Map<String, Object> why = new LinkedHashMap<>();
            Set<Integer> going = ids(c.getAttackers());
            boolean tried = look != null && look.result.decidedByRollouts;
            String plan = assault ? "It counted enough damage for an all-out attack, even through the blockers." : switch (aggression) {
                case 6 -> "It attacks with a single or limited force, where it expects to win the fight.";
                case 5 -> "All-out attack: by its count it wins the damage race.";
                case 4 -> "It is ahead in the race, so creatures attack when they can at least trade.";
                case 3 -> "It attacks where it expects a good trade or damage.";
                case 2 -> "It attacks only where a creature should survive or not be blocked.";
                case 1 -> "Careful: only creatures that can hardly be blocked attack.";
                default -> "Its attack rules found no attack worth making.";
            };
            if (tried) { compared(why, null, going.isEmpty() ? "Not attacking" : "This attack"); points(why, "The rules it started from: " + plan); }
            else { why.put("text", plan); }
            List<Map<String, String>> stay = new ArrayList<>();
            Map<List<String>, Integer> alike = new LinkedHashMap<>(); // [attacks or stays, name, reason] -> how many
            for (Card x : could) {
                Map<String, Object> f = fights.get(x.getId());
                boolean goes = going.contains(x.getId());
                if (goes && (f == null || assault)) { continue; }
                alike.merge(List.of(goes ? "goes" : "stays", x.getName(), goes ? fight(f) : free != null && !free.contains(x.getId()) ? "stays home as a blocker"
                        : f != null ? "stays home: " + fight(f) : "stays home; Forge kept no reason"), 1, Integer::sum);
            }
            alike.forEach((k, n) -> {
                String who = k.get(1) + (n > 1 ? " \u00d7" + n : "");
                if (k.get(0).equals("goes")) { points(why, who + ": " + k.get(2) + "."); } else { stay.add(other(who, k.get(2))); }
            });
            if (!stay.isEmpty()) {
                List<Object> all = new ArrayList<>((List<?>) why.getOrDefault("others", List.of()));
                all.addAll(stay.size() > MAX_OTHERS ? stay.subList(0, MAX_OTHERS) : stay);
                why.put("others", all);
            }
            if (going.isEmpty()) {
                why.put("text", "No attack. " + why.get("text"));
                noAttack.put(p, why);
            } else { ready.put(p, new Ready("attack", 0, why)); }
        });
    }

    private static String fight(Map<String, Object> f) {
        if ((Integer) f.get("numberOfPossibleBlockers") == 0) { return "nothing there can block it"; }
        boolean dies = (Boolean) f.get("canBeKilled") || (Boolean) f.get("canBeKilledByOne"), kills = (Boolean) f.get("canKillAll");
        String s = dies ? kills ? "a block could kill it, but it kills any blocker" : "a block could kill it, and it does not beat every blocker"
                : kills ? "it survives a block and kills any blocker" : "it survives a block";
        return s + ((Boolean) f.get("hasAttackEffect") ? ", and attacking has an extra effect" : "");
    }

    void blocked(Player p, Combat c) {
        explain(() -> {
            Map<String, Object> why = new LinkedHashMap<>();
            for (Card x : c.getAttackers()) {
                for (Card b : c.getBlockers(x)) {
                    if (b.getController() != p) { continue; }
                    String reason = switch (blocks.getOrDefault(x.getId() + ">" + b.getId(), "")) {
                        case "makeGoodBlocks" -> "a good block: it survives, or wins the exchange";
                        case "makeTradeBlocks" -> "a trade: both can die, and the AI accepts that";
                        case "makeChumpBlocks", "makeMultiChumpBlocks" -> "a sacrifice block, because its life is in danger";
                        case "makeGangBlocks", "reinforceBlockersToKill" -> "blocks together with others to kill the attacker";
                        case "makeGangNonLethalBlocks" -> "blocks together with others to hold the attacker";
                        case "reinforceBlockersAgainstTrample" -> "joins the block to soak up trample damage";
                        case "makeChumpBlocksToSavePW" -> "protects a planeswalker";
                        case "makeRequiredBlocks" -> "the rules force this block";
                        default -> "Forge kept no reason";
                    };
                    String line = b.getName() + " blocks " + x.getName() + ": " + reason + ".";
                    if (why.putIfAbsent("text", line) != null) { points(why, line); }
                }
            }
            if (!why.isEmpty()) { ready.put(p, new Ready("block", 0, why)); }
        });
    }

    @SuppressWarnings("unchecked")
    private static void points(Map<String, Object> why, String line) {
        if (line != null) { ((List<String>) why.computeIfAbsent("points", k -> new ArrayList<String>())).add(line); }
    }

    private static String capital(String s) { return s.isEmpty() ? s : Character.toUpperCase(s.charAt(0)) + s.substring(1); }
}
