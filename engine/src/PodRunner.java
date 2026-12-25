import com.google.common.eventbus.Subscribe;
import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import forge.GuiDesktop;
import forge.LobbyPlayer;
import forge.ai.*;
import forge.deck.*;
import forge.deck.io.DeckSerializer;
import forge.game.*;
import forge.game.card.Card;
import forge.game.event.GameEventTurnBegan;
import forge.game.player.*;
import forge.game.zone.ZoneType;
import forge.gui.GuiBase;
import forge.item.PaperCard;
import forge.model.FModel;
import forge.util.MyRandom;
import java.io.*;
import java.lang.management.ManagementFactory;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.zip.GZIPOutputStream;

/**
 * Plays 4-player Commander pods headless, one after another in a single JVM, with an AI "brain" per seat.
 *
 * Usage (working directory must be the Forge install):
 *   PodRunner <pods.tsv | -> <outDir> <profileDir> <timeoutSeconds> [cardNamesFile]
 * Each input line: podId, seed, four deck paths, four brains, optional timeout. "-" reads lines from stdin.
 * With "check-hints" as the first argument it only checks hints.txt, and fails when a line is wrong.
 * A line "REBUILD", podId, seed, script.json, timeout plays a written list of plays instead, see Guide and docs/rebuild.md;
 * it also writes <podId>.rebuild.json.
 * Finished pods are skipped, so a run can resume. cardNamesFile receives every card name Forge supports.
 *
 * Brains: heuristic (Forge's rule-based AI), mc (Flat Monte Carlo, Default profile), mc:<Profile>,
 *         profile:<Profile> (rule-based, that profile),
 *         remote:<url> (an outside program decides, see SeatPlayer).
 * Output per pod: <podId>.log.gz, one "TYPE<TAB>message" line per event, first line META.
 */
public class PodRunner {
    /** Exit code when a timed-out game would not stop; the caller restarts the runner, which then resumes. */
    static final int EXIT_STUCK = 3;
    /** -Drecord=true also writes <podId>.jsonl.gz with every choice; see docs/decision-format.md. */
    static final boolean RECORD = Boolean.getBoolean("record");
    /** -Dreplay=true also writes <podId>.replay.jsonl.gz to watch the game; see docs/replay-format.md. */
    static final boolean REPLAY = Boolean.getBoolean("replay");

