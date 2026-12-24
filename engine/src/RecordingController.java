import com.google.common.collect.ListMultimap;
import forge.ai.PlayerControllerAi;
import forge.card.ColorSet;
import forge.card.MagicColor;
import forge.game.*;
import forge.game.card.*;
import forge.game.cost.Cost;
import forge.game.player.*;
import forge.game.replacement.ReplacementEffect;
import forge.game.spellability.*;
import forge.game.trigger.WrappedAbility;
import forge.game.zone.ZoneType;
import forge.util.collect.FCollectionView;
import java.util.*;
import java.util.function.*;
import org.apache.commons.lang3.tuple.ImmutablePair;

/**
 * Records the smaller decisions that a play still needs, as "choose" lines: targets, modes, tutor picks, amounts,
 * yes or no, discards, sacrifices, scry and so on. Forge's AI makes them; this class only writes down what was offered
 * and what was picked. An error while writing drops that one line, never the game.
 */
abstract class RecordingController extends PlayerControllerAi {
    private static final Map<String, Object> NOTHING = Map.of();

    protected final SeatPlayer seat;
    /** Above 0 while Forge's AI is thinking or answers one question through another: only the outer one counts. */
    private int inside;
    private final Map<Integer, Integer> playOf = new HashMap<>(); // card id -> the line of the last play of that card

    RecordingController(Game game, Player p, SeatPlayer seat) {
        super(game, p, seat);
        this.seat = seat;
    }

    /** Look-ahead AIs play on inside copies of the game, with this same class. Those choices never happened. */
    protected final boolean imagined() { return player.getGame().isSimulationCopy(); }

    /** Runs something in which the AI only weighs its options, so that nothing is taken for a decision. */
    protected final <T> T thinking(Supplier<T> work) {
        inside++;
        try { return work.get(); } finally { inside--; }
    }

    // ---- writing it down

    private boolean silent() { return inside > 0 || !seat.records() || imagined(); }

    /** The line for a choice, except what is chosen; null when it cannot be told. */
    private Map<String, Object> ask(String kind, SpellAbility sa, Player about, String prompt, Collection<?> offered, Map<String, Object> more) {
        try {
            List<Map<String, Object>> options = new ArrayList<>();
            for (Object o : offered) { options.add(option(options.size() + 1, o)); }
            Map<String, Object> extra = new LinkedHashMap<>();
            extra.put("choose_kind", kind);
            extra.put("prompt", prompt == null ? "" : prompt);
            if (sa != null && sa.getHostCard() != null) {
                Card host = sa.getHostCard();
                extra.put("source", TableState.target(host, player));
                String text = TableState.known(host, player) ? String.valueOf(sa).strip() : "";
                if (!text.isEmpty()) { extra.put("ability", text); }
                Integer n = sa.getRootAbility().isTrigger() || sa.isTrigger() ? null : playOf.get(host.getId());
                if (n != null) { extra.put("play", n); }
            }
            if (about != null && about != player) { extra.put("about", about.getName()); }
            extra.putAll(more);
            extra.put("options", options);
            return SeatPlayer.question("choose", player, extra);
        } catch (RuntimeException e) {
            seat.unrecorded(e);
            return null;
        }
    }

    private Map<String, Object> option(int id, Object thing) {
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("id", id);
        if (thing instanceof SpellAbility sa && !onStack(sa)) {
            o.put("text", String.valueOf(sa));
            if (sa.getHostCard() != null) { o.put("card", TableState.name(sa.getHostCard(), player)); o.put("card_id", sa.getHostCard().getId()); }
        } else if (thing instanceof GameObject g) {
            Map<String, Object> t = TableState.target(g, player);
            o.put("text", t.get("name"));
            o.put("target", t);
            if (thing instanceof Card c) { o.put("card", t.get("name")); o.put("card_id", c.getId()); }
        } else {
            o.put("text", String.valueOf(thing));
        }
        return o;
    }

    private boolean onStack(SpellAbility sa) {
        for (SpellAbilityStackInstance i : player.getGame().getStack()) { if (i.getSpellAbility().equals(sa)) { return true; } }
        return false;
    }

    private static List<Integer> ids(Iterable<?> picked, Collection<?> offered) {
        List<Integer> out = new ArrayList<>();
        List<Object> left = new ArrayList<>(offered);
        for (Object p : picked) {
            int i = left.indexOf(p);
            if (i < 0) { throw new IllegalStateException("picked something that was not offered: " + p); }
            out.add(i + 1);
            left.set(i, null); // a mode may be offered twice, and picked twice
        }
        return out;
    }

