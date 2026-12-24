import com.google.common.eventbus.Subscribe;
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
import java.lang.reflect.Method;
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
 * Finished pods are skipped, so a run can resume. cardNamesFile receives every card name Forge supports.
 *
 * Brains: heuristic (Forge's rule-based AI), mc (Flat Monte Carlo, Default profile), mc:<Profile>,
 *         sim (full simulation AI), hybrid (hybrid simulation AI), profile:<Profile> (rule-based, that profile),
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
        addHints();
        if (a.length > 4) { writeCardNames(Paths.get(a[4])); }
        if (serve) { System.out.println("READY"); }
        BufferedReader in = serve ? new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8))
                : Files.newBufferedReader(Paths.get(a[0]));
        for (String line; (line = in.readLine()) != null; ) {
            if (line.isBlank()) { continue; }
            String[] f = line.split("\t");
            if (f.length > 10) { timeout = Integer.parseInt(f[10]); }
            Path dest = out.resolve(f[0] + ".log.gz");
            if (Files.exists(dest)) { continue; }
            boolean stopped = play(f, dest, timeout);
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
        Path tmp = file.resolveSibling(file.getFileName() + "." + ProcessHandle.current().pid());
        Files.write(tmp, names);
        Files.move(tmp, file, StandardCopyOption.ATOMIC_MOVE);
    }

    static LobbyPlayer brain(String name, String brain, String pod, List<String> records) {
        Set<AIOption> opts = null;
        String profile;
        if (brain.startsWith("remote:")) {
            SeatPlayer r = new SeatPlayer(name, brain.substring("remote:".length()), pod, records);
            r.setAiProfile("Heuristic");
            return r;
        }
        if (brain.equals("heuristic")) { profile = "Heuristic"; }
        else if (brain.equals("mc")) { profile = "Default"; }
        else if (brain.startsWith("mc:") || brain.startsWith("profile:")) { profile = brain.substring(brain.indexOf(':') + 1); }
        else if (brain.equals("sim")) { profile = "Heuristic"; opts = EnumSet.of(AIOption.USE_FULL_SIMULATION); }
        else if (brain.equals("hybrid")) { profile = "Heuristic"; opts = EnumSet.of(AIOption.USE_HYBRID_SIMULATION); }
        else { throw new IllegalArgumentException("Unknown brain " + brain); }
        if (!AiProfileUtil.getAvailableProfiles().contains(profile)) { throw new IllegalArgumentException("Unknown profile " + profile); }
        // The simulation AIs replace the controller's decisions, so only the other brains can be recorded.
        LobbyPlayerAi p = records != null && opts == null ? new SeatPlayer(name, null, pod, records) : new LobbyPlayerAi(name, opts);
        p.setAiProfile(profile);
        return p;
    }

    /**
     * What Forge's AI should wait for before it plays a card, for cards whose own script does not say. Forge's scripts
     * use the same NeedsToPlay hint. Ringsight finds a card that shares a color with a legendary creature you control,
     * and the Ring makes any creature legendary, so without a colored creature it finds nothing.
     */
    private static final Map<String, String> NEEDS_TO_PLAY = Map.of("Ringsight", "Creature.YouCtrl+nonColorless");

    /** The hint goes on the card's definition, because Forge makes a card anew from it at every zone change. */
    private static void addHints() throws ReflectiveOperationException {
        Method add = Class.forName("forge.card.CardFace").getDeclaredMethod("addSVar", String.class, String.class);
        add.setAccessible(true); // only Forge's own script reader is meant to call it
        for (Map.Entry<String, String> hint : NEEDS_TO_PLAY.entrySet()) {
            PaperCard c = FModel.getMagicDb().getCommonCards().getCard(hint.getKey());
            if (c != null) { add.invoke(c.getRules().getMainPart(), "NeedsToPlay", hint.getValue()); }
        }
    }

    static boolean play(String[] f, Path dest, int timeout) throws Exception {
        long seed = Long.parseLong(f[1]);
        GameRules rules = new GameRules(GameType.Commander);
        rules.setAppliedVariants(EnumSet.of(GameType.Commander));
        rules.setGamesPerMatch(1);
        StringBuilder body = new StringBuilder();
        List<RegisteredPlayer> players = new ArrayList<>();
        boolean mc = false;
        List<String> records = RECORD ? new ArrayList<>() : null;
        JsonArray seats = new JsonArray();
        MyRandom.setRandom(new Random(seed));
        for (int i = 0; i < 4; i++) {
            Deck deck = DeckSerializer.fromFile(new File(f[2 + i]));
            if (deck == null) { throw new IOException("Cannot load deck " + f[2 + i]); }
            RegisteredPlayer rp = RegisteredPlayer.forCommander(deck);
            rp.setPlayer(brain("Seat" + (i + 1), f[6 + i], f[0], records));
            mc |= f[6 + i].startsWith("mc");
            players.add(rp);
            StringBuilder cmd = new StringBuilder();
            for (PaperCard c : deck.getCommanders()) { cmd.append(cmd.length() > 0 ? " // " : "").append(c.getName()); }
            int cards = deck.getMain().countAll() + deck.getCommanders().size();
            if (RECORD) { seats.add(seatInfo("Seat" + (i + 1), f[6 + i], deck)); }
            row(body, "SEAT", "Seat" + (i + 1), f[6 + i], deck.getName(), cmd.toString(), String.valueOf(cards));
        }
        Match match = new Match(rules, players, "Pod");
        Game game = match.createGame();
        game.setNoGUIUser();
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
        row(all, "META", f[0], f[1], status, winner, String.valueOf(game.getPhaseHandler().getTurn()), String.valueOf(wall), String.valueOf(cpu));
        all.append(body);
        Path tmp = dest.resolveSibling(dest.getFileName() + ".tmp");
        try (Writer w = new OutputStreamWriter(new GZIPOutputStream(Files.newOutputStream(tmp)), StandardCharsets.UTF_8)) { w.append(all); }
        if (RECORD) { writeRecords(dest.resolveSibling(f[0] + ".jsonl.gz"), f[0], seats, winner, game, status, records); }
        if (replay != null) {
            replay.write(dest.resolveSibling(f[0] + ".replay.jsonl.gz"), winner, game.getPhaseHandler().getTurn());
            if (replay.problem != null) { System.out.println("REPLAY " + f[0] + " stopped: " + replay.problem); }
            if (reasons.problem != null) { System.out.println("REASONS " + f[0] + " stopped: " + reasons.problem); }
        }
        Files.move(tmp, dest, StandardCopyOption.ATOMIC_MOVE);
        System.out.printf("POD %s %s winner=%s turn=%d wall=%dms cpu=%dms%n", f[0], status, winner, game.getPhaseHandler().getTurn(), wall, cpu);
        return stopped;
    }

    static JsonObject seatInfo(String name, String brain, Deck deck) {
        JsonObject o = new JsonObject();
        o.addProperty("name", name);
        o.addProperty("player", brain);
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

    static void writeRecords(Path dest, String id, JsonArray seats, String winner, Game game, String status, List<String> records) throws IOException {
        JsonObject o = new JsonObject();
        o.addProperty("type", "game");
        o.addProperty("v", 1);
        o.addProperty("id", id);
        o.addProperty("source", "forge");
        o.addProperty("format", "commander");
        o.add("seats", seats);
        o.addProperty("winner", winner.isEmpty() ? null : winner);
        o.addProperty("turns", game.getPhaseHandler().getTurn());
        o.addProperty("finished", status.equals("ok"));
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
