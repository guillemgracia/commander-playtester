#!/bin/sh
# run_shard.sh <pods.tsv> <outDir> [timeoutSeconds]  Restarts the runner if a timed-out game would not stop.
FORGE=${FORGE_HOME:-$HOME/forge}; LAB=$(cd "$(dirname "$0")/.." && pwd)
pods=$(realpath "$1"); mkdir -p "$2"; out=$(realpath "$2"); cd "$FORGE" || exit 1
while :; do
  java ${RECORD:+-Drecord=true} ${REPLAY:+-Dreplay=true} -Xmx${HEAP:-2500m} -XX:+UseSerialGC -Dfile.encoding=UTF-8 -cp "$LAB/build:forge-gui-desktop-2.0.16-jar-with-dependencies.jar" \
    PodRunner "$pods" "$out" "$LAB/profiles" "${3:-600}" >>"$out/$(basename "$pods").out" 2>&1
  rc=$?; [ $rc -eq 3 ] || exit $rc
done