    /** The general case, for questions that the AI settles by itself. */
    private <T> T decide(Supplier<Map<String, Object>> question, Supplier<T> answer, Function<T, Object> told) {
        return carryOut(question, () -> thinking(answer), told);
    }

    /** For questions whose answer Forge also carries out at once: the choices made on the way are written too, before this one. told turns the answer into what the line says was chosen; null leaves the line out. */
    private <T> T carryOut(Supplier<Map<String, Object>> question, Supplier<T> answer, Function<T, Object> told) {
        if (silent()) { return answer.get(); }
        Map<String, Object> q = question.get();
        T a = answer.get();
        if (q != null) {
            try {
                Object chosen = told.apply(a);
                if (chosen != null) { seat.record(q, chosen); }
            } catch (RuntimeException e) { seat.unrecorded(e); }
        }
        return a;
    }

    /** Pick one thing, or none. */
    private <T> T one(String kind, SpellAbility sa, Player about, String prompt, Iterable<? extends T> from, boolean optional, Map<String, Object> more, Supplier<T> answer) {
        List<Object> offered = list(from);
        if (offered.size() < (optional ? 1 : 2)) { return answer.get(); }
        return decide(() -> {
            Map<String, Object> q = ask(kind, sa, about, prompt, offered, more);
            if (q != null && optional) { options(q).add(0, new LinkedHashMap<>(Map.of("id", 0, "text", "None"))); }
            return q;
        }, answer, a -> a == null ? (optional ? 0 : null) : ids(List.of(a), offered).get(0));
    }

    @SuppressWarnings("unchecked")
    private static List<Map<String, Object>> options(Map<String, Object> q) { return (List<Map<String, Object>>) q.get("options"); }

    /** Pick any number from min to max. */
    private <T extends Iterable<?>> T some(String kind, SpellAbility sa, Player about, String prompt, Iterable<?> from, int min, int max, Supplier<T> answer) {
        List<Object> offered = list(from);
        if (offered.isEmpty() || max <= 0 || min >= offered.size()) { return answer.get(); }
        Map<String, Object> more = new LinkedHashMap<>();
        more.put("min", Math.max(0, min));
        more.put("max", Math.min(max, offered.size()));
        return decide(() -> ask(kind, sa, about, prompt, offered, more), answer, a -> a == null ? List.of() : ids(a, offered));
    }

    private boolean may(SpellAbility sa, String prompt, String yes, String no, Supplier<Boolean> answer) {
        return decide(() -> yesNo(sa, prompt, yes, no), answer, a -> a ? 1 : 0);
    }

    private Map<String, Object> yesNo(SpellAbility sa, String prompt, String yes, String no) {
        Map<String, Object> q = ask("may", sa, null, prompt, List.of(), NOTHING);
        if (q != null) {
            options(q).add(new LinkedHashMap<>(Map.of("id", 1, "text", yes)));
            options(q).add(new LinkedHashMap<>(Map.of("id", 0, "text", no)));
        }
        return q;
    }

    private <T extends Number> T amount(SpellAbility sa, String prompt, Integer min, Integer max, Supplier<T> answer) {
        if (min != null && min.equals(max)) { return answer.get(); }
        Map<String, Object> more = new LinkedHashMap<>();
        if (min != null) { more.put("min", min); }
        if (max != null) { more.put("max", max); }
        return decide(() -> ask("amount", sa, null, prompt, List.of(), more), answer, a -> a);
    }

    private static List<Object> list(Iterable<?> from) {
        List<Object> out = new ArrayList<>();
        if (from != null) { from.forEach(out::add); }
        return out;
    }

    // ---- targets

    /** One part of a spell or ability that aims at something, with what it could be aimed at. */
    private record Aim(SpellAbility part, List<Object> could, Map<String, Object> question) { }

