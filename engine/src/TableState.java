import com.google.common.collect.Multiset;
import forge.ai.ComputerUtilMana;
import forge.card.mana.ManaCost;
import forge.game.*;
import forge.game.card.*;
import forge.game.keyword.KeywordInterface;
import forge.game.player.Player;
import forge.game.spellability.*;
import forge.game.zone.ZoneType;
import java.util.*;

/**
 * The table as one seat sees it, for the recorded choices and for outside players; see docs/decision-format.md.
 * Nothing the seat may not know goes in: opponents' hands and all libraries are only counted, and a face-down card
 * is named only to a player who may look at it.
 */
final class TableState {
    /** What the cards seen in each game say, by name. The record's first line keeps those that are in no decklist. */
    private static final Map<Game, Map<String, Object>> SEEN = Collections.synchronizedMap(new WeakHashMap<>());

    private TableState() { }

    static Map<String, Object> of(Player me) {
        Game g = me.getGame();
        Map<String, Object> s = new LinkedHashMap<>();
        s.put("turn", g.getPhaseHandler().getTurn());
        s.put("phase", String.valueOf(g.getPhaseHandler().getPhase()));
        s.put("active", String.valueOf(g.getPhaseHandler().getPlayerTurn()));
        if (g.isDay()) { s.put("day_night", "day"); } else if (g.isNight()) { s.put("day_night", "night"); }
        s.put("stack", stack(me));
        s.put("hand", cards(me.getCardsIn(ZoneType.Hand), me));
        List<Object> players = new ArrayList<>();
        for (Player p : g.getPlayers()) { players.add(player(p, me)); }
        s.put("players", players);
        return s;
    }

    private static Map<String, Object> player(Player p, Player viewer) {
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("name", p.getName());
        o.put("life", p.getLife());
        o.put("hand_size", p.getCardsIn(ZoneType.Hand).size());
        o.put("library_size", p.getCardsIn(ZoneType.Library).size());
        Map<String, Integer> dmg = new LinkedHashMap<>();
        for (Map.Entry<Card, Integer> e : p.getCommanderDamage()) { dmg.merge(e.getKey().getName(), e.getValue(), Integer::sum); }
        o.put("commander_damage_taken", dmg);
        Map<String, Integer> casts = new LinkedHashMap<>();
        for (Card c : p.getCommanders()) { if (p.getCommanderCast(c) > 0) { casts.put(c.getName(), p.getCommanderCast(c)); } }
        if (!casts.isEmpty()) { o.put("commander_casts", casts); }
        o.putAll(standing(p));
        o.put("mana_available", ComputerUtilMana.getAvailableManaEstimate(p, true));
        o.put("mana_colors", manaColors(p));
        if (!p.getManaPool().isEmpty()) {
            Map<String, Integer> pool = new LinkedHashMap<>();
            for (var m : p.getManaPool()) { pool.merge(forge.card.MagicColor.toShortString(m.getColor()), 1, Integer::sum); }
            o.put("mana_pool", pool);
        }
        o.put("lands_played", p.getLandsPlayedThisTurn());
        if (p.getMaxLandPlaysInfinite()) { o.put("land_limit", "none"); } else { o.put("land_limit", p.getMaxLandPlays()); }
        for (ZoneType z : List.of(ZoneType.Battlefield, ZoneType.Graveyard, ZoneType.Exile, ZoneType.Command)) {
            List<Card> in = new ArrayList<>();
            // The command zone also holds rules markers that no player would see as a card.
            for (Card c : p.getCardsIn(z)) { if (z != ZoneType.Command || !c.isImmutable() || c.isEmblem() || c.getType().isDungeon()) { in.add(c); } }
            o.put(z.name().toLowerCase(), cards(in, viewer));
        }
        List<Card> phased = phasedOut(p);
        if (!phased.isEmpty()) { o.put("phased_out", cards(phased, viewer)); }
        return o;
    }

    /** What is true of a player beside life: counters (poison, energy and so on) and the designations. */
    static Map<String, Object> standing(Player p) {
        Map<String, Object> o = new LinkedHashMap<>();
        Map<String, Integer> counters = counters(p);
        if (!counters.isEmpty()) { o.put("counters", counters); }
        if (p.isMonarch()) { o.put("monarch", true); }
        if (p.hasInitiative()) { o.put("initiative", true); }
        if (p.hasBlessing()) { o.put("city_blessing", true); }
        if (p.getSpeed() > 0) { o.put("speed", p.getSpeed()); }
        if (p.getNumRingTemptedYou() > 0) { o.put("ring_tempted", p.getNumRingTemptedYou()); }
        return o;
    }

