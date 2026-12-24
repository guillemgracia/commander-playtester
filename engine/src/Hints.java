import forge.card.*;
import forge.item.PaperCard;
import forge.model.FModel;
import java.io.IOException;
import java.lang.reflect.*;
import java.nio.file.*;
import java.util.*;

/**
 * Applies hints.txt: our own advice to Forge's AI on when to play a card. The hints go on the card's definition,
 * because Forge makes a card anew from it at every zone change. Forge's files stay as they are.
 */
final class Hints {
    /** Returns what is wrong with the file, one message per line that could not be applied. */
    static List<String> apply(Path file) throws IOException, ReflectiveOperationException {
        List<String> problems = new ArrayList<>();
        int n = 0;
        for (String line : Files.readAllLines(file)) {
            n++;
            if (line.isBlank() || line.startsWith("#")) { continue; }
            String[] f = line.split("\\|", 3);
            String problem = f.length < 3 || f[2].isBlank() ? "expected: Card name | setting | value" : apply(f[0].trim(), f[1].trim(), f[2].trim());
            if (problem != null) { problems.add("line " + n + ": " + problem); }
        }
        return problems;
    }

    /** Cards that hints.txt calls weak, though Forge doesn't mark them. */
    static final Set<String> WEAK = new TreeSet<>();

    private static String apply(String name, String setting, String value) throws ReflectiveOperationException {
        PaperCard card = FModel.getMagicDb().getCommonCards().getCard(name);
        // For an unknown name Forge may answer with a stand-in, so compare.
        if (card == null || !card.getRules().getName().equalsIgnoreCase(name) && !card.getName().equalsIgnoreCase(name)) { return "no card named " + name; }
        switch (setting) {
            case "Play":
                if (!value.equals("yes")) { return "Play can only be yes"; }
                CardAiHints h = card.getRules().getAiHints();
                Field hints = CardRules.class.getDeclaredField("aiHints");
                hints.setAccessible(true);
                hints.set(card.getRules(), new CardAiHints(false, h.getRemRandomDecks(), h.getRemNonCommanderDecks(), h.getDeckHints(), h.getDeckNeeds(), h.getDeckHas()));
                return null;
            case "Weak":
                if (!value.equals("yes")) { return "Weak can only be yes"; }
                WEAK.add(card.getRules().getName());
                return null;
            case "NeedsToPlay":
                set(card, "NeedsToPlay", value);
                return null;
            case "NeedsToCount":
                int space = value.lastIndexOf(' ');
                if (space < 0 || !value.substring(space + 1).matches("(GE|GT|LE|LT|EQ|NE)\\d+")) { return "a count ends with a comparison such as GE4"; }
                set(card, "HintCount", value.substring(0, space));
                set(card, "NeedsToPlayVar", "HintCount " + value.substring(space + 1));
                return null;
            default:
                return "no setting named " + setting;
        }
    }

    /** Cards without variables share one empty map, so the card gets a map of its own. */
    @SuppressWarnings("unchecked")
    private static void set(PaperCard card, String name, String value) throws ReflectiveOperationException {
        Object face = card.getRules().getMainPart();
        Field variables = Class.forName("forge.card.CardFace").getDeclaredField("variables");
        variables.setAccessible(true); // only Forge's own script reader is meant to change it
        Map<String, String> own = new TreeMap<>(String.CASE_INSENSITIVE_ORDER);
        Map<String, String> old = (Map<String, String>) variables.get(face);
        if (old != null) { own.putAll(old); }
        own.put(name, value);
        variables.set(face, own);
    }
}