    private Aim aim(SpellAbility part) {
        List<Object> could = new ArrayList<>();
        TargetChoices had = part.getTargets();
        if (part.getActivatingPlayer() == null) { return null; }
        if (part.getTargetRestrictions().getZone().contains(ZoneType.Stack)) {
            for (SpellAbilityStackInstance i : player.getGame().getStack()) {
                if (part.canTargetSpellAbility(i.getSpellAbility())) { could.add(i.getSpellAbility()); }
            }
        }
        could.addAll(part.getTargetRestrictions().getAllCandidates(part));
        // What it is already aimed at can fail the check just because it is taken.
        if (had != null) { for (GameObject t : had) { if (!could.contains(t)) { could.add(t); } } }
        Map<String, Object> more = new LinkedHashMap<>();
        more.put("min", part.getMinTargets());
        more.put("max", part.getMaxTargets());
        Map<String, Object> q = ask("target", part, null, part.getTargetRestrictions().getVTSelection(), could, more);
        return q == null ? null : new Aim(part, could, q);
    }

    private void aims(SpellAbility sa, List<Aim> to) {
        if (sa.hasParam("TargetingPlayer")) { return; } // another player aims it, and records it
        for (SpellAbility part = sa; part != null; part = part.getSubAbility()) {
            boolean known = false;
            for (Aim a : to) { known |= a.part.equals(part); }
            if (known || !part.usesTargeting()) { continue; }
            try {
                Aim a = aim(part);
                if (a != null) { to.add(a); }
            } catch (RuntimeException e) { seat.unrecorded(e); }
        }
    }

    /** Runs what puts these on the stack or resolves them, then writes what each was aimed at. */
    private <T> T aiming(List<SpellAbility> all, Supplier<T> work) {
        if (silent()) { return work.get(); }
        List<Aim> aims = new ArrayList<>();
        for (SpellAbility sa : all) { aims(sa, aims); }
        T out = work.get();
        for (SpellAbility sa : all) {
            aims(sa, aims); // the parts of a modal ability exist only once its modes are chosen
            for (Aim a : aims) {
                try {
                    if (a.part.getTargets() == null || a.could.isEmpty()) { continue; }
                    List<Integer> ids = ids(a.part.getTargets(), a.could);
                    if (ids.isEmpty() && a.part.getMinTargets() > 0) { continue; } // it never got as far as having targets
                    seat.record(a.question, ids);
                } catch (RuntimeException e) { seat.unrecorded(e); }
            }
            aims.clear();
        }
        return out;
    }

    @Override
    public boolean playChosenSpellAbility(SpellAbility sa) {
        if (!silent()) { playOf.put(sa.getHostCard().getId(), seat.lastLine()); }
        return aiming(List.of(sa), () -> super.playChosenSpellAbility(sa));
    }

    @Override
    public void orderAndPlaySimultaneousSa(List<SpellAbility> all) {
        aiming(new ArrayList<>(all), () -> { super.orderAndPlaySimultaneousSa(all); return null; });
    }

    @Override
    public boolean playTrigger(Card host, WrappedAbility sa, boolean mandatory) {
        return aiming(List.of(sa), () -> super.playTrigger(host, sa, mandatory));
    }

    @Override
    public boolean chooseTargetsFor(SpellAbility sa) {
        if (silent()) { return super.chooseTargetsFor(sa); }
        List<Aim> aims = new ArrayList<>();
        try { if (sa.usesTargeting()) { Aim a = aim(sa); if (a != null) { aims.add(a); } } } catch (RuntimeException e) { seat.unrecorded(e); }
        boolean out = super.chooseTargetsFor(sa);
        for (Aim a : aims) {
            try { if (a.part.getTargets() != null && !a.could.isEmpty()) { seat.record(a.question, ids(a.part.getTargets(), a.could)); } }
            catch (RuntimeException e) { seat.unrecorded(e); }
        }
        return out;
    }

    // ---- cards shown to this player

    @Override
    public void reveal(CardCollectionView cards, ZoneType zone, Player owner, String message, boolean suffix) {
        super.reveal(cards, zone, owner, message, suffix);
        if (imagined()) { return; }
        List<Integer> ids = new ArrayList<>();
        for (Card c : cards) { ids.add(c.getId()); }
        ReplayWriter.revealed(player.getGame(), player, owner, zone, ids);
    }

    @Override
    public void reveal(List<CardView> cards, ZoneType zone, PlayerView owner, String message, boolean suffix) {
        super.reveal(cards, zone, owner, message, suffix);
        if (imagined()) { return; }
        List<Integer> ids = new ArrayList<>();
        for (CardView c : cards) { ids.add(c.getId()); }
        Player whose = null;
        for (Player p : player.getGame().getRegisteredPlayers()) { if (owner != null && p.getId() == owner.getId()) { whose = p; } }
        ReplayWriter.revealed(player.getGame(), player, whose, zone, ids);
    }