    static List<Card> phasedOut(Player p) {
        List<Card> out = new ArrayList<>();
        for (Card c : p.getCardsIn(ZoneType.Battlefield, false)) { if (c.isPhasedOut()) { out.add(c); } }
        return out;
    }

    static Map<String, Integer> counters(GameEntity e) {
        Map<String, Integer> out = new TreeMap<>();
        for (Multiset.Entry<CounterType> k : e.getCounters().entrySet()) { out.put(k.getElement().getName(), k.getCount()); }
        return out;
    }

    /** The colors (WUBRG, C) that the player's usable mana sources can make now. */
    private static String manaColors(Player p) {
        StringBuilder out = new StringBuilder();
        List<SpellAbility> usable = new ArrayList<>();
        for (Card c : p.getCardsIn(ZoneType.Battlefield)) {
            for (SpellAbility sa : c.getManaAbilities()) {
                sa.setActivatingPlayer(p);
                if (sa.canPlay()) { usable.add(sa); }
            }
        }
        for (String color : List.of("W", "U", "B", "R", "G", "C")) {
            if (usable.stream().anyMatch(sa -> sa.canProduce(color))) { out.append(color); }
        }
        return out.toString();
    }

    private static List<Object> cards(Iterable<Card> from, Player viewer) {
        List<Object> out = new ArrayList<>();
        for (Card c : from) { out.add(card(c, viewer)); }
        return out;
    }

    static boolean known(Card c, Player viewer) { return !c.isFaceDown() || c.getView().canFaceDownBeShownTo(viewer.getView()); }

    /** The name the viewer knows a card by. A face-down card has no name of its own, so its looker gets the printed one. */
    static String name(Card c, Player viewer) {
        if (!known(c, viewer)) { return "Face-down card"; }
        return c.isFaceDown() ? c.getState(forge.card.CardStateName.Original).getName() : c.getName();
    }

    static Map<String, Object> card(Card c, Player viewer) {
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("id", c.getId());
        o.put("name", name(c, viewer));
        if (c.isFaceDown()) { o.put("face_down", true); }
        if (known(c, viewer)) {
            CardState face = c.isFaceDown() ? c.getState(forge.card.CardStateName.Original) : c.getCurrentState();
            o.put("type", (c.isFaceDown() ? face.getType() : c.getType()).toString());
            ManaCost cost = c.isFaceDown() ? face.getManaCost() : c.getManaCost();
            if (cost != null && !cost.isNoCost()) { o.put("cost", cost.toString()); }
            learn(c);
        }
        if (c.isCommander() && known(c, viewer)) { o.put("commander", true); }
        if (c.isCreature()) { o.put("power", c.getNetPower()); o.put("toughness", c.getNetToughness()); }
        Map<String, Integer> counters = counters(c);
        if (!counters.isEmpty()) { o.put("counters", counters); }
        if (c.isInPlay()) { inPlay(c, o); }
        if (c.getType().isDungeon() && c.getCurrentRoom() != null) { o.put("room", c.getCurrentRoom()); }
        return o;
    }

    private static void inPlay(Card c, Map<String, Object> o) {
        o.put("tapped", c.isTapped());
        if (c.isSick()) { o.put("summoning_sick", true); }
        if (c.getDamage() > 0) { o.put("damage", c.getDamage()); }
        if (c.isToken()) { o.put("token", true); }
        if (c.getCopiedPermanent() != null) { o.put("copy", true); }
        if (c.getEntityAttachedTo() != null) { o.put("attached_to", key(c.getEntityAttachedTo())); }
        if (c.getOwner() != c.getController()) { o.put("owner", c.getOwner().getName()); }
        if (c.isCreature()) {
            Set<String> words = new TreeSet<>();
            for (KeywordInterface k : c.getUnhiddenKeywords()) { if (!k.getOriginal().isEmpty()) { words.add(k.getOriginal()); } }
            if (!words.isEmpty()) { o.put("keywords", words); }
        }
        Map<String, Object> chosen = chosen(c);
        if (!chosen.isEmpty()) { o.put("chosen", chosen); }
        if (c.getClassLevel() > 1) { o.put("class_level", c.getClassLevel()); }
        if (c.isSaddled()) { o.put("saddled", true); }
        if (c.isMonstrous()) { o.put("monstrous", true); }
        if (c.isRenowned()) { o.put("renowned", true); }
        if (c.isRingBearer()) { o.put("ring_bearer", true); }
    }

