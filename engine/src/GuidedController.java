import com.google.common.collect.Iterables;
import forge.ai.AiController;
import forge.ai.ComputerUtilCard;
import forge.ai.PlayerControllerAi;
import forge.game.*;
import forge.game.ability.AbilityKey;
import forge.game.ability.ApiType;
import forge.game.card.*;
import forge.game.combat.Combat;
import forge.game.cost.Cost;
import forge.game.player.*;
import forge.game.spellability.*;
import forge.game.trigger.WrappedAbility;
import forge.game.zone.ZoneType;
import forge.util.collect.FCollectionView;
import java.util.*;

/**
 * Forge's AI, except in a game that follows a written list of plays (see Guide): there the list answers whatever it can,
 * and the AI only settles what it leaves open. In every other game this class only answers one
 * question that Forge's AI can't, see playerOrCard.
 */
abstract class GuidedController extends PlayerControllerAi {
    GuidedController(Game game, Player p, forge.LobbyPlayer seat) {
        super(game, p, seat);
    }

    /** Called once when a list is going to lead this game. */
    final void follow() {
        try { // triggers are aimed inside Forge's AI, and nowhere else
            var brains = PlayerControllerAi.class.getDeclaredField("brains");
            brains.setAccessible(true);
            brains.set(this, new AiController(player, player.getGame()) {
                @Override public boolean doTrigger(SpellAbility sa, boolean mandatory) {
                    boolean yes = super.doTrigger(sa, mandatory);
                    Guide g = guide();
                    return g != null && !(sa instanceof WrappedAbility) && aims(sa) && g.retarget(sa) || yes;
                }
            });
        } catch (ReflectiveOperationException e) { throw new IllegalStateException(e); }
    }

    private static boolean aims(SpellAbility sa) {
        for (; sa != null; sa = sa.getSubAbility()) { if (sa.usesTargeting()) { return true; } }
        return false;
    }

    protected final Guide guide() { return player == null || player.getGame().isSimulationCopy() ? null : Guide.of(player.getGame()); }

    /** The one thing on offer that the list names, or null. */
    private <T> T told(Iterable<? extends T> from, SpellAbility sa) {
        Guide g = guide();
        if (g == null) { return null; }
        List<T> w = g.wanted(from, sa);
        if (w.isEmpty()) { return null; }
        g.told = true;
        return w.get(0);
    }

    /** As many as the list names, filled up with the AI's own picks. Null when the list names none. */
    private <T> List<T> told(Iterable<? extends T> from, SpellAbility sa, int min, int max, java.util.function.Supplier<? extends Iterable<? extends T>> rest) {
        Guide g = guide();
        if (g == null || max <= 0) { return null; }
        List<T> w = g.wanted(from, sa);
        if (w.isEmpty()) { return null; }
        List<T> out = new ArrayList<>(w.subList(0, Math.min(max, w.size())));
        if (out.size() < min) {
            Iterable<? extends T> more = rest.get();
            if (more != null) { for (T t : more) { if (out.size() < min && !out.contains(t)) { out.add(t); } } }
            for (T t : from) { if (out.size() < min && !out.contains(t)) { out.add(t); } }
        }
        g.told = true;
        return out;
    }

    @Override
    public Player chooseStartingPlayer(boolean first) { return guide() == null ? super.chooseStartingPlayer(first) : guide().first(); }

    @Override
    public boolean mulliganKeepHand(Player first, int back) { return guide() != null || super.mulliganKeepHand(first, back); }

    @Override
    public void declareAttackers(Player attacker, Combat combat) {
        if (guide() == null || !guide().attack(attacker, combat)) { super.declareAttackers(attacker, combat); }
    }

    @Override
    public void declareBlockers(Player defender, Combat combat) {
        if (guide() == null) { super.declareBlockers(defender, combat); } else { guide().block(defender, combat); }
    }

    @Override
    public Integer announceRequirements(SpellAbility sa, int min, int max, String announce) {
        if (guide() != null && "X".equals(announce) && sa.getXManaCostPaid() != null) { return sa.getXManaCostPaid(); }
        return super.announceRequirements(sa, min, max, announce);
    }

    @Override
    public List<AbilitySub> chooseModeForAbility(SpellAbility sa, List<AbilitySub> possible, int min, int num, boolean allowRepeat) {
        Guide g = guide();
        if (g == null) { return super.chooseModeForAbility(sa, possible, min, num, allowRepeat); }
        List<AbilitySub> by = new ArrayList<>(possible);
        String words = g.words();
        by.sort(Comparator.comparingDouble(m -> -Guide.overlap(m.getDescription(), words)));
        List<AbilitySub> out = new ArrayList<>();
        for (AbilitySub m : by) {
            if (out.size() >= num || out.size() >= Math.max(1, min) && Guide.overlap(m.getDescription(), words) == 0) { break; }
            if (!aims(m) || g.retarget(m) || getAi().doTrigger(m, true)) { out.add(m); }
        }
        if (out.size() < min) { return super.chooseModeForAbility(sa, possible, min, num, allowRepeat); }
        out.sort(Comparator.comparingInt(possible::indexOf));
        return out;
    }

    @Override
    public <T extends GameEntity> T chooseSingleEntityForEffect(FCollectionView<T> from, DelayedReveal reveal, SpellAbility sa, String title, boolean optional, Player target, Map<String, Object> params) {
        T t = told(from, sa);
        if (t == null) { t = playerOrCard(from, sa); }
        return t != null ? t : super.chooseSingleEntityForEffect(from, reveal, sa, title, optional, target, params);
    }