    // ---- the rest, one method per question Forge asks

    @Override
    public List<SpellAbility> chooseSpellAbilityToPlay() { return thinking(super::chooseSpellAbilityToPlay); }

    @Override
    public List<AbilitySub> chooseModeForAbility(SpellAbility sa, List<AbilitySub> possible, int min, int num, boolean allowRepeat) {
        List<Object> offered = list(possible);
        if (offered.size() < 2) { return super.chooseModeForAbility(sa, possible, min, num, allowRepeat); }
        Map<String, Object> more = new LinkedHashMap<>();
        more.put("min", min);
        more.put("max", num);
        if (allowRepeat) { more.put("repeat", true); }
        return decide(() -> ask("mode", sa, null, "Choose modes", offered, more), () -> super.chooseModeForAbility(sa, possible, min, num, allowRepeat),
                a -> {
                    List<Integer> ids = new ArrayList<>();
                    // The parts may be copies of the ones on offer, so the text decides when the part itself is not found.
                    if (a != null) { for (AbilitySub s : a) { ids.add(1 + modeIndex(s, possible)); } }
                    return ids;
                });
    }

    private static int modeIndex(AbilitySub s, List<AbilitySub> possible) {
        int i = possible.indexOf(s);
        for (int j = 0; i < 0 && j < possible.size(); j++) { if (possible.get(j).getDescription().equals(s.getDescription())) { i = j; } }
        if (i < 0) { throw new IllegalStateException("unknown mode " + s); }
        return i;
    }

    @Override
    public <T extends GameEntity> T chooseSingleEntityForEffect(FCollectionView<T> from, DelayedReveal reveal, SpellAbility sa, String title, boolean optional, Player target, Map<String, Object> params) {
        return one("other", sa, null, title, from, optional, NOTHING, () -> super.chooseSingleEntityForEffect(from, reveal, sa, title, optional, target, params));
    }

    @Override
    public <T extends GameEntity> List<T> chooseEntitiesForEffect(FCollectionView<T> from, int min, int max, DelayedReveal reveal, SpellAbility sa, String title, Player target, Map<String, Object> params) {
        return some("other", sa, null, title, from, min, max, () -> super.chooseEntitiesForEffect(from, min, max, reveal, sa, title, target, params));
    }

    @Override
    public CardCollectionView chooseCardsForEffect(CardCollectionView from, SpellAbility sa, String title, int min, int max, boolean optional, Map<String, Object> params) {
        return some("other", sa, null, title, from, optional ? 0 : min, max, () -> super.chooseCardsForEffect(from, sa, title, min, max, optional, params));
    }

    @Override
    public Card chooseSingleCardForZoneChange(ZoneType to, List<ZoneType> origin, SpellAbility sa, CardCollection from, DelayedReveal reveal, String prompt, boolean optional, Player decider) {
        Map<String, Object> more = new LinkedHashMap<>();
        List<String> zones = new ArrayList<>();
        for (ZoneType z : origin) { zones.add(z.name().toLowerCase()); }
        more.put("from", zones);
        more.put("to", to.name().toLowerCase());
        // Forge's AI may also take nothing where a search allows it.
        return one("card", sa, null, prompt, from, true, more, () -> super.chooseSingleCardForZoneChange(to, origin, sa, from, reveal, prompt, optional, decider));
    }

    @Override
    public SpellAbility chooseSingleSpellForEffect(List<SpellAbility> from, SpellAbility sa, String title, Map<String, Object> params) {
        return one("other", sa, null, title, from, false, NOTHING, () -> super.chooseSingleSpellForEffect(from, sa, title, params));
    }

    @Override
    public List<SpellAbility> chooseSpellAbilitiesForEffect(List<SpellAbility> from, SpellAbility sa, String title, int num, Map<String, Object> params) {
        return some("other", sa, null, title, from, 0, num, () -> super.chooseSpellAbilitiesForEffect(from, sa, title, num, params));
    }

    @Override
    public boolean confirmAction(SpellAbility sa, PlayerActionConfirmMode mode, String message, List<String> options, Card shown, Map<String, Object> params) {
        boolean two = options != null && options.size() == 2;
        return may(sa, message, two ? options.get(0) : "Yes", two ? options.get(1) : "No", () -> super.confirmAction(sa, mode, message, options, shown, params));
    }

