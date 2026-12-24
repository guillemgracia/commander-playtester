import java.io.*;
import java.nio.file.*;
import java.util.*;
import java.util.zip.ZipFile;
import org.objectweb.asm.*;

/**
 * Build step: WeaveForge <forge.jar> <outDir>. Forge's AI works out why it wants or refuses each play and then keeps
 * only yes or no. This writes copies of its classes that also report those values to Reasons.seen just before the
 * methods below return. Nothing else in them changes. The copies go before Forge's jar on the class path.
 * It fails when a method is missing, so a Forge update cannot silently lose the reasons.
 */
public final class WeaveForge {
    private static final String[] METHODS = { // class, method; add "/n" to pick an overload by its number of arguments
        "SpellAbilityAi canPlayWithSubs", "SpellAbilityAi doTriggerNoCostWithSubs",
        "AiController canPlayAndPayFor", "LandPlanner choose",
        "ComputerUtilCard getBestRemovalTargetAI", "ComputerUtilCard getBestCreatureAI",
        "ComputerUtilCard getWorstCreatureAI", "ComputerUtilCard getMostExpensivePermanentAI/1",
        "ComputerUtilCard getBestLandToRemoveAI", "ComputerUtilCard getCheapestPermanentAI",
        "ComputerUtilCard getWorstPermanentAI",
        "AiAttackController doAssault", "AiAttackController notNeededAsBlockers",
        "AiAttackController declareAttackers", "AiAttackController$SpellAbilityFactors calculate",
        "AiBlockController makeGoodBlocks", "AiBlockController makeGangBlocks", "AiBlockController makeGangNonLethalBlocks",
        "AiBlockController makeTradeBlocks", "AiBlockController makeChumpBlocks/1", "AiBlockController makeMultiChumpBlocks",
        "AiBlockController reinforceBlockersAgainstTrample", "AiBlockController reinforceBlockersToKill",
        "AiBlockController makeChumpBlocksToSavePW", "AiBlockController makeRequiredBlocks", "AiBlockController clearBlockers",
        "simulation/FlatMonteCarloPicker rollout", "simulation/FlatMonteCarloPicker valueAtSecondMain",
        "simulation/FlatMonteCarloPicker chooseImpl/8"};

    public static void main(String[] a) throws IOException {
        Map<String, Set<String>> wanted = new TreeMap<>();
        for (String m : METHODS) { wanted.computeIfAbsent("forge/ai/" + m.split(" ")[0], k -> new TreeSet<>()).add(m.split(" ")[1]); }
        try (ZipFile jar = new ZipFile(a[0])) {
            for (Map.Entry<String, Set<String>> w : wanted.entrySet()) {
                ClassReader in = new ClassReader(jar.getInputStream(jar.getEntry(w.getKey() + ".class")));
                ClassWriter out = new ClassWriter(in, ClassWriter.COMPUTE_MAXS);
                Map<String, Integer> found = new TreeMap<>();
                in.accept(new ClassVisitor(Opcodes.ASM9, out) {
                    @Override public MethodVisitor visitMethod(int access, String name, String desc, String sig, String[] ex) {
                        MethodVisitor next = super.visitMethod(access, name, desc, sig, ex);
                        String exact = name + "/" + Type.getArgumentTypes(desc).length;
                        String key = w.getValue().contains(name) ? name : w.getValue().contains(exact) ? exact : null;
                        if (key == null || (access & (Opcodes.ACC_ABSTRACT | Opcodes.ACC_BRIDGE)) != 0) { return next; }
                        found.merge(key, 1, Integer::sum);
                        return new Report(next, name, desc, (access & Opcodes.ACC_STATIC) != 0);
                    }
                }, 0);
                for (String m : w.getValue()) {
                    if (found.getOrDefault(m, 0) != 1) { throw new IOException(w.getKey() + "." + m + ": found " + found.getOrDefault(m, 0) + " methods, expected 1"); }
                }
                Path to = Paths.get(a[1], w.getKey() + ".class");
                Files.createDirectories(to.getParent());
                Files.write(to, out.toByteArray());
            }
        }
    }

    /** Adds Reasons.seen(result, method, this, arguments) before each return. */
    private static final class Report extends MethodVisitor {
        private final String name;
        private final Type[] args;
        private final Type result;
        private final boolean fixed;

        Report(MethodVisitor next, String name, String desc, boolean fixed) {
            super(Opcodes.ASM9, next);
            this.name = name;
            this.args = Type.getArgumentTypes(desc);
            this.result = Type.getReturnType(desc);
            this.fixed = fixed;
        }

        @Override
        public void visitInsn(int op) {
            if (op >= Opcodes.IRETURN && op <= Opcodes.RETURN) {
                if (op == Opcodes.RETURN) { super.visitInsn(Opcodes.ACONST_NULL); }
                else { super.visitInsn(result.getSize() == 2 ? Opcodes.DUP2 : Opcodes.DUP); box(result); }
                super.visitLdcInsn(name);
                if (fixed) { super.visitInsn(Opcodes.ACONST_NULL); } else { super.visitVarInsn(Opcodes.ALOAD, 0); }
                super.visitIntInsn(Opcodes.BIPUSH, args.length);
                super.visitTypeInsn(Opcodes.ANEWARRAY, "java/lang/Object");
                int slot = fixed ? 0 : 1;
                for (int i = 0; i < args.length; i++) {
                    super.visitInsn(Opcodes.DUP);
                    super.visitIntInsn(Opcodes.BIPUSH, i);
                    super.visitVarInsn(args[i].getOpcode(Opcodes.ILOAD), slot);
                    box(args[i]);
                    super.visitInsn(Opcodes.AASTORE);
                    slot += args[i].getSize();
                }
                super.visitMethodInsn(Opcodes.INVOKESTATIC, "Reasons", "seen",
                        "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/Object;[Ljava/lang/Object;)V", false);
            }
            super.visitInsn(op);
        }

        private void box(Type t) {
            String box = switch (t.getSort()) {
                case Type.BOOLEAN -> "java/lang/Boolean";
                case Type.INT -> "java/lang/Integer";
                case Type.LONG -> "java/lang/Long";
                case Type.OBJECT, Type.ARRAY -> null;
                default -> throw new IllegalArgumentException("cannot report a " + t);
            };
            if (box != null) { super.visitMethodInsn(Opcodes.INVOKESTATIC, box, "valueOf", "(" + t.getDescriptor() + ")L" + box + ";", false); }
        }
    }
}