    /** "That player or a permanent they control" (Zevlor, Elturel Exile): Forge's AI breaks on such a mix, so take what suits the copied spell. Null for any other choice. */
    private <T extends GameEntity> T playerOrCard(FCollectionView<T> from, SpellAbility sa) {
        T who = null;
        List<T> cards = new ArrayList<>();
        for (T e : from) { if (e instanceof Player) { who = e; } else { cards.add(e); } }
        if (who == null || cards.isEmpty() || sa.getApi() != ApiType.CopySpellAbility) { return null; }
        SpellAbility spell = (SpellAbility) sa.getRootAbility().getTriggeringObject(AbilityKey.SpellAbility);
        while (spell != null && (!spell.usesTargeting() || spell.getTargets().isEmpty())) { spell = spell.getSubAbility(); }
        if (spell == null) { return who; }
        SpellAbility aimed = spell;
        cards.removeIf(c -> !aimed.canTarget(c));
        if (cards.isEmpty() || aimed.canTarget(who) && aimed.getTargets().getFirstTargetedPlayer() != null) { return who; }
        Card best = ComputerUtilCard.getBestAI(new CardCollection(Iterables.filter(cards, Card.class)));
        for (T c : cards) { if (c == best) { return c; } }
        return cards.get(0);
    }

    @Override
    public <T extends GameEntity> List<T> chooseEntitiesForEffect(FCollectionView<T> from, int min, int max, DelayedReveal reveal, SpellAbility sa, String title, Player target, Map<String, Object> params) {
        List<T> t = told(from, sa, min, max, () -> super.chooseEntitiesForEffect(from, min, max, reveal, sa, title, target, params));
        return t != null ? t : super.chooseEntitiesForEffect(from, min, max, reveal, sa, title, target, params);
    }

    @Override
    public CardCollectionView chooseCardsForEffect(CardCollectionView from, SpellAbility sa, String title, int min, int max, boolean optional, Map<String, Object> params) {
        List<Card> t = told(from, sa, min, max, () -> super.chooseCardsForEffect(from, sa, title, min, max, optional, params));
        return t != null ? new CardCollection(t) : super.chooseCardsForEffect(from, sa, title, min, max, optional, params);
    }

    /** A card that may come into play from a hand (Kodama of the East Tree): hands are guesses, so without a word of the list nothing does. */
    private boolean unseen(ZoneType to, List<ZoneType> origin) {
        return guide() != null && to == ZoneType.Battlefield && origin != null && origin.equals(List.of(ZoneType.Hand));
    }

    @Override
    public Card chooseSingleCardForZoneChange(ZoneType to, List<ZoneType> origin, SpellAbility sa, CardCollection from, DelayedReveal reveal, String prompt, boolean optional, Player decider) {
        Card c = told(from, sa);
        if (c == null && optional && unseen(to, origin)) { return null; }
        return c != null ? c : super.chooseSingleCardForZoneChange(to, origin, sa, from, reveal, prompt, optional, decider);
    }

    @Override
    public List<Card> chooseCardsForZoneChange(ZoneType to, List<ZoneType> origin, SpellAbility sa, CardCollection from, int min, int max, DelayedReveal reveal, String prompt, Player decider) {
        List<Card> t = told(from, sa, min, max, () -> List.<Card>of());
        if (t == null && min == 0 && unseen(to, origin)) { return List.of(); }
        return t != null ? t : super.chooseCardsForZoneChange(to, origin, sa, from, min, max, reveal, prompt, decider);
    }

    @Override
    public boolean confirmAction(SpellAbility sa, PlayerActionConfirmMode mode, String message, List<String> options, Card shown, Map<String, Object> params) {
        return said(sa) || super.confirmAction(sa, mode, message, options, shown, params);
    }

    @Override
    public boolean confirmTrigger(WrappedAbility sa) { return said(sa) || super.confirmTrigger(sa); }

    /** The list tells that this card did something here, so its player said yes. */
    private boolean said(SpellAbility sa) {
        Guide g = guide();
        if (g == null || sa == null || sa.getHostCard() == null || !g.mentions(sa.getHostCard())) { return false; }
        g.told = true;
        return true;
    }

    @Override
    public CardCollectionView choosePermanentsToSacrifice(SpellAbility sa, int min, int max, CardCollectionView from, String message) {
        List<Card> t = told(from, sa, min, max, () -> super.choosePermanentsToSacrifice(sa, min, max, from, message));
        return t != null ? new CardCollection(t) : super.choosePermanentsToSacrifice(sa, min, max, from, message);
    }

    @Override
    public CardCollection chooseCardsToDiscardFrom(Player p, SpellAbility sa, CardCollection from, int min, int max, CardCollectionView visible) {
        List<Card> t = told(from, sa, min, max, () -> List.<Card>of());
        if (t != null) { return new CardCollection(t); }
        return super.chooseCardsToDiscardFrom(p, sa, unneeded(p, from, min), min, max, visible);
    }

    /** What the AI may throw away: the list still needs the other cards. */
    private CardCollection unneeded(Player p, CardCollection from, int min) {
        Guide g = guide();
        if (g == null) { return from; }
        CardCollection out = new CardCollection(g.spares(p, from));
        return out.size() >= Math.max(1, min) ? out : from;
    }

    @Override
    public CardCollectionView chooseCardsToDiscardToMaximumHandSize(int num) {
        Guide g = guide();
        if (g == null) { return super.chooseCardsToDiscardToMaximumHandSize(num); }
        List<Card> out = g.spares(player, player.getCardsIn(ZoneType.Hand));
        if (out.size() < num) { return super.chooseCardsToDiscardToMaximumHandSize(num); }
        return new CardCollection(out.subList(0, num));
    }
}