    @Override
    public boolean confirmTrigger(WrappedAbility sa) {
        if (sa.isMandatory()) { return super.confirmTrigger(sa); }
        return may(sa, "Use " + TableState.name(sa.getHostCard(), player) + "'s triggered ability?", "Yes", "No", () -> super.confirmTrigger(sa));
    }

    @Override
    public boolean confirmReplacementEffect(ReplacementEffect r, SpellAbility sa, GameEntity affected, String question) {
        return decide(() -> {
            Map<String, Object> q = yesNo(sa, question, "Yes", "No");
            if (q != null) { q.remove("play"); } // such as a commander going back to the command zone, long after its cast
            return q;
        }, () -> super.confirmReplacementEffect(r, sa, affected, question), a -> a ? 1 : 0);
    }

    @Override
    public boolean payCostToPreventEffect(Cost cost, SpellAbility sa, boolean paid, FCollectionView<Player> payers) {
        return carryOut(() -> yesNo(sa, "Pay " + cost + "?", "Pay", "Don't pay"), () -> super.payCostToPreventEffect(cost, sa, paid, payers), a -> a ? 1 : 0);
    }

    @Override
    public boolean playSaFromPlayEffect(SpellAbility sa) {
        if (!(sa instanceof Spell)) { return super.playSaFromPlayEffect(sa); }
        return carryOut(() -> yesNo(sa, "Cast " + sa.getHostCard().getName() + "?", "Cast", "Don't cast"),
                () -> aiming(List.of(sa), () -> super.playSaFromPlayEffect(sa)), a -> a ? 1 : 0);
    }

    @Override
    public CardCollectionView choosePermanentsToSacrifice(SpellAbility sa, int min, int max, CardCollectionView from, String message) {
        return some("sacrifice", sa, null, message, from, min, max, () -> super.choosePermanentsToSacrifice(sa, min, max, from, message));
    }

    @Override
    public CardCollectionView choosePermanentsToDestroy(SpellAbility sa, int min, int max, CardCollectionView from, String message) {
        return some("other", sa, null, message, from, min, max, () -> super.choosePermanentsToDestroy(sa, min, max, from, message));
    }

    @Override
    public CardCollection chooseCardsToDiscardFrom(Player p, SpellAbility sa, CardCollection from, int min, int max, CardCollectionView visible) {
        if (p != player && !visible.containsAll(from)) { return super.chooseCardsToDiscardFrom(p, sa, from, min, max, visible); } // unseen cards stay out
        return some("discard", sa, p, "Choose cards to discard", from, min, max, () -> super.chooseCardsToDiscardFrom(p, sa, from, min, max, visible));
    }

    @Override
    public CardCollectionView chooseCardsToDiscardUnlessType(int num, CardCollectionView hand, String[] types, SpellAbility sa) {
        return some("discard", sa, null, "Discard " + num + " cards, or one of type " + String.join(", ", types), hand, 1, num,
                () -> super.chooseCardsToDiscardUnlessType(num, hand, types, sa));
    }

    @Override
    public CardCollectionView chooseCardsToDiscardToMaximumHandSize(int num) {
        return some("discard", null, null, "Discard down to the maximum hand size", player.getCardsIn(ZoneType.Hand), num, num,
                () -> super.chooseCardsToDiscardToMaximumHandSize(num));
    }

    @Override
    public CardCollectionView tuckCardsViaMulligan(CardCollectionView hand, int num) {
        List<Object> held = list(hand); // Forge's AI takes cards out of the list it is given
        return some("bottom", null, null, "Put cards from your hand on the bottom after the mulligan", held, num, num, () -> super.tuckCardsViaMulligan(hand, num));
    }

    /** Scry and surveil: chosen are the cards that do not stay on top. */
    private ImmutablePair<CardCollection, CardCollection> look(String kind, String prompt, CardCollection top, Supplier<ImmutablePair<CardCollection, CardCollection>> answer) {
        List<Object> offered = list(top);
        return decide(() -> ask(kind, null, null, prompt, offered, NOTHING), answer, a -> ids(a.getRight() == null ? List.of() : a.getRight(), offered));
    }

    @Override
    public ImmutablePair<CardCollection, CardCollection> arrangeForScry(CardCollection top) {
        return look("scry", "Choose cards to put on the bottom of your library", top, () -> super.arrangeForScry(top));
    }

