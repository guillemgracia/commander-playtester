# Forge simulation engine: headless 4-player Commander games behind a small HTTP service.
FROM python:3.13-slim AS forge
ARG FORGE_VERSION=2.0.16
ADD --checksum=sha256:feb1338c2f4a8c62e9289b6270caa7fcc38f2441d5ec4d7cff237c2c1a3b15d0 \
    https://github.com/Card-Forge/forge/releases/download/forge-${FORGE_VERSION}/forge-installer-${FORGE_VERSION}.tar.bz2 /tmp/forge.tar.bz2
# Leave out the adventure game, music, sounds and skins: simulations never load them.
RUN python3 - <<'PY'
import tarfile
skip = ("res/adventure/", "res/music/", "res/sound/", "res/skins/", "adventure-editor", "forge-gui-mobile", "gdx-", "forge-adventure")
with tarfile.open("/tmp/forge.tar.bz2") as t:
    keep = [m for m in t if not m.name.removeprefix("./").startswith(skip)]
    t.extractall("/opt/forge", members=keep, filter="data")
PY

FROM eclipse-temurin:21-jdk-noble AS runner
ARG FORGE_VERSION=2.0.16
COPY --from=forge /opt/forge/forge-gui-desktop-${FORGE_VERSION}-jar-with-dependencies.jar /forge.jar
# Only used here: WeaveForge changes a few of Forge's AI classes so that they report their reasons.
ADD --checksum=sha256:8cadd43ac5eb6d09de05faecca38b917a040bb9139c7edeb4cc81c740b713281 \
    https://repo1.maven.org/maven2/org/ow2/asm/asm/9.7.1/asm-9.7.1.jar /asm.jar
COPY src/*.java /src/
RUN javac -nowarn -cp /asm.jar -d /weave /src/WeaveForge.java \
 && java -cp /weave:/asm.jar WeaveForge /forge.jar /build
# Forge's look-ahead AI stops working when it can't copy the game; the patch fixes the cases that come up in Commander.
# The patched class goes in /build, which comes before Forge's jar on the classpath.
ADD --checksum=sha256:48fd9b0e30d0f1059405386a2eb706553aff4b8cf26657479e2471fdb83bb0c1 \
    https://raw.githubusercontent.com/Card-Forge/forge/forge-${FORGE_VERSION}/forge-ai/src/main/java/forge/ai/simulation/GameCopier.java /patched/forge/ai/simulation/GameCopier.java
# The AI's check of "remove counters of any type" (Moxite Refinery) crashes, and the AI then passes. The patch says no instead.
ADD --checksum=sha256:5fe219c35f0f7067d7c6943b85c8f7f91272b5ef88707b5b863d24fbaf16f833 \
    https://raw.githubusercontent.com/Card-Forge/forge/forge-${FORGE_VERSION}/forge-ai/src/main/java/forge/ai/ComputerUtilCost.java /patched/forge/ai/ComputerUtilCost.java
COPY patches /patches
RUN apt-get update -qq && apt-get install -yqq patch >/dev/null \
 && patch /patched/forge/ai/simulation/GameCopier.java /patches/GameCopier.patch \
 && patch /patched/forge/ai/ComputerUtilCost.java /patches/ComputerUtilCost.patch \
 && javac -nowarn -cp /forge.jar -d /build /patched/forge/ai/simulation/GameCopier.java /patched/forge/ai/ComputerUtilCost.java
RUN javac -nowarn -cp /build:/forge.jar -d /build /src/PodRunner.java /src/SeatPlayer.java /src/Guide.java /src/GuidedController.java /src/RecordingController.java /src/TableState.java /src/ReplayWriter.java /src/Reasons.java /src/Hints.java

FROM python:3.13-slim
ARG FORGE_VERSION=2.0.16
ENV FORGE_VERSION=${FORGE_VERSION} FORGE_HOME=/opt/forge ENGINE_HOME=/app DATA_DIR=/data \
    WORKERS=2 HEAP=2500m PORT=8081 HOME=/home/engine PYTHONUNBUFFERED=1 PATH=/opt/java/openjdk/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin
COPY --from=eclipse-temurin:21-jre-noble /opt/java/openjdk /opt/java/openjdk
RUN useradd --create-home --home-dir /home/engine --uid 1000 engine && install -d -o engine /data
COPY --from=forge --chown=engine /opt/forge /opt/forge
COPY --from=runner /build /app/build
COPY profiles /app/profiles
COPY ais.json hints.txt scores.txt combos.txt /app/
COPY src/engine.py src/parse_log.py src/score_player.py /app/src/
ARG ENGINE_REVISION=
ENV ENGINE_REVISION=${ENGINE_REVISION}
USER engine
# A typo in scores.txt stops the build too.
RUN python3 /app/src/score_player.py check
# A typo in hints.txt stops the build here instead of being ignored later.
RUN cd /opt/forge && java -Djava.awt.headless=true -cp /app/build:/opt/forge/forge-gui-desktop-${FORGE_VERSION}-jar-with-dependencies.jar PodRunner check-hints /tmp /app/profiles 0
VOLUME /data
EXPOSE 8081
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8081/health', timeout=4)"
CMD ["python3", "/app/src/engine.py"]