    /** What was chosen for a permanent as it entered, such as Cavern of Souls' creature type. */
    static Map<String, Object> chosen(Card c) {
        Map<String, Object> o = new LinkedHashMap<>();
        if (c.isFaceDown()) { return o; }
        if (c.hasChosenType()) { o.put("type", c.getChosenType()); }
        if (c.hasChosenColor()) {
            List<String> colors = new ArrayList<>();
            c.getChosenColors().forEach(colors::add);
            o.put("color", colors);
        }
        if (c.hasNamedCard()) { o.put("card_name", c.getNamedCard()); }
        if (c.hasChosenNumber()) { o.put("number", c.getChosenNumber()); }
        if (c.hasChosenPlayer()) { o.put("player", c.getChosenPlayer().getName()); }
        if (c.getChosenMode() != null && !c.getChosenMode().isEmpty()) { o.put("mode", c.getChosenMode()); }
        return o;
    }

    /** The stack, top first: who is behind each spell or ability, and what it is aimed at. */
    private static List<Object> stack(Player viewer) {
        List<Object> out = new ArrayList<>();
        for (SpellAbilityStackInstance i : viewer.getGame().getStack()) {
            Card c = i.getSourceCard();
            Map<String, Object> o = new LinkedHashMap<>();
            o.put("id", stackKey(i));
            o.put("name", name(c, viewer));
            o.put("card_id", c.getId());
            o.put("controller", i.getActivatingPlayer().getName());
            o.put("kind", i.isSpell() ? "spell" : i.isTrigger() ? "trigger" : "ability");
            if (known(c, viewer)) { o.put("text", String.valueOf(i.getStackDescription())); learn(c); }
            List<Object> aimed = new ArrayList<>();
            for (SpellAbilityStackInstance part = i; part != null; part = part.getSubInstance()) {
                if (part.getTargetChoices() == null) { continue; }
                for (GameObject t : part.getTargetChoices()) { aimed.add(target(t, viewer)); }
            }
            o.put("targets", aimed);
            out.add(o);
        }
        return out;
    }

    static String stackKey(SpellAbilityStackInstance i) { return "stack:" + i.getId(); }

    /** Something that can be aimed at or chosen, told so that it can be found again in the state. */
    static Map<String, Object> target(Object t, Player viewer) {
        Map<String, Object> o = new LinkedHashMap<>();
        if (t instanceof Card c) {
            o.put("id", key(c));
            o.put("name", name(c, viewer));
            if (c.getController() != null) { o.put("controller", c.getController().getName()); }
            if (known(c, viewer)) { learn(c); }
        } else if (t instanceof GameEntity e) {
            o.put("id", key(e));
            o.put("name", e.getName());
        } else if (t instanceof SpellAbility sa) {
            for (SpellAbilityStackInstance i : viewer.getGame().getStack()) { if (i.getSpellAbility().equals(sa)) { o.put("id", stackKey(i)); } }
            o.put("name", name(sa.getHostCard(), viewer));
            if (sa.getActivatingPlayer() != null) { o.put("controller", sa.getActivatingPlayer().getName()); }
        } else {
            o.put("name", String.valueOf(t));
        }
        return o;
    }

    /** Players and cards have separate id ranges, so the id says which it is. */
    static String key(GameEntity e) { return (e instanceof Player ? "player:" : "card:") + e.getId(); }

    // ---- card texts

    private static void learn(Card c) {
        if (c.isFaceDown() || c.getName().isEmpty()) { return; }
        Map<String, Object> seen = SEEN.computeIfAbsent(c.getGame(), g -> Collections.synchronizedMap(new TreeMap<>()));
        if (seen.containsKey(c.getName())) { return; }
        Map<String, Object> o = new LinkedHashMap<>();
        o.put("type", c.getType().toString());
        ManaCost cost = c.getManaCost();
        if (cost != null && !cost.isNoCost()) { o.put("cost", cost.toString()); }
        if (c.isToken()) {
            o.put("token", true);
            o.put("color", c.getColor().toString());
        }
        if (c.isCreature()) { o.put("power", c.getCurrentState().getBasePower()); o.put("toughness", c.getCurrentState().getBaseToughness()); }
        String text = c.getOracleText();
        o.put("text", text == null || text.isEmpty() ? c.getAbilityText() : text);
        seen.put(c.getName(), o);
    }

    /** The cards seen in this game that none of these decklists names: tokens, emblems, back faces and the like. */
    static Map<String, Object> otherCards(Game game, Set<String> inDecks) {
        Map<String, Object> out = new TreeMap<>(SEEN.getOrDefault(game, Map.of()));
        out.keySet().removeAll(inDecks);
        return out;
    }
}