    public static void main(String[] a) throws Exception {
        boolean serve = a[0].equals("-");
        Path out = Paths.get(a[1]).toAbsolutePath();
        Files.createDirectories(out);
        int timeout = Integer.parseInt(a[3]);
        System.setProperty("java.awt.headless", "true");
        GuiBase.setInterface(new GuiDesktop());
        FModel.initialize(null, null);
        AiProfileUtil.loadAllProfiles(a[2]);
        int problems = 0;
        for (String problem : Hints.apply(Paths.get(System.getProperty("hints", a[2] + "/../hints.txt")))) { problems++; System.err.println("hints.txt " + problem); }
        if (a[0].equals("check-hints")) { System.exit(problems == 0 ? 0 : 1); }
        if (a.length > 4) { writeCardNames(Paths.get(a[4])); writeWeakCards(Paths.get(a[4] + ".weak")); }
        if (serve) { System.out.println("READY"); }
        BufferedReader in = serve ? new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8))
                : Files.newBufferedReader(Paths.get(a[0]));
        for (String line; (line = in.readLine()) != null; ) {
            if (line.isBlank()) { continue; }
            String[] f = line.split("\t");
            if (f[0].equals("REBUILD")) {
                if (!rebuild(f[1], Long.parseLong(f[2]), Paths.get(f[3]), out, Integer.parseInt(f[4]))) { System.exit(EXIT_STUCK); }
                continue;
            }
            if (f.length > 10) { timeout = Integer.parseInt(f[10]); }
            Path dest = out.resolve(f[0] + ".log.gz");
            if (Files.exists(dest)) { continue; }
            boolean stopped = play(f[0], Long.parseLong(f[1]), Arrays.copyOfRange(f, 2, 6), Arrays.copyOfRange(f, 6, 10), f.length > 11 ? f[11].split(",") : null, dest, timeout, null);
            if (!stopped) { System.exit(EXIT_STUCK); }
        }
        System.exit(0);
    }

    static void writeCardNames(Path file) throws IOException {
        Set<String> names = new TreeSet<>();
        for (PaperCard c : FModel.getMagicDb().getCommonCards().getAllCards()) {
            names.add(c.getName());
            names.add(c.getDisplayName()); // reskins, such as a Universes Within name
            if (c.getRules().getOtherPart() != null) {
                names.add(c.getRules().getMainPart().getName());
                names.add(c.getRules().getOtherPart().getName());
                names.add(c.getRules().getMainPart().getName() + " // " + c.getRules().getOtherPart().getName());
            }
        }
        replace(file, names);
    }

    /** The cards the AI plays badly: those Forge marks, without the ones hints.txt frees, and with the ones it calls weak. */
    static void writeWeakCards(Path file) throws IOException {
        Set<String> names = new TreeSet<>(Hints.WEAK);
        for (PaperCard c : FModel.getMagicDb().getCommonCards().getUniqueCards()) {
            if (c.getRules().getAiHints().getRemAIDecks()) { names.add(c.getRules().getName()); }
        }
        replace(file, names);
    }

    private static void replace(Path file, Collection<String> lines) throws IOException {
        Path tmp = file.resolveSibling(file.getFileName() + "." + ProcessHandle.current().pid());
        Files.write(tmp, lines);
        Files.move(tmp, file, StandardCopyOption.ATOMIC_MOVE);
    }

    static LobbyPlayer brain(String name, String brain, String pod, List<String> records) {
        String profile;
        if (brain.startsWith("remote:")) {
            SeatPlayer r = new SeatPlayer(name, brain.substring("remote:".length()), pod, records);
            r.setAiProfile("Heuristic");
            return r;
        }
        if (brain.equals("heuristic")) { profile = "Heuristic"; }
        else if (brain.equals("mc")) { profile = "Default"; }
        else if (brain.startsWith("mc:") || brain.startsWith("profile:")) { profile = brain.substring(brain.indexOf(':') + 1); }
        else { throw new IllegalArgumentException("Unknown brain " + brain); }
        if (!AiProfileUtil.getAvailableProfiles().contains(profile)) { throw new IllegalArgumentException("Unknown profile " + profile); }
        LobbyPlayerAi p = records != null ? new SeatPlayer(name, null, pod, records) : new LobbyPlayerAi(name, null);
        p.setAiProfile(profile);
        return p;
    }

    /** How often a rebuilt game may start again after it found lands that nobody mentioned. */
    private static final int MAX_ATTEMPTS = 40;

    /** Plays the list of plays in a file. Each attempt takes seconds, because Forge's AI has next to nothing to think about. */
    static boolean rebuild(String id, long seed, Path file, Path out, int timeout) throws Exception {
        JsonObject script = new Gson().fromJson(Files.readString(file), JsonObject.class);
        JsonArray seats = script.getAsJsonArray("seats");
        String[] decks = new String[seats.size()], brains = new String[seats.size()], ais = new String[seats.size()];
        for (int i = 0; i < decks.length; i++) {
            decks[i] = file.resolveSibling(seats.get(i).getAsJsonObject().get("deck").getAsString()).toString();
            brains[i] = "heuristic";
            ais[i] = "human";
        }
        Map<Integer, TreeSet<Integer>> lands = new TreeMap<>();
        Set<Integer> neededBy = new TreeSet<>();
        long now = System.nanoTime(), end = now + timeout * 1_000_000_000L, half = now + timeout * 500_000_000L;
        for (int n = 1; ; n++) {
            Guide guide = new Guide(script, lands, neededBy, n < MAX_ATTEMPTS && System.nanoTime() < half);
            int left = (int) Math.max(5, (end - System.nanoTime()) / 1_000_000_000L);
            boolean stopped = play(id, seed, decks, brains, ais, out.resolve(id + ".log.gz"), left, guide);
            if (!stopped || !guide.again) { return stopped; }
        }
    }

    /** guide: the list of plays to follow, or null for a game in which the AIs decide. */
    static boolean play(String id, long seed, String[] decks, String[] brains, String[] ais, Path dest, int timeout, Guide guide) throws Exception {
        GameRules rules = new GameRules(GameType.Commander);
        rules.setAppliedVariants(EnumSet.of(GameType.Commander));
        rules.setGamesPerMatch(1);
        StringBuilder body = new StringBuilder();
        List<RegisteredPlayer> players = new ArrayList<>();
        boolean mc = false;
        List<String> records = RECORD ? new ArrayList<>() : null;
        JsonArray seats = new JsonArray();
        MyRandom.setRandom(new Random(seed));
        for (int i = 0; i < decks.length; i++) {
            Deck deck = DeckSerializer.fromFile(new File(decks[i]));
            if (deck == null) { throw new IOException("Cannot load deck " + decks[i]); }
            RegisteredPlayer rp = RegisteredPlayer.forCommander(deck);
            if (guide != null) {
                SeatPlayer s = new SeatPlayer("Seat" + (i + 1), null, id, records);
                s.setAiProfile("Heuristic");
                s.guide = guide;
                rp.setPlayer(s);
            } else { rp.setPlayer(brain("Seat" + (i + 1), brains[i], id, records)); }
            mc |= brains[i].startsWith("mc");
            players.add(rp);
            StringBuilder cmd = new StringBuilder();
            for (PaperCard c : deck.getCommanders()) { cmd.append(cmd.length() > 0 ? " // " : "").append(c.getName()); }
            int cards = deck.getMain().countAll() + deck.getCommanders().size();
            if (RECORD) { seats.add(seatInfo("Seat" + (i + 1), guide != null ? "human" : brains[i], ais == null ? brains[i] : ais[i], deck)); }
            row(body, "SEAT", "Seat" + (i + 1), guide != null ? "human" : brains[i], deck.getName(), cmd.toString(), String.valueOf(cards));
        }
        Match match = new Match(rules, players, "Pod");
        Game game = match.createGame();
        game.setNoGUIUser();
        if (guide != null) { guide.lead(game); }
        game.AI_FLAT_MONTE_CARLO = mc; // seats opt out through their profile's FLAT_MC_ENABLED
        List<String> snaps = new ArrayList<>();
        game.subscribeToEvents(new Object() {
            @Subscribe public void turn(GameEventTurnBegan e) { snapshot(game, e.turnNumber(), snaps); }
        });

        Reasons reasons = REPLAY ? new Reasons(game) : null;
        Reasons.watch(reasons);
        ReplayWriter replay = REPLAY ? new ReplayWriter(game, reasons) : null;

        var os = (com.sun.management.OperatingSystemMXBean) ManagementFactory.getOperatingSystemMXBean();
        long cpu0 = os.getProcessCpuTime(), t0 = System.nanoTime();
        String status = "ok";
        ExecutorService ex = Executors.newSingleThreadExecutor();
        Future<?> job = ex.submit(() -> match.startGame(game));
        ex.shutdown();
        try {
            job.get(timeout, TimeUnit.SECONDS);
        } catch (TimeoutException e) {
            status = "timeout";
            job.cancel(true);
            game.setGameOver(GameEndReason.Draw);
        } catch (ExecutionException e) {
            status = "error";
            StringWriter sw = new StringWriter();
            e.getCause().printStackTrace(new PrintWriter(sw));
            row(body, "ERROR", sw.toString());
            game.setGameOver(GameEndReason.Draw);
        }
        long wall = (System.nanoTime() - t0) / 1_000_000, cpu = (os.getProcessCpuTime() - cpu0) / 1_000_000;
        boolean stopped = ex.awaitTermination(20, TimeUnit.SECONDS);
        Reasons.watch(null);
        AiCache.clear(); // it would keep this game in memory
        if (guide != null && guide.again && status.equals("ok") && stopped) {
            guide.close();
            if (replay != null) { replay.close(); }
            return true;
        }

        String winner = "";
        GameOutcome o = game.getOutcome();
        if (status.equals("ok") && o != null && !o.isDraw() && o.getWinningLobbyPlayer() != null) { winner = o.getWinningLobbyPlayer().getName(); }
        for (String s : snaps) { body.append(s); }
        for (RegisteredPlayer rp : players) {
            if (rp.getPlayer() instanceof SeatPlayer r && r.isRemote()) {
                row(body, "REMOTE", r.getName(), String.valueOf(r.asked), String.valueOf(r.fellBack), r.lastProblem);
            }
        }
        List<GameLogEntry> log = new ArrayList<>(game.getGameLog().getLogEntries(null));
        Collections.reverse(log);
        for (GameLogEntry l : log) { row(body, l.type().name(), l.message()); }

        StringBuilder all = new StringBuilder();
        row(all, "META", id, String.valueOf(seed), status, winner, String.valueOf(game.getPhaseHandler().getTurn()), String.valueOf(wall), String.valueOf(cpu));
        all.append(body);
        Path tmp = dest.resolveSibling(dest.getFileName() + ".tmp");
        try (Writer w = new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(tmp)), StandardCharsets.UTF_8)) { w.append(all); }
        if (RECORD) { writeRecords(dest.resolveSibling(id + ".jsonl.gz"), id, seats, winner, game, status, records, players); }
        if (replay != null) {
            replay.write(dest.resolveSibling(id + ".replay.jsonl.gz"), winner, game.getPhaseHandler().getTurn());
            if (replay.problem != null) { System.out.println("REPLAY " + id + " stopped: " + replay.problem); }
            if (reasons.problem != null) { System.out.println("REASONS " + id + " stopped: " + reasons.problem); }
        }
        if (guide != null) { Files.writeString(dest.resolveSibling(id + ".rebuild.json"), guide.report(status).toString()); guide.close(); }
        Files.move(tmp, dest, StandardCopyOption.ATOMIC_MOVE);
        System.out.printf("POD %s %s winner=%s turn=%d wall=%dms cpu=%dms%n", id, status, winner, game.getPhaseHandler().getTurn(), wall, cpu);
        return stopped;
    }

    static JsonObject seatInfo(String name, String brain, String ai, Deck deck) {
        JsonObject o = new JsonObject();
        o.addProperty("name", name);
        o.addProperty("player", brain);
        o.addProperty("ai", ai);
        o.addProperty("deck", deck.getName());
        JsonArray commanders = new JsonArray();
        for (PaperCard c : deck.getCommanders()) { commanders.add(c.getName()); }
        o.add("commander", commanders);
        JsonObject list = new JsonObject();
        for (Map.Entry<PaperCard, Integer> e : deck.getMain()) {
            String card = e.getKey().getName();
            list.addProperty(card, e.getValue() + (list.has(card) ? list.get(card).getAsInt() : 0));
        }
        o.add("decklist", list);
        return o;
    }

    static void writeRecords(Path dest, String id, JsonArray seats, String winner, Game game, String status, List<String> records, List<RegisteredPlayer> players) throws IOException {
        JsonObject o = new JsonObject();
        o.addProperty("type", "game");
        o.addProperty("v", 1);
        o.addProperty("id", id);
        o.addProperty("source", players.get(0).getPlayer() instanceof SeatPlayer s && s.guide != null ? "video" : "forge");
        o.addProperty("format", "commander");
        o.add("seats", seats);
        o.addProperty("winner", winner.isEmpty() ? null : winner);
        o.addProperty("turns", game.getPhaseHandler().getTurn());
        o.addProperty("finished", status.equals("ok"));
        Set<String> inDecks = new HashSet<>();
        int unrecorded = 0;
        for (RegisteredPlayer rp : players) {
            for (var section : rp.getDeck()) { for (var e : section.getValue()) { inDecks.add(e.getKey().getName()); } }
            if (rp.getPlayer() instanceof SeatPlayer s) { unrecorded += s.unrecorded; }
        }
        o.add("other_cards", new GsonBuilder().create().toJsonTree(TableState.otherCards(game, inDecks)));
        if (unrecorded > 0) { o.addProperty("choices_lost", unrecorded); }
        try (Writer w = new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(dest)), StandardCharsets.UTF_8)) {
            w.append(new GsonBuilder().serializeNulls().create().toJson(o)).append('\n');
            for (String r : records) { w.append(r).append('\n'); }
        }
    }

    static void snapshot(Game game, int turn, List<String> snaps) {
        for (Player p : game.getPlayers()) {
            int lands = 0, creatures = 0;
            for (Card c : p.getCardsIn(ZoneType.Battlefield)) {
                if (c.isLand()) { lands++; }
                if (c.isCreature()) { creatures++; }
            }
            StringBuilder s = new StringBuilder();
            row(s, "SNAP", String.valueOf(turn), p.getName(), String.valueOf(p.getLife()),
                    String.valueOf(p.getCardsIn(ZoneType.Hand).size()), String.valueOf(lands), String.valueOf(creatures));
            snaps.add(s.toString());
        }
    }

    static void row(StringBuilder sb, String... cols) {
        for (int i = 0; i < cols.length; i++) {
            if (i > 0) { sb.append('\t'); }
            sb.append(cols[i].replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "").replace('\t', ' '));
        }
        sb.append('\n');
    }
}