    @Override
    public ImmutablePair<CardCollection, CardCollection> arrangeForSurveil(CardCollection top) {
        return look("surveil", "Choose cards to put into your graveyard", top, () -> super.arrangeForSurveil(top));
    }

    @Override
    public Integer announceRequirements(SpellAbility sa, int min, int max, String announce) { return amount(sa, announce, min, max, () -> super.announceRequirements(sa, min, max, announce)); }

    @Override
    public int chooseNumber(SpellAbility sa, String title, int min, int max) { return amount(sa, title, min, max, () -> super.chooseNumber(sa, title, min, max)); }

    @Override
    public int chooseNumber(SpellAbility sa, String title, int min, int max, Map<String, Object> params) {
        return amount(sa, title, min, max, () -> super.chooseNumber(sa, title, min, max, params));
    }

    @Override
    public int chooseNumber(SpellAbility sa, String title, List<Integer> from, Player about) {
        return one("other", sa, about, title, from, false, NOTHING, () -> super.chooseNumber(sa, title, from, about));
    }

    private boolean binary(SpellAbility sa, String question, BinaryChoiceType kind, Supplier<Boolean> answer) {
        String[] words = kind.name().split("Or");
        return may(sa, question, words[0], words.length > 1 ? words[1] : "No", answer);
    }

    @Override
    public boolean chooseBinary(SpellAbility sa, String question, BinaryChoiceType kind, Boolean usual) { return binary(sa, question, kind, () -> super.chooseBinary(sa, question, kind, usual)); }

    @Override
    public boolean chooseBinary(SpellAbility sa, String question, BinaryChoiceType kind, Map<String, Object> params) { return binary(sa, question, kind, () -> super.chooseBinary(sa, question, kind, params)); }

    @Override
    public byte chooseColor(String message, SpellAbility sa, ColorSet colors) {
        List<Object> offered = new ArrayList<>();
        for (MagicColor.Color c : colors) { offered.add(c.getName()); }
        if (offered.size() < 2) { return super.chooseColor(message, sa, colors); }
        return decide(() -> ask("color", sa, null, message, offered, NOTHING), () -> super.chooseColor(message, sa, colors),
                a -> ids(List.of(MagicColor.Color.fromByte(a).getName()), offered).get(0));
    }

    @Override
    public String chooseSomeType(String kind, SpellAbility sa, Collection<String> from, boolean optional) {
        Map<String, Object> more = Map.of("type_of", kind);
        // Hundreds of creature types would be on offer, so only the answer is written, as text.
        return decide(() -> ask("name", sa, null, "Choose a " + kind + " type", List.of(), more), () -> super.chooseSomeType(kind, sa, from, optional), a -> a);
    }

    @Override
    public String chooseCardName(SpellAbility sa, Predicate<forge.card.ICardFace> allowed, String valid, String message) {
        return decide(() -> ask("name", sa, null, message, List.of(), NOTHING), () -> super.chooseCardName(sa, allowed, valid, message), a -> a);
    }

    @Override
    public CounterType chooseCounterType(List<CounterType> from, SpellAbility sa, String prompt, Map<String, Object> params) {
        return one("other", sa, null, prompt, from, false, NOTHING, () -> super.chooseCounterType(from, sa, prompt, params));
    }

    @Override
    public Object vote(SpellAbility sa, String prompt, List<Object> from, ListMultimap<Object, Player> votes, Player about, boolean optional) {
        return one("vote", sa, about, prompt, from, optional, NOTHING, () -> super.vote(sa, prompt, from, votes, about, optional));
    }

    @Override
    public boolean chooseCardsPile(SpellAbility sa, CardCollectionView one, CardCollectionView two, String faceUp) {
        return may(sa, "Pile 1: " + pile(one, faceUp, true) + ". Pile 2: " + pile(two, faceUp, false), "Pile 1", "Pile 2", () -> super.chooseCardsPile(sa, one, two, faceUp));
    }

    private String pile(CardCollectionView cards, String faceUp, boolean first) {
        if (faceUp.equals("True") || faceUp.equals("One") && !first) { return cards.size() + " face-down cards"; }
        List<String> names = new ArrayList<>();
        for (Card c : cards) { names.add(TableState.name(c, player)); }
        return String.join(", ", names);
    }
}
